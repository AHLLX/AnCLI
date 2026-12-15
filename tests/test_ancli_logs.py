"""Offline tests for unified AnCLI operation logging and `ancli logs`."""

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

from test_install_transaction import BASH, ROOT, posix


def _load_core():
    spec = importlib.util.spec_from_file_location("ancli_logs_core", ROOT / "src" / "ancli-core.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_scrub_secret_text_and_extract_error_lines():
    core = _load_core()
    scrubbed = core._scrub_secret_text(
        "\x1b[91m[X]\x1b[0m ancli config codex-cli --set OPENAI_API_KEY=sk-123456 "
        "proxy=http://alice:hunter2@127.0.0.1:7890 http://127.0.0.1:3080/?token=tok-secret DEEPSEEK_API_KEY=ds-secret"
    )
    assert "private" not in core._scrub_secret_text('TOKEN=private --set OTHER="two private words"')
    assert "sk-123456" not in scrubbed
    assert "hunter2" not in scrubbed
    assert "tok-secret" not in scrubbed
    assert "ds-secret" not in scrubbed
    assert "?token=<redacted>" in scrubbed
    assert "--set OPENAI_API_KEY=<redacted>" in scrubbed
    assert "http://alice:<redacted>@127.0.0.1:7890" in scrubbed

    errors = core._extract_error_lines([
        "[i] Command still running (15s)...",
        "normal download progress line",
        json.dumps({"status": "ok", "changelog": "fixed malloc() crash and failed state"}),
        json.dumps({"status": "error", "error": "upstream timeout"}),
        "\x1b[91m[X] npm ERR! network error\x1b[0m",
        "[X] npm ERR! network error",
        "malloc(): invalid size (unsorted)",
        "退出码: 1",
    ])
    assert errors == [
        "[X] upstream timeout",
        "[X] npm ERR! network error",
        "malloc(): invalid size (unsorted)",
        "退出码: 1",
    ]


def test_record_operation_dedupes_id_and_rotates(tmp_path, monkeypatch):
    core = _load_core()
    ancli_dir = tmp_path / "ancli"
    ancli_dir.mkdir()
    monkeypatch.setattr(core, "ANCLI_DIR", str(ancli_dir))
    monkeypatch.setattr(core, "OPERATIONS_LOG", str(ancli_dir / "operations.jsonl"))
    monkeypatch.setattr(core, "OPERATIONS_LOG_MAX", 5)

    for idx in range(7):
        assert core._record_operation({
            "ts": 1000 + idx,
            "id": f"task_{idx}",
            "channel": "cli",
            "source": "module",
            "action": "check",
            "status": "ok",
            "summary": f"run {idx}",
            "errors": [],
        })

    # Updating an existing task id replaces the entry instead of duplicating it.
    assert core._record_operation({
        "ts": 1006,
        "id": "task_6",
        "channel": "webui",
        "source": "agy",
        "action": "install",
        "status": "failed",
        "summary": "updated failure",
        "errors": ["[X] failed"],
    })

    entries = core._read_operations()
    assert len(entries) == 5
    assert [e["id"] for e in entries] == ["task_2", "task_3", "task_4", "task_5", "task_6"]
    assert entries[-1]["status"] == "failed"
    assert entries[-1]["summary"] == "updated failure"


def test_track_operation_captures_webui_log_and_json_summary(tmp_path, monkeypatch, capsys):
    core = _load_core()
    ancli_dir = tmp_path / "ancli"
    ancli_dir.mkdir()
    monkeypatch.setattr(core, "ANCLI_DIR", str(ancli_dir))
    monkeypatch.setattr(core, "OPERATIONS_LOG", str(ancli_dir / "operations.jsonl"))

    task_id = "1797302400123_42"
    task_log = ancli_dir / f".webui_{task_id}.log"
    task_log.write_text("> npm install -g @openai/codex\nmalloc(): invalid size (unsorted)\n", encoding="utf-8")
    monkeypatch.setenv("ANCLI_TASK_ID", task_id)

    with pytest.raises(SystemExit) as exc:
        with core._track_operation("install", ["install", "codex-cli"]):
            print("Installing Codex CLI...")
            sys.exit(1)
    assert exc.value.code == 1

    monkeypatch.delenv("ANCLI_TASK_ID", raising=False)
    capsys.readouterr()

    # JSON output must stay uncorrupted while check-module summary is extracted cleanly.
    with core._track_operation("check-module", ["check-module", "--channel=beta", "--json"]):
        print(json.dumps({
            "status": "ok",
            "channel": "beta",
            "current_version": "v1.2.676-beta",
            "latest_version": "v1.2.677-beta",
            "has_update": True,
        }))

    out = capsys.readouterr().out.strip()
    assert json.loads(out)["has_update"] is True

    entries = core._read_operations()
    assert len(entries) == 2
    assert entries[0]["id"] == task_id
    assert entries[0]["channel"] == "webui"
    assert entries[0]["source"] == "codex-cli"
    assert entries[0]["status"] == "failed"
    assert entries[0]["exit_code"] == 1
    assert "malloc(): invalid size (unsorted)" in entries[0]["errors"]
    assert entries[1]["channel"] == "cli"
    assert entries[1]["source"] == "module"
    assert entries[1]["status"] == "ok"
    assert "v1.2.676-beta -> v1.2.677-beta" in entries[1]["summary"]


def test_collect_logs_and_cmd_logs_merges_webui_and_app_issues(tmp_path, monkeypatch, capsys):
    core = _load_core()
    ancli_dir = tmp_path / "ancli"
    rootfs = tmp_path / "rootfs"
    (ancli_dir / "bin").mkdir(parents=True)
    (rootfs / "bin").mkdir(parents=True)
    (rootfs / "bin" / "bash").write_text("#!/bin/sh\n", encoding="utf-8")
    (ancli_dir / "bin" / "proot").write_text("proot", encoding="utf-8")

    monkeypatch.setattr(core, "ANCLI_DIR", str(ancli_dir))
    monkeypatch.setattr(core, "ROOTFS", str(rootfs))
    monkeypatch.setattr(core, "INSTALLED_FILE", str(ancli_dir / "installed.json"))
    monkeypatch.setattr(core, "UPDATE_CACHE", str(ancli_dir / ".update_cache.json"))
    monkeypatch.setattr(core, "OPERATIONS_LOG", str(ancli_dir / "operations.jsonl"))
    monkeypatch.setattr(core, "CONFIG_FILE", str(tmp_path / "ancli-config.json"))
    monkeypatch.setattr(core, "_OP_UNINSTALL_GLOB", str(tmp_path / ".ancli-uninstall-*.log.meta"))
    monkeypatch.setattr(core, "_load_bundled_registry", lambda: {
        "apps": {
            "agy": {
                "name": "Antigravity CLI",
                "executable": "agy",
                "version": "1.5.31",
                "version_cmd": "agy --version",
                "latest": {"source": "manifest"},
            }
        }
    })
    monkeypatch.setattr(core, "_guest_binary_status", lambda exe: {"present": False, "path": None})
    monkeypatch.setattr(core, "_android_data_mounted", lambda: True)
    monkeypatch.setattr(core, "_get_detected_proxy", lambda: "127.0.0.1:1080")
    monkeypatch.setattr(core, "_get_current_module_version", lambda: ("v1.2.676-beta", 87))
    monkeypatch.setattr(core, "container_status_payload", lambda: {"config": {"profile": "full", "network_mode": "system", "mirror": "tuna"}})

    (ancli_dir / "installed.json").write_text(json.dumps({
        "agy": {"name": "Antigravity CLI", "executable": "agy", "installed_version": "1.5.28", "version_verified": True}
    }), encoding="utf-8")
    (ancli_dir / ".update_cache.json").write_text(json.dumps({
        "ts": 1797302000,
        "succeeded": 0,
        "failed": 1,
        "latest": {
            "agy": {
                "version": "1.5.31",
                "source": "manifest",
                "error": "HTTP 502 Bad Gateway",
                "version_probe_ok": True,
                "integrity_ok": False,
            }
        },
    }), encoding="utf-8")

    # Persisted success entry + outer WebUI exit failure (e.g. PRoot abort after Python).
    core._record_operation({
        "ts": 1797302100.0,
        "id": "1797302100000_11",
        "channel": "webui",
        "source": "agy",
        "action": "update",
        "command": "ancli update agy",
        "status": "ok",
        "exit_code": 0,
        "duration_s": 2.0,
        "summary": "partial",
        "errors": [],
    })
    (ancli_dir / ".webui_1797302100000_11.log.meta").write_text(json.dumps({
        "id": "1797302100000_11",
        "command": "/data/adb/ksu/bin/ancli update agy",
        "scope": "agy",
        "logFile": str(ancli_dir / ".webui_1797302100000_11.log"),
    }), encoding="utf-8")
    (ancli_dir / ".webui_1797302100000_11.log.exit").write_text("134\n", encoding="utf-8")
    (ancli_dir / ".webui_1797302100000_11.log").write_text(
        "proot error: Aborted (core dumped)\n", encoding="utf-8"
    )

    # Unrecorded container failure present only in WebUI files.
    (ancli_dir / ".webui_1797302200000_22.log.meta").write_text(json.dumps({
        "id": "1797302200000_22",
        "command": "/data/adb/ksu/bin/ancli container install --profile=full",
        "scope": "",
        "logFile": str(ancli_dir / ".webui_1797302200000_22.log"),
    }), encoding="utf-8")
    (ancli_dir / ".webui_1797302200000_22.log.exit").write_text("1\n", encoding="utf-8")
    (ancli_dir / ".webui_1797302200000_22.log").write_text(
        "[X] apt-get failed to fetch archive\n", encoding="utf-8"
    )

    assert core.cmd_logs(["--json", "--failed"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["counts"]["total"] == 2
    assert payload["counts"]["failed"] == 2
    assert len(payload["app_issues"]) == 1
    assert "cloud_error: HTTP 502 Bad Gateway" in payload["app_issues"][0]["problems"]
    assert "executable missing" in payload["app_issues"][0]["problems"]
    assert payload["operations"][0]["id"] == "1797302200000_22"
    assert payload["operations"][0]["action"] == "container"
    assert payload["operations"][1]["id"] == "1797302100000_11"
    assert payload["operations"][1]["status"] == "failed"
    assert payload["operations"][1]["exit_code"] == 134
    assert any("Aborted" in e for e in payload["operations"][1]["errors"])

    # Text mode & --clear
    assert core.cmd_logs(["--source=agy"]) == 0
    text_out = capsys.readouterr().out
    assert "AnCLI 统一诊断与操作日志" in text_out
    assert "Antigravity CLI" in text_out
    assert "Aborted" in text_out

    assert core.cmd_logs(["--clear", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["cleared"] is True
    assert core._read_operations() == []


def test_shell_scripts_syntax_and_archive_tasks(tmp_path):
    for rel in (
        "src/module/system/bin/ancli",
        "src/module/container-bootstrap.sh",
        "src/module/module-update.sh",
    ):
        r = subprocess.run([BASH, "-n", posix(ROOT / rel)], capture_output=True, encoding="utf-8", check=False)
        assert r.returncode == 0, f"{rel}: {r.stderr}"

    ancli_dir = tmp_path / "ancli"
    ancli_dir.mkdir()
    script_src = (ROOT / "src" / "module" / "container-bootstrap.sh").read_text(encoding="utf-8")
    patched = script_src.replace('ANCLI_DIR="/data/local/tmp/ancli"', f'ANCLI_DIR="{posix(ancli_dir)}"', 1)
    if sys.platform == "win32":  # Git Bash lacks flock
        patched = patched.replace("flock -x 0 <&9", "true")
    test_script = tmp_path / "container-bootstrap.sh"
    test_script.write_text(patched, encoding="utf-8", newline="\n")

    log_file = ancli_dir / ".webui_1797302300000_33.log"
    log_file.write_text("[X] PRoot TLS alignment failed TOKEN=secret-one\nAborted\n", encoding="utf-8")
    (ancli_dir / ".webui_1797302300000_33.log.exit").write_text("134\n", encoding="utf-8")
    (ancli_dir / ".webui_1797302300000_33.log.meta").write_text(json.dumps({
        "id": "1797302300000_33",
        "command": "/data/adb/ksu/bin/ancli uninstall codex-cli --set KEY=secret-two",
        "scope": "codex-cli",
        "logFile": posix(log_file),
    }), encoding="utf-8")

    r_arch = subprocess.run(
        [BASH, posix(test_script), "archive-tasks", posix(log_file)],
        capture_output=True,
        encoding="utf-8",
        check=False,
    )
    assert r_arch.returncode == 0, r_arch.stderr
    subprocess.run(r_arch.args, check=True)
    ops_lines = (ancli_dir / "operations.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(ops_lines) == 1
    assert "secret-" not in ops_lines[0]
    entry = json.loads(ops_lines[0])
    assert entry["action"] == "uninstall"
    assert entry["id"] == "1797302300000_33"
    assert entry["source"] == "codex-cli"
    assert entry["status"] == "failed"
    assert entry["exit_code"] == 134
    assert any("Aborted" in err for err in entry["errors"])

    meta = Path(str(log_file) + ".meta")
    meta.write_text("{}", encoding="utf-8")
    assert subprocess.run(r_arch.args).returncode != 0
    assert log_file.exists()

    r_logs = subprocess.run(
        [BASH, posix(test_script), "logs", "--json"],
        capture_output=True,
        encoding="utf-8",
        check=False,
    )
    assert r_logs.returncode == 0, r_logs.stderr
    parsed = json.loads(r_logs.stdout)
    assert parsed["rootfs_ready"] is False
    assert len(parsed["operations"]) == 1
    assert parsed["operations"][0]["id"] == "1797302300000_33"

    for flags in (("--clear", "--json"), ("--json", "--clear")):
        operations_log = ancli_dir / "operations.jsonl"
        operations_log.write_text(ops_lines[0] + "\n", encoding="utf-8")
        cleared = subprocess.run(
            [BASH, posix(test_script), "logs", *flags],
            capture_output=True,
            encoding="utf-8",
            check=True,
        )
        assert json.loads(cleared.stdout) == {"status": "ok", "cleared": True}
        assert not operations_log.exists()


def test_reset_environment_clears_operations_log(tmp_path, monkeypatch):
    core = _load_core()
    ancli_dir = tmp_path / "ancli"
    rootfs = tmp_path / "rootfs"
    (ancli_dir / "bin").mkdir(parents=True)
    (rootfs / "root").mkdir(parents=True)
    (rootfs / "usr" / "local" / "bin").mkdir(parents=True)
    (rootfs / "usr" / "bin").mkdir(parents=True)
    (rootfs / "bin").mkdir(parents=True)

    monkeypatch.setattr(core, "ANCLI_DIR", str(ancli_dir))
    monkeypatch.setattr(core, "ROOTFS", str(rootfs))
    monkeypatch.setattr(core, "MOD_DIR", str(tmp_path / "mod"))
    monkeypatch.setattr(core, "KSU_BIN", str(tmp_path / "ksu" / "bin"))
    monkeypatch.setattr(core, "AP_BIN", str(tmp_path / "ap" / "bin"))
    monkeypatch.setattr(core, "INSTALLED_FILE", str(ancli_dir / "installed.json"))
    monkeypatch.setattr(core, "SECRETS_DIR", str(ancli_dir / "secrets"))
    monkeypatch.setattr(core, "UPDATE_CACHE", str(ancli_dir / ".update_cache.json"))
    monkeypatch.setattr(core, "DNS_CACHE", str(ancli_dir / ".dns_cache"))
    monkeypatch.setattr(core, "OPERATIONS_LOG", str(ancli_dir / "operations.jsonl"))
    monkeypatch.setattr(core, "CONFIG_FILE", str(rootfs / "root" / ".ancli-config.json"))
    monkeypatch.setattr(core, "SHARED_SKILL_DIR", str(rootfs / "root" / ".agents" / "skills"))
    monkeypatch.setattr(core, "_fix_config_permissions", lambda: None)

    core._record_operation({
        "ts": 1000,
        "id": "old_op",
        "channel": "cli",
        "source": "module",
        "action": "check",
        "status": "ok",
        "summary": "old",
        "errors": [],
    })
    assert (ancli_dir / "operations.jsonl").exists()
    result = core.reset_environment(verbose=False)
    assert result["status"] == "ok"
    assert not (ancli_dir / "operations.jsonl").exists()


def test_operation_threads_do_not_overwrite_each_other(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    core = _load_core()
    monkeypatch.setattr(core, "ANCLI_DIR", str(tmp_path))
    monkeypatch.setattr(core, "OPERATIONS_LOG", str(tmp_path / "operations.jsonl"))
    with ThreadPoolExecutor(max_workers=6) as pool:
        assert all(pool.map(core._record_operation, [{"id": f"1_{n}"} for n in range(30)]))
    assert len({op["id"] for op in core._read_operations()}) == 30
