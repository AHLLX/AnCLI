#!/usr/bin/env python3
"""AnCLI 核心包管理器与容器运行态控制器 (ancli-core.py)。

运行于 Ubuntu PRoot 容器内部，严格仅依赖 Python 标准库，负责：
1. 全局配置管理（default_cwd、lang、proxy_mode、proxy_url）与多语言文案；
2. 随模块打包的离线应用目录 (registry.json) 加载与已安装状态 (installed.json) 持久化；
3. 双注入 (Dual-Injection) 包装脚本生成（/data/adb/modules/ancli/system/bin 与 KSU/AP 动态 bin）及密钥隔离；
4. 命令白名单校验、本地版本探针与上游最新版本检查 (.update_cache.json)；
5. 运行时上下文 (AGENTS.md)、共享技能目录 (~/.agents/skills)、DNS/app-data 通道、dsh Cookie 补丁与 xdg-open 宿主机桥接；
6. 交互式终端菜单及供 WebUI / 自动化调用的 `--json` 结构化接口。
"""

import os
import sys
import glob
import json
import shlex
import time
import threading
import tempfile
import subprocess
import shutil
import urllib.request
import urllib.parse
import urllib.error
import http.client
import re
import ssl
import contextlib
import datetime
import tarfile
import zipfile
import hashlib
import platform

# Capture stdlib urlopen at import time so per-request ProxyHandler openers stay
# active in production while test fixtures monkeypatching urllib.request.urlopen
# still intercept every HTTP request deterministically.
_STDLIB_URLOPEN = urllib.request.urlopen

# 2026-11-13: TLS 降级回退仅限定在单次请求作用域内，严禁修改全局 ssl 上下文，
# 以防止容器内 CA 证书库不完整时意外削弱全进程 TLS 校验安全性。

# PRoot 容器内部与宿主机映射核心路径
ANCLI_DIR = "/data/local/tmp/ancli"
ROOTFS = f"{ANCLI_DIR}/rootfs"
MOD_DIR = "/data/adb/modules/ancli"

# KernelSU / APatch 动态即时生效 bin 目录
KSU_BIN = "/data/adb/ksu/bin"
AP_BIN  = "/data/adb/ap/bin"

VERSION = "1.2.688-beta"
VERSION_CODE = 100

# 2026-11-13: 应用目录随模块固化打包；官方版本检查直接读取各应用自身的 `latest` 字段，
# 不再从网络拉取第二份 AnCLI 注册表。
INSTALLED_FILE = f"{ANCLI_DIR}/installed.json"
SECRETS_DIR    = f"{ANCLI_DIR}/secrets"   # 各工具独立的 API 密钥文件（权限 0600）
CONFIG_FILE    = "/root/.ancli-config.json"

# 当调用方从根目录 "/" 启动时（如 Termius 或新 su 会话），默认重定向至较小且已知的目录，
# 避免 Node/TUI 工具扫描包含大量 Codex 缓存、会话和 skills 的 /root。
DEFAULT_CWD    = "/root/.ancli-work"
# 2026-11-13: `ancli config` 仅接受以下全局配置键；各工具的 API 密钥仍由注册表定义并保存在 secrets/<tool>.env。
GLOBAL_CONFIG_KEYS = (
    "default_cwd",
    "lang",
    "proxy_mode",
    "proxy_url",
    "agent_memory",
    "update_channel",
    "container_profile",
)
# 运行时动态绑定挂载的 Android 根目录（在 $ROOTFS 磁盘上不存在实体目录，校验存在性时跳过）
BIND_MOUNT_ROOTS = ("/dev", "/proc", "/sys", "/sdcard", "/storage", "/mnt",
                    "/data", "/apex", "/system", "/linkerconfig")
# `ancli check` 写入的官方最新版本缓存，会合并到 `ancli list --json` 输出中供 WebUI 离线兜底
UPDATE_CACHE   = f"{ANCLI_DIR}/.update_cache.json"
OPERATIONS_LOG = f"{ANCLI_DIR}/operations.jsonl"
OPERATIONS_LOG_MAX = 200
_OP_UNINSTALL_GLOB = "/data/local/tmp/.ancli-uninstall-*.log.meta"
MODULE_UPDATE_DIR = "/sdcard/Download"
CONTAINER_CONFIG_FILE = f"{ANCLI_DIR}/container-config.json"
CONTAINER_PROFILES_FILE = f"{ANCLI_DIR}/container-profiles.json"
DNS_CACHE      = f"{ANCLI_DIR}/.dns_cache"   # 由宿主机 ancli_env.sh 探测写入的真实 DNS 缓存
CHECK_TTL      = 6 * 3600                 # 旧版 WebUI 客户端参考的缓存提示周期（6 小时）
CHECK_TTL_FAILED = 15 * 60                # 检查失败后的较短重试提示周期（15 分钟）
PROBE_TIMEOUT  = 20                       # 单次 `version_cmd` 版本探针超时时间（秒）

# 容器内命令执行安全白名单前缀（管道安装脚本使用 `env` 注入变量后再调用 `bash`）
ALLOWED_CMD_PREFIXES = ("pip ", "npm ", "apt-get ", "apt ", "curl ", "rm ", "agy ", "bash ", "sh ", "env ")
GUEST_BIN_DIRS = ("/usr/local/bin", "/usr/bin", "/bin", "/root/.local/bin")

# ---------------------------------------------------------------------------
# 全局配置与多语言支持 (Configuration & Multi-language Support)
# ---------------------------------------------------------------------------

def _detect_arch():
    m = platform.machine().lower()
    if m in ("aarch64", "arm64"):
        return "arm64"
    if m in ("x86_64", "amd64"):
        return "x86_64"
    return m or "unknown"


def load_config():
    """读取全局配置文件 `/root/.ancli-config.json`，缺失或损坏时回退默认中文配置。"""
    if os.path.exists(CONFIG_FILE):
        try:
            with open(CONFIG_FILE, "r") as f:
                return json.load(f)
        except Exception:
            pass
    return {"lang": "zh"}


def load_container_profiles():
    """Load the bundled container profile catalog without network access."""
    candidates = (CONTAINER_PROFILES_FILE, os.path.join(ANCLI_DIR, "bin", "container-profiles.json"))
    for path in candidates:
        try:
            with open(path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            if isinstance(data.get("profiles"), dict):
                return data
        except (OSError, ValueError, TypeError):
            continue
    return {"schema_version": 1, "default_profile": "standard", "profiles": {}}


def load_container_config(profiles=None):
    """Return persisted host-side container settings with safe defaults."""
    defaults = {
        "profile": "standard",
        "install_mode": "deferred",
        "network_mode": "system",
        "proxy_url": "",
        "mirror": "tuna",
    }
    try:
        with open(CONTAINER_CONFIG_FILE, "r", encoding="utf-8") as fh:
            value = json.load(fh)
        if isinstance(value, dict):
            defaults.update({k: value[k] for k in defaults if k in value})
    except (OSError, ValueError, TypeError):
        pass
    if profiles is None:
        profiles = load_container_profiles().get("profiles") or {}
    valid_profiles = set(profiles.keys()) if profiles else {"minimal", "standard", "developer", "full"}
    if defaults["profile"] not in valid_profiles:
        defaults["profile"] = "standard"
    if defaults["install_mode"] not in ("installed", "deferred"):
        defaults["install_mode"] = "deferred"
    if defaults["network_mode"] not in ("system", "manual", "direct"):
        defaults["network_mode"] = "system"
    defaults["proxy_url"] = str(defaults.get("proxy_url") or "")
    if defaults["mirror"] not in ("tuna", "ustc", "official"):
        defaults["mirror"] = "tuna"
    profile = profiles.get(defaults["profile"], {})
    defaults["profile_name"] = profile.get("name", defaults["profile"])
    defaults["description"] = profile.get("description", "")
    defaults["estimated_size_mb"] = profile.get("estimated_size_mb", 0)
    defaults["host_arch"] = _detect_arch()
    defaults["rootfs_arch"] = _detect_arch()
    defaults["rootfs_ready"] = os.path.exists(f"{ROOTFS}/bin/bash") or os.path.exists("/bin/bash")
    defaults["proot_deployed"] = os.path.exists(f"{ANCLI_DIR}/bin/proot")
    return defaults


def _normalize_proxy_url(value):
    """Normalize and validate an HTTP(S) proxy URL. Returns (ok, normalized_or_error)."""
    value = (value or "").strip()
    if value:
        # 支持用户直接填写 IP:端口（如 192.168.1.10:7890），自动补全协议前缀
        if not re.match(r'^[a-zA-Z]+://', value):
            value = f"http://{value}"
        try:
            parsed = urllib.parse.urlparse(value)
            scheme = parsed.scheme
            hostname = parsed.hostname
            username = parsed.username
            password = parsed.password
            port = parsed.port
        except ValueError as exc:
            if "out of range" in str(exc).lower():
                return False, "代理端口必须在 1 到 65535 之间"
            return False, "代理地址格式错误，请输入 IP:端口 或 http://IP:端口"
        if scheme not in ("http", "https") or not hostname:
            return False, "代理地址格式错误，请输入 IP:端口 或 http://IP:端口"
        if username or password or "\n" in value or "\r" in value or "\x00" in value:
            return False, "代理地址不能包含认证信息或控制字符"
        if port is None or not (1 <= port <= 65535):
            return False, "代理端口必须在 1 到 65535 之间"
    return True, value


def _update_container_config(profile=None, network=None, mirror=None, proxy_url=None):
    """Merge updates into container-config.json without dropping unrelated keys."""
    profiles = load_container_profiles().get("profiles") or {}
    valid_profiles = set(profiles.keys()) if profiles else {"minimal", "standard", "developer", "full"}

    raw = {}
    try:
        with open(CONTAINER_CONFIG_FILE, "r", encoding="utf-8") as fh:
            loaded = json.load(fh)
        if isinstance(loaded, dict):
            raw = loaded
    except (OSError, ValueError, TypeError):
        pass

    merged = {
        "profile": "standard",
        "install_mode": "deferred",
        "network_mode": "system",
        "proxy_url": "",
        "mirror": "tuna",
    }
    merged.update(raw)

    if profile is not None:
        profile = str(profile).strip()
        if profile not in valid_profiles:
            return False, f"无效容器规格：{profile}"
        merged["profile"] = profile
    if network is not None:
        network = str(network).strip().lower()
        if network not in ("system", "manual", "direct"):
            return False, f"无效网络模式：{network}"
        merged["network_mode"] = network
    if mirror is not None:
        mirror = str(mirror).strip().lower()
        if mirror not in ("tuna", "ustc", "official"):
            return False, f"无效镜像源：{mirror}"
        merged["mirror"] = mirror
    if proxy_url is not None:
        ok, norm_or_err = _normalize_proxy_url(proxy_url)
        if not ok:
            return False, norm_or_err
        merged["proxy_url"] = norm_or_err

    if merged.get("profile") in profiles:
        merged["estimated_size_mb"] = profiles[merged["profile"]].get("estimated_size_mb", 0)
    else:
        merged.setdefault("estimated_size_mb", 0)

    os.makedirs(os.path.dirname(CONTAINER_CONFIG_FILE), exist_ok=True)
    tmp = CONTAINER_CONFIG_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(merged, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, CONTAINER_CONFIG_FILE)
    return True, ""


def container_status_payload():
    profiles = load_container_profiles().get("profiles") or {}
    config = load_container_config(profiles)
    return {"config": config, "profiles": profiles}

def save_config(config):
    """将全局配置字典持久化写入 `/root/.ancli-config.json`。"""
    try:
        with open(CONFIG_FILE, "w") as f:
            json.dump(config, f, indent=2)
    except Exception:
        pass


def get_default_cwd():
    """Configured default working directory; "" means the built-in DEFAULT_CWD."""
    return (load_config().get("default_cwd") or "").strip()


def _cwd_visible_in_container(path):
    """True when `path` exists from inside the container.

    Bind-mounted roots do not exist under $ROOTFS on disk, so they are accepted
    without an existence check (the wrapper binds them at run time)."""
    if any(path == root or path.startswith(root + "/") for root in BIND_MOUNT_ROOTS):
        return True
    try:
        return os.path.isdir(ROOTFS + path)
    except OSError:
        return False


def set_default_cwd(value):
    """Persist the default working directory. Returns (ok, error)."""
    value = (value or "").strip()
    if value:
        if not value.startswith("/"):
            return False, "默认目录必须是绝对路径（例如 /sdcard 或 /sdcard/projects）"
        parts = [p for p in value.split("/") if p]
        if any(p in (".", "..") for p in parts):
            return False, "默认目录不能包含 . 或 .."
        if "\n" in value or "\x00" in value:
            return False, "默认目录包含非法字符"
        value = value.rstrip("/") or "/"
        if not _cwd_visible_in_container(value):
            return False, f"容器里看不到这个目录：{value}（先创建它，或检查拼写）"
    cfg = load_config()
    cfg["default_cwd"] = value
    save_config(cfg)
    return True, ""


def set_lang(value):
    """Persist the menu language. Returns (ok, error)."""
    value = (value or "").strip().lower()
    if value not in STRINGS:
        return False, f"不支持的语言：{value}（可选：{', '.join(STRINGS)}）"
    cfg = load_config()
    cfg["lang"] = value
    save_config(cfg)
    return True, ""


def set_proxy_url(value):
    """持久化手动代理地址（格式支持 IP:端口 或 http(s)://IP:端口），置空则回退至系统探测。"""
    ok, result = _normalize_proxy_url(value)
    if not ok:
        return False, result
    cfg = load_config()
    cfg["proxy_url"] = result
    save_config(cfg)
    return True, ""


def _get_detected_proxy():
    """返回当前检测到的代理地址（格式为 'IP:端口'），未连接或未检测到时返回空字符串。"""
    cfg = load_config()
    mode = cfg.get("proxy_mode", "system")
    if mode == "direct":
        return ""
    if mode == "manual":
        raw = (cfg.get("proxy_url") or "").strip()
        if raw:
            if not re.match(r'^[a-zA-Z]+://', raw):
                raw = f"http://{raw}"
            try:
                p = urllib.parse.urlparse(raw)
                if p.hostname and p.port:
                    return f"{p.hostname}:{p.port}"
            except ValueError:
                pass
        return ""

    # mode == "system": 优先从宿主机 ancli_env.sh 探测并写入的缓存读取
    cache_files = (f"{ANCLI_DIR}/.proxy_cache", f"{ANCLI_DIR}/.proxy_cache_last")
    now_ts = int(time.time())
    for c_path in cache_files:
        try:
            if os.path.exists(c_path):
                with open(c_path, "r", encoding="utf-8", errors="ignore") as f:
                    line = f.readline().strip()
                if line:
                    parts = line.split()
                    if len(parts) >= 2 and parts[0] and parts[1].isdigit():
                        if len(parts) >= 3 and parts[2].isdigit():
                            ts = int(parts[2])
                            if ts > 0 and (now_ts - ts > 3600):
                                continue  # 超过 1 小时的代理缓存失效，不作为当前生效代理
                        return f"{parts[0]}:{parts[1]}"
        except OSError:
            pass

    # 尝试从进程环境变量回退提取
    for env_key in ("http_proxy", "all_proxy", "HTTP_PROXY", "ALL_PROXY"):
        val = os.environ.get(env_key)
        if val:
            val = val.strip()
            if not re.match(r'^[a-zA-Z]+://', val):
                val = f"http://{val}"
            try:
                p = urllib.parse.urlparse(val)
                if p.hostname and p.port:
                    return f"{p.hostname}:{p.port}"
            except ValueError:
                pass
    return ""


def set_proxy_mode(value):
    """校验并持久化全局代理模式（system / manual / direct），返回 `(ok, error)`。"""
    value = (value or "").strip().lower()
    if value not in ("system", "manual", "direct"):
        return False, "代理模式必须是 system、manual 或 direct"
    cfg = load_config()
    cfg["proxy_mode"] = value
    if value == "direct":
        # 直连模式下清空旧的宿主代理缓存，防止残留旧代理污染
        for p in (f"{ANCLI_DIR}/.proxy_cache", f"{ANCLI_DIR}/.proxy_cache_last"):
            try:
                if os.path.exists(p):
                    os.remove(p)
            except OSError:
                pass
    save_config(cfg)
    return True, ""


def set_agent_memory(value):
    """设置是否启用 Agent 全局记忆模板（enabled / disabled），置空返回错误。"""
    val = (value or "").strip().lower()
    if val in ("1", "true", "enabled", "yes", "on", "add"):
        mode = "enabled"
    elif val in ("0", "false", "disabled", "no", "off", "none", "skip"):
        mode = "disabled"
    else:
        return False, "agent_memory 必须是 enabled (添加) 或 disabled (不添加)"
    cfg = load_config()
    cfg["agent_memory"] = mode
    save_config(cfg)
    setup_runtime_context(verbose=False)
    return True, ""


def set_update_channel(value):
    """设置模块更新通道（stable / beta），空或非法返回错误。"""
    val = (value or "").strip().lower()
    if val not in ("stable", "beta"):
        return False, "更新通道必须是 stable (正式主线) 或 beta (Beta 预览)"
    cfg = load_config()
    cfg["update_channel"] = val
    save_config(cfg)
    return True, ""


def set_container_profile(value):
    """Persist the selected container profile even before rootfs installation."""
    val = (value or "").strip()
    if not val:
        return False, "容器规格不能为空"
    return _update_container_config(profile=val)


def settings_command(argv):
    """Handle `ancli config` without an app id (global settings only)."""
    errors = []
    memory = None
    changed_default_cwd = False
    for key, value in parse_set_env(argv).items():
        if key == "default_cwd":
            ok, err = set_default_cwd(value)
            changed_default_cwd = changed_default_cwd or ok
        elif key == "lang":
            ok, err = set_lang(value)
        elif key == "proxy_url":
            ok, err = set_proxy_url(value)
        elif key == "proxy_mode":
            ok, err = set_proxy_mode(value)
        elif key == "agent_memory":
            ok, err = set_agent_memory(value)
        elif key == "update_channel":
            ok, err = set_update_channel(value)
        elif key == "container_profile":
            ok, err = set_container_profile(value)
        else:
            ok, err = False, f"未知配置项：{key}（支持 {', '.join(GLOBAL_CONFIG_KEYS)}）"
        if not ok:
            errors.append(err)

    cfg = load_config()
    container_cfg = load_container_config()
    if changed_default_cwd:
        # Refresh the guest-global context after a configuration change. JSON
        # callers receive the result as data; human callers get the progress line.
        memory = setup_runtime_context(verbose="--json" not in argv)
    detected_proxy = _get_detected_proxy()
    if "--json" in argv:
        payload = {
            "lang": cfg.get("lang", "zh"),
            "default_cwd": cfg.get("default_cwd", ""),
            "effective_cwd": cfg.get("default_cwd") or DEFAULT_CWD,
            "proxy_url": cfg.get("proxy_url", ""),
            "proxy_mode": cfg.get("proxy_mode", "system"),
            "agent_memory": cfg.get("agent_memory", "unconfigured"),
            "update_channel": cfg.get("update_channel", "stable"),
            "container_profile": container_cfg.get("profile", "standard"),
            "detected_proxy": detected_proxy,
            "proxy_connected": bool(detected_proxy),
            "supported_keys": list(GLOBAL_CONFIG_KEYS),
        }
        if memory is not None:
            payload["runtime_context"] = memory
        print(json.dumps(payload, ensure_ascii=False))
    else:
        configured = cfg.get("default_cwd", "")
        print(f"默认工作目录: {configured or DEFAULT_CWD}"
              f"{'' if configured else '（内置默认）'}")
        print("  从 / 启动工具时使用；设置示例："
              "ancli config --set default_cwd=/sdcard/projects")
        print(f"语言: {cfg.get('lang', 'zh')}")
        print(f"代理模式: {cfg.get('proxy_mode', 'system')}")
        print(f"代理地址: {cfg.get('proxy_url') or '未设置'}")
        print(f"当前代理: {detected_proxy or '未连接'}")
        print(f"Agent全局记忆: {cfg.get('agent_memory', '未选择 (默认开启)')}")
        chan = cfg.get('update_channel', 'stable')
        print(f"更新通道: {'Beta 预览 (beta)' if chan == 'beta' else '正式主线 (stable)'}")
        print(f"容器规格: {container_cfg.get('profile', 'standard')}")
    err_stream = sys.stderr if "--json" in argv else sys.stdout
    for err in errors:
        print(f"\033[91m[X] {err}\033[0m", file=err_stream)
    if errors:
        raise SystemExit(1)

CURRENT_CONFIG = load_config()
LANG = CURRENT_CONFIG.get("lang", "zh")

# 2026-11-13: Keep the terminal menu short; details belong in help and logs.
STRINGS = {
    "zh": {
        "title": "AnCLI",
        "repair_opt": "修复环境",
        "check_opt": "检查更新",
        "check_title": "检查更新",
        "uninstall_opt": "卸载",
        "lang_opt": "切换语言（中文）",
        "exit_opt": "退出",
        "choose_opt": "请选择一个选项: ",
        "installed": "[已安装]",
        "invalid_choice": "无效的选择。",
        
        "uninstall_menu_title": "卸载",
        "uninstall_specific": "卸载指定应用",
        "uninstall_all": "卸载全部应用（保留环境）",
        "uninstall_complete": "完全卸载",
        "cancel": "取消",
        "no_apps_installed": "尚未安装任何应用。",
        "select_app_uninstall": "选择要卸载的应用:",
        "enter_num_uninstall": "输入数字进行卸载 (0 取消): ",
        "confirm_uninstall_all": "确定要卸载所有应用吗？(y/n): ",
        "all_apps_uninstalled": "[OK] 所有应用已卸载。",
        "uninstall_instructions": "\n\033[91m管理器卸载和 WebUI 彻底卸载都会删除容器、工具、密钥和配置。请先备份，然后从 Magisk、KernelSU 或 APatch 管理器卸载模块并重启。\033[0m\n",
        
        "manage_title": "管理 {}",
        "manage_update": "更新",
        "manage_uninstall": "卸载",
        "manage_config": "配置环境变量",
        "manage_cancel": "取消",
        "action_prompt": "操作: ",
        
        "help_text": """\033[1;36mAnCLI (Android CLI) - 命令行环境管理器\033[0m

\033[1m用法:\033[0m
  ancli                          打开交互式菜单
  ancli install <app_id>         安装指定的应用
  ancli uninstall <app_id>       卸载指定的应用
  ancli update <app_id>          更新指定的应用
  ancli config <app_id>          重新配置应用的环境变量
  ancli config                   查看全局设置（目录、语言、代理）
  ancli config --help            查看全部全局配置项
  ancli config --json            输出全局配置和支持的配置键
  ancli config --set default_cwd=/sdcard/projects
                                 设置从 / 启动工具时的默认目录
  ancli config --set lang=zh      设置交互界面语言（或 en）
  ancli config --set proxy_mode=system
                                 也可设为 manual 或 direct
  ancli config --set proxy_url=http://host:port
                                 设置手动代理地址（manual 模式生效）
  ancli config <app_id> --set KEY=VALUE
                                 设置该工具声明的环境变量
  ancli list                     列出所有已安装的应用
  ancli check                    联网检查版本与可更新项
  ancli check-module --channel=beta
                                 检查 AnCLI 模块的 Beta 版本
  ancli download-module --channel=beta
                                 下载并校验模块更新包
  ancli doctor --json            输出只读路径、挂载和工具诊断
  ancli logs                     查看统一的操作、反馈、检查异常与报错日志
  ancli logs --failed --json     以 JSON 格式仅输出失败操作与异常项
  ancli skills                   统一各 Agent 的全局 skills 目录（~/.agents/skills）
  ancli agent-init               生成容器全局 Agent 记忆与环境指导
  ancli agent-init --refresh     仅更新此前由 AnCLI 生成的记忆文件
  ancli agent-init --finalize    写入首次实测环境并删除初始化提示
  ancli repair                   检测并修复 DNS、权限和封装
  ancli shell [命令...]          进入容器 Ubuntu Bash（或直接在容器内执行命令）
  ancli reset --yes              删除应用、密钥、配置、记忆和日志，恢复模块初始环境
  ancli reset --yes --reinstall  清理后重新安装清理前已安装的应用（不恢复密钥和代理）
  ancli --version                显示版本
  ancli --help                   显示此帮助信息

\033[1m执行后端:\033[0m
  所有工具均运行在 Ubuntu PRoot 容器中，路径为:
    /data/local/tmp/ancli/rootfs

\033[1m直接调用 (绕过 noexec 限制):\033[0m
  sh /data/local/tmp/ancli/bin/agy
  sh /data/local/tmp/ancli/bin/claude
  sh /data/local/tmp/ancli/bin/mimo

\033[1m示例:\033[0m
  ancli install aider
  ancli install agy
  ancli config aider
  ancli list
""",
        "installed_apps_title": "已安装应用",
        "no_apps_installed_msg": "\033[93m[i] 暂无已安装应用。\033[0m",
        "app_active": "[就绪]",
        "app_broken": "[缺少文件]",
        "app_update_available": "（可更新至 v{}）",
        "app_installed_at": "    安装时间: {}",
        "check_no_apps": "[i] 没有已安装的应用可检查。",
        "check_installed": "[OK] {}：已安装 v{}",
        "check_version_fail": "[!] {}：无法读取已安装版本（{}）",
        "check_registry_missing": "[!] {} 已安装但不在 registry 中，跳过。",
        "check_lookup_fail": "[!] {}：官方版本查询失败（{}）",
        "check_keep_version": "    保留之前解析的 v{}",
        "check_official": "[i] {}：官方 v{} [{}] {}",
        "check_no_source": "[i] {}：未配置官方版本来源",
        "check_update_available": "可更新",
        "check_up_to_date": "已是最新",
        "app_config_keys": "    配置: {}",
        "lang_switched": "\033[92m[OK] 已切换语言为：中文\033[0m",
    },
    "en": {
        "title": "AnCLI",
        "repair_opt": "Repair environment",
        "check_opt": "Check updates",
        "check_title": "Update check",
        "uninstall_opt": "Uninstall",
        "lang_opt": "Switch language (English)",
        "exit_opt": "Exit",
        "choose_opt": "Choose an option: ",
        "installed": "[Installed]",
        "invalid_choice": "Invalid choice.",
        
        "uninstall_menu_title": "Uninstall",
        "uninstall_specific": "Uninstall an app",
        "uninstall_all": "Uninstall all apps (keep environment)",
        "uninstall_complete": "Remove AnCLI and apps",
        "cancel": "Cancel",
        "no_apps_installed": "No apps installed yet.",
        "select_app_uninstall": "Select app to uninstall:",
        "enter_num_uninstall": "Enter number to uninstall (0 to cancel): ",
        "confirm_uninstall_all": "Are you sure you want to uninstall ALL apps? (y/n): ",
        "all_apps_uninstalled": "[OK] All apps uninstalled.",
        "uninstall_instructions": "\n\033[91mManager and WebUI uninstall both delete the container, tools, secrets and configuration. Back up first, then uninstall from Magisk, KernelSU or APatch and reboot.\033[0m\n",
        
        "manage_title": "Manage {}",
        "manage_update": "Update",
        "manage_uninstall": "Uninstall",
        "manage_config": "Configure env vars",
        "manage_cancel": "Cancel",
        "action_prompt": "Action: ",
        
        "help_text": """\033[1;36mAnCLI (Android CLI) - CLI environment manager\033[0m

\033[1mUsage:\033[0m
  ancli                          Open the interactive menu
  ancli install <app_id>         Install an app from the registry
  ancli uninstall <app_id>       Uninstall an installed app
  ancli update <app_id>          Update an installed app
  ancli config <app_id>          Reconfigure env vars for an app
  ancli config                   Show global settings (directory, language, proxy)
  ancli config --help            Show all global configuration keys
  ancli config --json            Print global configuration and supported keys
  ancli config --set default_cwd=/sdcard/projects
                                 Where tools start when launched from /
  ancli config --set lang=zh      Set the interactive language (or en)
  ancli config --set proxy_mode=system
                                 Select system detection (or manual/direct)
  ancli config --set proxy_url=http://host:port
                                 Set the manual proxy URL (used in manual mode)
  ancli config <app_id> --set KEY=VALUE
                                 Set a registry-declared environment variable
  ancli list                     List all installed apps
  ancli check                    Check versions and available updates
  ancli check-module --channel=beta
                                 Check the AnCLI Beta module channel
  ancli download-module --channel=beta
                                 Download and verify a module update ZIP
  ancli doctor --json            Print read-only path, mount, and tool diagnostics
  ancli logs                     Show unified operations, feedback, update errors, and log tails
  ancli logs --failed --json     Output only failed operations and app errors as JSON
  ancli skills                   Unify the agent CLIs' global skills dir (~/.agents/skills)
  ancli agent-init               Create the guest-global Agent memory and environment guide
  ancli agent-init --refresh     Refresh only a memory file previously generated by AnCLI
  ancli agent-init --finalize    Record first-run facts and remove the bootstrap prompt
  ancli repair                   Detect and repair DNS, permissions, and wrappers
  ancli shell [cmd...]           Enter the Ubuntu container shell (or run a command inside it)
  ancli reset --yes              Delete apps, secrets, config, memory and logs; restore module baseline
  ancli reset --yes --reinstall  Reset, then reinstall the previous apps without secrets or proxy settings
  ancli --version                Show version
  ancli --help                   Show this help message

\033[1mExecution Backend:\033[0m
  All tools run inside the Ubuntu PRoot container at:
    /data/local/tmp/ancli/rootfs

\033[1mDirect Invocation (bypasses noexec):\033[0m
  sh /data/local/tmp/ancli/bin/agy
  sh /data/local/tmp/ancli/bin/claude
  sh /data/local/tmp/ancli/bin/mimo

\033[1mExamples:\033[0m
  ancli install aider
  ancli install agy
  ancli config aider
  ancli list
""",
        "installed_apps_title": "Installed apps",
        "no_apps_installed_msg": "\033[93m[i] No apps installed.\033[0m",
        "app_active": "[Ready]",
        "app_broken": "[Missing files]",
        "app_update_available": " (update to v{})",
        "app_installed_at": "    Installed: {}",
        "check_no_apps": "[i] No installed apps to check.",
        "check_installed": "[OK] {}: installed v{}",
        "check_version_fail": "[!] {}: could not read the installed version ({})",
        "check_registry_missing": "[!] {} is installed but not in the registry; skipping.",
        "check_lookup_fail": "[!] {}: official version lookup failed ({})",
        "check_keep_version": "    keeping the previously resolved v{}",
        "check_official": "[i] {}: official v{} [{}] {}",
        "check_no_source": "[i] {}: no official version source configured",
        "check_update_available": "update available",
        "check_up_to_date": "up to date",
        "app_config_keys": "    Config: {}",
        "lang_switched": "\033[92m[OK] Language switched to: English\033[0m",
    }
}

def _t(key, *args):
    """按当前全局语言 `LANG` 查找并格式化本地化文案。"""
    global LANG
    text = STRINGS.get(LANG, STRINGS["zh"]).get(key, key)
    if args:
        return text.format(*args)
    return text


# ---------------------------------------------------------------------------
# 内置应用目录、上游版本探测与安装状态持久化 (Catalog, Version Checks & State)
# ---------------------------------------------------------------------------

def _host_matches_no_proxy(host):
    """Return True when *host* matches an entry in `no_proxy` / `NO_PROXY`."""
    host = (host or "").strip().strip("[]").lower()
    if not host:
        return False
    raw = os.environ.get("no_proxy") or os.environ.get("NO_PROXY") or ""
    for item in raw.split(","):
        token = item.strip().lower()
        if not token:
            continue
        if token == "*":
            return True
        if token.startswith("[") and "]" in token:
            token = token[1:token.index("]")]
        elif token.count(":") == 1:
            token = token.split(":", 1)[0]
        if host == token:
            return True
        if token.startswith("."):
            if host.endswith(token) or host == token[1:]:
                return True
        elif host.endswith("." + token):
            return True
    return False


def _normalize_proxy_scheme(raw):
    """Ensure proxy string includes a URL scheme when given as host:port."""
    val = (raw or "").strip()
    if not val:
        return ""
    if not re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", val):
        return f"http://{val}"
    return val


def _resolve_http_proxy(url):
    """Resolve effective proxy for *url* without silently overriding `direct` mode.

    Returns ``(proxy_mode, proxy_url_or_None, description)``.
    """
    cfg = load_config()
    mode = (cfg.get("proxy_mode") or "system").strip().lower()
    if mode not in ("direct", "manual", "system"):
        mode = "system"

    parsed = urllib.parse.urlparse(url)
    host = parsed.hostname or ""

    if mode == "direct":
        # Direct mode must never consult system/env caches or inject a proxy.
        return "direct", None, "direct"

    if mode == "manual":
        raw_manual = _normalize_proxy_scheme(cfg.get("proxy_url") or "")
        if not raw_manual:
            return "manual", None, "manual (unconfigured -> direct)"
        if _host_matches_no_proxy(host):
            return "manual", None, "manual -> direct (NO_PROXY)"
        return "manual", raw_manual, f"manual ({raw_manual})"

    # mode == "system"
    if _host_matches_no_proxy(host):
        return "system", None, "system -> direct (NO_PROXY)"

    detected = _get_detected_proxy()
    if detected:
        proxy_url = _normalize_proxy_scheme(detected)
        return "system", proxy_url, f"system ({proxy_url})"

    scheme = (parsed.scheme or "https").lower()
    env_keys = (
        ("https_proxy", "HTTPS_PROXY", "http_proxy", "HTTP_PROXY", "all_proxy", "ALL_PROXY")
        if scheme == "https"
        else ("http_proxy", "HTTP_PROXY", "all_proxy", "ALL_PROXY")
    )
    for key in env_keys:
        val = _normalize_proxy_scheme(os.environ.get(key) or "")
        if val:
            return "system", val, f"system ({val})"

    return "system", None, "system (direct)"


def _open_request_with_proxy(req, timeout=30):
    """Open *req* via stdlib HTTP/1.1 honoring AnCLI proxy_mode and NO_PROXY."""
    _mode, proxy_url, _desc = _resolve_http_proxy(req.full_url)
    if proxy_url and proxy_url.lower().startswith(("socks4://", "socks5://", "socks5h://")):
        raise urllib.error.URLError(
            f"Python stdlib HTTP client cannot route via SOCKS proxy '{proxy_url}'; "
            "use an http:// proxy port instead"
        )

    # Preserve test hermeticity when urllib.request.urlopen is monkeypatched.
    if urllib.request.urlopen is not _STDLIB_URLOPEN:
        try:
            return urllib.request.urlopen(req, timeout=timeout)
        except urllib.error.HTTPError:
            raise
        except (ssl.SSLError, urllib.error.URLError) as e:
            if not _is_cert_verification_error(e):
                raise
            print(f"\033[93m[!] TLS certificate verification failed ({e}); retrying this request without verification.\033[0m", flush=True)
            return urllib.request.urlopen(req, timeout=timeout, context=ssl._create_unverified_context())

    proxy_map = {"http": proxy_url, "https": proxy_url} if proxy_url else {}
    opener = urllib.request.build_opener(urllib.request.ProxyHandler(proxy_map))
    try:
        return opener.open(req, timeout=timeout)
    except urllib.error.HTTPError:
        raise
    except (ssl.SSLError, urllib.error.URLError) as e:
        if not _is_cert_verification_error(e):
            raise
        print(f"\033[93m[!] TLS certificate verification failed ({e}); retrying this request without verification.\033[0m", flush=True)
        unverified_opener = urllib.request.build_opener(
            urllib.request.ProxyHandler(proxy_map),
            urllib.request.HTTPSHandler(context=ssl._create_unverified_context()),
        )
        return unverified_opener.open(req, timeout=timeout)


def _urlopen_response(url, headers, timeout):
    """Open a streaming HTTP/1.1 response with proxy_mode awareness and narrow TLS fallback."""
    req = urllib.request.Request(url, headers=dict(headers or {}))
    return _open_request_with_proxy(req, timeout=timeout)


def _verify_downloaded_archive(path, expected_size=None, expected_sha512=None,
                               validate_tar_gz=False, required_tar_member=None):
    """Validate downloaded file size, optional SHA-512, and optional tar.gz structure."""
    if not os.path.isfile(path):
        return False, "downloaded file is missing"
    actual_size = os.path.getsize(path)
    if actual_size <= 0:
        return False, "downloaded file is empty (0 bytes)"
    if expected_size is not None and actual_size != expected_size:
        return False, f"size mismatch: got {actual_size} bytes, expected {expected_size} bytes"

    if expected_sha512:
        digest = hashlib.sha512()
        with open(path, "rb") as fh:
            while True:
                buf = fh.read(1024 * 1024)
                if not buf:
                    break
                digest.update(buf)
        got = digest.hexdigest().lower()
        want = expected_sha512.strip().lower()
        if got != want:
            return False, f"SHA-512 mismatch (got {got[:16]}..., expected {want[:16]}...)"

    if validate_tar_gz:
        try:
            with tarfile.open(path, "r:gz") as tf:
                members = tf.getmembers()
                if not members:
                    return False, "archive is empty"
                matched_member = False
                for member in members:
                    norm = member.name.lstrip("./")
                    parts = [p for p in norm.replace("\\", "/").split("/") if p]
                    if member.name.startswith("/") or ".." in parts:
                        return False, f"unsafe archive member path: {member.name}"
                    if required_tar_member and member.isfile() and (
                        norm == required_tar_member or os.path.basename(norm) == required_tar_member
                    ):
                        matched_member = True
                if required_tar_member and not matched_member:
                    return False, f"required member '{required_tar_member}' not found in archive"
        except (tarfile.TarError, EOFError, OSError, ValueError) as exc:
            return False, f"invalid tar.gz archive: {exc}"

    return True, ""


def _remove_file_quiet(path):
    """Best-effort delete of *path* without raising."""
    try:
        if os.path.lexists(path):
            os.remove(path)
    except OSError:
        pass


def _download_file_resumable(url, dest_path, expected_size=None, expected_sha512=None,
                             max_retries=4, timeout=30, backoff_base=2, chunk_size=65536,
                             headers=None, validate_tar_gz=False, required_tar_member=None):
    """Download *url* to *dest_path* over stdlib HTTP/1.1 with retries and HTTP Range resume.

    Uses ``<dest_path>.part`` and ``<dest_path>.part.meta.json`` while transferring,
    atomically renames on verified completion, preserves ``.part`` on network drops
    for future resume, and removes corrupt ``.part`` files if integrity verification fails.
    """
    parent = os.path.dirname(dest_path) or "."
    os.makedirs(parent, exist_ok=True)
    part_path = f"{dest_path}.part"
    meta_path = f"{dest_path}.part.meta.json"

    def _load_meta():
        try:
            with open(meta_path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError, TypeError):
            return {}

    def _save_meta(data):
        try:
            with open(meta_path, "w", encoding="utf-8") as fh:
                json.dump(data, fh)
        except OSError:
            pass

    if os.path.exists(part_path):
        meta = _load_meta()
        stale_reason = None
        if meta and meta.get("url") and meta.get("url") != url:
            stale_reason = "source URL changed"
        elif meta and expected_sha512 and meta.get("expected_sha512") and (
            str(meta.get("expected_sha512")).lower() != expected_sha512.strip().lower()
        ):
            stale_reason = "expected SHA-512 changed"
        if stale_reason:
            print(f"\033[93m[i] Discarding stale partial file ({stale_reason}): {part_path}\033[0m", flush=True)
            _remove_file_quiet(part_path)
            _remove_file_quiet(meta_path)

    _mode, _purl, proxy_desc = _resolve_http_proxy(url)
    print(f"\033[96m[i] Download URL: {url}\033[0m", flush=True)
    print(f"\033[96m[i] Proxy mode: {proxy_desc} | Protocol: HTTP/1.1 (stdlib)\033[0m", flush=True)

    max_attempts = max(1, int(max_retries) + 1)
    last_error = "unknown download error"

    for attempt in range(1, max_attempts + 1):
        meta = _load_meta()
        resume_from = os.path.getsize(part_path) if os.path.exists(part_path) else 0
        known_total = expected_size or (meta.get("total_bytes") if isinstance(meta.get("total_bytes"), int) else None)
        resumed_attempt = resume_from > 0

        if expected_size and resume_from == expected_size and resume_from > 0:
            ok, verify_err = _verify_downloaded_archive(
                part_path, expected_size=expected_size, expected_sha512=expected_sha512,
                validate_tar_gz=validate_tar_gz, required_tar_member=required_tar_member,
            )
            if ok:
                os.replace(part_path, dest_path)
                _remove_file_quiet(meta_path)
                print(f"\033[92m[OK] Verified existing partial download ({resume_from} bytes) -> {dest_path}\033[0m", flush=True)
                return True, ""
            print(f"\033[93m[!] Existing partial file failed verification ({verify_err}); resetting partial file.\033[0m", flush=True)
            _remove_file_quiet(part_path)
            _remove_file_quiet(meta_path)
            resume_from = 0
            resumed_attempt = False

        req_headers = {"User-Agent": "AnCLI", **dict(headers or {})}
        if resume_from > 0:
            req_headers["Range"] = f"bytes={resume_from}-"
            print(
                f"\033[96m[i] Attempt {attempt}/{max_attempts}: resuming from {resume_from} bytes"
                f"{f' of {known_total}' if known_total else ''}...\033[0m",
                flush=True,
            )
        else:
            print(
                f"\033[96m[i] Attempt {attempt}/{max_attempts}: starting download"
                f"{f' ({known_total} bytes)' if known_total else ''}...\033[0m",
                flush=True,
            )

        downloaded = resume_from
        server_total = expected_size
        open_mode = "wb"

        try:
            req = urllib.request.Request(url, headers=req_headers)
            with _open_request_with_proxy(req, timeout=timeout) as response:
                status = getattr(response, "status", None)
                if status is None and hasattr(response, "getcode"):
                    status = response.getcode()
                status = status or 200
                resp_etag = (response.headers.get("ETag") or "").strip() if response.headers else ""
                prev_etag = (meta.get("etag") or "").strip()

                if status == 206 and resume_from > 0:
                    cr = (response.headers.get("Content-Range") or "") if response.headers else ""
                    m_cr = re.match(r"^bytes\s+(\d+)-(\d+)/(\d+|\*)$", cr.strip(), re.I)
                    if not m_cr or int(m_cr.group(1)) != resume_from:
                        raise ValueError(f"unexpected Content-Range '{cr}' for resume offset {resume_from}")
                    if prev_etag and resp_etag and prev_etag != resp_etag:
                        print("\033[93m[!] Upstream ETag changed during resume; restarting from 0 bytes.\033[0m", flush=True)
                        _remove_file_quiet(part_path)
                        _remove_file_quiet(meta_path)
                        raise ValueError("upstream ETag changed across resume")
                    if m_cr.group(3).isdigit():
                        server_total = int(m_cr.group(3))
                    open_mode = "ab"
                    downloaded = resume_from
                else:
                    if resume_from > 0:
                        print("\033[93m[i] Server returned HTTP 200 (no Range resume); restarting from 0 bytes.\033[0m", flush=True)
                    cl = (response.headers.get("Content-Length") or "") if response.headers else ""
                    if str(cl).isdigit():
                        server_total = int(cl)
                    open_mode = "wb"
                    downloaded = 0
                    resumed_attempt = False

                _save_meta({
                    "url": url,
                    "expected_sha512": expected_sha512 or "",
                    "etag": resp_etag or prev_etag,
                    "total_bytes": server_total,
                })

                last_log_ts = time.monotonic()
                last_pct_bucket = -1
                with open(part_path, open_mode) as out_fh:
                    while True:
                        chunk = response.read(chunk_size)
                        if not chunk:
                            break
                        out_fh.write(chunk)
                        out_fh.flush()
                        downloaded += len(chunk)
                        now = time.monotonic()
                        if server_total:
                            pct = min(100, int(downloaded * 100 / server_total))
                            bucket = pct // 10
                            if bucket > last_pct_bucket or (now - last_log_ts >= 3.0) or downloaded >= server_total:
                                print(f"[i] Progress: {downloaded}/{server_total} bytes ({pct}%)", flush=True)
                                last_pct_bucket = bucket
                                last_log_ts = now
                        elif now - last_log_ts >= 3.0:
                            print(f"[i] Downloaded {downloaded} bytes...", flush=True)
                            last_log_ts = now

            if server_total and downloaded < server_total:
                raise http.client.IncompleteRead(b"", server_total - downloaded)

            ok, verify_err = _verify_downloaded_archive(
                part_path,
                expected_size=expected_size or server_total,
                expected_sha512=expected_sha512,
                validate_tar_gz=validate_tar_gz,
                required_tar_member=required_tar_member,
            )
            if not ok:
                # Corrupt bytes must not stay resumable; discard .part and either retry once or fail cleanly.
                _remove_file_quiet(part_path)
                _remove_file_quiet(meta_path)
                last_error = f"verification failed: {verify_err}"
                print(f"\033[93m[!] Attempt {attempt}/{max_attempts} {last_error}; discarded corrupt temp file.\033[0m", flush=True)
                if attempt < max_attempts and resumed_attempt:
                    wait_s = min(30, backoff_base ** (attempt - 1))
                    print(f"\033[96m[i] Retrying fresh download in {wait_s}s...\033[0m", flush=True)
                    time.sleep(wait_s)
                    continue
                print(
                    f"\033[91m[X] Download failed. URL: {url} | Proxy mode: {proxy_desc} | "
                    f"Retries: {attempt - 1} | Reason: {last_error} | Resumable temp file retained: no\033[0m",
                    flush=True,
                )
                return False, last_error

            if os.path.lexists(dest_path):
                _remove_file_quiet(dest_path)
            os.replace(part_path, dest_path)
            _remove_file_quiet(meta_path)
            final_size = os.path.getsize(dest_path)
            print(
                f"\033[92m[OK] Download complete and verified: {dest_path} ({final_size} bytes)\033[0m",
                flush=True,
            )
            return True, ""

        except urllib.error.HTTPError as e:
            cr_err = (e.headers.get("Content-Range") or "") if getattr(e, "headers", None) else ""
            try:
                e.close()
            except Exception:
                pass
            if e.code == 416 and resume_from > 0:
                m_416 = re.match(r"^bytes\s+\*/(\d+)$", cr_err.strip(), re.I)
                remote_total = int(m_416.group(1)) if m_416 else None
                if remote_total == resume_from and (expected_size is None or expected_size == remote_total):
                    ok, verify_err = _verify_downloaded_archive(
                        part_path,
                        expected_size=expected_size or remote_total,
                        expected_sha512=expected_sha512,
                        validate_tar_gz=validate_tar_gz,
                        required_tar_member=required_tar_member,
                    )
                    if ok:
                        if os.path.lexists(dest_path):
                            _remove_file_quiet(dest_path)
                        os.replace(part_path, dest_path)
                        _remove_file_quiet(meta_path)
                        print(f"\033[92m[OK] Resumed file matched server size ({resume_from} bytes) and passed verification.\033[0m", flush=True)
                        return True, ""
                print("\033[93m[!] HTTP 416 range mismatch; removing invalid partial file and restarting.\033[0m", flush=True)
                _remove_file_quiet(part_path)
                _remove_file_quiet(meta_path)
                last_error = f"HTTP 416 Range Not Satisfiable ({cr_err})"
            elif e.code in (400, 401, 403, 404, 410, 451):
                last_error = f"HTTP {e.code} {getattr(e, 'reason', '')}".strip()
                kept_size = os.path.getsize(part_path) if os.path.exists(part_path) else 0
                kept_note = f"yes ({part_path}, {kept_size} bytes)" if kept_size > 0 else "no"
                print(
                    f"\033[91m[X] Download failed. URL: {url} | Proxy mode: {proxy_desc} | "
                    f"Downloaded: {kept_size} bytes | Retries: {attempt - 1} | "
                    f"Reason: {last_error} | Resumable temp file retained: {kept_note}\033[0m",
                    flush=True,
                )
                return False, last_error
            else:
                last_error = f"HTTP {e.code} {getattr(e, 'reason', '')}".strip()

        except (urllib.error.URLError, http.client.HTTPException, TimeoutError,
                OSError, ssl.SSLError, ValueError) as e:
            last_error = str(e) or type(e).__name__

        cur_part_size = os.path.getsize(part_path) if os.path.exists(part_path) else downloaded
        print(
            f"\033[93m[!] Attempt {attempt}/{max_attempts} failed at {cur_part_size} bytes: {last_error}\033[0m",
            flush=True,
        )
        if attempt < max_attempts:
            wait_s = min(30, backoff_base ** (attempt - 1))
            print(f"\033[96m[i] Retrying in {wait_s}s (partial bytes preserved for resume)...\033[0m", flush=True)
            time.sleep(wait_s)

    final_part_size = os.path.getsize(part_path) if os.path.exists(part_path) else 0
    kept_note = f"yes ({part_path}, {final_part_size} bytes)" if final_part_size > 0 else "no"
    print(
        f"\033[91m[X] Download failed after {max_attempts} attempts. URL: {url} | "
        f"Proxy mode: {proxy_desc} | Downloaded: {final_part_size} bytes | "
        f"Retries: {max_attempts - 1} | Reason: {last_error} | "
        f"Resumable temp file retained: {kept_note}\033[0m",
        flush=True,
    )
    return False, last_error


def _urlopen_verified(url, headers, timeout):
    """Read a URL with TLS verification; fall back only on certificate errors."""
    with _urlopen_response(url, headers, timeout) as response:
        return response.read()


def _is_cert_verification_error(e):
    """True only when the failure is TLS certificate *validation* (a MITM-able
    downgrade), not protocol/handshake errors. Keeps the unverified fallback
    as narrow as possible."""
    if isinstance(e, ssl.SSLCertVerificationError):
        return True
    return isinstance(e, urllib.error.URLError) and isinstance(e.reason, ssl.SSLCertVerificationError)


def _http_text(url, timeout=15):
    """Fetch a URL as text (TLS verified, unverified only on cert errors).
    urllib honours the http_proxy/https_proxy vars exported by ancli_env.sh,
    so this works behind the same Android system proxy as the installers."""
    return _urlopen_verified(url, {'User-Agent': 'AnCLI'}, timeout).decode('utf-8', errors='replace')


def _http_json(url, timeout=15):
    """Fetch a URL and decode it as JSON."""
    return json.loads(_http_text(url, timeout))



def _registry_paths():
    """Return the two module-owned catalog copies, newest first."""
    paths = [f"{ANCLI_DIR}/registry.json", f"{ANCLI_DIR}/bin/registry.json"]
    existing = []
    for path in paths:
        try:
            if os.path.exists(path):
                existing.append((os.path.getmtime(path), path))
        except OSError:
            continue
    existing.sort(key=lambda item: item[0], reverse=True)
    return [path for _, path in existing]


def _load_bundled_registry():
    """Load the catalog shipped with this module; never access the network."""
    for path in _registry_paths():
        try:
            with open(path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            if isinstance(data, dict) and isinstance(data.get("apps"), dict):
                return data
        except (OSError, ValueError, TypeError):
            continue
    return None


def load_registry(required=True):
    """Load the module catalog and fail clearly when the payload is missing."""
    registry = _load_bundled_registry()
    if registry is not None:
        return registry
    message = "[X] Bundled application catalog is missing or invalid. Repair or reinstall the module."
    if required:
        print(message)
        sys.exit(1)
    return {}

def load_installed():
    """读取 `installed.json` 已安装工具元数据；文件损坏时给出警告并重置为空字典。"""
    if os.path.exists(INSTALLED_FILE):
        try:
            with open(INSTALLED_FILE, "r") as f:
                return json.load(f)
        except (json.JSONDecodeError, ValueError):
            print("\033[93m[!] Warning: installed.json corrupted, resetting.\033[0m")
            return {}
    return {}

def save_installed(installed):
    """Save installed metadata without persisting secret values."""
    safe_installed = {}
    for app_id, raw in (installed or {}).items():
        info = dict(raw) if isinstance(raw, dict) else {}
        env = info.pop("env", None)
        names = list(info.get("configured_env") or [])
        if isinstance(env, dict):
            names = list(dict.fromkeys(names + list(env.keys())))
        if names:
            info["configured_env"] = names
        safe_installed[app_id] = info
    installed = safe_installed
    tmp_file = f"{INSTALLED_FILE}.tmp"
    try:
        # Check if old tmp exists and delete it to prevent permission error
        if os.path.exists(tmp_file):
            try:
                os.remove(tmp_file)
            except Exception:
                pass
        with open(tmp_file, "w") as f:
            json.dump(installed, f, indent=2)

        # Replace atomically. os.replace() overwrites in one step: the old
        # remove()+rename() pair had a window where a crash/kill left the whole
        # database (records + configured env keys) missing.
        os.replace(tmp_file, INSTALLED_FILE)
        # Root-owned 0644: AnCLI is a root tool (`su -c ancli …` / the manager's
        # WebUI bridge), so the state file needs no shell-user write bit — only
        # readability for `ancli list`. It holds no secrets; those live in
        # SECRETS_DIR (0600, chowned to the shell uid so wrappers can source them).
        os.chmod(INSTALLED_FILE, 0o644)
    except Exception as e:
        print(f"\033[91m[X] Failed to save installation database: {e}\033[0m")
        if os.path.exists(tmp_file):
            try:
                os.remove(tmp_file)
            except Exception:
                pass

_local_state_lock = threading.Lock()


@contextlib.contextmanager
def _state_lock(path):
    """Lock a stable sibling across read/modify/replace, shared with host flock."""
    try:
        import fcntl
    except ImportError:  # Windows offline tests
        with _local_state_lock:
            yield
        return
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(f"{path}.lock", "a", encoding="utf-8") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def _mutate_installed(mutator):
    with _state_lock(INSTALLED_FILE):
        installed = load_installed()
        result = mutator(installed)
        save_installed(installed)
        return result


def _write_secrets_file(executable, env_dict):
    """Write API keys to a per-tool secrets file (mode 0600) inside SECRETS_DIR.
    Keeps sensitive credentials out of world-readable (chmod 755) wrapper scripts."""
    try:
        os.makedirs(SECRETS_DIR, exist_ok=True)
        os.chmod(SECRETS_DIR, 0o700)
        # Wrappers are executed by both root and the Android shell user (UID 2000).
        # chown the dir so the shell user can traverse it and source the secrets.
        if os.system(f"chown 2000:2000 {SECRETS_DIR} 2>/dev/null") != 0:
            print(f"\033[93m[!] Warning: chown failed on {SECRETS_DIR}; shell user may not be able to read secrets\033[0m")
    except Exception:
        pass

    secrets_path = f"{SECRETS_DIR}/{executable}.env"
    try:
        if os.path.exists(secrets_path):
            os.remove(secrets_path)
        with open(secrets_path, "w", encoding="utf-8") as f:
            for k, v in env_dict.items():
                # shlex.quote safely handles values containing quotes or special shell chars
                f.write(f"export {k}={shlex.quote(v)}\n")
        os.chmod(secrets_path, 0o600)
        # Same ownership fix as installed.json: shell user must be able to read it.
        if os.system(f"chown 2000:2000 {secrets_path} 2>/dev/null") != 0:
            print(f"\033[93m[!] Warning: chown failed on {secrets_path}; shell user may not be able to read secrets\033[0m")
        print(f"\033[92m[OK] Secrets stored securely: {secrets_path}\033[0m")
    except Exception as e:
        print(f"\033[93m[!] Warning: Could not write secrets file: {e}\033[0m")

def _read_secrets_file(executable):
    """Parse existing `export KEY=VALUE` pairs from SECRETS_DIR/{executable}.env."""
    secrets_path = f"{SECRETS_DIR}/{executable}.env"
    result = {}
    if not os.path.isfile(secrets_path):
        return result
    try:
        with open(secrets_path, "r", encoding="utf-8", errors="ignore") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                if line.startswith("export "):
                    line = line[7:].lstrip()
                if "=" not in line:
                    continue
                k, _, raw_val = line.partition("=")
                k = k.strip()
                if not k:
                    continue
                try:
                    parts = shlex.split(raw_val)
                    val = parts[0] if parts else ""
                except ValueError:
                    val = raw_val.strip()
                result[k] = val
    except OSError:
        pass
    return result


def generate_proot_wrapper(executable, env_dict=None, runtime_env_list=None, proxy_mode="system", no_daemon=None):
    """Generate a wrapper that routes execution into the Ubuntu PRoot container."""
    if '/' in executable or '\\' in executable or '..' in executable:
        print(f"\033[91m[X] Invalid executable name: {executable}\033[0m")
        return

    static_exports = ""
    # Inject static runtime env vars from registry (e.g., HOME override for npm tools)
    if runtime_env_list:
        for item in runtime_env_list:
            if '=' in item:
                key, _, val = item.partition('=')
                if key.replace('_', '').isalnum():
                    static_exports += f'export {key}={shlex.quote(val)}\n'

    # Write user-supplied API keys to a secure per-tool secrets file (mode 0600).
    # The wrapper sources the file at runtime, preventing credential embedding in
    # world-readable scripts (chmod 755).
    existing_secrets = os.path.exists(f"{SECRETS_DIR}/{executable}.env")
    if env_dict:
        _write_secrets_file(executable, env_dict)
        secrets_line = f". {ANCLI_DIR}/secrets/{executable}.env 2>/dev/null || true"
    elif existing_secrets:
        secrets_line = f". {ANCLI_DIR}/secrets/{executable}.env 2>/dev/null || true"
    else:
        secrets_line = f"# No secrets configured. Run: ancli config {executable}"
    proxy_override = ""
    if proxy_mode == "direct":
        proxy_override = (
            "# This tool opts out of the Android system proxy.\n"
            "unset http_proxy https_proxy all_proxy HTTP_PROXY HTTPS_PROXY ALL_PROXY "
            "npm_config_proxy npm_config_https_proxy NPM_CONFIG_PROXY NPM_CONFIG_HTTPS_PROXY\n"
        )
    # Android PRoot cannot provide the Linux namespace support required by
    # Codex's shared app-server daemon. Run in-process when registry `no_daemon`
    # (or legacy executable == 'codex' fallback) requests it.
    use_no_daemon = (executable == "codex") if no_daemon is None else bool(no_daemon)
    codex_no_daemon = "--no-daemon " if use_no_daemon else ""

    # Build the single PRoot wrapper used by every supported app.
    wrapper = f"""#!/system/bin/sh
# AnCLI wrapper for: {executable}

# 0. Container re-entrance guard: if called inside PRoot, execute guest binary directly
#    to prevent nested PRoot lockups and watchdog timeouts.
if [ "$ANCLI_IN_CONTAINER" = "1" ] || [ -n "$PROOT_TMP_DIR" ]; then
    if [ -x "/usr/local/bin/{executable}" ]; then
        exec "/usr/local/bin/{executable}" {codex_no_daemon}"$@"
    elif [ -x "/usr/bin/{executable}" ]; then
        exec "/usr/bin/{executable}" {codex_no_daemon}"$@"
    elif [ -x "/bin/{executable}" ]; then
        exec "/bin/{executable}" {codex_no_daemon}"$@"
    elif [ -x "/root/.local/bin/{executable}" ]; then
        exec "/root/.local/bin/{executable}" {codex_no_daemon}"$@"
    fi
    echo "[AnCLI] error: already inside container, but guest '{executable}' is missing or not executable (+x)" >&2
    exit 126
fi

# 1. Load centralized proxy & environment variables
. {ANCLI_DIR}/bin/ancli_env.sh 2>/dev/null || true

# 2. Load tool-specific secrets (mode 0600, not embedded in this script)
{secrets_line}

# 3. Inject static runtime env vars (from registry)
{static_exports}
{proxy_override}
# 3.1 Configured default working directory (`ancli config --set default_cwd=...`,
#     also editable in the WebUI). Read at run time from the config file, so a
#     change takes effect without regenerating wrappers. Empty = built-in /root.
_ancli_default_cwd=""
_ancli_cfg={ROOTFS}/root/.ancli-config.json
if [ -f "$_ancli_cfg" ]; then
_ancli_default_cwd=$(sed -n 's/^[[:space:]]*"default_cwd"[[:space:]]*:[[:space:]]*"\\([^"]*\\)".*/\\1/p' "$_ancli_cfg" 2>/dev/null | head -n 1)
fi
# Accept it only when the container can really use it: bind roots always exist at
# run time, everything else has to exist under the rootfs.
case "$_ancli_default_cwd" in
"") ;;
/dev*|/proc*|/sys*|/sdcard*|/storage*|/mnt*|/data*|/apex*|/system*|/linkerconfig*) ;;
*) [ -d "{ROOTFS}$_ancli_default_cwd" ] || _ancli_default_cwd="" ;;
esac

# 4. Resolve PRoot working directory: fall back to the small TUI directory when
#    PWD is not visible inside the rootfs (e.g. an unbound host path like
#    /cache), which would otherwise make proot exit with 'unable to change
#    the current working directory'.
ANCLI_TUI_CWD=/root/.ancli-work
mkdir -p "{ROOTFS}$ANCLI_TUI_CWD" 2>/dev/null || true
PROOT_CWD="$PWD"
case "$PROOT_CWD" in
/|/dev*|/proc*|/sys*|/sdcard*|/storage*|/mnt*|/data*|/apex*|/system*|/linkerconfig*)
    ;;
*)
    if [ ! -d "{ROOTFS}$PROOT_CWD" ]; then
        if [ -n "$_ancli_default_cwd" ]; then
            PROOT_CWD="$_ancli_default_cwd"
        else
            PROOT_CWD="$ANCLI_TUI_CWD"
        fi
    fi
    ;;
esac
# Launching from / (or an unmapped path) means TUI tools (codex/mimo/claude/...
#) scan the working tree at startup. Do not use /root as the implicit fallback:
# it contains the Codex cache, sessions and skills and can be hundreds of MB.
# Use a small stable directory so a bare `su` -> `codex` starts promptly while
# preserving the user's explicit project directory and configured default_cwd.
# Start in the configured default directory when there is one, else the small
# TUI directory.
if [ "$PROOT_CWD" = "/" ]; then
if [ -n "$_ancli_default_cwd" ]; then
    PROOT_CWD="$_ancli_default_cwd"
else
    PROOT_CWD="$ANCLI_TUI_CWD"
fi
fi
: "${{PROOT_CWD:=$ANCLI_TUI_CWD}}"
# 5. Provide /dev/shm: Android's /dev has no shm, and Node/Bun workers plus
#    some libraries require shared memory. Bound only when the dir is usable.
SHM_BIND=""
if mkdir -p {ANCLI_DIR}/shm 2>/dev/null; then
# 1777 (sticky, /tmp-style) so the shell user (uid 2000) can write inside
chmod 1777 {ANCLI_DIR}/shm 2>/dev/null || true
SHM_BIND="-b {ANCLI_DIR}/shm:/dev/shm"
fi
# 6. Open URLs for tools that ask. Android's own binaries (am, cmd) cannot execute
#    inside the glibc container, so the container-side xdg-open appends what it was
#    asked to open to this queue and we drain it from the host. The watcher lives
#    only as long as this wrapper (PPID) or 30 minutes, whichever comes first, and
#    drains once more at the end so short-lived tools are covered too.
ANCLI_OPEN_QUEUE={ANCLI_DIR}/.open_url
# Prefer a full browser over the system chooser: with no default browser set,
# `am start` raises "Open with", and a WebView-based pick (Via and friends) can
# drop the auth cookie `dsh web` sets on the token URL, leaving the page on
# "authentication required". Chrome first, then the other common engines.
ANCLI_BROWSERS="com.android.chrome com.chrome.beta com.microsoft.emmx org.mozilla.firefox com.brave.browser com.sec.android.app.sbrowser com.vivaldi.browser com.opera.browser"
ancli_open_browser() {{
for _ancli_pkg in $ANCLI_BROWSERS; do
    if /system/bin/pm list packages "$_ancli_pkg" 2>/dev/null | grep -q "^package:$_ancli_pkg$"; then
        /system/bin/am start -a android.intent.action.VIEW -d "$1" -p "$_ancli_pkg" >/dev/null 2>&1 && return 0
    fi
done
/system/bin/am start -a android.intent.action.VIEW -d "$1" >/dev/null 2>&1 && return 0
/system/bin/am start --user 0 -a android.intent.action.VIEW -d "$1" >/dev/null 2>&1
}}
ancli_open_drain() {{
[ -s "$ANCLI_OPEN_QUEUE" ] || return 0
while IFS= read -r _ancli_url; do
    case "$_ancli_url" in
        http://*|https://*)
            if ancli_open_browser "$_ancli_url"; then
                echo "[AnCLI] opened in the browser: $_ancli_url" >&2
            else
                # Never fail silently: the whole point of the bridge is that the
                # user can still reach the URL by hand.
                echo "[AnCLI] could not open a browser — open this yourself: $_ancli_url" >&2
                echo "[AnCLI] (use this URL, not the bare 127.0.0.1 address: the token is per run)" >&2
            fi
            ;;
    esac
done < "$ANCLI_OPEN_QUEUE"
: > "$ANCLI_OPEN_QUEUE" 2>/dev/null || true
}}
ANCLI_OPEN_WATCHER_PID=""
if [ -w "$(dirname "$ANCLI_OPEN_QUEUE")" ]; then
(
    trap 'exit 0' TERM INT HUP
    _ancli_ticks=0
    while [ "$_ancli_ticks" -lt 1800 ]; do
        [ -s "$ANCLI_OPEN_QUEUE" ] && ancli_open_drain
        if [ -n "$PPID" ]; then
            # Exit with the tool (and do not linger on a hung/zombie parent: a
            # stuck proot once left this watcher behind for half an hour).
            if ! kill -0 "$PPID" 2>/dev/null; then break; fi
            case "$(sed 's/.*) //' /proc/$PPID/stat 2>/dev/null | cut -d' ' -f1)" in
                Z) break ;;
            esac
        fi
        _ancli_ticks=$((_ancli_ticks + 1))
        sleep 1
    done
    ancli_open_drain
) </dev/null &
ANCLI_OPEN_WATCHER_PID=$!
fi
# BROWSER is exported to the tool above: the npm `open` package prefers its own
# vendored freedesktop xdg-open over PATH, and without this it ends with
# "xdg-open: no method available for opening 'http://…'" (rc 3) on a headless
# container. Pointed here, it execs our hand-off shim instead.
# 7. Terminal state: a full-screen TUI (mimo, agy, opencode) puts the tty in raw
#    mode, and when it dies without restoring that the caller's shell looks dead —
#    no echo, Enter only moves the cursor, no command runs. The guest cannot fix
#    it once its process is gone, so this wrapper saves the settings first and
#    puts them back on every exit path. `exec` is deliberately not used anymore:
#    it would replace this shell, leaving nobody to restore the terminal.
_ancli_saved_tty=""
if [ -t 0 ]; then
    # A previous force-stop may have killed a TUI before it restored canonical
    # input/echo. Normalize that stale raw state before saving the state that
    # this wrapper will restore after the next TUI exits.
    _ancli_tty_state=$(stty -a 2>/dev/null)
    if printf '%s\n' "$_ancli_tty_state" | grep -Eq '(^|[;[:space:]])-icanon([;[:space:]]|$)|(^|[;[:space:]])-echo([;[:space:]]|$)'; then
        stty sane 2>/dev/null || true
    fi
    _ancli_saved_tty=$(stty -g 2>/dev/null) || _ancli_saved_tty=""
fi
ancli_restore_tty() {{
# Restore line discipline and visual state even when the TUI exits by signal.
# Some Android terminal apps keep the alternate screen/hidden cursor otherwise,
# making it look as if the shell did not return.
if [ -n "$_ancli_saved_tty" ]; then
    stty "$_ancli_saved_tty" 2>/dev/null || stty sane 2>/dev/null || true
else
    stty sane 2>/dev/null || true
fi
printf '\033[?25h\033[?1049l\033[0m\r\n' 2>/dev/null || true
return 0
}}
# A terminal app may deliver HUP/TERM to the wrapper after the Codex task is
# disconnected. Signal only this wrapper's direct children. Sending to -$$ is
# unsafe: the wrapper may share that process group with its caller, and after
# disabling this trap the group signal can terminate the wrapper before it has
# waited for PRoot or restored the terminal.
ancli_signal_exit() {{
_ancli_signal="$1"
trap - INT TERM HUP EXIT
_ancli_direct_children="$(pgrep -P "$$" 2>/dev/null)"
_ancli_descendants=""
ancli_collect_descendants() {{
    for _child in $(pgrep -P "$1" 2>/dev/null); do
        _ancli_descendants="$_ancli_descendants $_child"
        ancli_collect_descendants "$_child"
    done
}}
ancli_collect_descendants "$$"
for _p in $_ancli_descendants; do
    kill -"$_ancli_signal" "$_p" 2>/dev/null || true
done
# Give PRoot and the helper processes time to exit before restoring the tty.
# If a child ignores the signal, escalate only against the recorded direct
# children; never signal the caller's process group.
_ancli_wait=0
while [ "$_ancli_wait" -lt 3 ]; do
    _ancli_alive=0
    for _p in $_ancli_descendants; do
        kill -0 "$_p" 2>/dev/null && _ancli_alive=1
    done
    [ "$_ancli_alive" -eq 0 ] && break
    sleep 1
    _ancli_wait=$((_ancli_wait + 1))
done
if [ "$_ancli_wait" -ge 3 ]; then
    for _p in $_ancli_descendants; do
        kill -KILL "$_p" 2>/dev/null || true
    done
fi
for _p in $_ancli_direct_children; do wait "$_p" 2>/dev/null || true; done
ancli_restore_tty
case "$_ancli_signal" in
    INT) exit 130 ;;
    TERM) exit 143 ;;
    HUP) exit 129 ;;
    *) exit 128 ;;
esac
}}
trap 'ancli_signal_exit INT' INT
trap 'ancli_signal_exit TERM' TERM
trap 'ancli_signal_exit HUP' HUP
trap 'ancli_restore_tty' EXIT

# 8. Android app-data channel: an app-launched shell lives in that app's mount
#    namespace, where Android hides other apps' /data/data behind a tmpfs. A
#    non-recursive bind of /data does not inherit that submount, so the real
#    tree becomes reachable at {ANDROID_DATA_MNT}/data/<pkg> — visible inside the
#    container because /mnt is bound. Best effort: needs root and a writable /mnt.
ANCLI_DATA_MNT={ANDROID_DATA_MNT}
if [ "$(id -u 2>/dev/null)" = "0" ]; then
if ! grep -qs " $ANCLI_DATA_MNT " /proc/mounts; then
    mkdir -p "$ANCLI_DATA_MNT" 2>/dev/null
    mount --bind /data "$ANCLI_DATA_MNT" 2>/dev/null
fi
fi

# 9. Launch PRoot with unified global binds.
# Bind every common Android tree that exists in this mount namespace. Some
# adb-root namespaces omit /sdcard even though /storage and /mnt are present;
# skipping only that absent path avoids a noisy proot warning while preserving
# the full physical-tree mapping wherever Android exposes it.
ANCLI_BIND_ARGS=""
for _ancli_bind in /sdcard /storage /mnt /data /apex /linkerconfig /system; do
    if [ -e "$_ancli_bind" ] || [ -d "$_ancli_bind" ]; then
        ANCLI_BIND_ARGS="$ANCLI_BIND_ARGS -b $_ancli_bind"
    fi
done
# 2026-11-13: Tie the Agent lifetime to the terminal session that launched it.
# Android may reparent a root shell to PID 1 after Termius is swiped away,
# leaving the PRoot and Agent alive with a dead PTY. Keep PRoot in the foreground
# so TUI programs retain the terminal's foreground process group, and use a
# side watchdog to terminate its direct children when the original parent
# disappears or the PID is reused.
ANCLI_PARENT_PID="$PPID"
ANCLI_PARENT_START=""
if [ -r "/proc/$ANCLI_PARENT_PID/stat" ]; then
    ANCLI_PARENT_START=$(sed 's/.*) //' "/proc/$ANCLI_PARENT_PID/stat" 2>/dev/null | cut -d' ' -f20)
fi
ancli_parent_alive() {{
    [ -r "/proc/$ANCLI_PARENT_PID/stat" ] || return 1
    if [ -n "$ANCLI_PARENT_START" ]; then
        [ "$(sed 's/.*) //' "/proc/$ANCLI_PARENT_PID/stat" 2>/dev/null | cut -d' ' -f20)" = "$ANCLI_PARENT_START" ] || return 1
    fi
    return 0
}}
ANCLI_WRAPPER_PID="$$"
(
    trap 'exit 0' TERM INT HUP
    while ancli_parent_alive; do
        sleep 1
    done
    # The foreground PRoot is a direct child of this wrapper. Kill it and the
    # watchdog itself without putting the interactive child in the background.
    for _ancli_pid in $(pgrep -P "$ANCLI_WRAPPER_PID" 2>/dev/null); do
        kill -TERM "$_ancli_pid" 2>/dev/null
    done
    sleep 1
    for _ancli_pid in $(pgrep -P "$ANCLI_WRAPPER_PID" 2>/dev/null); do
        kill -KILL "$_ancli_pid" 2>/dev/null
    done
) </dev/null &
ANCLI_WATCHDOG_PID=$!
export PROOT_NO_SECCOMP=1
{ANCLI_DIR}/bin/proot -r {ROOTFS} -b /dev -b /proc -b /sys -b {ANCLI_DIR} \\
$ANCLI_BIND_ARGS \\
-b {ANCLI_DIR}/hosts:/etc/hosts -b /data/adb $SHM_BIND \\
        -w "$PROOT_CWD" /usr/bin/env ANCLI_IN_CONTAINER=1 PWD="$PROOT_CWD" PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin:/root/.local/bin:/data/adb/ksu/bin:/data/adb/ap/bin:/system/bin SHELL=/bin/bash BROWSER=/usr/local/bin/xdg-open {executable} {codex_no_daemon}"$@"
_ancli_rc=$?
[ -n "$ANCLI_OPEN_WATCHER_PID" ] && kill "$ANCLI_OPEN_WATCHER_PID" 2>/dev/null || true
[ -n "$ANCLI_OPEN_WATCHER_PID" ] && wait "$ANCLI_OPEN_WATCHER_PID" 2>/dev/null || true
kill "$ANCLI_WATCHDOG_PID" 2>/dev/null || true
wait "$ANCLI_WATCHDOG_PID" 2>/dev/null || true
ancli_restore_tty
exit $_ancli_rc
"""
    _write_wrapper_to_paths(executable, wrapper)

def _write_wrapper_to_paths(executable, wrapper):
    """Write a wrapper script to ANCLI_DIR/bin, module system/bin, and instant KSU/AP paths."""
    def _atomic_write_exec(target_path, copy_fallback_src=None):
        os.makedirs(os.path.dirname(target_path), exist_ok=True)
        try:
            if os.path.lexists(target_path):
                os.remove(target_path)
            with open(target_path, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(wrapper)
            os.chmod(target_path, 0o755)
            return True, None
        except OSError as exc:
            if copy_fallback_src and os.path.isfile(copy_fallback_src):
                rc = os.system(
                    f"rm -f {shlex.quote(target_path)} >/dev/null 2>&1 && "
                    f"cp -f {shlex.quote(copy_fallback_src)} {shlex.quote(target_path)} >/dev/null 2>&1 && "
                    f"chmod 755 {shlex.quote(target_path)} >/dev/null 2>&1"
                )
                if rc == 0 and os.path.isfile(target_path):
                    return True, None
            return False, exc

    # Direct host entrypoint in ANCLI_DIR/bin (always preserved for explicit invocation).
    ancli_bin_path = f"{ANCLI_DIR}/bin/{executable}"
    ok, err = _atomic_write_exec(ancli_bin_path)
    if ok:
        print(f"\033[92m[OK] Written: {ancli_bin_path}\033[0m")
    else:
        print(f"\033[93m[!] Warning: Could not write to {ancli_bin_path}: {err}\033[0m")

    # 1. Systemless module path (takes effect after reboot if metamodule mounts system/bin).
    sys_path = f"{MOD_DIR}/system/bin/{executable}"
    ok, err = _atomic_write_exec(sys_path, copy_fallback_src=ancli_bin_path)
    if ok:
        print(f"\033[92m[OK] Systemless wrapper written: {sys_path}\033[0m")
    else:
        print(f"\033[93m[!] Warning: Could not write systemless wrapper to {sys_path}: {err}\033[0m")

    # 2. Instant-access dynamic paths (KernelSU / APatch; immediate availability without reboot).
    instant_written = []
    for inst_dir in (KSU_BIN, AP_BIN):
        if not os.path.isdir(inst_dir):
            continue
        inst_path = f"{inst_dir}/{executable}"
        ok, err = _atomic_write_exec(inst_path, copy_fallback_src=ancli_bin_path)
        if ok:
            instant_written.append(inst_path)
            print(f"\033[92m[OK] Instant wrapper written: {inst_path}\033[0m")
        else:
            print(f"\033[93m[!] Warning: Could not write instant wrapper to {inst_path}: {err}\033[0m")

    if instant_written:
        print(f"\033[96m[i] '{executable}' is immediately runnable via {', '.join(instant_written)} (or '{ancli_bin_path}').\033[0m")
    else:
        print(f"\033[96m[i] Restart device to expose '/system/bin/{executable}' globally (or use 'ancli shell' / 'sh {ancli_bin_path}' immediately).\033[0m")

def remove_wrapper(executable):
    """删除双注入路径中的工具包装脚本，并同步清理对应的 secrets 密钥文件。"""
    paths = [
        f"{ANCLI_DIR}/bin/{executable}",
        f"{MOD_DIR}/system/bin/{executable}",
        f"{KSU_BIN}/{executable}",
        f"{AP_BIN}/{executable}",
    ]
    for p in paths:
        if os.path.exists(p):
            try:
                os.remove(p)
            except Exception:
                pass
    # Also remove the associated secrets file to avoid leaving stale credentials on disk
    secrets_path = f"{SECRETS_DIR}/{executable}.env"
    if os.path.exists(secrets_path):
        try:
            os.remove(secrets_path)
        except Exception:
            pass


def _deploy_agy_host_bash_compat(verbose=True):
    """Remove any legacy AnCLI fake `/system/bin/bash` override.

    AnCLI never overlays `/system/bin/bash` with a fake host shim; real GNU bash
    remains available inside the Ubuntu PRoot container (`/bin/bash` and
    `ancli shell`)."""
    for legacy_dir in (f"{MOD_DIR}/system/bin", KSU_BIN, AP_BIN):
        target = f"{legacy_dir}/bash"
        if not os.path.lexists(target):
            continue
        try:
            with open(target, "r", encoding="utf-8", errors="replace") as fh:
                head = fh.read(512)
            if "AnCLI AGY host bash compatibility" in head or "AnCLI proot shim" in head:
                os.remove(target)
        except OSError:
            pass
    return []

# ---------------------------------------------------------------------------
# Security
# ---------------------------------------------------------------------------

def _strip_quoted_segments(cmd):
    """Neutralise quoted segments so operator checks apply only to text the
    shell will interpret. Single-quoted spans are fully literal and dropped
    (except ANSI-C `$'...'` quoting, where escapes still expand, so its
    content stays visible to the checks). Inside double quotes `;` `<` `>` `&`
    are also literal, so they are blanked out — but `$(` and backticks still
    execute there, so they remain visible to the checks."""
    cmd = re.sub(r"(?<!\$)'[^']*'", "", cmd)
    return re.sub(
        r'"([^"]*)"',
        lambda m: '"' + re.sub(r"[;&<>]", "", m.group(1)) + '"',
        cmd,
    )


def validate_cmd(cmd, allowed_prefixes=None, allow_operators=True):
    """Security: verify command starts with an allowed prefix and contains no
    shell metacharacters that could escalate to arbitrary command execution.
    `&&`, `||` and `|` are intentionally allowed for install_cmd chains and
    curl | bash fallbacks; pass `allow_operators=False` for anything that runs
    automatically without the user asking (registry version probes).
    Note this is defense-in-depth: commands starting with `bash`/`sh` may still
    run arbitrary script content.

    `allowed_prefixes` extends the whitelist for one call — used by registry
    version probes (`claude --version`), whose executable names come from the
    same registry that already supplies arbitrary install_cmd strings."""
    cmd_stripped = cmd.strip()
    # Drop benign multi-char operators and quoted content, so the standalone
    # dangerous forms (';', '>', '<', '&', newline, $(), ``) can be flagged
    # without rejecting legitimately quoted values (e.g. env K='a;b').
    probe = cmd_stripped
    if allow_operators:
        probe = probe.replace("&&", "").replace("||", "")
    stripped_ops = _strip_quoted_segments(probe)
    operators = ['`', '$(', ';', '>', '<', '&', '\n']
    if not allow_operators:
        operators.append('|')
    for operator in operators:
        if operator in stripped_ops:
            print(f"\033[91m[X] Blocked command with shell operator '{operator}': {cmd_stripped}\033[0m")
            return False
    prefixes = tuple(allowed_prefixes) if allowed_prefixes else ALLOWED_CMD_PREFIXES
    if not any(cmd_stripped.startswith(prefix) for prefix in prefixes):
        print(f"\033[91m[X] Blocked untrusted command: {cmd_stripped}\033[0m")
        print(f"\033[93m    Allowed prefixes: {', '.join(prefixes)}\033[0m")
        return False
    return True

def _registry_exe_prefixes(registry=None):
    """ALLOWED_CMD_PREFIXES plus every registry executable, so a registry-defined
    `version_cmd` (e.g. "claude --version") can run while no arbitrary command can."""
    prefixes = list(ALLOWED_CMD_PREFIXES)
    reg = registry if registry is not None else (_load_bundled_registry() or {})
    for app in (reg.get('apps') or {}).values():
        exe = str(app.get('executable', ''))
        if _is_safe_exec_name(exe):
            prefixes.append(f"{exe} ")
    return tuple(prefixes)

def _is_safe_exec_name(exe):
    """A bare command name (no path separators / traversal) we may whitelist."""
    exe = str(exe or '')
    return bool(exe) and not any(c in exe for c in '/\\') and '..' not in exe \
        and exe.replace('-', '').replace('_', '').isalnum()


COMMAND_STATUS_INTERVAL = 15


def run_cmd(cmd):
    """在通过白名单校验后，于容器 `/bin/bash` 中以 `set -o pipefail` 执行命令。"""
    if not validate_cmd(cmd):
        return False
    # A redirected Python stdout is block-buffered. Flush all preceding status
    # messages before starting a child which may be silent for several minutes.
    print(f"\033[96m> {cmd}\033[0m", flush=True)
    done = threading.Event()
    started = time.monotonic()

    def report_waiting():
        while not done.wait(COMMAND_STATUS_INTERVAL):
            elapsed = int(time.monotonic() - started)
            print(f"[i] Command still running ({elapsed}s)...", flush=True)

    reporter = threading.Thread(target=report_waiting, daemon=True)
    reporter.start()
    try:
        # Inherit both output streams; do not buffer or alter the exit status.
        result = subprocess.run(
            f"set -o pipefail; {cmd}",
            shell=True,
            executable="/bin/bash"
        )
    finally:
        done.set()
        reporter.join()
    if result.returncode != 0 and _ACTIVE_OP_NOTES is not None:
        _ACTIVE_OP_NOTES.append(f"[X] Subprocess exited {result.returncode}: {_scrub_secret_text(cmd)}")
    return result.returncode == 0

def _capture_cmd(cmd, allowed_prefixes=None, timeout=None, merge_stderr=False, allow_operators=True):
    """Run a container command and capture its stdout.

    Used by the version probes (`version_cmd` in the registry): the child's raw
    output must never leak into `--json` output, so it is captured instead of
    inherited. `merge_stderr` also captures stderr, for tools that print their
    version there. Returns (ok, text); never raises."""
    if not validate_cmd(cmd, allowed_prefixes, allow_operators=allow_operators):
        return False, ""
    if timeout is None:
        timeout = PROBE_TIMEOUT
    try:
        result = subprocess.run(
            cmd, shell=True, executable="/bin/bash",
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT if merge_stderr else subprocess.DEVNULL,
            timeout=timeout,
        )
    except Exception:
        return False, ""
    return result.returncode == 0, result.stdout.decode('utf-8', errors='replace')


def _version_on_named_line(text, exe):
    """Conservative parse for the stderr fallback.

    Only a version token on a line that names the tool or the word "version"
    counts — a plain `_first_version()` on stderr would happily read a runtime
    version out of an error banner (e.g. "requires node v20.11.0"), which would
    then be stored as the tool's version and hide real updates."""
    exe = str(exe or '').lower()
    for line in str(text or '').splitlines():
        low = line.lower()
        if (exe and exe in low) or 'version' in low:
            ver = _first_version(line)
            if ver:
                return ver
    return None


def _probe_prefixes(app, registry=None):
    """Whitelist for one probe: registry executables plus this app's own binary
    (self-sufficient on a fresh/offline install where no cache exists)."""
    prefixes = list(_registry_exe_prefixes(registry))
    exe = str(app.get('executable') or '')
    if _is_safe_exec_name(exe):
        prefixes.append(f"{exe} ")
    return tuple(prefixes)


def _probe_cmd_allowed(cmd, app, prefixes):
    """A `version_cmd` runs *automatically* (WebUI load, `ancli check`), so it is
    held to a stricter standard than install_cmd: the first token must be the
    app's own executable and no shell operator is tolerated."""
    tokens = cmd.split()
    if not tokens:
        return False
    exe = str(app.get('executable') or '')
    if not exe or tokens[0] != exe:
        return False
    return validate_cmd(cmd, prefixes, allow_operators=False)


def _probe_installed_version(app, registry=None):
    """Ask the installed tool for its own version via the registry `version_cmd`.

    The exit code is deliberately NOT trusted: some wrappers report a spurious
    non-zero status even after printing a valid version (grok exits 126 on
    device). A version found on stdout is the tool speaking for itself, so it
    wins; the stderr pass is a narrow fallback (stdout empty and the tool
    succeeded) parsed conservatively — see `_version_on_named_line`."""
    cmd = str(app.get('version_cmd') or '').strip()
    if not cmd:
        return None
    prefixes = _probe_prefixes(app, registry)
    if not _probe_cmd_allowed(cmd, app, prefixes):
        print(f"\033[93m[!] Refusing unsafe version_cmd for "
              f"{app.get('name', app.get('executable', '?'))}: {cmd!r} "
              "(must start with its own executable and use no shell operators)\033[0m")
        return None
    ok, out = _capture_cmd(cmd, prefixes, timeout=PROBE_TIMEOUT)
    ver = _first_version(out)
    if ver:
        return ver
    if ok and not out.strip():
        _, merged = _capture_cmd(cmd, prefixes, timeout=PROBE_TIMEOUT, merge_stderr=True)
        return _version_on_named_line(merged, app.get('executable'))
    return None

# ---------------------------------------------------------------------------
# Install / Uninstall / Update / Config / Repair
# ---------------------------------------------------------------------------

def _fix_config_permissions():
    """Hand auth config directories to the shell user (uid 2000) so both root and
    the shell user can read/write their own OAuth credentials.

    Ownership transfer + `u+rwX,go-rwx` instead of `chmod -R 755`: root ignores
    DAC so it keeps access, the shell user owns the files, and other apps can no
    longer read OAuth tokens out of the container."""
    root_dir = f"{ROOTFS}/root"
    if not os.path.isdir(root_dir):
        return
    # chmod the root home dir itself so shell user can enter it
    os.system(f"chmod 755 {root_dir} 2>/dev/null")
    for conf_dir in [".config", ".claude", ".codex", ".gemini", ".local", ".agents",
                     ".dsh", ".grok", ".mimocode"]:
        full_path = f"{root_dir}/{conf_dir}"
        if os.path.exists(full_path):
            # Use numeric UID 2000 (Android shell) for reliability
            os.system(f"chown -R 2000:2000 {full_path} 2>/dev/null")
            os.system(f"chmod -R u+rwX,go-rwx {full_path} 2>/dev/null")


def _resolve_guest_path(path, max_hops=8):
    """Resolve symlinks inside ROOTFS without escaping to the host filesystem."""
    root_abs = os.path.abspath(ROOTFS)
    cur = os.path.abspath(path)
    for _ in range(max_hops):
        try:
            if os.path.commonpath([root_abs, cur]) != root_abs:
                return None
        except ValueError:
            return None
        if not os.path.islink(cur):
            return cur
        try:
            target = os.readlink(cur)
        except OSError:
            return None
        if target.startswith("/"):
            cur = os.path.abspath(os.path.join(root_abs, target.lstrip("/")))
        else:
            cur = os.path.abspath(os.path.join(os.path.dirname(cur), target))
    return None


def _guest_binary_status(exec_name):
    """Inspect guest PATH dirs for `exec_name`, following ROOTFS symlinks safely."""
    for bin_dir in GUEST_BIN_DIRS:
        candidate = f"{ROOTFS}{bin_dir}/{exec_name}"
        if not os.path.lexists(candidate):
            continue
        resolved = _resolve_guest_path(candidate)
        if not resolved or not os.path.isfile(resolved):
            continue
        try:
            mode = os.stat(resolved).st_mode
        except OSError:
            mode = 0
        return {
            "executable": exec_name,
            "path": f"{bin_dir}/{exec_name}",
            "present": True,
            "executable_bit": bool(mode & 0o111),
        }
    return {
        "executable": exec_name,
        "path": None,
        "present": False,
        "executable_bit": False,
    }


def _agy_is_present():
    """Return True when agy is recorded in installed.json or present in ROOTFS."""
    installed = load_installed()
    if isinstance(installed, dict) and "agy" in installed:
        return True
    if _binary_exists("agy"):
        return True
    return bool(ROOTFS and os.path.isdir(os.path.join(ROOTFS, "root", ".gemini", "antigravity-cli")))


def _ensure_agy_cli_settings(verbose=False):
    """Default agy terminal sandbox to disabled under Android PRoot.

    PRoot lacks CLONE_NEWUSER/seccomp namespace isolation, while agy's exebox
    availability probe reads /proc sysctls only and wrongly considers user
    namespaces enabled. Setting `enableTerminalSandbox: false` avoids the
    failed sandboxed launch unless the user explicitly configured the key.
    """
    if not ROOTFS or not os.path.isdir(ROOTFS):
        return False
    if not _agy_is_present():
        return False
    settings_dir = os.path.join(ROOTFS, "root", ".gemini", "antigravity-cli")
    settings_path = os.path.join(settings_dir, "settings.json")
    data = {}
    if os.path.lexists(settings_path):
        try:
            with open(settings_path, "r", encoding="utf-8") as fh:
                loaded = json.load(fh)
            if not isinstance(loaded, dict):
                return False
            data = loaded
        except Exception as e:
            if verbose:
                print(f"\033[93m[!] Keeping existing agy settings untouched ({settings_path}): {e}\033[0m")
            return False
        if "enableTerminalSandbox" in data:
            return False

    data["enableTerminalSandbox"] = False
    tmp_path = f"{settings_path}.ancli.tmp"
    try:
        os.makedirs(settings_dir, exist_ok=True)
        if os.path.lexists(tmp_path):
            os.remove(tmp_path)
        with open(tmp_path, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(data, fh, indent=2, ensure_ascii=False)
            fh.write("\n")
        os.chmod(tmp_path, 0o644)
        os.replace(tmp_path, settings_path)
        if verbose:
            print("\033[92m[OK] Configured agy PRoot default: enableTerminalSandbox=false.\033[0m")
        return True
    except OSError as e:
        if verbose:
            print(f"\033[93m[!] Could not update agy settings ({settings_path}): {e}\033[0m")
        return False
    finally:
        if os.path.lexists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass


# Shared skill root read by mimo, agy, grok, dsh and opencode (verified from each
# binary's own path literals). ~/.claude/skills is the same convention for Claude
# Code, which is the one tool that does not read .agents.
SHARED_SKILL_DIR = "/root/.agents/skills"
SKILL_LINK_DIRS = (
    "/root/.claude/skills",
    "/root/.grok/skills",
    "/root/.mimocode/skills",
    "/root/.config/opencode/skills",
    "/root/.dsh/skills"
)

# 2026-11-13: Maintain one generated guest-global context file.  The configured
# default working directory controls tool launch location only; it is not a
# second memory-file location.  Keep the template in the module package so a
# release can update the guidance without embedding it in this core script.
RUNTIME_CONTEXT_NAME = "AGENTS.md"
RUNTIME_CONTEXT_MARKER = "<!-- ancli:runtime-context v1 -->"
RUNTIME_CONTEXT_PENDING_MARKER = "<!-- ancli:first-run:pending -->"
RUNTIME_CONTEXT_END_MARKER = "<!-- ancli:first-run:end -->"
RUNTIME_CONTEXT_FINALIZED_MARKER = "<!-- ancli:first-run:finalized"


def _runtime_context_bootstrap_section():
    """Return the first-run protocol inserted into a fresh device context."""
    return f"""{RUNTIME_CONTEXT_PENDING_MARKER}
## 首次环境确认（仅首次运行）

第一次读取本文件时，先在当前容器内执行 `pwd`、`ancli doctor --json`、`ancli status --json`、`ancli list --json`，再用 `command -v` 和实际命令结果复核要使用的工具。检查 `/system`、`/data`、`/sdcard`、`/storage`、`/mnt`、`/apex`、`/linkerconfig`、`/data/adb` 和 `/mnt/ancli-data` 的存在性、挂载关系与读写能力，确认可用的 Android 宿主命令（例如 `getprop`、`pm`、`dumpsys`、`cmd`、`am`）。

根据探测结果补充本文件的“本设备实测环境”内容，写入真实路径、绑定关系、可用命令、工具版本和操作边界；不要写入 API key、cookie、token、代理地址或其他密钥。完成后执行 `ancli agent-init --finalize`，由 AnCLI 将探测结果写回本文件并删除本节。以后以实测内容为准，仍需在环境变化时重新运行探测。
"""


def setup_skill_dirs(verbose=True):
    """Point every installed agent CLI at one shared global skills directory.

    All agent tools except Claude Code already read `~/.agents/skills`, so that is
    the canonical root; the per-tool directories are symlinked to it (and Claude
    Code's `~/.claude/skills` too). Existing *non-empty* directories are left
    untouched — a user who keeps different skills per tool keeps them. Idempotent.

    Returns {'created': [...], 'linked': [...], 'kept': [...]}. Never raises."""
    result = {"created": [], "linked": [], "kept": []}
    try:
        if not os.path.isdir(SHARED_SKILL_DIR):
            os.makedirs(SHARED_SKILL_DIR, exist_ok=True)
            os.system(f"chown -R 2000:2000 {SHARED_SKILL_DIR} 2>/dev/null")
            os.chmod(SHARED_SKILL_DIR, 0o755)
            result["created"].append(SHARED_SKILL_DIR)
    except Exception as e:
        print(f"\033[93m[!] Could not create {SHARED_SKILL_DIR}: {e}\033[0m")
        return result

    for path in SKILL_LINK_DIRS:
        try:
            if os.path.islink(path):
                if os.path.realpath(path) == os.path.realpath(SHARED_SKILL_DIR):
                    result["linked"].append(path)      # already correct
                else:
                    result["kept"].append(path)        # points somewhere else on purpose
                continue
            if os.path.isdir(path):
                if os.listdir(path):
                    result["kept"].append(path)        # user's own skills: do not touch
                    continue
                os.rmdir(path)                         # empty placeholder -> replace
            elif os.path.exists(path):
                result["kept"].append(path)            # a file: leave it alone
                continue
            os.makedirs(os.path.dirname(path), exist_ok=True)
            os.symlink(SHARED_SKILL_DIR, path)
            result["linked"].append(path)
        except Exception as e:
            print(f"\033[93m[!] Could not link {path}: {e}\033[0m")

    if verbose:
        print(f"\033[92m[OK] Shared skills dir: {SHARED_SKILL_DIR}\033[0m")
        if result["linked"]:
            print(f"\033[92m[OK] Linked to it: {', '.join(result['linked'])}\033[0m")
        if result["kept"]:
            print(f"\033[93m[i] Left as-is (own skills or different target): "
                  f"{', '.join(result['kept'])}\033[0m")
        print("\033[96m[i] Put a skill at "
              f"{SHARED_SKILL_DIR}/<name>/SKILL.md (frontmatter: name + description) "
              "and every agent CLI sees it; project-local <repo>/.agents/skills also works.\033[0m")
    return result


def _effective_default_cwd():
    """Return the directory used when a wrapper is launched from `/`."""
    return get_default_cwd() or DEFAULT_CWD


def _runtime_context_template_paths():
    """Search the live AnCLI payload first, then the source tree used by tests."""
    module_template = os.path.join(ANCLI_DIR, "runtime-context", RUNTIME_CONTEXT_NAME)
    module_copy = os.path.join(MOD_DIR, "ancli", "runtime-context", RUNTIME_CONTEXT_NAME)
    source_copy = os.path.join(os.path.dirname(__file__), "runtime-context", RUNTIME_CONTEXT_NAME)
    return (module_template, module_copy, source_copy)


def _load_runtime_context_template():
    """按优先级查找并加载带有 AnCLI 标记的 `AGENTS.md` 运行时上下文模板。"""
    for path in _runtime_context_template_paths():
        try:
            with open(path, "r", encoding="utf-8") as fh:
                text = fh.read()
            if RUNTIME_CONTEXT_MARKER in text:
                return text
        except (OSError, UnicodeError):
            continue
    return None


def _runtime_context_target():
    """Return the single global runtime-context location inside the guest."""
    target_dir = os.path.join(ROOTFS, "root", ".agents")
    return target_dir, os.path.join(target_dir, RUNTIME_CONTEXT_NAME)


def _runtime_context_compat_targets():
    """Return vendor-specific discovery paths backed by the canonical context."""
    codex_dir = os.path.join(ROOTFS, "root", ".codex")
    gemini_dir = os.path.join(ROOTFS, "root", ".gemini")
    # Codex CLI discovers ~/.codex/AGENTS.md as its global project context.
    # Keep it backed by the same canonical file as the other Agent clients.
    # Antigravity builds in the field have used both .gemini names, so retain
    # both links as well. A user-owned regular file is preserved by
    # _sync_runtime_context_compat unless --refresh explicitly permits replacing
    # an AnCLI-generated file.
    return [
        os.path.join(codex_dir, "AGENTS.md"),
        os.path.join(gemini_dir, "AGENTS.md"),
        os.path.join(gemini_dir, "GEMINI.md"),
    ]


def _sync_runtime_context_compat(target_file, refresh=False):
    """Expose the canonical context at Agent clients' documented global paths."""
    result = []
    for path in _runtime_context_compat_targets():
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            if os.path.islink(path) and os.path.realpath(path) == os.path.realpath(target_file):
                result.append({"path": path, "status": "linked"})
                continue
            if os.path.lexists(path):
                if not refresh:
                    result.append({"path": path, "status": "kept"})
                    continue
                if os.path.islink(path):
                    os.unlink(path)
                elif os.path.isfile(path):
                    with open(path, "r", encoding="utf-8", errors="replace") as fh:
                        if RUNTIME_CONTEXT_MARKER not in fh.read():
                            result.append({"path": path, "status": "kept"})
                            continue
                    os.remove(path)
                else:
                    result.append({"path": path, "status": "kept"})
                    continue
            os.symlink("../.agents/AGENTS.md", path)
            result.append({"path": path, "status": "linked"})
        except OSError as e:
            result.append({"path": path, "status": "error", "reason": str(e)})
    return result


def _remove_legacy_runtime_contexts():
    """Remove only files carrying AnCLI's marker from retired locations."""
    candidates = [
        os.path.join(ROOTFS, "root", RUNTIME_CONTEXT_NAME),
        os.path.join(ROOTFS, "root", ".dsh", RUNTIME_CONTEXT_NAME),
        os.path.join(ANCLI_DIR, "agent-memory", RUNTIME_CONTEXT_NAME),
    ]
    cwd = _effective_default_cwd().strip()
    if cwd.startswith("/") and cwd != "/":
        candidates.append(os.path.join(cwd, RUNTIME_CONTEXT_NAME))
    for path in candidates:
        try:
            if not os.path.isfile(path) or os.path.islink(path):
                continue
            with open(path, "r", encoding="utf-8", errors="replace") as fh:
                marked = RUNTIME_CONTEXT_MARKER in fh.read()
            if marked:
                os.remove(path)
        except OSError:
            continue


def _installed_memory_summary():
    """汇总当前已安装工具名称与已配置环境变量名（仅键名，绝不含密钥值）。"""
    installed = load_installed()
    if not installed:
        return "无（尚未安装工具）", "无"
    names = []
    env_names = []
    for app_id, info in installed.items():
        name = info.get("name") or app_id
        executable = info.get("executable") or app_id
        names.append(f"{name} (`{executable}`)")
        keys = info.get("configured_env") or list((info.get("env") or {}).keys())
        for key in keys:
            if key not in env_names:
                env_names.append(key)
    return ", ".join(names), ", ".join(env_names) if env_names else "无"


def _render_runtime_context(template):
    """将环境路径、已安装工具与配置变量占位符渲染进运行时上下文模板。"""
    installed, configured_env = _installed_memory_summary()
    replacements = {
        "{{ANCLI_VERSION}}": VERSION,
        "{{DEFAULT_CWD}}": _effective_default_cwd(),
        "{{ROOTFS}}": ROOTFS,
        "{{ANCLI_DIR}}": ANCLI_DIR,
        "{{ANDROID_DATA_MNT}}": ANDROID_DATA_MNT,
        "{{SHARED_SKILL_DIR}}": SHARED_SKILL_DIR,
        "{{INSTALLED_APPS}}": installed,
        "{{CONFIGURED_ENV}}": configured_env,
    }
    for key, value in replacements.items():
        template = template.replace(key, str(value))
    return template


def _runtime_context_probe():
    """Collect non-secret facts for the device-specific first-run context."""
    installed = load_installed()
    commands = {}
    for name in ("bash", "python3", "node", "npm", "git", "curl", "java"):
        commands[name] = bool(shutil.which(name))
    android_paths = {}
    for path in (
        "/system", "/data", "/sdcard", "/storage", "/mnt", "/apex",
        "/linkerconfig", "/data/adb", ANDROID_DATA_MNT,
    ):
        android_paths[path] = {
            "present": os.path.exists(path),
            "readable": os.access(path, os.R_OK),
            "writable": os.access(path, os.W_OK),
        }
    host_commands = {}
    for name in ("getprop", "pm", "dumpsys", "cmd", "am"):
        path = f"/system/bin/{name}"
        host_commands[name] = {
            "path": path,
            "present": os.path.exists(path),
            "executable": os.access(path, os.X_OK),
        }
    apps = []
    for app_id, info in installed.items():
        apps.append({
            "id": app_id,
            "name": info.get("name") or app_id,
            "executable": info.get("executable") or app_id,
            "version": info.get("installed_version") or "unknown",
        })
    return {
        "checked_at": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
        "uid": getattr(os, "getuid", lambda: None)(),
        "euid": getattr(os, "geteuid", lambda: None)(),
        "cwd": os.getcwd(),
        "execution_backend": "proot-ubuntu",
        "ancli_version": VERSION,
        "container": container_status_payload(),
        "paths": {
            "rootfs": ROOTFS,
            "ancli_dir": ANCLI_DIR,
            "default_cwd": _effective_default_cwd(),
            "runtime_context": os.path.join(ROOTFS, "root", ".agents", RUNTIME_CONTEXT_NAME),
            "shared_skills": SHARED_SKILL_DIR,
            "data_channel": ANDROID_DATA_MNT,
        },
        "host_compatibility": {
            "bash": {
                "paths": [],
                "installed": False,
            },
        },
        "commands": commands,
        "android_paths": android_paths,
        "host_commands": host_commands,
        "android_data_mounted": ensure_android_data(verbose=False),
        "installed_apps": apps,
        "configured_env_names": sorted({
            key
            for info in installed.values()
            for key in (info.get("configured_env") or list((info.get("env") or {}).keys()))
        }),
    }


def _render_runtime_context_probe(probe):
    """Render a compact, secret-free device probe section."""
    lines = [
        f"{RUNTIME_CONTEXT_FINALIZED_MARKER} {probe['checked_at']} -->",
        "## 本设备实测环境",
        f"- 实测时间：{probe['checked_at']}",
        f"- 执行后端：{probe['execution_backend']}，AnCLI v{probe['ancli_version']}",
        f"- 当前身份：uid {probe['uid']}，euid {probe['euid']}；当前目录：{probe['cwd']}",
        f"- Android 数据通道：{probe['paths']['data_channel']}，挂载状态：{'可用' if probe['android_data_mounted'] else '未确认'}",
        "",
        "### 容器路径",
    ]
    for key, value in probe["paths"].items():
        lines.append(f"- {key}：{value}")
    lines.extend(["", "### 容器工具"])
    for name, available in probe["commands"].items():
        lines.append(f"- {name}：{'可用' if available else '未发现'}")
    lines.extend(["", "### Android 宿主路径"])
    for path, state in probe["android_paths"].items():
        if not state["present"]:
            label = "不存在或未绑定"
        else:
            rw = "读写" if state["writable"] else ("只读" if state["readable"] else "不可读")
            label = f"存在，{rw}"
        lines.append(f"- {path}：{label}")
    lines.extend(["", "### Android 宿主命令入口"])
    for name, state in probe["host_commands"].items():
        if state["present"]:
            label = "存在且可执行" if state["executable"] else "存在但未确认可执行"
        else:
            label = "未发现"
        lines.append(f"- {name}：{state['path']}，{label}")
    compat = probe.get("host_compatibility", {}).get("bash", {})
    compat_label = "已部署" if compat.get("installed") else "未发现"
    lines.extend(["", "### AGY 宿主兼容入口"])
    lines.append(f"- bash：{compat_label}；候选路径：{', '.join(compat.get('paths', []))}")
    lines.extend(["", "### 已安装工具"])
    if probe["installed_apps"]:
        for app in probe["installed_apps"]:
            lines.append(f"- {app['id']}：{app['name']}，入口 {app['executable']}，版本 {app['version']}")
    else:
        lines.append("- 无已安装工具")
    lines.extend([
        "",
        "### 运行边界",
        "- Android 宿主一次性探测：执行 `ancli android probe --json`；它读取 Android 版本、内核、架构、挂载、存储、DNS 和系统代理，不写入敏感标识。",
        "- 工具通过宿主 wrapper 进入单层 Ubuntu PRoot；共享存储使用 /sdcard，跨 App 的真实 /data 使用 /mnt/ancli-data/data/<包名>。",
        "- Android 宿主命令必须先用实际结果确认；不要把容器内同名命令自动当成宿主能力。",
        "- 配置通过 ancli config，工具安装和更新通过 ancli install、ancli update；密钥只保存在对应 secrets 文件，不写入本记忆。",
    ])
    return "\n".join(lines)


def _find_runtime_context_end(text, start=0):
    """Locate the end anchor for the first-run bootstrap section."""
    for anchor in (
        "\n" + RUNTIME_CONTEXT_END_MARKER,
        RUNTIME_CONTEXT_END_MARKER,
        "\n工具通过宿主 wrapper",
    ):
        idx = text.find(anchor, start)
        if idx >= 0:
            return idx
    return -1


def _inject_runtime_context_bootstrap(text):
    """Add the first-run protocol to an older generated context in place."""
    if RUNTIME_CONTEXT_PENDING_MARKER in text or RUNTIME_CONTEXT_FINALIZED_MARKER in text:
        return text
    index = _find_runtime_context_end(text)
    if index < 0:
        return text
    return text[:index] + "\n\n" + _runtime_context_bootstrap_section().rstrip() + text[index:]


def _replace_runtime_context_bootstrap(text, probe):
    """Replace the first-run protocol with the device-specific probe section."""
    start = text.find(RUNTIME_CONTEXT_PENDING_MARKER)
    if start < 0:
        return None
    end = _find_runtime_context_end(text, start)
    if end < 0:
        return None
    return text[:start] + _render_runtime_context_probe(probe) + text[end:]


def finalize_runtime_context(verbose=True):
    """Write actual device facts into the pending context and remove its prompt."""
    _, target_file = _runtime_context_target()
    result = {"path": target_file, "status": "skipped", "reason": None}
    if not os.path.isfile(target_file) or os.path.islink(target_file):
        result["status"] = "error"
        result["reason"] = "运行时记忆文件不存在或不是普通文件"
        return result
    try:
        with open(target_file, "r", encoding="utf-8") as fh:
            current = fh.read()
        if RUNTIME_CONTEXT_FINALIZED_MARKER in current:
            result["status"] = "already_finalized"
            result["reason"] = "本设备实测内容已经写入"
            result["compatibility"] = _sync_runtime_context_compat(target_file, refresh=False)
            return result
        if RUNTIME_CONTEXT_PENDING_MARKER not in current:
            result["reason"] = "未找到首次环境确认提示，未改写用户文件"
            return result
        probe = _runtime_context_probe()
        updated = _replace_runtime_context_bootstrap(current, probe)
        if updated is None:
            result["reason"] = "首次环境确认区块格式不完整，未改写用户文件"
            return result
        tmp_file = f"{target_file}.ancli.tmp"
        if os.path.exists(tmp_file):
            os.remove(tmp_file)
        with open(tmp_file, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(updated)
        os.chmod(tmp_file, 0o644)
        os.replace(tmp_file, target_file)
        result["status"] = "finalized"
        result["probe"] = probe
        result["compatibility"] = _sync_runtime_context_compat(target_file, refresh=False)
        if verbose:
            print(f"\033[92m[OK] 已将本设备实测环境写入 Agent 记忆：{target_file}\033[0m")
            print("\033[96m[i] 已移除首次环境确认提示；后续会话直接使用实测内容。\033[0m")
    except OSError as e:
        result["status"] = "error"
        result["reason"] = str(e)
    finally:
        try:
            if os.path.exists(f"{target_file}.ancli.tmp"):
                os.remove(f"{target_file}.ancli.tmp")
        except OSError:
            pass
    return result


def setup_runtime_context(verbose=True, refresh=False):
    """Create the guest-global `AGENTS.md` without overwriting user guidance.

    The first run creates the file.  Later runs leave any existing file alone;
    `--refresh` may replace only a file carrying AnCLI's own marker, so a user
    project AGENTS.md can never be clobbered accidentally.  Returns a small
    status dict suitable for the `--json` command.
    """
    target_dir, target_file = _runtime_context_target()
    result = {
        "path": target_file or "",
        "default_cwd": _effective_default_cwd(),
        "status": "skipped",
        "reason": None,
    }
    cfg = load_config()
    if cfg.get("agent_memory") == "disabled":
        if target_file and os.path.exists(target_file):
            has_marker = False
            try:
                with open(target_file, "r", encoding="utf-8", errors="replace") as fh:
                    has_marker = (RUNTIME_CONTEXT_MARKER in fh.read())
            except OSError:
                pass
            if has_marker:
                try:
                    os.remove(target_file)
                except OSError:
                    pass
        for p in _runtime_context_compat_targets():
            if os.path.islink(p) or os.path.exists(p):
                try:
                    os.remove(p)
                except OSError:
                    pass
        result["status"] = "disabled"
        result["reason"] = "已根据配置禁用 Agent 全局记忆（纯净模式）"
        if verbose:
            print("\033[96m[i] Agent 全局记忆已禁用（纯净模式），未写入 AGENTS.md。\033[0m")
        return result

    template = _load_runtime_context_template()
    if template is None:
        result["reason"] = "模块中缺少 runtime-context/AGENTS.md 模板"
        if verbose:
            print(f"\033[93m[!] {result['reason']}，请重新刷入模块或运行开发部署。\033[0m")
        return result

    try:
        _remove_legacy_runtime_contexts()
        os.makedirs(target_dir, exist_ok=True)
        exists = os.path.lexists(target_file)
        # 2026-11-13: Older installs left an empty placeholder at the global
        # memory path. It contains no user guidance, so replace it with the
        # rendered runtime context instead of treating it as authoritative.
        empty_placeholder = (
            exists
            and os.path.isfile(target_file)
            and not os.path.islink(target_file)
            and os.path.getsize(target_file) == 0
        )
        if exists and not refresh and not empty_placeholder:
            with open(target_file, "r", encoding="utf-8", errors="replace") as fh:
                current = fh.read()
            if RUNTIME_CONTEXT_MARKER in current and not (
                RUNTIME_CONTEXT_PENDING_MARKER in current
                or RUNTIME_CONTEXT_FINALIZED_MARKER in current
            ):
                migrated = _inject_runtime_context_bootstrap(current)
                if migrated != current:
                    tmp_file = f"{target_file}.ancli.tmp"
                    with open(tmp_file, "w", encoding="utf-8", newline="\n") as fh:
                        fh.write(migrated)
                    os.chmod(tmp_file, 0o644)
                    os.replace(tmp_file, target_file)
                    result["status"] = "migrated"
                    result["reason"] = "已为旧版生成记忆补充首次环境确认协议"
                    result["compatibility"] = _sync_runtime_context_compat(target_file, refresh=False)
                    if verbose:
                        print(f"\033[92m[OK] 已补充首次环境确认协议：{target_file}\033[0m")
                        for item in result["compatibility"]:
                            if item["status"] == "linked":
                                print(f"\033[92m[OK] Agent 兼容记忆入口：{item['path']}\033[0m")
                    return result
            result["status"] = "kept"
            result["reason"] = "目标文件已存在，保留用户内容"
            result["compatibility"] = _sync_runtime_context_compat(target_file, refresh=False)
            if verbose:
                print(f"\033[96m[i] 已保留默认目录中的现有 Agent 记忆文件：{target_file}\033[0m")
                for item in result["compatibility"]:
                    if item["status"] == "linked":
                        print(f"\033[92m[OK] Agent 兼容记忆入口：{item['path']}\033[0m")
            return result
        if exists:
            if os.path.islink(target_file) or not os.path.isfile(target_file):
                result["status"] = "kept"
                result["reason"] = "目标路径不是普通文件，未覆盖"
                if verbose:
                    print(f"\033[93m[i] 未覆盖非普通文件：{target_file}\033[0m")
                return result
            with open(target_file, "r", encoding="utf-8", errors="replace") as fh:
                if RUNTIME_CONTEXT_MARKER not in fh.read():
                    if not empty_placeholder:
                        result["status"] = "kept"
                        result["reason"] = "目标文件不是 AnCLI 生成文件，未覆盖"
                        if verbose:
                            print(f"\033[93m[i] 已保留用户自己的 Agent 记忆文件：{target_file}\033[0m")
                        return result

        tmp_file = f"{target_file}.ancli.tmp"
        if os.path.exists(tmp_file):
            os.remove(tmp_file)
        with open(tmp_file, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(_render_runtime_context(template))
        os.chmod(tmp_file, 0o644)
        os.replace(tmp_file, target_file)
        result["status"] = "refreshed" if exists else "created"
        result["compatibility"] = _sync_runtime_context_compat(target_file, refresh=refresh)
        _deploy_guest_ancli(verbose=False)
        if verbose:
            label = "已更新" if exists else "已创建"
            print(f"\033[92m[OK] {label}默认 Agent 记忆文件：{target_file}\033[0m")
            for item in result["compatibility"]:
                if item["status"] == "linked":
                    print(f"\033[92m[OK] Agent 兼容记忆入口：{item['path']}\033[0m")
    except Exception as e:
        result["status"] = "error"
        result["reason"] = str(e)
        if verbose:
            print(f"\033[93m[!] 无法写入默认 Agent 记忆文件：{e}\033[0m")
    finally:
        try:
            if os.path.exists(f"{target_file}.ancli.tmp"):
                os.remove(f"{target_file}.ancli.tmp")
        except Exception:
            pass
    return result

def _get_android_dns():
    """Resolve the device's real DNS servers, IPv4 preferred, deduplicated.

    The core runs inside the glibc container, where Android's `getprop`/`dumpsys`
    cannot execute at all — so the host-side wrapper (`ancli_env.sh`) probes them
    once per hour and writes `.dns_cache`. That cache is the primary source; the
    direct probes below only ever succeed when the core runs on the host itself
    (tests, or a future non-container path). Returns [] when nothing is usable."""
    import ipaddress
    servers = []

    def add(value):
        value = (value or "").strip().lstrip("/")
        if not value:
            return
        try:
            ip = ipaddress.ip_address(value)
        except ValueError:
            return
        # Skip junk that would break resolution inside the container.
        if ip.is_loopback or ip.is_link_local or ip.is_unspecified or ip.is_multicast:
            return
        value = str(ip)
        if value not in servers:
            servers.append(value)

    try:
        with open(DNS_CACHE, "r") as handle:
            cached = handle.read().split()
        for value in cached[1:]:        # cached[0] is the capture timestamp
            add(value)
    except OSError:
        pass

    if not servers:
        for prop in ["net.dns1", "net.dns2"]:
            try:
                add(subprocess.check_output(f"getprop {prop}", shell=True).decode().strip())
            except Exception:
                continue
    if not servers:
        try:
            dump = subprocess.check_output("dumpsys connectivity", shell=True).decode(errors="replace")
        except Exception:
            dump = ""
        for group in re.findall(r"DnsAddresses:\s*\[([^\]]*)\]", dump):
            for token in group.split(","):
                add(token)

    # IPv4 first, and IPv6 only when the network offers nothing else: glibc reads
    # at most three nameservers, and spending slots on IPv6 resolvers that a
    # VPN-less container may not reach costs resilience.
    ipv4 = [value for value in servers if ":" not in value]
    return ipv4 or servers


def _write_resolv_conf():
    """Write a working /etc/resolv.conf into the container.
    Order: the device's real DNS first (matches the current network *and* any VPN),
    then China-friendly resolvers, then public ones. 8.8.8.8 is last on purpose:
    it is blocked or poisoned on many networks, and a leading unresolvable
    nameserver makes every lookup wait for its timeout."""
    resolv_path = f"{ROOTFS}/etc/resolv.conf"
    # Check if resolv.conf is a symlink, remove it if so to write actual file
    if os.path.islink(resolv_path):
        os.remove(resolv_path)
    nameservers = _get_android_dns()
    for fallback in ["223.5.5.5", "119.29.29.29", "1.1.1.1", "8.8.8.8"]:
        if len(nameservers) >= 3:  # glibc MAXNS: only the first 3 are read
            break
        if fallback not in nameservers:
            nameservers.append(fallback)
    with open(resolv_path, "w") as f:
        for ns in nameservers[:3]:
            f.write(f"nameserver {ns}\n")
    print(f"\033[92m[OK] Container DNS configured: {', '.join(nameservers[:3])}\033[0m")


# ---------------------------------------------------------------------------
# Android app-data channel
# ---------------------------------------------------------------------------
# An `su` started from an app (Termius, an SSH server app, ...) inherits that
# app's mount namespace, where Android hides *other* apps' data behind a tmpfs
# mounted over /data/data (mode 751, only the app's own dirs visible). A plain
# bind of /data does not inherit submounts, so binding it elsewhere exposes the
# real tree again. The wrapper mounts it on the host at ANDROID_DATA_MNT, which
# the container sees at the same path because /mnt is bound into the rootfs.
ANDROID_DATA_MNT = "/mnt/ancli-data"


def _android_data_mounted():
    """True when ANDROID_DATA_MNT is a mount point right now."""
    try:
        with open("/proc/mounts", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                parts = line.split()
                if len(parts) >= 2 and parts[1] == ANDROID_DATA_MNT:
                    return True
    except OSError:
        pass
    return False


def ensure_android_data(verbose=True):
    """Expose the real /data at ANDROID_DATA_MNT (idempotent, best effort).

    Runs inside the container, but `mount` is not virtualised by proot: the bind
    lands in the caller's mount namespace, exactly like the manual
    `mount --bind /data /mnt/dtest` that proved the trick on device. Never
    raises — a non-root shell or a read-only /mnt just leaves the channel
    unavailable and the caller carries on."""
    if _android_data_mounted():
        if verbose:
            print(f"\033[92m[OK] App-data channel ready: {ANDROID_DATA_MNT}\033[0m")
        return True
    try:
        os.makedirs(ANDROID_DATA_MNT, exist_ok=True)
        # util-linux mount lives in /usr/bin; do not depend on the caller's PATH.
        for mount_bin in ("/usr/bin/mount", "/bin/mount", "mount"):
            rc = os.system(f"{mount_bin} --bind /data {ANDROID_DATA_MNT} >/dev/null 2>&1")
            if rc == 0 and _android_data_mounted():
                if verbose:
                    print(f"\033[92m[OK] App-data channel mounted: {ANDROID_DATA_MNT}\033[0m")
                return True
    except Exception:
        pass
    if verbose:
        print(f"\033[93m[!] Could not mount {ANDROID_DATA_MNT} (needs root); other apps' "
              f"/data/data stays hidden in this mount namespace.\033[0m")
    return False


def repair_env(registry):
    """Diagnose and fix container environment, resolv.conf, permissions, and wrappers."""
    print("\033[96m[*] Starting environment diagnostics and repair...\033[0m")
    if not isinstance(registry, dict):
        # A malformed/legacy registry must not crash the repair path.
        print("\033[93m[!] Registry payload is not an object; repairing without it.\033[0m")
        registry = {}

    # Guard: ROOTFS must be a real path before doing any recursive operations
    if not ROOTFS or not os.path.isabs(ROOTFS) or len(ROOTFS) < 10:
        print(f"\033[91m[X] Refusing to operate: ROOTFS path looks invalid: {ROOTFS}\033[0m")
        return

    # 0. Decode config values that older WebUI builds stored percent-encoded,
    #    then let the wrapper regeneration below rewrite the secrets files.
    try:
        migrate_encoded_env()
    except Exception as e:
        print(f"\033[93m[!] Could not migrate stored config values: {e}\033[0m")

    # 1. Fix resolv.conf DNS
    try:
        _write_resolv_conf()
    except Exception as e:
        print(f"\033[91m[X] Failed to repair DNS: {e}\033[0m")

    # 1.1 Fix/Create custom pure hosts file (used as isolated /etc/hosts inside proot)
    hosts_path = f"{ANCLI_DIR}/hosts"
    try:
        with open(hosts_path, "w") as f:
            f.write("127.0.0.1 localhost\n::1 localhost ip6-localhost ip6-loopback\n")
        os.chmod(hosts_path, 0o644)
        print("\033[92m[OK] Pure custom hosts template created.\033[0m")
    except Exception as e:
        print(f"\033[91m[X] Failed to create hosts template: {e}\033[0m")

    # 2. Fix auth config directory permissions (key fix for agy re-launch failures)
    _ensure_agy_cli_settings(verbose=True)
    print("\033[96m[*] Repairing auth credential directory permissions...\033[0m")
    _fix_config_permissions()
    print("\033[92m[OK] Auth config folder permissions and ownership restored.\033[0m")

    # 2.1 One shared global skills directory for every agent CLI
    print("\033[96m[*] Setting up the shared skills directory...\033[0m")
    setup_skill_dirs()

    # 2.2 Keep one concise, generated memory file beside the configured default
    # working directory.  Existing user guidance is intentionally preserved.
    print("\033[96m[*] Setting up the default Agent memory file...\033[0m")
    setup_runtime_context(refresh=True)

    # 2.3 AGY's remote command runner can invoke `bash -c` on Android before
    # entering the Ubuntu guest. Install the narrow host compatibility entrypoint
    # without restoring the removed native backend or any broad command shim.
    _deploy_agy_host_bash_compat()

    # 2.4 Android app-data channel: the real /data without the app namespace's
    #     /data/data mask (no-op when it is already mounted or we lack root).
    print("\033[96m[*] Checking the Android app-data channel...\033[0m")
    try:
        ensure_android_data()
    except Exception as e:
        print(f"\033[93m[!] App-data channel check failed: {e}\033[0m")

    # 3. Repair proot and ancli-core.py executable permissions
    try:
        proot_path = f"{ANCLI_DIR}/bin/proot"
        if os.path.exists(proot_path):
            os.chmod(proot_path, 0o755)
        # Fix binary installation directories. Avoid `chmod -R` here: it would
        # strip setuid bits (e.g. /bin/su, /usr/bin/sudo) inside the rootfs.
        # Instead fix the directories themselves plus each installed tool binary.
        for bin_dir in GUEST_BIN_DIRS:
            full_bin = f"{ROOTFS}{bin_dir}"
            if os.path.isdir(full_bin):
                os.chmod(full_bin, 0o755)
        installed = load_installed()
        for app_id, info in installed.items():
            exec_name = info.get('executable', app_id)
            repaired = False
            for bin_dir in GUEST_BIN_DIRS:
                candidate = f"{ROOTFS}{bin_dir}/{exec_name}"
                if not os.path.lexists(candidate):
                    continue
                target = _resolve_guest_path(candidate) if os.path.islink(candidate) else candidate
                if target and os.path.isfile(target):
                    os.chmod(target, 0o755)
                    repaired = True
            if not repaired:
                print(f"\033[93m[!] Guest executable '{exec_name}' for {app_id} is missing or broken in container PATH dirs.\033[0m")
        print("\033[92m[OK] Key binary executable permissions restored (0755).\033[0m")
    except Exception as e:
        print(f"\033[91m[X] Failed to restore binary permissions: {e}\033[0m")

    # 3.1 Deploy xdg-open browser redirect wrapper and guest ancli entrypoint inside container
    _deploy_xdg_open()
    print("\033[92m[OK] Browser redirect wrapper deployed (/usr/local/bin/xdg-open).\033[0m")
    _deploy_guest_ancli()

    # 3.2 Re-apply the dsh WebUI cookie & OAuth popup patches (npm overwrites them on every update)
    patch_dsh_web_cookie()
    patch_dsh_web_oauth_popup()

    # 3.3 自动修复历史版本常见环境隐患：
    # a. Git dubious ownership：在 /etc/gitconfig 中全局注入 safe.directory = *
    try:
        gitconfig_path = f"{ROOTFS}/etc/gitconfig"
        existing_gitconfig = ""
        if os.path.exists(gitconfig_path):
            with open(gitconfig_path, "r", encoding="utf-8", errors="ignore") as f:
                existing_gitconfig = f.read()
        if "safe.directory" not in existing_gitconfig:
            with open(gitconfig_path, "a", encoding="utf-8") as f:
                if existing_gitconfig and not existing_gitconfig.endswith("\n"):
                    f.write("\n")
                f.write("[safe]\n\tdirectory = *\n")
            print("\033[92m[OK] Git dubious ownership 修复：已配置 safe.directory = *\033[0m")
    except Exception as e:
        print(f"\033[93m[!] 配置 Git safe.directory 失败: {e}\033[0m")

    # b. 解锁 Python PEP 668 并配置 PyPI 镜像
    try:
        for ext_m in glob.glob(f"{ROOTFS}/usr/lib/python3*/EXTERNALLY-MANAGED"):
            if os.path.lexists(ext_m):
                os.remove(ext_m)
        mirror = (load_container_config().get("mirror") or "tuna").strip().lower()
        pip_urls = {
            "tuna": "https://pypi.tuna.tsinghua.edu.cn/simple",
            "ustc": "https://pypi.mirrors.ustc.edu.cn/simple",
            "official": "https://pypi.org/simple",
        }
        pip_url = pip_urls.get(mirror, pip_urls["tuna"])
        pip_conf = f"{ROOTFS}/etc/pip.conf"
        os.makedirs(os.path.dirname(pip_conf), exist_ok=True)
        known_bare_confs = {
            f"[global]\nindex-url = {u}"
            for u in (*pip_urls.values(), "https://mirrors.ustc.edu.cn/pypi/simple")
        }
        should_write_pip = not os.path.exists(pip_conf)
        if not should_write_pip:
            try:
                with open(pip_conf, "r", encoding="utf-8", errors="ignore") as f:
                    existing_pip = f.read()
                stripped_pip = existing_pip.strip()
                if (
                    not stripped_pip
                    or "# AnCLI managed" in existing_pip
                    or stripped_pip in known_bare_confs
                ):
                    should_write_pip = True
            except OSError:
                should_write_pip = False
        if should_write_pip:
            with open(pip_conf, "w", encoding="utf-8", newline="\n") as f:
                f.write(f"# AnCLI managed\n[global]\nindex-url = {pip_url}\n")
        print("\033[92m[OK] Python pip 运行限制解除 (PEP 668 已解锁，镜像已就绪)。\033[0m")
    except Exception as e:
        print(f"\033[93m[!] 修复 Python pip 环境失败: {e}\033[0m")

    # c. 确保 npm 全局模块目录完整
    try:
        for npm_d in [
            f"{ROOTFS}/usr/local/bin",
            f"{ROOTFS}/usr/local/sbin",
            f"{ROOTFS}/usr/local/lib/node_modules",
            f"{ROOTFS}/usr/local/share",
            f"{ROOTFS}/root/.npm/_logs",
        ]:
            os.makedirs(npm_d, exist_ok=True)
            os.chmod(npm_d, 0o755)
        print("\033[92m[OK] npm 全局安装基础路径已验证并补全。\033[0m")
    except Exception as e:
        print(f"\033[93m[!] 验证 npm 全局路径失败: {e}\033[0m")

    # d. 确保共享内存 /dev/shm 权限
    try:
        shm_d = f"{ANCLI_DIR}/shm"
        os.makedirs(shm_d, exist_ok=True)
        os.chmod(shm_d, 0o1777)
    except Exception:
        pass

    # e. 清理历史旧版本遗留的有害宽泛宿主机 shim（如 git/curl）
    try:
        for inst_b in (KSU_BIN, AP_BIN):
            if os.path.isdir(inst_b):
                for s_name in ("git", "curl"):
                    s_file = os.path.join(inst_b, s_name)
                    if os.path.isfile(s_file):
                        try:
                            with open(s_file, "r", encoding="utf-8", errors="ignore") as sf:
                                if "AnCLI proot shim" in sf.read(256):
                                    os.remove(s_file)
                                    print(f"\033[92m[OK] 已清理历史遗留宿主机 shim: {s_file}\033[0m")
                        except Exception:
                            pass
        mod_sys_b = f"{MOD_DIR}/system/bin"
        if os.path.isdir(mod_sys_b):
            for s_name in ("git", "bash", "curl"):
                m_shim = os.path.join(mod_sys_b, s_name)
                if os.path.isfile(m_shim):
                    try:
                        with open(m_shim, "r", encoding="utf-8", errors="ignore") as sf:
                            if "AnCLI proot shim" in sf.read(256):
                                os.remove(m_shim)
                    except Exception:
                        pass
    except Exception as e:
        print(f"\033[93m[!] 清理历史 shim 警告: {e}\033[0m")

    # f. 同步更新宿主机主命令 ancli 包装器
    try:
        ancli_src = f"{MOD_DIR}/system/bin/ancli"
        if os.path.isfile(ancli_src):
            tmp_ancli = f"{ANCLI_DIR}/bin/.ancli.tmp"
            staged_ancli = ancli_src
            try:
                os.makedirs(os.path.dirname(tmp_ancli), exist_ok=True)
                with open(ancli_src, "rb") as sf, open(tmp_ancli, "wb") as tf:
                    tf.write(sf.read())
                os.chmod(tmp_ancli, 0o755)
                staged_ancli = tmp_ancli
            except OSError:
                staged_ancli = ancli_src
            try:
                ancli_bin_dst = os.path.join(ANCLI_DIR, "bin", "ancli")
                if os.path.isdir(os.path.dirname(ancli_bin_dst)):
                    try:
                        if os.path.lexists(ancli_bin_dst):
                            os.remove(ancli_bin_dst)
                        shutil.copy2(ancli_src, ancli_bin_dst)
                        os.chmod(ancli_bin_dst, 0o755)
                    except OSError:
                        os.system(
                            f"rm -f {shlex.quote(ancli_bin_dst)} >/dev/null 2>&1 && "
                            f"cp -f {shlex.quote(staged_ancli)} {shlex.quote(ancli_bin_dst)} "
                            f">/dev/null 2>&1 && chmod 755 {shlex.quote(ancli_bin_dst)} >/dev/null 2>&1"
                        )
                for inst_b in (KSU_BIN, AP_BIN):
                    if not os.path.isdir(inst_b):
                        continue
                    dst = os.path.join(inst_b, "ancli")
                    try:
                        if os.path.lexists(dst):
                            os.remove(dst)
                        shutil.copy2(ancli_src, dst)
                        os.chmod(dst, 0o755)
                    except OSError:
                        os.system(
                            f"cp -f {shlex.quote(staged_ancli)} {shlex.quote(dst)} "
                            f">/dev/null 2>&1 && chmod 755 {shlex.quote(dst)} >/dev/null 2>&1"
                        )
            finally:
                if staged_ancli == tmp_ancli and os.path.exists(tmp_ancli):
                    try:
                        os.remove(tmp_ancli)
                    except OSError:
                        pass
    except Exception:
        pass

    # 4. Repair missing application wrappers
    installed = load_installed()
    if installed:
        print(f"\033[96m[*] Verifying wrappers for installed apps: {', '.join(installed.keys())}...\033[0m")
        if not registry:
            try:
                registry = load_registry()
            except Exception:
                pass

        for app_id, info in installed.items():
            exec_name = info.get('executable', app_id)
            app_reg = registry['apps'].get(app_id) if registry and 'apps' in registry else None
            runtime_env = app_reg.get('runtime_env', []) if app_reg else []
            proxy_mode = app_reg.get('proxy_mode', 'system') if app_reg else 'system'
            no_daemon = app_reg.get('no_daemon') if isinstance(app_reg, dict) else None
            stored_env = info.get('env', {})
            generate_proot_wrapper(exec_name, stored_env if stored_env else None, runtime_env,
                                   proxy_mode, no_daemon=no_daemon)
        print("\033[92m[OK] Wrappers updated to latest engine.\033[0m")
    else:
        print("\033[90m[i] No installed apps to repair.\033[0m")

    if "dsh" in installed and not (_ensure_node_runtime() and _ensure_dsh_pnpm()):
        return False
    print("\033[92m[OK] Repair complete! If problems persist, try: ancli config <app_id>\033[0m")

def _patch_dsh_browser_exchange(content):
    """Commit a same-origin document after dsh has validated the launch token."""
    exchange = re.compile(
        r'res\.writeHead\(303, \{\s*'
        r'"accept-ch": BROWSER_DEVICE_HINTS,\s*'
        r'"cache-control": "no-store",\s*'
        r'"location": "\./",\s*'
        r'"referrer-policy": "no-referrer",\s*'
        r'"set-cookie": superseded\.length === 0 \? minted : \[minted, \.\.\.superseded\],?\s*'
        r'\}\);\s*res\.end\(\);'
    )
    return exchange.sub(
        lambda _: """const ancliBrowserLaunch = req.method === "GET" &&
                header(req.headers, "host") === "127.0.0.1:3080" &&
                header(req.headers, "sec-fetch-mode") === "navigate";
            res.writeHead(ancliBrowserLaunch ? 200 : 303, {
                "accept-ch": BROWSER_DEVICE_HINTS,
                "cache-control": "no-store",
                "referrer-policy": "no-referrer",
                "set-cookie": superseded.length === 0 ? minted : [minted, ...superseded],
                ...(ancliBrowserLaunch ? {
                    "content-type": "text/html; charset=utf-8",
                    "content-security-policy": "default-src 'none'; base-uri 'none'; frame-ancestors 'none'"
                } : { "location": "./" })
            });
            res.end(ancliBrowserLaunch ? '<!doctype html><meta charset="utf-8"><meta http-equiv="refresh" content="0;url=./"><title>DeepSeek Harness</title><a href="./">Open DeepSeek Harness</a>' : undefined);""",
        content,
        count=1,
    )


def patch_dsh_web_cookie(verbose=True):
    """Let `dsh web`'s auth cookie survive an Android app-initiated navigation.

    Chrome carries cross-site request metadata through HTTP redirects triggered
    by an Android Intent. Older dsh builds need a Lax cookie for that navigation.
    Newer builds also check the request source, so commit a same-origin launch
    document after the token exchange and let it navigate to the app.

    npm overwrites this file on every dsh install/update, so call this from repair
    and after installing/updating dsh. Idempotent. Returns the patched paths."""
    patched = []
    package_root = f"{ROOTFS}/usr/local/lib/node_modules/@deepseek-ai"
    files = []
    for package in ("dsh-client-connection", "dsh-host-authentication-token"):
        candidates = [
            f"{package_root}/dsh/node_modules/@deepseek-ai/{package}/lib",
            f"{package_root}/{package}/lib",
        ]
        matches = [path for directory in candidates for path in sorted(glob.glob(f"{directory}/*.js"))]
        files.extend(matches or glob.glob(f"{package_root}/**/{package}/lib/*.js", recursive=True))

    for path in files:
        try:
            with open(path, "r", encoding="utf-8", errors="surrogateescape") as f:
                content = f.read()
            updated = content.replace("SameSite=Strict", "SameSite=Lax")
            if os.path.basename(os.path.dirname(os.path.dirname(path))) == "dsh-host-authentication-token":
                updated = _patch_dsh_browser_exchange(updated)
            if updated == content:
                continue
            mode = os.stat(path).st_mode
            with open(path, "w", encoding="utf-8", errors="surrogateescape") as f:
                f.write(updated)
            os.chmod(path, mode)
            patched.append(path)
        except Exception as e:
            if verbose:
                print(f"\033[93m[!] Could not patch {path}: {e}\033[0m")
    if verbose:
        if patched:
            print(f"\033[92m[OK] dsh WebUI browser handoff patched for Android: {len(patched)} file(s)\033[0m")
        else:
            print("\033[96m[i] dsh WebUI cookie already patched (or dsh is not installed).\033[0m")
    return patched


def patch_dsh_web_oauth_popup(verbose=True):
    """Avoid Android Chrome `about:blank` stalls during `dsh web` OAuth login.

    Upstream opens a blank popup (`window.open('about:blank', '_blank')`), clears
    `popup.opener = null`, and navigates it asynchronously once `startSignIn`
    returns `authorizeUrl`. On Android Chrome, switching to the new tab puts the
    original page in the background and prevents it from navigating the detached
    `about:blank` tab. Skipping the blank tab and opening `authorizeUrl` directly
    (with same-tab `location.assign` fallback when async popups are blocked)
    prevents the blank-tab trap. Idempotent."""
    patched = []
    candidates = [
        f"{ROOTFS}/usr/local/lib/node_modules/@deepseek-ai/dsh/node_modules/"
        "@deepseek-ai/dsh-client-ui-settings-account/lib/client.js",
        f"{ROOTFS}/usr/local/lib/node_modules/@deepseek-ai/"
        "dsh-client-ui-settings-account/lib/client.js",
    ]
    files = [p for p in candidates if os.path.isfile(p)]
    if not files:
        files = glob.glob(
            f"{ROOTFS}/usr/local/lib/node_modules/@deepseek-ai/**/dsh-client-ui-settings-account/lib/client.js",
            recursive=True)

    old_begin = "begin(){this.dispose();this.popup=window.open(`about:blank`,`_blank`);if(this.popup)this.popup.opener=null}"
    new_begin = "begin(){this.dispose()}"
    old_nav = "if(this.popup&&!this.popup.closed)this.popup.location.replace(this.destination(attempt.authorizeUrl))"
    new_nav = (
        "const _u=this.destination(attempt.authorizeUrl);"
        "if(this.popup&&!this.popup.closed)this.popup.location.replace(_u);"
        "else{this.popup=window.open(_u,`_blank`,`noopener`);if(!this.popup)window.location.assign(_u)}"
    )

    for path in files:
        try:
            with open(path, "r", encoding="utf-8", errors="surrogateescape") as f:
                content = f.read()
            updated = content
            if old_begin in updated:
                updated = updated.replace(old_begin, new_begin)
            if old_nav in updated:
                updated = updated.replace(old_nav, new_nav)
            if updated == content:
                continue
            mode = os.stat(path).st_mode
            with open(path, "w", encoding="utf-8", errors="surrogateescape") as f:
                f.write(updated)
            os.chmod(path, mode)
            patched.append(path)
        except Exception as e:
            if verbose:
                print(f"\033[93m[!] Could not patch {path}: {e}\033[0m")
    if verbose:
        if patched:
            print(f"\033[92m[OK] dsh WebUI OAuth popup patched for Android: "
                  f"{len(patched)} file(s)\033[0m")
        else:
            print("\033[96m[i] dsh WebUI OAuth popup already patched (or dsh is not installed).\033[0m")
    return patched


def _should_patch_web_cookie(app, app_id=None):
    """Return True when the app uses `patch_dsh_web_cookie` (registry-driven with fallback)."""
    if isinstance(app, dict) and "patch_web_cookie" in app:
        return bool(app.get("patch_web_cookie"))
    exe = app.get("executable") if isinstance(app, dict) else None
    return exe == "dsh" or app_id == "dsh"


def _deploy_xdg_open():
    """Give the container a working `xdg-open`.

    Android's own binaries (`am`, `cmd`) cannot execute inside the glibc guest —
    `/system/bin/am` fails with "cmd: inaccessible or not found" — so a shim that
    calls `am` there *looks* successful (exit 0) while opening nothing, which is
    exactly what `dsh web` (via the npm `open` package) hit. The container-side
    shim therefore only queues the URL; the generated wrapper on the host drains
    that queue into `am start`, because all supported tools run inside the guest."""
    try:
        xdg_content = """#!/bin/sh
# AnCLI: hand the URL to the host wrapper, which opens it with `am start`.
# Android's binaries cannot run inside this glibc container, so calling `am`
# here would silently do nothing.
_queue="{ancli_dir}/.open_url"
for _arg in "$@"; do
    case "$_arg" in
        --version|-v) echo "xdg-open (AnCLI host bridge)"; exit 0 ;;
        -*) continue ;;
    esac
    case "$_arg" in
        http://*|https://*|mailto:*|tel:*)
            if printf '%s\\n' "$_arg" >> "$_queue" 2>/dev/null; then
                exit 0
            fi
            echo "[AnCLI] could not reach the host bridge; open this yourself: $_arg" >&2
            exit 1
            ;;
    esac
    echo "[AnCLI] cannot open '$_arg' here: Android only opens URLs; use am start on the host." >&2
    exit 1
done
exit 0
""".format(ancli_dir=ANCLI_DIR)
        for name in ("xdg-open", "sensible-browser"):
            target = f"{ROOTFS}/usr/local/bin/{name}"
            os.makedirs(os.path.dirname(target), exist_ok=True)
            if os.path.exists(target) or os.path.islink(target):
                try:
                    os.remove(target)
                except Exception:
                    pass
            with open(target, "w") as f:
                f.write(xdg_content)
            os.chmod(target, 0o755)

            # Symlinks in /usr/bin and /bin for hardcoded lookups.
            for link_dir in ["/usr/bin", "/bin"]:
                link_path = f"{ROOTFS}{link_dir}/{name}"
                try:
                    if os.path.exists(link_path) or os.path.islink(link_path):
                        os.remove(link_path)
                    os.symlink(f"/usr/local/bin/{name}", link_path)
                except Exception:
                    pass

    except Exception:
        pass


def _deploy_guest_ancli(verbose=True):
    """Deploy the container-internal `ancli` entrypoint.

    Allows AI Agents and interactive users inside the PRoot Ubuntu guest
    to invoke `ancli status`, `ancli doctor`, `ancli agent-init`, etc.
    directly without `command not found`.
    """
    guest_bin = f"{ROOTFS}/usr/local/bin/ancli"
    script = (
        "#!/bin/sh\n"
        "export ANCLI_IN_CONTAINER=1\n"
        'export PATH="/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin:/root/.local/bin:$PATH"\n'
        'exec python3 /data/local/tmp/ancli/bin/ancli-core.py "$@"\n'
    )
    try:
        os.makedirs(os.path.dirname(guest_bin), exist_ok=True)
        if os.path.lexists(guest_bin):
            try:
                os.remove(guest_bin)
            except OSError:
                pass
        with open(guest_bin, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(script)
        os.chmod(guest_bin, 0o755)

        for link_dir in ["/usr/bin", "/bin"]:
            link_path = f"{ROOTFS}{link_dir}/ancli"
            try:
                if os.path.lexists(link_path):
                    os.remove(link_path)
                os.symlink("/usr/local/bin/ancli", link_path)
            except Exception:
                pass

        # 确保容器内 /usr/local/bin/bash 存在（指向 /bin/bash），方便 Go/exec.LookPath 优先命中
        guest_bash = f"{ROOTFS}/usr/local/bin/bash"
        if not os.path.lexists(guest_bash):
            try:
                os.symlink("/bin/bash", guest_bash)
            except Exception:
                pass

        etc_env = f"{ROOTFS}/etc/environment"
        try:
            with open(etc_env, "w", encoding="utf-8", newline="\n") as fh:
                fh.write('PATH="/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin:/root/.local/bin:/data/adb/ksu/bin:/data/adb/ap/bin:/system/bin"\n')
        except Exception:
            pass

        if verbose:
            print("\033[92m[OK] Container ancli entrypoint deployed (/usr/local/bin/ancli).\033[0m")
        return True
    except Exception as e:
        if verbose:
            print(f"\033[93m[!] Could not deploy container ancli entrypoint: {e}\033[0m")
        return False

def _record_installed_version(installed, app_id, app, registry=None):
    """Store the version the *tool itself* reports (registry `version_cmd`).

    Recording the registry's declared version instead is what made the WebUI's
    update badges useless: the record then equals the registry value, so a
    comparison can never see a newer upstream release. Falls back to the
    declared version only when the probe is unavailable — never to the AnCLI
    framework version, which would beat every real tool version."""
    probed = _probe_installed_version(app, registry)
    record = installed[app_id]
    if probed:
        record['installed_version'] = probed
        record['version_verified'] = True
    else:
        record['installed_version'] = record.get('installed_version') or app.get('version') or 'unknown'
        record['version_verified'] = False
    return probed

def _install_proot_common(app_id, app, registry=None):
    """Shared post-install bookkeeping: write wrapper and save state.

    Re-installing an already installed app must NOT lose its configuration:
    the stored env (API keys / proxy / base URL) is carried over and re-injected
    into the regenerated wrapper + secrets file."""
    runtime_env = app.get('runtime_env', [])
    proxy_mode = app.get('proxy_mode', 'system')
    installed = load_installed()
    existing = installed.get(app_id) or {}
    carried_env = existing.get('env') or {}
    carried_env_names = existing.get('configured_env') or list(carried_env.keys())
    if carried_env:
        print(f"\033[92m[i] Keeping the existing configuration: {', '.join(carried_env.keys())}\033[0m")
    generate_proot_wrapper(app['executable'], carried_env if carried_env else {}, runtime_env,
                           proxy_mode, no_daemon=app.get('no_daemon'))
    _deploy_xdg_open()
    _deploy_guest_ancli(verbose=False)
    record = {
        "name": app['name'],
        "executable": app['executable'],
        "install_mode": "proot",
        "installed_version": existing.get('installed_version', 'unknown'),
        "installed_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "configured_env": carried_env_names,
    }
    installed[app_id] = record
    probed = _record_installed_version(installed, app_id, app)
    suffix = f" v{probed}" if probed else ""
    # Self-check: an installer whose command "succeeded" but left no runnable
    # binary (wrong runtime, missing file, half-extracted tarball) must not be
    # reported as a success.
    if not probed and not _binary_exists(app['executable']):
        print(f"\033[91m[X] {app['name']} does not seem to be installed: no executable "
              f"'{app['executable']}' was found in the container.\033[0m")
        return False
    final_entry = dict(installed[app_id])
    _mutate_installed(lambda db: db.__setitem__(app_id, final_entry))
    # Fix permissions immediately so the tool is usable without a reboot.
    if app_id == "agy" or app.get("executable") == "agy":
        _ensure_agy_cli_settings(verbose=False)
    _fix_config_permissions()
    setup_skill_dirs(verbose=False)
    # Refresh the summary only after recording a successful installation.
    setup_runtime_context(verbose=False, refresh=True)
    if _should_patch_web_cookie(app, app_id):
        patch_dsh_web_cookie(verbose=False)
        patch_dsh_web_oauth_popup(verbose=False)
    try:
        official, source, err = _latest_version(app, registry)
        cache = _load_update_cache()
        latest = dict(cache.get('latest') or {})
        latest[app_id] = {"version": official, "source": source, "error": err}
        _save_update_cache({"ts": cache.get('ts', 0), "latest": latest})
    except Exception:
        pass
    print(f"\033[92m[OK] Successfully installed {app['name']}{suffix}! Type '{app['executable']}' to run.\033[0m")
    print(f"\033[93m[i] Configure API keys anytime with: ancli config {app_id}\033[0m")
    return True

def _supports_app_arch(app, verbose=True):
    """Reject architecture-specific installers before they change the guest."""
    supported = app.get('supported_arches')
    if supported is None:
        return True
    arch = _detect_arch()
    if isinstance(supported, list) and arch in supported:
        return True
    choices = ', '.join(str(item) for item in supported) if isinstance(supported, list) else 'none'
    if verbose:
        print(f"\033[91m[X] {app.get('name', 'App')} does not support container architecture "
              f"'{arch}' in this AnCLI release (supported: {choices}). No changes made.\033[0m")
    return False


def _arch_command_app(app, action, verbose=True):
    """Select an explicit installer for the guest architecture; never fall back on a missing mapping."""
    field = action + '_cmd'
    variants = app.get(field + '_by_arch')
    if variants is None:
        return app
    arch = _detect_arch()
    cmd = variants.get(arch) if isinstance(variants, dict) else None
    # The canonical command is explicitly bound to its original architecture.
    if cmd is None and arch == app.get('default_command_arch'):
        cmd = app.get(field)
    if not isinstance(cmd, str) or not cmd.strip():
        if verbose:
            print(f"\033[91m[X] {app.get('name', 'App')} has no {action} command for architecture '{arch}'. No changes made.\033[0m")
        return None
    return {**app, field: cmd}


def install_app(app_id, registry):
    """根据应用目录定义在 PRoot 容器内安装指定 CLI 工具并生成双注入包装器。"""
    if app_id not in registry['apps']:
        print(f"\033[91m[X] App {app_id} not found in registry.\033[0m")
        return False
    app = registry['apps'][app_id]

    if not _supports_app_arch(app):
        return False
    app = _arch_command_app(app, 'install')
    if app is None:
        return False

    print(f"\033[92m[*] Installing {app['name']}...\033[0m")
    print(f"\033[96m[i] Backend: proot\033[0m")
    notice = app.get('sandbox_notice') if 'sandbox_notice' in app else app.get('post_install_note')
    if notice is None and app.get('executable') == 'codex':
        notice = (
            "Android PRoot cannot provide Codex's default bubblewrap mount sandbox. "
            "After installation, start Codex, run /permissions, select Full Access, "
            "then retry shell commands. Full Access disables Codex's command sandbox; "
            "use only in a trusted workspace."
        )
    if isinstance(notice, str) and notice.strip():
        print(f"\033[93m[!] {notice.strip()}\033[0m")
    return _install_proot(app_id, app, registry)

def _build_pipe_script_cmd(script_path, installer_env=None, installer_args=""):
    """Build the shell command that runs a downloaded installer script.

    `env KEY=VAL bash script ...` instead of a nested `bash -c '...'` wrapper:
    every token is individually shlex.quote()'d so values with spaces or quotes
    survive intact without shell-quote nesting bugs. Shared with the tests so
    they exercise the production builder instead of a copy of it."""
    cmd = f"bash {shlex.quote(script_path)}"
    if installer_env:
        env_prefix = " ".join(
            f"{shlex.quote(k)}={shlex.quote(v)}" for k, v in installer_env.items()
        )
        cmd = f"env {env_prefix} {cmd}"
    if installer_args:
        # shlex.split honors quoting inside installer_args (e.g. --dir "/a b")
        cmd += " " + " ".join(shlex.quote(a) for a in shlex.split(installer_args))
    return cmd


def _install_pipe_script(app_id, app, registry=None):
    """Install a tool by downloading its installer script via Python urllib, then executing it.
    This is registry-driven and bypasses the ADB shell pipe/escape issues that corrupt
    'curl | bash' style commands when run through adb ('|', '--', etc. get mangled)."""
    installer_url  = app.get('installer_url', '')
    installer_args = app.get('installer_args', '')
    installer_env  = app.get('installer_script_env', {})

    if not installer_url:
        print(f"\033[91m[X] No 'installer_url' in registry entry for {app_id}.\033[0m")
        return False

    script_path = f"/tmp/install_{app_id}.sh"
    try:
        print(f"\033[96m[*] Downloading {app['name']} installer via Python (bypasses pipe escaping)...\033[0m")

        # TLS: verify certs first; fall back to unverified only on cert errors
        # (the container CA store may be incomplete). Proxy selection is per-request
        # inside _urlopen_verified without mutating global opener state.
        content = _urlopen_verified(installer_url, {'User-Agent': 'Mozilla/5.0'}, timeout=30)
        os.makedirs("/tmp", exist_ok=True)
        with open(script_path, "wb") as f:
            f.write(content)

        cmd = _build_pipe_script_cmd(script_path, installer_env, installer_args)

        if run_cmd(cmd):
            return _install_proot_common(app_id, app, registry)
        print(f"\033[91m[X] Installer script failed for {app_id}.\033[0m")
        return False

    except Exception as e:
        print(f"\033[91m[X] Python downloader failed: {e}\033[0m")
        print("\033[93m[!] Falling back to registry install_cmd...\033[0m")
        if run_cmd(app.get('install_cmd', f"echo 'No install_cmd for {app_id}'" )):
            return _install_proot_common(app_id, app, registry)
        print(f"\033[91m[X] Installation failed.\033[0m")
        return False
    finally:
        # Do not leave downloaded installers behind in the container.
        try:
            if os.path.exists(script_path):
                os.remove(script_path)
        except Exception:
            pass


def _resolve_manifest_url_for_app(app):
    """Pick the architecture-specific manifest JSON URL for *app*."""
    arch = _detect_arch()
    by_arch = app.get("manifest_url_by_arch")
    if isinstance(by_arch, dict) and by_arch.get(arch):
        return str(by_arch[arch]).strip()
    if app.get("manifest_url"):
        return str(app["manifest_url"]).strip()
    latest = app.get("latest")
    if isinstance(latest, dict):
        l_by_arch = latest.get("url_by_arch")
        if isinstance(l_by_arch, dict) and l_by_arch.get(arch):
            return str(l_by_arch[arch]).strip()
        if latest.get("url"):
            return str(latest["url"]).strip()
    return ""


def _extract_tar_gz_member(archive_path, member_name, dest_bin):
    """Safely extract *member_name* from tar.gz archive and atomically install to *dest_bin*."""
    dest_dir = os.path.dirname(dest_bin)
    os.makedirs(dest_dir, exist_ok=True)
    tmp_bin = os.path.join(dest_dir, f".{os.path.basename(dest_bin)}.tmp.{os.getpid()}")
    with tarfile.open(archive_path, "r:gz") as tf:
        target_member = None
        for member in tf.getmembers():
            if not member.isfile():
                continue
            norm = member.name.lstrip("./")
            parts = [p for p in norm.replace("\\", "/").split("/") if p]
            if member.name.startswith("/") or ".." in parts:
                continue
            if norm == member_name or os.path.basename(norm) == member_name:
                target_member = member
                break
        if target_member is None:
            raise FileNotFoundError(f"archive member '{member_name}' not found")
        src_fh = tf.extractfile(target_member)
        if src_fh is None:
            raise OSError(f"cannot read archive member '{member_name}'")
        try:
            with open(tmp_bin, "wb") as out_fh:
                shutil.copyfileobj(src_fh, out_fh)
        finally:
            src_fh.close()
    os.chmod(tmp_bin, 0o755)
    try:
        os.replace(tmp_bin, dest_bin)
    except OSError:
        _remove_file_quiet(dest_bin)
        os.replace(tmp_bin, dest_bin)


def _install_manifest_archive(app_id, app, registry=None, is_update=False):
    """Install or update a release tarball via Python stdlib HTTP/1.1, Range resume, and SHA-512 verification."""
    name = app.get("name", app_id)
    manifest_url = _resolve_manifest_url_for_app(app)
    if not manifest_url:
        print(f"\033[91m[X] No release manifest URL configured for {app_id} (arch={_detect_arch()}).\033[0m", flush=True)
        return False

    _mode, _purl, proxy_desc = _resolve_http_proxy(manifest_url)
    print(f"\033[96m[*] Resolving {name} release manifest...\033[0m", flush=True)
    print(f"\033[96m[i] Manifest URL: {manifest_url} | Proxy mode: {proxy_desc}\033[0m", flush=True)

    manifest = None
    manifest_err = None
    for attempt in range(1, 4):
        try:
            raw = _urlopen_verified(manifest_url, {"User-Agent": "AnCLI"}, timeout=20)
            manifest = json.loads(raw.decode("utf-8", errors="replace"))
            if not isinstance(manifest, dict):
                raise ValueError("manifest JSON must be an object")
            break
        except Exception as exc:
            manifest_err = str(exc) or type(exc).__name__
            print(f"\033[93m[!] Manifest attempt {attempt}/3 failed: {manifest_err}\033[0m", flush=True)
            if attempt < 3:
                time.sleep(attempt)

    if manifest is None:
        print(f"\033[91m[X] Failed to fetch release manifest ({manifest_url}): {manifest_err}\033[0m", flush=True)
        return False

    pkg_url = str(manifest.get("url") or "").strip()
    pkg_ver = str(manifest.get("version") or "unknown").strip()
    pkg_sha512 = str(manifest.get("sha512") or "").strip()
    raw_size = manifest.get("size")
    try:
        expected_size = int(raw_size) if raw_size is not None and int(raw_size) > 0 else None
    except (TypeError, ValueError):
        expected_size = None

    if not pkg_url.startswith("https://"):
        print(f"\033[91m[X] Invalid or non-HTTPS package URL in manifest: {pkg_url!r}\033[0m", flush=True)
        return False
    if pkg_sha512 and not re.fullmatch(r"[0-9a-fA-F]{128}", pkg_sha512):
        print(f"\033[91m[X] Invalid SHA-512 checksum format in manifest.\033[0m", flush=True)
        return False

    print(f"\033[96m[i] Resolved {name} v{pkg_ver} for {_detect_arch()}\033[0m", flush=True)
    staging_dir = os.path.join(ROOTFS, "root", ".cache", "ancli", "downloads", app_id)
    raw_name = os.path.basename(urllib.parse.unquote(urllib.parse.urlparse(pkg_url).path))
    safe_name = raw_name if re.fullmatch(r"[A-Za-z0-9._-]+", raw_name or "") else f"{app_id}.tar.gz"
    archive_path = os.path.join(staging_dir, safe_name)
    member_name = str(app.get("archive_member") or app.get("executable") or app_id).strip()

    ok, err = _download_file_resumable(
        pkg_url,
        archive_path,
        expected_size=expected_size,
        expected_sha512=pkg_sha512 or None,
        validate_tar_gz=True,
        required_tar_member=member_name,
    )
    if not ok:
        return False

    install_target = str(app.get("install_target") or f"/usr/local/bin/{app.get('executable', app_id)}").strip()
    target_parts = [p for p in install_target.replace("\\", "/").split("/") if p]
    if not install_target.startswith("/") or ".." in target_parts:
        print(f"\033[91m[X] Unsafe install_target path: {install_target!r}\033[0m", flush=True)
        return False

    dest_bin = os.path.join(ROOTFS, *target_parts)
    try:
        _extract_tar_gz_member(archive_path, member_name, dest_bin)
        _remove_file_quiet(archive_path)
        print(f"\033[92m[OK] Installed {member_name} -> {install_target} ({os.path.getsize(dest_bin)} bytes, mode 0755)\033[0m", flush=True)
    except Exception as exc:
        print(f"\033[91m[X] Failed extracting archive '{archive_path}': {exc}\033[0m", flush=True)
        return False

    post_cmd = str(app.get("post_install_cmd") or "").strip()
    if post_cmd and not is_update:
        try:
            if not run_cmd(post_cmd):
                print(f"\033[93m[i] Optional post-install hook '{post_cmd}' returned non-zero; binary ready at {install_target}.\033[0m", flush=True)
        except OSError as exc:
            print(f"\033[93m[i] Optional post-install hook skipped ({exc}); binary ready at {install_target}.\033[0m", flush=True)

    if is_update:
        return True
    return _install_proot_common(app_id, app, registry)


def _ensure_apt_sandbox():
    """Ensure APT sandbox user is configured as root in PRoot environment so GPG signature verification works."""
    sandbox_conf = "/etc/apt/apt.conf.d/01sandbox"
    try:
        conf_dir = os.path.dirname(sandbox_conf)
        if os.path.isdir(conf_dir) and not os.path.isfile(sandbox_conf):
            with open(sandbox_conf, "w", encoding="utf-8") as f:
                f.write('APT::Sandbox::User "root";\n')
    except Exception:
        pass


def _ensure_policy_rc_d():
    """Ensure /usr/sbin/policy-rc.d prevents dpkg/apt maintainer scripts from invoking services under PRoot."""
    targets = [f"{ROOTFS}/usr/sbin/policy-rc.d"]
    if os.path.isdir("/etc/apt/apt.conf.d"):
        targets.append("/usr/sbin/policy-rc.d")
    for policy_rc in targets:
        try:
            sbin_dir = os.path.dirname(policy_rc)
            if os.path.isdir(sbin_dir) and not os.path.isfile(policy_rc):
                with open(policy_rc, "w", encoding="utf-8", newline="\n") as f:
                    f.write("#!/bin/sh\nexit 101\n")
                os.chmod(policy_rc, 0o755)
        except Exception:
            pass


def _ensure_node_runtime():
    node_setup = f"{ANCLI_DIR}/node-setup.sh"
    if not os.path.isfile(node_setup):
        print("[X] Node.js 修复脚本缺失，请先升级 AnCLI 模块。")
        return False
    print("[i] 正在检查 Node.js 与 npm，缺失或版本过低时将自动安装。")
    if not run_cmd("sh " + node_setup):
        print("[X] Node.js / npm 初始化失败，请检查网络后重试。")
        return False
    return True


def _ensure_dsh_pnpm():
    """DSH invokes pnpm by name for both Web and CLI plugin operations."""
    def ready():
        ok, version = _capture_cmd("pnpm --version", ("pnpm ",), timeout=15,
                                   allow_operators=False)
        return ok and bool(re.fullmatch(r"\d+\.\d+\.\d+[^\s]*", version.strip()))

    with _state_lock(os.path.join(ANCLI_DIR, ".dsh-pnpm")):
        if ready():
            return True
        print("[i] 正在为 dsh 插件管理器安装 pnpm...")
        if run_cmd("npm install -g --ignore-scripts --no-audit --no-fund pnpm@11.29.1") and ready():
            print("[OK] dsh 插件管理器的 pnpm 已就绪。")
            return True
        print("[X] pnpm 不可用，请检查 npm 网络或命令路径，再运行 ancli repair。")
        return False


def _install_proot(app_id, app, registry=None):
    """Install a tool inside the Ubuntu PRoot container.
    Dispatches to the appropriate installer based on the registry 'install_method' field:
      'pipe_script' — downloads an installer script via Python urllib (bypasses ADB escaping)
      'cmd'         — runs install_cmd directly inside the container (default)
    Returns True only when the tool was actually installed."""
    # Ensure 'curl' and 'ca-certificates' exist in container before executing any install commands.
    if not shutil.which("curl"):
        print("\033[96m[i] Container is missing 'curl'. Auto-installing dependencies via apt...\033[0m")
        _ensure_apt_sandbox()
        _ensure_policy_rc_d()
        apt_cmd = "apt-get update -qy && env DEBIAN_FRONTEND=noninteractive apt-get install -qy --no-install-recommends curl ca-certificates"
        if not run_cmd(apt_cmd):
            print("\033[91m[X] Failed to install 'curl' inside container. Installation might fail.\033[0m")
        else:
            print("\033[92m[OK] 'curl' and certificates installed successfully.\033[0m")

    # Old minimal containers may have no npm or an outdated Node. Repair the
    # runtime before invoking npm-based agent installers.
    requires_node = app.get('requires_node')
    if requires_node is None:
        requires_node = app_id in ("codex-cli", "dsh")
    if requires_node:
        if not _ensure_node_runtime():
            return False
        if app_id == "dsh" and not _ensure_dsh_pnpm():
            return False

    # Dispatch based on install_method defined in registry
    install_method = app.get('install_method', 'cmd')
    if install_method == 'manifest_archive':
        return _install_manifest_archive(app_id, app, registry, is_update=False)
    if install_method == 'pipe_script':
        return _install_pipe_script(app_id, app, registry)

    # Generic direct command install path
    if run_cmd(app['install_cmd']):
        return _install_proot_common(app_id, app, registry)
    print(f"\033[91m[X] Installation failed.\033[0m")
    return False


def uninstall_app(app_id, registry):
    """卸载指定工具，清理双注入包装器、密钥文件、上下文记录及更新缓存。"""
    installed = load_installed()
    if app_id not in installed:
        print(f"\033[93m[!] App {app_id} is not installed.\033[0m")
        return False
    app = registry['apps'].get(app_id, {})
    cmd = app.get('uninstall_cmd', f"echo 'No uninstall cmd for {app_id}'")
    print(f"\033[93m[*] Uninstalling {app.get('name', app_id)}...\033[0m")

    ok = run_cmd(cmd)

    remove_wrapper(app.get('executable', app_id))
    dl_cache_dir = os.path.join(ROOTFS, "root", ".cache", "ancli", "downloads", app_id)
    if os.path.isdir(dl_cache_dir):
        shutil.rmtree(dl_cache_dir, ignore_errors=True)
    _mutate_installed(lambda db: db.pop(app_id, None))
    setup_runtime_context(verbose=False, refresh=True)
    # Forget the removed app's upstream version so it is not shown as installed.
    cache = _load_update_cache()
    if app_id in (cache.get('latest') or {}):
        cache['latest'].pop(app_id, None)
        _save_update_cache(cache)
    if not ok:
        print("\033[93m[!] The tool's own uninstall command failed, but its wrappers and "
              "install record were removed.\033[0m")
        return False
    print(f"\033[92m[OK] Successfully uninstalled.\033[0m")
    return True


def _reset_remove_path(path):
    """Remove one reset-owned path without following directory symlinks."""
    try:
        if os.path.islink(path) or os.path.isfile(path):
            os.remove(path)
            return True
        if os.path.isdir(path):
            shutil.rmtree(path)
            return True
    except OSError as e:
        print(f"\033[93m[!] Could not remove {path}: {e}\033[0m")
    return False


def _reset_registry_executables():
    """Collect known app executables without a network fetch."""
    names = set()
    try:
        for info in load_installed().values():
            if isinstance(info, dict) and info.get("executable"):
                names.add(str(info["executable"]))
    except Exception:
        pass
    for path in _registry_paths():
        try:
            with open(path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            for info in (data.get("apps") or {}).values():
                if isinstance(info, dict) and info.get("executable"):
                    names.add(str(info["executable"]))
            if names:
                break
        except (OSError, ValueError, TypeError):
            continue
    return {name for name in names if re.fullmatch(r"[A-Za-z0-9._-]+", name)}


def reset_environment(keep_log=None, verbose=True, reinstall=False):
    """Delete user-installed AnCLI state and recreate the module baseline.

    The immutable module payload and Ubuntu rootfs remain in place. Everything
    generated by app installation, credentials, user config, skills, runtime
    memory, update cache, and WebUI history is removed. ``keep_log`` is used by
    the WebUI so the reset operation can keep its own new output log while
    deleting all previous logs. When ``reinstall`` is true, the pre-reset app
    IDs are installed again from the bundled registry, with
    no old secrets or proxy configuration restored.
    """
    root_home = os.path.join(ROOTFS, "root")
    keep_paths = set()
    if keep_log:
        keep_log = os.path.realpath(str(keep_log))
        ancli_root = os.path.realpath(ANCLI_DIR) + os.sep
        if not keep_log.startswith(ancli_root):
            return {"status": "error", "reason": "keep log must be inside ANCLI_DIR"}
        keep_paths.update({keep_log, keep_log + ".exit", keep_log + ".meta"})

    before = list(load_installed().keys())
    executables = _reset_registry_executables()
    removed = 0

    # Remove every known wrapper and its per-tool secret first. Keep `ancli`
    # itself so the caller can finish the reset and immediately use the module.
    for executable in executables:
        remove_wrapper(executable)

    # Delete app binaries and package trees while preserving the Ubuntu base
    # system. A future install will bootstrap Node/pip payloads again.
    app_paths = [
        os.path.join(ROOTFS, "usr", "local", "lib", "node_modules"),
        os.path.join(ROOTFS, "usr", "local", "lib", "python3.12", "dist-packages"),
        os.path.join(ROOTFS, "usr", "local", "lib", "python3.11", "dist-packages"),
        os.path.join(ROOTFS, "root", ".npm"),
        os.path.join(ROOTFS, "root", ".cache"),
        os.path.join(ROOTFS, "root", ".local"),
        os.path.join(ROOTFS, "root", ".config"),
        os.path.join(ROOTFS, "root", ".claude"),
        os.path.join(ROOTFS, "root", ".dsh"),
        os.path.join(ROOTFS, "root", ".gemini"),
        os.path.join(ROOTFS, "root", ".grok"),
        os.path.join(ROOTFS, "root", ".mimocode"),
    ]
    for pattern in ("python*/dist-packages", "python*/site-packages"):
        app_paths.extend(glob.glob(os.path.join(ROOTFS, "usr", "local", "lib", pattern)))
    for path in app_paths:
        if os.path.lexists(path) and _reset_remove_path(path):
            removed += 1

    # Remove all files placed in /usr/local/bin by app installers, then restore
    # AnCLI's browser hand-off shims below. The directory itself is retained.
    local_bin = os.path.join(ROOTFS, "usr", "local", "bin")
    if os.path.isdir(local_bin):
        for name in os.listdir(local_bin):
            path = os.path.join(local_bin, name)
            if _reset_remove_path(path):
                removed += 1
    os.makedirs(local_bin, exist_ok=True)

    # Remove user files under the guest HOME while retaining Ubuntu's standard
    # shell startup files. Project files under /sdcard are host data and are
    # intentionally outside this reset boundary.
    if os.path.isdir(root_home):
        preserved = {".bashrc", ".profile", ".bash_logout"}
        for name in os.listdir(root_home):
            if name in preserved:
                continue
            path = os.path.join(root_home, name)
            if _reset_remove_path(path):
                removed += 1
    else:
        os.makedirs(root_home, exist_ok=True)

    # Clear AnCLI's mutable state but keep core, proot, registry copies, hosts,
    # runtime-context template, and rootfs itself.
    mutable_files = (
        INSTALLED_FILE, UPDATE_CACHE, DNS_CACHE,
        os.path.join(ROOTFS, "root", ".ancli-registry.json"),
        f"{ANCLI_DIR}/.proxy_cache", f"{ANCLI_DIR}/.proxy_cache_last",
        f"{ANCLI_DIR}/.open_url", f"{ANCLI_DIR}/agent-memory/AGENTS.md",
    )
    with _state_lock(OPERATIONS_LOG):
        if os.path.lexists(OPERATIONS_LOG) and _reset_remove_path(OPERATIONS_LOG):
            removed += 1
    for path in mutable_files:
        if os.path.lexists(path) and _reset_remove_path(path):
            removed += 1
    if os.path.lexists(SECRETS_DIR):
        if _reset_remove_path(SECRETS_DIR):
            removed += 1
    # Remove generated wrappers left by an old registry while keeping the core
    # runtime files that make the next install possible.
    bin_dir = os.path.join(ANCLI_DIR, "bin")
    preserved_bin = {"proot", "loader", "loader-m32", "ancli-core.py", "ancli_env.sh", "registry.json"}
    if os.path.isdir(bin_dir):
        for name in os.listdir(bin_dir):
            if name in preserved_bin:
                continue
            if _reset_remove_path(os.path.join(bin_dir, name)):
                removed += 1
    agent_memory_dir = os.path.join(ANCLI_DIR, "agent-memory")
    if os.path.lexists(agent_memory_dir) and _reset_remove_path(agent_memory_dir):
        removed += 1
    for path in glob.glob(f"{ANCLI_DIR}/.webui_*.log*"):
        if os.path.realpath(path) in keep_paths:
            continue
        if _reset_remove_path(path):
            removed += 1

    os.makedirs(SECRETS_DIR, exist_ok=True)
    try:
        os.chmod(SECRETS_DIR, 0o700)
    except OSError:
        pass
    _deploy_xdg_open()
    _deploy_guest_ancli(verbose=False)
    setup_runtime_context(verbose=False, refresh=True)
    setup_skill_dirs(verbose=False)
    _fix_config_permissions()
    try:
        with open(f"{ANCLI_DIR}/hosts", "w", encoding="utf-8") as fh:
            fh.write("127.0.0.1 localhost\n::1 localhost ip6-localhost ip6-loopback\n")
        os.chmod(f"{ANCLI_DIR}/hosts", 0o644)
    except OSError:
        pass

    result = {
        "status": "ok",
        "installed_apps_removed": before,
        "removed_paths": removed,
        "runtime_context": os.path.join(ROOTFS, "root", ".agents", RUNTIME_CONTEXT_NAME),
        "logs_cleared": True,
        "reinstall_requested": bool(reinstall),
        "reinstalled_apps": [],
        "reinstall_failures": [],
        "container_preserved": True,
        "container": container_status_payload(),
    }
    if reinstall and before:
        try:
            registry = load_registry()
            for app_id in before:
                if install_app(app_id, registry):
                    result["reinstalled_apps"].append(app_id)
                else:
                    result["reinstall_failures"].append(app_id)
        except SystemExit as e:
            result["reinstall_failures"] = list(before)
            result["reinstall_error"] = f"registry unavailable (exit {e.code})"
        except Exception as e:
            result["reinstall_failures"] = list(before)
            result["reinstall_error"] = str(e)
        if result["reinstall_failures"]:
            result["status"] = "ok_with_reinstall_errors"
    if verbose:
        print(f"\033[92m[OK] Reset complete: removed {len(before)} installed app record(s) "
              f"and {removed} generated path(s).\033[0m")
        print(f"\033[92m[OK] Fresh Agent memory restored: {result['runtime_context']}\033[0m")
        if reinstall:
            print(f"\033[96m[i] Reinstall requested: {len(result['reinstalled_apps'])} succeeded, "
                  f"{len(result['reinstall_failures'])} failed. Old secrets and proxy settings were not restored.\033[0m")
        if not reinstall:
            print("\033[96m[i] Ubuntu rootfs and the AnCLI module payload were kept; install tools again from the WebUI.\033[0m")
        elif result["reinstall_failures"]:
            print("\033[93m[!] Some apps were not reinstalled; inspect the task log and retry them from the WebUI.\033[0m")
    return result

def update_app(app_id, registry):
    """Update an installed app, regenerate the wrapper with cached env, and record
    the version the tool now reports. Returns True only on a successful update, so
    a failed download surfaces as a non-zero exit instead of a fake success."""
    installed = load_installed()
    if app_id not in installed:
        print(f"\033[93m[!] App {app_id} is not installed.\033[0m")
        return False
    app = registry['apps'].get(app_id, {})
    if not _supports_app_arch(app):
        return False
    app = _arch_command_app(app, 'update')
    if app is None:
        return False
    if app_id == "dsh" and not (_ensure_node_runtime() and _ensure_dsh_pnpm()):
        return False
    cmd = app.get('update_cmd', f"echo 'No update cmd for {app_id}'")
    name = app.get('name', app_id)
    print(f"\033[93m[*] Updating {name}...\033[0m")

    if app.get('update_method') == 'manifest_archive':
        if not _install_manifest_archive(app_id, app, registry, is_update=True):
            print(f"\033[91m[X] Update failed for {name} — manifest archive update did not succeed.\033[0m")
            print("\033[93m[!] The installed version is unchanged. Check your network/proxy, "
                  "then retry or inspect the log above.\033[0m")
            return False
    elif not run_cmd(cmd):
        print(f"\033[91m[X] Update failed for {name} — '{cmd}' did not succeed.\033[0m")
        print("\033[93m[!] The installed version is unchanged. Check your network/proxy, "
              "then retry or inspect the log above.\033[0m")
        return False

    runtime_env = app.get('runtime_env', [])
    proxy_mode = app.get('proxy_mode', 'system')
    generate_proot_wrapper(app.get('executable', app_id), None, runtime_env,
                           proxy_mode, no_daemon=app.get('no_daemon'))

    probed = _record_installed_version(installed, app_id, app, registry)
    installed[app_id]['installed_at'] = time.strftime("%Y-%m-%d %H:%M:%S")
    # Configuration may have changed while the package manager was running.
    _merge_installed_fields({app_id: {key: installed[app_id][key] for key in
                                     ("installed_version", "version_verified", "installed_at")}})
    setup_runtime_context(verbose=False, refresh=True)
    if app_id == "agy" or app.get("executable") == "agy":
        _ensure_agy_cli_settings(verbose=False)
    _fix_config_permissions()
    if _should_patch_web_cookie(app, app_id):
        # npm just replaced the packaged files: re-apply the Android cookie & OAuth popup patches.
        patch_dsh_web_cookie(verbose=False)
        patch_dsh_web_oauth_popup(verbose=False)

    # The update command always pulls the vendor's latest channel, so immediately
    # re-resolve the official version: the badge/status is correct without waiting
    # for the next full `ancli check`.
    official, source, err = _latest_version(app, registry)
    cache = _load_update_cache()
    latest = dict(cache.get('latest') or {})
    latest[app_id] = {"version": official, "source": source, "error": err}
    _save_update_cache({"ts": cache.get('ts', 0), "latest": latest})

    if probed:
        print(f"\033[92m[OK] Successfully updated {name} to v{probed}.\033[0m")
    else:
        print(f"\033[92m[OK] Successfully updated {name}.\033[0m")
        print(f"\033[93m[!] Could not read the new version ('{app.get('version_cmd', '')}'); "
              "run 'ancli check' to refresh the update status.\033[0m")
    if err:
        print(f"\033[93m[!] Official version lookup failed after the update ({err}); "
              "the update itself succeeded.\033[0m")
    elif official and (app.get('latest') or app.get('version')):
        if probed and _update_available(probed, official, True):
            print(f"\033[93m[!] {name} reports v{probed} but the official latest is v{official} "
                  f"[{source}] — the source may lag behind the vendor; retry later.\033[0m")
        else:
            print(f"\033[96m[i] {name} is on the official latest (v{official}, {source}).\033[0m")
    return True

def reconfigure_app(app_id, registry, set_env=None):
    """Reconfigure env vars and regenerate wrapper for an installed app.
    With set_env (dict from `config <id> --set K=V`), runs non-interactively
    (used by the WebUI); otherwise prompts interactively as before."""
    installed = load_installed()
    if app_id not in installed:
        print(f"\033[93m[!] App {app_id} is not installed.\033[0m")
        return
    app = registry['apps'].get(app_id, {})
    executable = app.get('executable') or installed[app_id].get('executable') or app_id
    all_vars = app.get('env_vars', []) + app.get('optional_env_vars', [])
    if not all_vars and not set_env:
        # No configurable vars: drop any stale secrets file from earlier
        # versions (e.g. mimo's OPENAI_API_KEY, which the tool ignores).
        for stale_name in dict.fromkeys((executable, app_id)):
            secrets_path = f"{SECRETS_DIR}/{stale_name}.env"
            if os.path.exists(secrets_path):
                try:
                    os.remove(secrets_path)
                    print(f"\033[93m[i] Removed stale secrets file for {app_id} (no env vars configured).\033[0m")
                except Exception:
                    pass
        if installed[app_id].get('configured_env') != [] or installed[app_id].get('env'):
            installed[app_id]['configured_env'] = []
            if 'env' in installed[app_id]:
                installed[app_id]['env'] = {}
            _merge_installed_fields({app_id: {"configured_env": [], "env": {}}})
        print(f"\033[93m[!] No configurable env vars for {app_id}.\033[0m")
        return
    print(f"\033[96m[*] Reconfiguring {app.get('name', app_id)}...\033[0m")

    exec_secrets_path = f"{SECRETS_DIR}/{executable}.env"
    legacy_secrets_path = f"{SECRETS_DIR}/{app_id}.env" if app_id != executable else None
    existing_secrets = _read_secrets_file(executable)
    if not os.path.exists(exec_secrets_path) and legacy_secrets_path and os.path.isfile(legacy_secrets_path):
        existing_secrets = _read_secrets_file(app_id)
    stored_mem_env = installed[app_id].get('env', {})
    env_dict = {}
    if set_env:
        # Non-interactive: keep existing values, overlay the --set pairs.
        env_dict.update(existing_secrets)
        if isinstance(stored_mem_env, dict):
            env_dict.update(stored_mem_env)
        for k, v in set_env.items():
            if v == "" or v is None:
                env_dict.pop(k, None)
            else:
                env_dict[k] = v
    else:
        for var in all_vars:
            prev_val = (
                (stored_mem_env.get(var, '') if isinstance(stored_mem_env, dict) else '')
                or existing_secrets.get(var, '')
            )
            hint = f" [{prev_val}]" if prev_val else ""
            val = input(f"\033[96mEnter {var}{hint} (leave blank to keep/skip): \033[0m").strip()

            if val:
                env_dict[var] = val
            elif prev_val:
                env_dict[var] = prev_val  # Keep existing value if skipped

    if not env_dict:
        for stale_name in dict.fromkeys((executable, app_id)):
            secrets_path = f"{SECRETS_DIR}/{stale_name}.env"
            if os.path.exists(secrets_path):
                try:
                    os.remove(secrets_path)
                except Exception:
                    pass
        installed[app_id]['configured_env'] = []
    else:
        installed[app_id]['configured_env'] = list(env_dict.keys())

    runtime_env = app.get('runtime_env', [])
    proxy_mode = app.get('proxy_mode', 'system')
    generate_proot_wrapper(executable, env_dict if env_dict else None, runtime_env,
                           proxy_mode, no_daemon=app.get('no_daemon'))

    if env_dict and legacy_secrets_path and os.path.exists(legacy_secrets_path):
        try:
            os.remove(legacy_secrets_path)
        except OSError:
            pass

    def _apply_cfg(db):
        entry = dict(db.get(app_id) or installed.get(app_id) or {})
        entry['env'] = env_dict
        if 'configured_env' in installed[app_id]:
            entry['configured_env'] = list(installed[app_id]['configured_env'])
        else:
            entry.pop('configured_env', None)
        db[app_id] = entry
    _mutate_installed(_apply_cfg)
    print(f"\033[92m[OK] Reconfigured and wrapper regenerated.\033[0m")

# ---------------------------------------------------------------------------
# WebUI JSON API (non-interactive, machine-readable output)
# ---------------------------------------------------------------------------

@contextlib.contextmanager
def _stdout_to_stderr():
    """Keep `--json` stdout parseable: progress/diagnostics go to stderr.

    Redirects at BOTH levels: the Python-level `sys.stdout` (our own prints and
    official version checks) and file descriptor 1 (anything a child process
    writes — `os.system`/`subprocess` helpers, which ignore `sys.stdout`)."""
    sys.stdout.flush()
    saved_fd = None
    try:
        saved_fd = os.dup(1)
        os.dup2(2, 1)
    except OSError:
        # fd 1 closed/duplicated away: fall back to the Python-level redirect
        # rather than failing the whole `--json` command.
        if saved_fd is not None:
            try:
                os.close(saved_fd)
            except OSError:
                pass
            saved_fd = None
    try:
        with contextlib.redirect_stdout(sys.stderr):
            yield
    finally:
        sys.stdout.flush()
        if saved_fd is not None:
            try:
                os.dup2(saved_fd, 1)
            finally:
                os.close(saved_fd)


def _binary_exists(exec_name):
    """Check whether a tool's binary exists inside the container."""
    return bool(_guest_binary_status(exec_name)["present"])


def _first_version(text):
    """Extract the first version-like token from arbitrary tool output:
    'v2.1.283' -> '2.1.283', 'grok 1.0.0 (3cd0d0cbce)' -> '1.0.0',
    '0.1.7-rc.2' -> '0.1.7-rc.2' (a prerelease suffix stays attached).
    Up to four numeric segments are kept. None if nothing parses."""
    m = re.search(r'(\d+(?:\.\d+){1,3})(?:-([0-9A-Za-z.\-]+))?', str(text or ''))
    if not m:
        return None
    return f"{m.group(1)}-{m.group(2)}" if m.group(2) else m.group(1)


def _ver_key(v):
    """Total-order sortable key for a version string, prerelease-aware.

    Semver-ish ordering matters here because some upstreams (DeepSeek Harness)
    ship only prereleases: '0.1.7-rc.2' < '0.1.7-rc.3' < '0.1.7'. Comparing bare
    numeric cores would call all three equal and freeze the update badge.
    Returns None when no version can be parsed (callers treat that as unknown)."""
    m = re.search(r'(\d+(?:\.\d+){0,3})(?:[-+]([0-9A-Za-z.\-]+))?', str(v or ''))
    if not m:
        return None
    core = [int(x) for x in m.group(1).split('.')]
    core = (core + [0, 0, 0, 0])[:4]
    prerelease = m.group(2)
    if not prerelease:
        return tuple(core) + (1, 0, 0, 0, 0)
    nums = [int(x) for x in re.findall(r'\d+', prerelease)][:4]
    nums = (nums + [0, 0, 0, 0])[:4]
    return tuple(core) + (0,) + tuple(nums)


def _update_available(local_ver, cloud_ver, local_trusted=True):
    """True when the upstream version is newer than the installed one.

    `local_trusted=False` marks install records written before version probing
    existed: they hold the AnCLI framework version (e.g. 1.2.2), which compares
    "newer" than a tool's real version and would silently hide every update.
    For those records any difference counts as a candidate — one `ancli check`
    (or `ancli update`) rewrites the record with the tool's real version."""
    cv = _ver_key(cloud_ver)
    if cv is None:
        return False
    lv = _ver_key(local_ver)
    if lv is None:
        return True
    if not local_trusted:
        return lv != cv
    return lv < cv


def _json_path(data, path):
    """Resolve a dotted path ('info.version') inside parsed JSON; None when missing."""
    cur = data
    for part in str(path or '').split('.'):
        if not part:
            continue
        if isinstance(cur, list):
            try:
                cur = cur[int(part)]
            except (ValueError, IndexError):
                return None
        elif isinstance(cur, dict):
            cur = cur.get(part)
        else:
            return None
        if cur is None:
            return None
    return cur


def _latest_version(app, registry):
    """Resolve a tool's *official* latest version from its upstream source.

    Registry `latest` spec (see AGENTS.md §6):
      {"source": "github", "repo": "owner/repo"}       -> releases/latest tag_name
      {"source": "pypi",   "package": "name"}          -> info.version
      {"source": "npm",    "package": "name"}          -> version of the latest dist-tag
      {"source": "json",   "url": URL, "path": "a.b"}  -> dotted path in a JSON document
      {"source": "text",   "urls": [URL, ...]}         -> first version token in a text body
      {"source": "static"}                             -> the registry's declared "version"
      {"source": "none"}                               -> detection unavailable by design

    Returns (version|None, source_label, error|None). Never raises: a network
    failure must not break `list`/`check` — it is reported per app instead."""
    spec = app.get('latest') if isinstance(app.get('latest'), dict) else {}
    src = spec.get('source')
    # Human/machine label used in logs, the update cache and the WebUI.
    label = src or 'unknown'
    if src == 'github':
        label = f"github:{spec.get('repo', '')}"
    elif src in ('pypi', 'npm'):
        label = f"{src}:{spec.get('package', '')}"
    elif src == 'json':
        label = 'manifest'
    elif src == 'text':
        label = 'channel'
    known_sources = ('github', 'pypi', 'npm', 'json', 'text', 'static', 'none', None)
    if src not in known_sources:
        return None, label, f"unknown latest.source {src!r}"
    try:
        if src == 'github':
            data = _http_json(f"https://api.github.com/repos/{spec.get('repo', '')}/releases/latest")
            return _first_version(data.get('tag_name')), label, None
        if src == 'pypi':
            data = _http_json(f"https://pypi.org/pypi/{spec.get('package', '')}/json")
            return _first_version(_json_path(data, 'info.version')), label, None
        if src == 'npm':
            pkg = str(spec.get('package', ''))
            # A scoped name is one path segment on the registry: @scope%2Fname
            data = _http_json(f"https://registry.npmjs.org/{pkg.replace('/', '%2F')}/latest")
            return _first_version(_json_path(data, 'version')), label, None
        if src == 'json':
            url = spec.get('url', '')
            url_by_arch = spec.get('url_by_arch')
            if isinstance(url_by_arch, dict):
                url = url_by_arch.get(_detect_arch()) or url
            data = _http_json(url)
            return _first_version(_json_path(data, spec.get('path', 'version'))), label, None
        if src == 'text':
            last_err = None
            for url in (spec.get('urls') or [spec.get('url')]):
                if not url:
                    continue
                try:
                    body = _http_text(url)
                except Exception as e:
                    last_err = e
                    continue
                # A channel pointer is a bare version; require it to be one, so an
                # HTML error page can never be parsed into a bogus "version".
                ver = _strict_channel_version(body)
                if ver:
                    return ver, label, None
                last_err = last_err or ValueError('no version token in channel response')
            return None, label, str(last_err) if last_err else 'no version in channel response'
    except Exception as e:
        return None, label, str(e)

    if src == 'none':
        return None, 'none', None
    # 'static' (or a legacy entry without a spec): the registry's declared version.
    # Never fall back to the AnCLI framework version — it would compare "newer"
    # than every real tool version and hide updates.
    declared = app.get('version')
    if declared:
        return declared, 'registry', None
    return None, label, "no declared version and no latest source"


def _strict_channel_version(body):
    """First line of a channel pointer that is *only* a version number."""
    for line in str(body or '').splitlines():
        line = line.strip()
        if not line:
            continue
        m = re.fullmatch(r'v?(\d+(?:\.\d+){1,3}(?:[-+][0-9A-Za-z.\-]+)?)', line)
        return m.group(1) if m else None
    return None


def _load_update_cache():
    """Results of the last `ancli check` (never fatal: {} when absent/corrupt)."""
    try:
        with open(UPDATE_CACHE, "r") as f:
            data = json.load(f)
        if isinstance(data, dict):
            if not isinstance(data.get('latest'), dict):
                # A hand-edited/older cache must not crash the CLI later.
                data['latest'] = {}
            data.setdefault('ts', 0)
            return data
    except Exception:
        pass
    return {"ts": 0, "latest": {}}


def _save_update_cache(cache):
    """Write the update cache atomically; failure is a warning, never an error."""
    tmp = f"{UPDATE_CACHE}.tmp"
    try:
        # Only clear a stale temp file: os.replace() swaps the cache in one step,
        # so a reader never observes a missing file (the old remove+rename pair
        # left such a window).
        if os.path.exists(tmp):
            os.remove(tmp)
        with open(tmp, "w") as f:
            json.dump(cache, f, ensure_ascii=False, indent=2)
        os.replace(tmp, UPDATE_CACHE)
        # Root-owned 0644, like installed.json: AnCLI runs under su, and the cache
        # only holds public version strings (no secrets).
        os.chmod(UPDATE_CACHE, 0o644)
        return True
    except Exception as e:
        print(f"\033[93m[!] Could not write update cache: {e}\033[0m")
        try:
            os.remove(tmp)
        except Exception:
            pass
        return False


def _merge_installed_fields(updates):
    """Persist {app_id: {field: value}} without clobbering concurrent writers.

    `ancli check` can run for a minute or more (probes + upstream queries) while
    the user installs/updates from the WebUI. Writing back a snapshot taken at the
    start would roll those records back, or delete an app installed in the
    meantime. So re-read the database right before writing and merge only the
    fields this run is authoritative for. Returns the number of fields changed."""
    if not updates:
        return 0
    with _state_lock(INSTALLED_FILE):
        current = load_installed()
        changed = 0
        for aid, fields in updates.items():
            record = current.get(aid)
            if not isinstance(record, dict):
                continue          # uninstalled meanwhile -> do not resurrect it
            for key, value in fields.items():
                if record.get(key) != value:
                    record[key] = value
                    changed += 1
        if changed:
            save_installed(current)
        return changed


def check_updates(registry=None, probe=True, app_ids=None):
    """Refresh both halves of update detection:

      1. the *installed* version of every installed tool (registry `version_cmd`),
      2. the tool's *official latest* version (registry `latest` source),

    and persist (2) in UPDATE_CACHE so `ancli list --json` / the WebUI stay fast
    and offline-safe. Returns the cache dict (with `failed`/`succeeded` counts)."""
    registry = registry if registry is not None else load_registry()
    installed = load_installed()
    # Repair config values that older WebUI builds stored percent-encoded. Merged
    # (not saved wholesale) together with the probes at the end of this run.
    try:
        migrated_env = migrate_encoded_env(installed, save=False)
    except Exception as e:
        print(f"\033[93m[!] Could not migrate stored config values: {e}\033[0m")
        migrated_env = {}

    cache = _load_update_cache()
    latest = dict(cache.get('latest') or {})
    pending = {aid: {'env': env} for aid, env in migrated_env.items()}
    failed = 0
    succeeded = 0
    probe_results = {}
    integrity_results = {}

    if not installed:
        print(f"\033[93m{_t('check_no_apps')}\033[0m")

    selected_ids = list(installed.keys()) if app_ids is None else list(dict.fromkeys(app_ids))
    if app_ids is not None:
        missing_ids = [aid for aid in selected_ids if aid not in installed]
        if missing_ids:
            print(f"\033[91m[X] Not installed: {', '.join(missing_ids)}\033[0m")
    for aid in selected_ids:
        if aid not in installed:
            continue
        app = (registry.get('apps') or {}).get(aid)
        if not app:
            print(f"\033[93m{_t('check_registry_missing', aid)}\033[0m")
            continue
        name = app.get('name', aid)

        if probe:
            probed = _probe_installed_version(app, registry)
            if app.get('version_cmd'):
                probe_results[aid] = bool(probed)
            integrity_results[aid] = bool(_binary_exists(app.get('executable', aid)))
            # npm can leave a command shim behind when an update is force-stopped.
            # Check package metadata and executable entry point too when declared
            # by registry `integrity_pkg_json`, so a surviving shim is not mistaken
            # for a complete installation.
            integrity_spec = app.get('integrity_pkg_json')
            if integrity_spec is None and aid == 'dsh':
                integrity_spec = '@deepseek-ai/dsh'
            if isinstance(integrity_spec, str) and integrity_spec.strip():
                spec_val = integrity_spec.strip()
                if spec_val.endswith('/package.json') or spec_val == 'package.json':
                    package_json = os.path.join(ROOTFS, spec_val.lstrip('/'))
                    package_dir = os.path.dirname(package_json)
                    expected_pkg_name = None
                else:
                    package_dir = f"{ROOTFS}/usr/local/lib/node_modules/{spec_val}"
                    package_json = os.path.join(package_dir, 'package.json')
                    expected_pkg_name = spec_val
                try:
                    with open(package_json, 'r', encoding='utf-8') as fh:
                        package_data = json.load(fh)
                    bins = package_data.get('bin') or {}
                    bin_targets = [bins] if isinstance(bins, str) else list(bins.values()) if isinstance(bins, dict) else []
                    name_ok = (package_data.get('name') == expected_pkg_name) if expected_pkg_name else bool(package_data.get('name'))
                    package_ok = bool(name_ok and bin_targets)
                    package_ok = package_ok and all(
                        isinstance(target, str) and os.path.isfile(os.path.join(package_dir, target))
                        for target in bin_targets
                    )
                    integrity_results[aid] = integrity_results[aid] and package_ok and bool(probed)
                except (OSError, ValueError, TypeError):
                    integrity_results[aid] = False
                if not integrity_results[aid]:
                    print(f"\033[91m[X] {name} installation integrity check failed: "
                          "package metadata, CLI entry point, executable, or version probe is missing.\033[0m")
            if probed:
                pending.setdefault(aid, {}).update(
                    {'installed_version': probed, 'version_verified': True})
                print(f"\033[92m{_t('check_installed', name, probed)}\033[0m")
            else:
                print(f"\033[93m{_t('check_version_fail', name, app.get('version_cmd', '') or 'version_cmd')}\033[0m")

        ver, src, err = _latest_version(app, registry)
        previous = latest.get(aid) if isinstance(latest.get(aid), dict) else {}
        if err:
            failed += 1
            # Keep the last known-good version: a transient outage must not wipe it
            # (the UI would fall back to the registry's declared value for 6 hours).
            latest[aid] = {
                "version": previous.get('version'),
                "source": previous.get('source') or src,
                "error": err,
            }
            print(f"\033[93m{_t('check_lookup_fail', name, err)}\033[0m")
            if previous.get('version'):
                print(f"\033[90m{_t('check_keep_version', previous['version'])}\033[0m")
        elif ver:
            succeeded += 1
            latest[aid] = {"version": ver, "source": src, "error": None}
            local = pending.get(aid, {}).get('installed_version') or installed[aid].get('installed_version', 'unknown')
            trusted = 'installed_version' in pending.get(aid, {}) or not app.get('version_cmd')
            mark = _t('check_update_available') if _update_available(local, ver, trusted) else _t('check_up_to_date')
            print(f"\033[96m{_t('check_official', name, ver, src, mark)}\033[0m")
        else:
            latest[aid] = {"version": None, "source": src, "error": None}
            print(f"\033[90m{_t('check_no_source', name)}\033[0m")
        if probe and app.get('version_cmd'):
            latest[aid]["version_probe_ok"] = probe_results.get(aid, False)
        if probe:
            latest[aid]["integrity_ok"] = integrity_results.get(aid, False)

    # Drop entries for tools that are gone (kept small and honest).
    latest = {aid: entry for aid, entry in latest.items() if aid in installed}

    _merge_installed_fields(pending)

    cache = {
        "ts": int(time.time()),
        "latest": latest,
        "succeeded": succeeded,
        "failed": failed,
        "probe_results": probe_results,
        "integrity_results": integrity_results,
    }
    if not _save_update_cache(cache):
        # The caller may still use the in-memory result.
        print("\033[93m[!] Update results are in effect for this run only "
              "(the cache could not be written; a SELinux-restricted shell can do that).\033[0m")
    return cache


def _app_record(aid, app, installed_flag, info, entry=None):
    """One WebUI/JSON record: registry metadata + install state + update verdict."""
    entry = entry if isinstance(entry, dict) else {}
    exec_name = info.get('executable', app.get('executable', aid))
    local_ver = info.get('installed_version', 'unknown')
    # Records written before version probing hold the AnCLI framework version and
    # must not be trusted blindly (that is what hid real updates).
    verified = bool(info.get('version_verified'))
    trusted = verified or not app.get('version_cmd')
    spec = app.get('latest') if isinstance(app.get('latest'), dict) else {}
    declared_source = spec.get('source') or 'registry'

    # Prefer the official version resolved by `ancli check`; otherwise fall back to
    # the registry's declared value and say so (source 'registry', not verified).
    checked = False
    if entry.get('version'):
        cloud_ver = entry['version']
        source = entry.get('source') or declared_source
        # A 'registry' source means the value came from the registry file itself
        # (static/declared fallback), not from a live upstream lookup.
        checked = source != 'registry'
    elif declared_source == 'none':
        cloud_ver = None
        source = 'none'
    else:
        cloud_ver = app.get('version', 'unknown')
        source = 'registry'

    update_avail = bool(
        installed_flag
        and source != 'none'
        and cloud_ver not in ('unknown', '', None)
        and _update_available(local_ver, cloud_ver, trusted)
    )
    selected_update = (_arch_command_app(app, 'update', verbose=False)
                       if _supports_app_arch(app, verbose=False) else None)
    return {
        "id": aid,
        "name": app.get('name', aid),
        "description": app.get('description', ''),
        "executable": exec_name,
        "installed": installed_flag,
        "active": _binary_exists(exec_name) if installed_flag else False,
        "installed_version": local_ver,
        "version_verified": verified,
        "version_probe_ok": entry.get('version_probe_ok'),
        "integrity_ok": entry.get('integrity_ok'),
        "cloud_version": cloud_ver,
        "cloud_source": source,
        "cloud_checked": checked,
        "cloud_error": entry.get('error'),
        "update_available": update_avail,
        "update_cmd": selected_update.get('update_cmd', '') if selected_update else '',
        # Only expose an explicitly declared, non-interactive launcher to the
        # WebUI.  Terminal agents need a real TTY and must remain terminal-only.
        "launch": app.get('launch') if isinstance(app.get('launch'), dict) else None,
        "required_env_vars": app.get('env_vars', []),
        "optional_env_vars": app.get('optional_env_vars', []),
        "configured_keys": info.get('configured_env') or list((info.get('env') or {}).keys()),
    }


def list_apps_json(catalog_revision=None):
    """Bundled catalog + install state + last known official versions as JSON.

    Offline-safe by design: it reads the module catalog and the
    `.update_cache.json` written by `ancli check`."""
    with _stdout_to_stderr():
        registry = _load_bundled_registry() or {}
        installed = load_installed()
        cache = _load_update_cache()
        latest = cache.get('latest') or {}
        apps = []
        for aid, app in (registry.get('apps') or {}).items():
            apps.append(_app_record(aid, app, aid in installed, installed.get(aid, {}), latest.get(aid)))
    catalog_fields = ("id", "name", "description", "update_cmd", "launch",
                      "required_env_vars", "optional_env_vars")
    catalog = [{key: app[key] for key in catalog_fields} for app in apps]
    revision = hashlib.sha256(
        json.dumps([VERSION, catalog], sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()
    catalog_unchanged = revision == catalog_revision
    if catalog_unchanged:
        static_fields = set(catalog_fields) - {"id"}
        apps = [{key: value for key, value in app.items() if key not in static_fields} for app in apps]
    print(json.dumps({
        "ancli_version": VERSION,
        "apps": apps,
        "catalog_revision": revision,
        "catalog_unchanged": catalog_unchanged,
        "last_check": cache.get('ts', 0),
        # Shorten the auto-check window after a failed run so a transient outage
        # (or GitHub rate limiting) is retried instead of frozen for 6 hours.
        "check_ttl": CHECK_TTL if not cache.get('failed') else CHECK_TTL_FAILED,
        "check_failed": cache.get('failed', 0),
    }, ensure_ascii=False))


def check_updates_json(app_ids=None):
    """`ancli check --json`: refresh official versions, optionally for selected installed apps."""
    with _stdout_to_stderr():
        registry = load_registry()
        cache = check_updates(registry, app_ids=app_ids)
        installed = load_installed()
        latest = cache.get('latest') or {}
        apps = []
        for aid, app in (registry.get('apps') or {}).items():
            if aid in installed and (app_ids is None or aid in app_ids):
                apps.append(_app_record(aid, app, True, installed[aid], latest.get(aid)))
    print(json.dumps({
        "ancli_version": VERSION,
        "checked_at": cache.get('ts', 0),
        "updates": sum(1 for a in apps if a['update_available']),
        "succeeded": cache.get('succeeded', 0),
        "failed": cache.get('failed', 0),
        "probe_results": cache.get('probe_results', {}),
        "integrity_results": cache.get('integrity_results', {}),
        "apps": apps,
    }, ensure_ascii=False))
    return cache


def _get_current_module_version():
    """读取当前模块版本名称与整型 versionCode。"""
    v_name = f"v{VERSION}" if not str(VERSION).startswith("v") else str(VERSION)
    v_code = VERSION_CODE
    for prop_path in (
        f"{MOD_DIR}/module.prop",
        "/data/adb/modules/ancli/module.prop",
        f"{ANCLI_DIR}/module.prop",
    ):
        if os.path.exists(prop_path):
            try:
                with open(prop_path, "r", encoding="utf-8", errors="ignore") as fh:
                    for line in fh:
                        line = line.strip()
                        if line.startswith("version="):
                            v_name = line.split("=", 1)[1].strip()
                        elif line.startswith("versionCode="):
                            try:
                                v_code = int(line.split("=", 1)[1].strip())
                            except ValueError:
                                pass
                break
            except OSError:
                pass
    return v_name, v_code


def check_module_update(channel=None):
    """检查 AnCLI 模块本身的更新。
    channel 可为 'stable' 或 'beta'，默认读取配置 update_channel。
    返回结构字典供 CLI 和 WebUI 统一消费。
    """
    cfg = load_config()
    if not channel:
        channel = cfg.get("update_channel", "stable")
    channel = (channel or "stable").strip().lower()
    if channel not in ("stable", "beta"):
        channel = "stable"

    cur_ver, cur_code = _get_current_module_version()
    result = {
        "status": "ok",
        "channel": channel,
        "current_version": cur_ver,
        "current_version_code": cur_code,
        "has_update": False,
        "latest_version": cur_ver,
        "latest_version_code": cur_code,
        "zip_url": "",
        "changelog": "",
        "published_at": "",
        "html_url": "",
    }

    try:
        if channel == "stable":
            update_data = None
            try:
                update_data = _http_json("https://raw.githubusercontent.com/AHLLX/AnCLI/main/update.json", timeout=12)
            except Exception:
                pass

            if update_data and isinstance(update_data, dict):
                remote_code = int(update_data.get("versionCode", 0))
                remote_ver = str(update_data.get("version", ""))
                result["latest_version"] = remote_ver
                result["latest_version_code"] = remote_code
                result["zip_url"] = update_data.get("zipUrl", "")
                result["html_url"] = f"https://github.com/AHLLX/AnCLI/releases/tag/{remote_ver}"
                changelog_url = update_data.get("changelog", "")
                if remote_code > cur_code:
                    result["has_update"] = True
                elif remote_code == cur_code and remote_ver and remote_ver != cur_ver:
                    result["has_update"] = True

                if result["has_update"] and changelog_url:
                    try:
                        result["changelog"] = _http_text(changelog_url, timeout=8)[:2000]
                    except Exception:
                        result["changelog"] = f"正式版本 {remote_ver}"
                else:
                    result["changelog"] = f"正式版本 {remote_ver}"
            else:
                rel = _http_json("https://api.github.com/repos/AHLLX/AnCLI/releases/latest", timeout=12)
                tag = rel.get("tag_name", "")
                result["latest_version"] = tag
                result["html_url"] = rel.get("html_url", "")
                result["published_at"] = rel.get("published_at", "")
                result["changelog"] = rel.get("body", "") or f"正式版本 {tag}"
                for asset in rel.get("assets", []):
                    name = asset.get("name", "")
                    if name.endswith(".zip"):
                        result["zip_url"] = asset.get("browser_download_url", "")
                        m = re.search(r"ancli-(\d+)-", name)
                        if m:
                            result["latest_version_code"] = int(m.group(1))
                        break
                if result["latest_version_code"] > cur_code:
                    result["has_update"] = True
                elif result["latest_version_code"] == cur_code and tag and tag != cur_ver:
                    result["has_update"] = True

        else:  # channel == "beta"
            releases = _http_json("https://api.github.com/repos/AHLLX/AnCLI/releases?per_page=5", timeout=12)
            if not isinstance(releases, list) or not releases:
                raise RuntimeError("未获取到 Releases 列表")
            latest_rel = releases[0]
            tag = latest_rel.get("tag_name", "")
            result["latest_version"] = tag
            result["html_url"] = latest_rel.get("html_url", "")
            result["published_at"] = latest_rel.get("published_at", "")
            result["changelog"] = latest_rel.get("body", "") or f"Beta 版本 {tag}"
            for asset in latest_rel.get("assets", []):
                name = asset.get("name", "")
                if name.endswith(".zip"):
                    result["zip_url"] = asset.get("browser_download_url", "")
                    m = re.search(r"ancli-(\d+)-", name)
                    if m:
                        result["latest_version_code"] = int(m.group(1))
                    break
            if result["latest_version_code"] > cur_code:
                result["has_update"] = True
            elif result["latest_version_code"] == cur_code and tag and tag != cur_ver:
                result["has_update"] = True
            else:
                result["has_update"] = False

    except Exception as exc:
        result["status"] = "error"
        result["error"] = str(exc)

    return result


# 2026-11-16：给 WebUI 提供可校验、可报告进度的模块更新下载，不再把 ZIP 交给浏览器处理。
def download_module_update(channel=None):
    """Download the selected module channel into the host-visible update directory.

    The WebUI runs this command in the guest; ``/sdcard/Download`` is the
    Android shared Download directory through the standard bind.  Progress lines are deliberately
    plain text so the WebUI can update a progress bar without parsing stdout as
    JSON.  The ZIP is validated before a ready marker is emitted.
    """
    result = check_module_update(channel)
    if result.get("status") != "ok":
        print(f"[X] 模块版本检查失败：{result.get('error', '未知错误')}")
        return None

    zip_url = str(result.get("zip_url") or "").strip()
    if not zip_url or not zip_url.startswith("https://github.com/AHLLX/AnCLI/releases/download/"):
        print("[X] 更新清单没有受信任的模块下载地址。")
        return None

    asset_name = os.path.basename(urllib.parse.unquote(urllib.parse.urlparse(zip_url).path))
    if not re.fullmatch(
        r"ancli-\d+-v?\d+\.\d+\.\d+(?:-[A-Za-z0-9][A-Za-z0-9.-]*)?\.zip",
        asset_name,
    ):
        print("[X] 模块下载文件名不符合 AnCLI 资产格式。")
        return None

    target = os.path.join(MODULE_UPDATE_DIR, asset_name)
    partial = None
    expected_version = str(result.get("latest_version") or "")
    expected_code = int(result.get("latest_version_code") or 0)
    received = 0
    last_report = 0.0

    try:
        os.makedirs(MODULE_UPDATE_DIR, exist_ok=True)
        # Use a private temporary filename in Download; never remove an existing
        # user file before the replacement has been fully downloaded and checked.
        fd, partial = tempfile.mkstemp(prefix="." + asset_name + ".", suffix=".part", dir=MODULE_UPDATE_DIR)
        os.close(fd)

        print(f"[i] 正在下载 {asset_name} …", flush=True)
        with _urlopen_response(zip_url, {"User-Agent": "AnCLI"}, timeout=30) as response:
            raw_total = response.headers.get("Content-Length") or "0"
            try:
                total = max(0, int(raw_total))
            except (TypeError, ValueError):
                total = 0
            with open(partial, "wb") as output:
                while True:
                    chunk = response.read(64 * 1024)
                    if not chunk:
                        break
                    output.write(chunk)
                    received += len(chunk)
                    now = time.monotonic()
                    if total and (now - last_report >= 0.2 or received >= total):
                        percent = min(100, int(received * 100 / total))
                        print(f"ANCLI_DOWNLOAD_PROGRESS {received} {total} {percent}", flush=True)
                        last_report = now
                output.flush()

        with zipfile.ZipFile(partial) as package:
            names = set(package.namelist())
            if "module.prop" not in names:
                raise ValueError("ZIP 根目录缺少 module.prop")
            prop = package.read("module.prop").decode("utf-8", errors="replace")
        found_version = re.search(r"^version=(.+)$", prop, re.M)
        found_code = re.search(r"^versionCode=(\d+)$", prop, re.M)
        actual_version = found_version.group(1).strip() if found_version else ""
        actual_code = int(found_code.group(1)) if found_code else 0
        if expected_version and actual_version != expected_version:
            raise ValueError(f"ZIP 版本不匹配：清单 {expected_version}，文件 {actual_version}")
        if expected_code and actual_code != expected_code:
            raise ValueError(f"ZIP versionCode 不匹配：清单 {expected_code}，文件 {actual_code}")

        if os.path.exists(target):
            # Keep an identical existing download; never overwrite a different
            # file the user has already placed in Download.
            with open(target, "rb") as previous, open(partial, "rb") as current:
                old_hash = hashlib.file_digest(previous, "sha256").digest()
                new_hash = hashlib.file_digest(current, "sha256").digest()
            if old_hash != new_hash:
                raise FileExistsError(f"下载目录已有同名不同内容的文件，请先重命名：{target}")
            os.remove(partial)
        else:
            os.replace(partial, target)
        partial = None

        if not total:
            print(f"ANCLI_DOWNLOAD_PROGRESS {received} {received} 100", flush=True)
        print(
            "ANCLI_MODULE_DOWNLOAD_READY "
            + json.dumps(
                {
                    "path": target,
                    "version": actual_version or expected_version,
                    "version_code": actual_code or expected_code,
                    "bytes": received,
                },
                ensure_ascii=False,
            ),
            flush=True,
        )
        print(f"[OK] 更新包已下载并校验：{target}", flush=True)
        return {
            "path": target,
            "version": actual_version or expected_version,
            "version_code": actual_code or expected_code,
            "bytes": received,
        }
    except Exception as exc:
        for stale in (partial,):
            try:
                if stale and os.path.exists(stale):
                    os.remove(stale)
            except OSError:
                pass
        print(f"[X] 更新包下载失败：{exc}")
        return None



def check_module_command(argv):
    """CLI handler for `ancli check-module`."""
    channel = None
    json_mode = "--json" in argv
    for arg in argv:
        if arg.startswith("--channel="):
            channel = arg.split("=", 1)[1]
    if json_mode:
        with _stdout_to_stderr():
            res = check_module_update(channel)
        print(json.dumps(res, ensure_ascii=False))
    else:
        res = check_module_update(channel)
        print(f"=== AnCLI 模块更新检查 [{res.get('channel', 'stable')}] ===")
        if res.get("status") == "error":
            print(f"\033[91m[X] 检查失败: {res.get('error')}\033[0m")
            return 1
        if res.get("has_update"):
            print(f"\033[92m[!] 发现新版本: {res.get('latest_version')} (Build {res.get('latest_version_code')})\033[0m")
            if res.get("zip_url"):
                print(f"下载链接: {res.get('zip_url')}")
            if res.get("changelog"):
                print(f"\n--- 更新说明 ---\n{res.get('changelog')[:500]}")
        else:
            print(f"\033[92m[OK] 当前已是最新版本 ({res.get('current_version')})\033[0m")
    return 0 if res.get("status") == "ok" else 1


def status_json():
    """Container/module status as pure JSON (used by the WebUI)."""
    with _stdout_to_stderr():
        cfg = load_config()
        _, version_code = _get_current_module_version()
        detected_proxy = _get_detected_proxy()
        host_arch = _detect_arch()
        payload = {
            "ancli_version": VERSION,
            "version_code": version_code,
            "execution_backend": "proot-ubuntu",
            "rootfs_ready": os.path.exists(f"{ROOTFS}/bin/bash") or os.path.exists("/bin/bash"),
            "proot_deployed": os.path.exists(f"{ANCLI_DIR}/bin/proot"),
            "host_arch": host_arch,
            "rootfs_arch": host_arch,
            "installed_count": len(load_installed()),
            "android_data": ensure_android_data(verbose=False),
            "host_bash_compat": any(
                os.path.isfile(f"{path}/bash") for path in (f"{MOD_DIR}/system/bin", KSU_BIN, AP_BIN)
            ),
            "proxy_mode": cfg.get("proxy_mode", "system"),
            "proxy_url": cfg.get("proxy_url", ""),
            "detected_proxy": detected_proxy,
            "proxy_connected": bool(detected_proxy),
            "agent_memory": cfg.get("agent_memory", "unconfigured"),
            "container": container_status_payload(),
        }
    print(json.dumps(payload, ensure_ascii=False))


def doctor_json():
    """Return a read-only path and runtime capability report for agents."""
    with _stdout_to_stderr():
        installed = load_installed()
        host_arch = _detect_arch()
        paths = {
            "rootfs": ROOTFS,
            "ancli_dir": ANCLI_DIR,
            "host_arch": host_arch,
            "rootfs_arch": host_arch,
            "default_cwd": _effective_default_cwd(),
            "runtime_context": os.path.join(ROOTFS, "root", ".agents", RUNTIME_CONTEXT_NAME),
            "shared_skills": SHARED_SKILL_DIR,
            "data_channel": ANDROID_DATA_MNT,
        }
        commands = {}
        for name in ("bash", "python3", "node", "npm", "git", "curl", "java"):
            commands[name] = bool(shutil.which(name))
        payload = {
            "ancli_version": VERSION,
            "execution_backend": "proot-ubuntu",
            "rootfs_ready": os.path.exists(f"{ROOTFS}/bin/bash") or os.path.exists("/bin/bash"),
            "proot_deployed": os.path.exists(f"{ANCLI_DIR}/bin/proot"),
            "host_arch": host_arch,
            "rootfs_arch": host_arch,
            "android_data": ensure_android_data(verbose=False),
            "host_compatibility": {
                "bash": {
                    "paths": [],
                    "installed": False,
                },
            },
            "paths": paths,
            "commands": commands,
            "installed_apps": sorted(installed.keys()),
            "installed_executables": {
                app_id: _guest_binary_status((info or {}).get("executable", app_id))
                for app_id, info in sorted(installed.items())
            },
            "configured_env_names": sorted({
                key
                for info in installed.values()
                for key in (info.get("configured_env") or list((info.get("env") or {}).keys()))
            }),
            "container": container_status_payload(),
        }
    print(json.dumps(payload, ensure_ascii=False))


def container_command(argv):
    """Inspect or update host-side container settings from inside the guest."""
    action = next((arg for arg in argv if not arg.startswith("-")), "status")
    payload = container_status_payload()
    if action in ("status", "list"):
        if "--json" in argv:
            print(json.dumps(payload, ensure_ascii=False))
        else:
            lines = [f"容器规格: {payload['config']['profile_name']} ({payload['config']['profile']})"]
            # 2026-11-19：0 表示没有可用估算，不在状态摘要中显示占用提示。
            try:
                estimated_size_mb = int(payload["config"].get("estimated_size_mb") or 0)
            except (TypeError, ValueError):
                estimated_size_mb = 0
            if estimated_size_mb > 0:
                lines.append(f"预计占用: {estimated_size_mb} MB")
            lines.extend((
                f"安装状态: {'已安装' if payload['config']['rootfs_ready'] else '待安装'}",
                f"网络模式: {payload['config']['network_mode']}",
            ))
            print("\n".join(lines))
        return
    if action == "set":
        values = parse_set_env(argv)
        profile = values.get("profile") or values.get("container_profile")
        network = values.get("network") or values.get("network_mode")
        mirror = values.get("mirror")
        proxy_url = values.get("proxy_url") if "proxy_url" in values else None
        for arg in argv:
            if arg.startswith("--profile="):
                profile = urllib.parse.unquote(arg.split("=", 1)[1])
            elif arg.startswith("--network="):
                network = urllib.parse.unquote(arg.split("=", 1)[1])
            elif arg.startswith("--mirror="):
                mirror = urllib.parse.unquote(arg.split("=", 1)[1])
            elif arg.startswith("--proxy-url="):
                proxy_url = urllib.parse.unquote(arg.split("=", 1)[1])
        ok, err = _update_container_config(
            profile=profile if profile is not None else payload["config"]["profile"],
            network=network if network is not None else payload["config"]["network_mode"],
            mirror=mirror,
            proxy_url=proxy_url,
        )
        if not ok:
            raise SystemExit(err)
        result = container_status_payload()
        print(json.dumps(result, ensure_ascii=False) if "--json" in argv else
              f"[OK] 已选择容器规格：{result['config']['profile_name']}，"
              f"网络：{result['config']['network_mode']}，"
              f"镜像：{result['config']['mirror']}")
        return
    if action in ("install", "apply"):
        # A host wrapper handles this before PRoot when the rootfs is absent.
        # Inside an already running guest, explain the boundary instead of
        # attempting a nested PRoot bootstrap.
        raise SystemExit("容器安装必须从 Android 宿主执行：ancli container install")
    raise SystemExit("用法：ancli container status|set|install")


def android_command(argv):
    """Bridge Android host probing and commands from within or outside the container.

    When running inside PRoot and the host bridge watcher is active, commands are dispatched
    to the host Android root shell to execute outside the PRoot mount namespace
    with parameter quoting, stdout, stderr, and exit code capture (batch execution, no interactive stdin).
    """
    candidates = (
        f"{ANCLI_DIR}/android-probe.sh",
        os.path.join(ANCLI_DIR, "bin", "android-probe.sh"),
        os.path.join(MOD_DIR, "android-probe.sh"),
        "/data/adb/modules/ancli/android-probe.sh",
    )
    probe_script = None
    for c in candidates:
        if os.path.exists(c):
            probe_script = c
            break

    sh_bin = "/system/bin/sh" if os.path.exists("/system/bin/sh") else "/bin/sh"
    if not probe_script or not os.path.exists(probe_script):
        sys.stderr.write("AnCLI: android probe script is missing\n")
        sys.exit(1)

    in_container = (
        os.environ.get("ANCLI_IN_CONTAINER") == "1"
        or bool(os.environ.get("PROOT_TMP_DIR"))
        or os.path.exists("/etc/debian_version")
        or os.path.exists("/etc/os-release")
    )
    bridge_dir = f"{ANCLI_DIR}/.bridge"
    bridge_active = os.path.exists(f"{bridge_dir}/active")

    if in_container:
        if not bridge_active:
            for _ in range(10):
                time.sleep(0.1)
                if os.path.exists(f"{bridge_dir}/active"):
                    bridge_active = True
                    break
        if not bridge_active:
            sys.stderr.write("[AnCLI] Android host bridge service is not running on host. Run 'ancli repair' on host or restart the module.\n")
            sys.exit(1)

        req_id = f"{os.getpid()}_{int(time.time() * 1000)}"
        req_file = f"{bridge_dir}/reqs/req_{req_id}.sh"
        out_file = f"{bridge_dir}/out_{req_id}"
        err_file = f"{bridge_dir}/err_{req_id}"
        exit_file = f"{bridge_dir}/exit_{req_id}"

        cmd_str = f"exec {shlex.quote(sh_bin)} {shlex.quote(probe_script)} " + " ".join(shlex.quote(a) for a in argv)
        try:
            os.makedirs(f"{bridge_dir}/reqs", exist_ok=True)
            with open(req_file + ".tmp", "w", encoding="utf-8") as f:
                f.write("#!/system/bin/sh\n")
                f.write(cmd_str + "\n")
            os.replace(req_file + ".tmp", req_file)

            deadline = time.time() + 60.0
            while time.time() < deadline:
                if os.path.exists(exit_file):
                    break
                time.sleep(0.05)

            if os.path.exists(exit_file):
                with open(exit_file, "r", encoding="utf-8", errors="ignore") as f:
                    code_str = f.read().strip()
                exit_code = int(code_str) if (code_str and (code_str.isdigit() or (code_str.startswith('-') and code_str[1:].isdigit()))) else 1
                if os.path.exists(out_file):
                    with open(out_file, "r", encoding="utf-8", errors="ignore") as f:
                        sys.stdout.write(f.read())
                        sys.stdout.flush()
                if os.path.exists(err_file):
                    with open(err_file, "r", encoding="utf-8", errors="ignore") as f:
                        sys.stderr.write(f.read())
                        sys.stderr.flush()
                for tmp_f in (out_file, err_file, exit_file, req_file):
                    try:
                        if os.path.exists(tmp_f):
                            os.remove(tmp_f)
                    except OSError:
                        pass
                sys.exit(exit_code)
            else:
                sys.stderr.write("[AnCLI] host bridge timeout waiting for response\n")
                sys.exit(124)
        except Exception as e:
            sys.stderr.write(f"[AnCLI] host bridge IPC error: {e}\n")
            sys.exit(1)

    cmd = [sh_bin, probe_script] + argv
    try:
        rc = subprocess.call(cmd)
        sys.exit(rc)
    except Exception as e:
        sys.stderr.write(f"AnCLI: android bridge execution error: {e}\n")
        sys.exit(1)


def parse_set_env(argv):
    """Parse `--set KEY=VALUE` pairs from argv into a dict.

    Values arrive percent-encoded from the WebUI (`encodeURIComponent`) because
    they are pasted into a shell command string; decode them here. `unquote` is
    idempotent for values without %XX, so hand-typed input still works."""
    result = {}
    i = 0
    while i < len(argv):
        if argv[i] == "--set" and i + 1 < len(argv):
            k, _, v = argv[i + 1].partition('=')
            if k:
                result[urllib.parse.unquote(k)] = urllib.parse.unquote(v)
            i += 2
        else:
            i += 1
    return result


def migrate_encoded_env(installed=None, save=True):
    """Repair env values stored by earlier builds as literal percent-encoding.

    The WebUI always sent `--set KEY=<encodeURIComponent(value)>`, but the core
    stored the value verbatim until now, so tools received
    'https%3A%2F%2Fapi.deepseek.com%2Fanthropic' instead of a URL. Decoding is
    idempotent for clean values. Affected secrets files are rewritten so the
    wrappers, which source them at runtime, pick the fixed value up immediately.

    Returns {app_id: fixed_env} for the apps that changed; with save=False the
    caller persists the result itself (see `_merge_installed_fields`)."""
    installed = installed if installed is not None else load_installed()
    fixed_envs = {}
    for aid, info in (installed or {}).items():
        if not isinstance(info, dict):
            continue
        env = info.get('env') or {}
        if not isinstance(env, dict):
            continue
        fixed = {k: urllib.parse.unquote(str(v)) for k, v in env.items()}
        if fixed != env:
            info['env'] = fixed
            fixed_envs[aid] = fixed
            try:
                _write_secrets_file(info.get('executable', aid), fixed)
            except Exception:
                pass
    if fixed_envs:
        if save:
            save_installed(installed)
        print(f"\033[92m[OK] Decoded previously mis-encoded config values for: "
              f"{', '.join(fixed_envs)}\033[0m")
    return fixed_envs


_ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
_SECRET_SET_FLAG_RE = re.compile(r"(--set(?:=|\s+)[A-Za-z0-9_.-]+=)(\"[^\"]*\"|'[^']*'|\S+)")
_SECRET_URL_AUTH_RE = re.compile(r"(https?://[^/\s:@]+:)([^/\s@]+)(@)")
_SECRET_QUERY_RE = re.compile(r"(?i)([?&](?:token|access_token|auth_token|api_key|secret|password)=)([^&\s]+)")
_SECRET_KV_RE = re.compile(
    r"(?i)(\b[A-Z0-9_]*(?:API_KEY|TOKEN|SECRET|PASSWORD)[A-Z0-9_]*=)"
    r"(\"[^\"]*\"|'[^']*'|\S+)"
)
_ERROR_LINE_RE = re.compile(
    r"(?i)(?:\[x\]|\[!\]|\berror\b|failed|exception|traceback|aborted|malloc\(\)|"
    r"corruption|double free|timed out|退出码:|exit code:|npm err!|npm error|"
    r"\bcurl:|permission denied|\beconn|\benotfound|\b(?:403|404|500|502|503)\b)"
)
_ACTIVE_OP_LOCK = threading.Lock()
_ACTIVE_OP_NOTES = None


def _scrub_secret_text(text):
    """Strip ANSI escapes and mask secrets before storing command/log summaries."""
    cleaned = _ANSI_ESCAPE_RE.sub("", str(text or "")).replace("\r", "")
    cleaned = _SECRET_SET_FLAG_RE.sub(r"\1<redacted>", cleaned)
    cleaned = _SECRET_URL_AUTH_RE.sub(r"\1<redacted>\3", cleaned)
    cleaned = _SECRET_QUERY_RE.sub(r"\1<redacted>", cleaned)
    cleaned = _SECRET_KV_RE.sub(r"\1<redacted>", cleaned)
    return cleaned


def _extract_error_lines(lines, limit=8):
    """Return deduplicated error/warning lines from raw stdout/stderr/log lines."""
    out = []
    for raw in lines or ():
        line = _scrub_secret_text(raw).strip()
        if not line or line.startswith("[i] Command still running"):
            continue
        if line.startswith("{") and line.endswith("}"):
            try:
                obj = json.loads(line)
            except ValueError:
                obj = None
            if isinstance(obj, dict):
                if obj.get("status") == "error" and obj.get("error"):
                    err_line = f"[X] {_scrub_secret_text(obj['error'])}"[:400]
                    if not out or out[-1] != err_line:
                        out.append(err_line)
                continue
        if _ERROR_LINE_RE.search(line):
            if not out or out[-1] != line:
                out.append(line[:400])
    return out[-limit:] if limit > 0 else out


def _read_tail_lines(path, max_bytes=32768, max_lines=100):
    """Read tail lines of a text log file safely without loading huge logs."""
    if not path or not os.path.isfile(path):
        return []
    try:
        with open(path, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            if size > max_bytes:
                fh.seek(-max_bytes, os.SEEK_END)
            else:
                fh.seek(0, os.SEEK_SET)
            data = fh.read()
        lines = [_scrub_secret_text(line).strip() for line in data.decode("utf-8", errors="replace").splitlines()]
        lines = [line for line in lines if line]
        return lines[-max_lines:] if max_lines > 0 else lines
    except OSError:
        return []


def _parse_json_from_lines(lines):
    """Extract the most recent JSON object emitted across lines, if any."""
    clean = [str(x or "").strip() for x in (lines or ()) if str(x or "").strip()]
    for line in reversed(clean):
        if line.startswith("{") and line.endswith("}"):
            try:
                obj = json.loads(line)
                if isinstance(obj, dict):
                    return obj
            except ValueError:
                pass
    for idx, line in enumerate(clean):
        if line.startswith("{"):
            buf = [line]
            for end in range(idx + 1, min(len(clean), idx + 150)):
                buf.append(clean[end])
                if clean[end].endswith("}"):
                    try:
                        obj = json.loads("\n".join(buf))
                        if isinstance(obj, dict):
                            return obj
                    except ValueError:
                        pass
    return None


def _task_log_path_for_id(task_id):
    """Resolve an active WebUI task log file for a validated ANCLI_TASK_ID."""
    tid = str(task_id or "").strip()
    if not re.fullmatch(r"\d{10,}_\d+", tid):
        return None
    for candidate in (
        f"{ANCLI_DIR}/.webui_{tid}.log",
        f"/data/local/tmp/.ancli-uninstall-{tid}.log",
    ):
        if os.path.isfile(candidate):
            return candidate
    return None


class _TeeStream:
    """Line-buffering tee stream that keeps original stdout/stderr and tty behavior."""

    def __init__(self, orig, sink, lock, max_lines=400):
        self._orig = orig
        self._sink = sink
        self._lock = lock
        self._max = max_lines
        self._buf = ""

    def write(self, data):
        written = self._orig.write(data)
        if data:
            with self._lock:
                self._buf += str(data)
                while "\n" in self._buf:
                    line, self._buf = self._buf.split("\n", 1)
                    cleaned = _scrub_secret_text(line).strip()
                    if cleaned:
                        self._sink.append(cleaned)
                        if len(self._sink) > self._max:
                            del self._sink[:-self._max]
        return written

    def flush(self):
        return self._orig.flush()

    def flush_partial(self):
        with self._lock:
            tail = _scrub_secret_text(self._buf).strip()
            self._buf = ""
            if tail:
                self._sink.append(tail)
                if len(self._sink) > self._max:
                    del self._sink[:-self._max]

    def isatty(self):
        return getattr(self._orig, "isatty", lambda: False)()

    def fileno(self):
        return self._orig.fileno()

    def __getattr__(self, name):
        return getattr(self._orig, name)


def _format_op_command(argv):
    args = [str(a) for a in (argv or ())]
    raw = "ancli" + (" " + " ".join(args) if args else "")
    return _scrub_secret_text(raw)


def _classify_op(action, argv=None, source=None):
    """Normalize `(action, source)` for persistent operation history."""
    act = str(action or "").strip().lower()
    args = [str(a) for a in (argv or ())]
    if source:
        return act or "unknown", str(source)
    if act == "check":
        for idx, arg in enumerate(args):
            if arg.startswith("--app="):
                return "app-check", arg.split("=", 1)[1]
            if arg == "--app" and idx + 1 < len(args):
                return "app-check", args[idx + 1]
        return "check", "module"
    if act in ("install", "update", "uninstall"):
        target = next((a for a in args[1:] if not a.startswith("-")), "")
        return act, (target or "module")
    if act == "config":
        target = args[1] if len(args) > 1 and not args[1].startswith("-") else ""
        return "config", (target or "module")
    if act in ("check-module", "download-module", "repair", "reset", "skills", "agent-init", "container"):
        return act, "module"
    return (act or "unknown"), "module"


def _read_operations():
    """Load persisted JSONL operation entries from `OPERATIONS_LOG`."""
    if not os.path.isfile(OPERATIONS_LOG):
        return []
    entries = []
    try:
        with open(OPERATIONS_LOG, "r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                text = line.strip()
                if not text:
                    continue
                try:
                    obj = json.loads(text)
                    if isinstance(obj, dict):
                        entries.append(obj)
                except ValueError:
                    continue
    except OSError:
        return []
    return entries


def _write_operations(entries):
    """Persist bounded operation history atomically into `OPERATIONS_LOG`."""
    trimmed = list(entries or ())[-OPERATIONS_LOG_MAX:]
    os.makedirs(ANCLI_DIR, exist_ok=True)
    tmp = f"{OPERATIONS_LOG}.tmp.{os.getpid()}"
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            for item in trimmed:
                fh.write(json.dumps(item, ensure_ascii=False) + "\n")
        os.replace(tmp, OPERATIONS_LOG)
        try:
            os.chmod(OPERATIONS_LOG, 0o644)
        except OSError:
            pass
        return True
    except OSError:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except OSError:
            pass
        return False


def _record_operation(entry):
    """Append or update one operation entry in `OPERATIONS_LOG` safely."""
    if not isinstance(entry, dict):
        return False
    with _state_lock(OPERATIONS_LOG):
        entries = _read_operations()
        entry_id = entry.get("id")
        if entry_id:
            entries = [item for item in entries if item.get("id") != entry_id]
        entries.append(entry)
        return _write_operations(entries)


def _summarize_operation(action, source, status, exit_code, stdout_lines, stderr_lines, task_lines):
    """Generate concise feedback summary + error list for one completed run."""
    combined = list(stdout_lines or ()) + list(stderr_lines or ()) + list(task_lines or ())
    errors = _extract_error_lines(combined, limit=8)
    payload = _parse_json_from_lines(stdout_lines) or _parse_json_from_lines(task_lines)
    summary = ""

    if isinstance(payload, dict):
        if action in ("check", "app-check") and isinstance(payload.get("apps"), list):
            apps = payload["apps"]
            failed_n = int(payload.get("failed") or 0)
            updates_n = int(payload.get("updates") or 0)
            for item in apps:
                if not isinstance(item, dict):
                    continue
                name = item.get("name") or item.get("id") or "?"
                if item.get("cloud_error"):
                    msg = f"[!] {name}: {item['cloud_error']}"
                    if msg not in errors:
                        errors.append(msg)
                elif item.get("integrity_ok") is False or item.get("active") is False:
                    msg = f"[!] {name}: 完整性或可执行文件异常"
                    if msg not in errors:
                        errors.append(msg)
            if len(apps) == 1 and isinstance(apps[0], dict):
                a0 = apps[0]
                nm = a0.get("name") or a0.get("id") or source
                if a0.get("cloud_error"):
                    summary = f"{nm} 检查失败: {a0['cloud_error']}"
                elif a0.get("update_available"):
                    summary = f"{nm} 发现更新 v{a0.get('installed_version', '?')} -> v{a0.get('cloud_version', '?')}"
                elif a0.get("cloud_checked"):
                    summary = f"{nm} 已是最新 (v{a0.get('installed_version', '?')})"
                else:
                    summary = f"{nm} 状态正常 (v{a0.get('installed_version', '?')})"
            else:
                summary = f"检查 {len(apps)} 个应用 · 可更新 {updates_n} · 失败 {failed_n}"
        elif action == "check-module" and ("status" in payload or "current_version" in payload):
            ch = payload.get("channel") or "stable"
            if payload.get("status") == "error":
                err = payload.get("error") or "未知错误"
                summary = f"模块检查失败 ({ch}): {err}"
                if err not in " ".join(errors):
                    errors.append(f"[X] {summary}")
            elif payload.get("has_update"):
                summary = f"模块发现更新 ({ch}): {payload.get('current_version')} -> {payload.get('latest_version')}"
            else:
                summary = f"模块已是最新 ({ch}: {payload.get('current_version')})"
        elif action == "reset" and "status" in payload:
            removed = len(payload.get("installed_apps_removed") or ())
            fails = payload.get("reinstall_failures") or ()
            summary = f"环境重置完成 (移除 {removed} 个应用" + (f", 重装失败: {', '.join(fails)})" if fails else ")")
        elif action == "agent-init" and "status" in payload:
            summary = f"Agent 全局记忆初始化 ({payload.get('status')})"

    if not summary:
        for line in reversed(combined):
            if line.startswith(("[OK]", "✓")) and not re.match(r"^✓\s*(完成|Done)$", line):
                summary = line[:200]
                break
    if not summary and errors:
        summary = errors[-1][:200]
    if not summary:
        if status == "ok":
            summary = f"{action} 完成" + (f" ({source})" if source != "module" else "")
        else:
            summary = f"{action} 失败" + (f" (退出码 {exit_code})" if exit_code is not None else "")
    return summary, errors[-8:]


@contextlib.contextmanager
def _track_operation(action, argv=None, source=None, channel=None):
    """Capture stdout/stderr/errors and persist one operation entry on exit."""
    global _ACTIVE_OP_NOTES
    norm_action, norm_source = _classify_op(action, argv=argv, source=source)
    task_id = str(os.environ.get("ANCLI_TASK_ID") or "").strip() or None
    op_channel = channel or ("webui" if task_id else "cli")
    cmd_str = _format_op_command(argv)
    stdout_lines = []
    stderr_lines = []
    notes = []
    started_ts = time.time()
    started_mono = time.monotonic()
    exit_code = 0
    exc_detail = None

    orig_out, orig_err = sys.stdout, sys.stderr
    prev_notes = _ACTIVE_OP_NOTES
    tee_out = _TeeStream(orig_out, stdout_lines, _ACTIVE_OP_LOCK)
    tee_err = _TeeStream(orig_err, stderr_lines, _ACTIVE_OP_LOCK)
    _ACTIVE_OP_NOTES = notes
    sys.stdout = tee_out
    sys.stderr = tee_err
    try:
        yield
    except SystemExit as e:
        code = e.code
        if code is None:
            exit_code = 0
        elif isinstance(code, int):
            exit_code = code
        else:
            exit_code = 1
            exc_detail = str(code)
        raise
    except Exception as e:
        exit_code = 1
        exc_detail = f"{type(e).__name__}: {e}"
        raise
    finally:
        tee_out.flush_partial()
        tee_err.flush_partial()
        sys.stdout = orig_out
        sys.stderr = orig_err
        _ACTIVE_OP_NOTES = prev_notes

        task_log = _task_log_path_for_id(task_id) if task_id else None
        task_lines = _read_tail_lines(task_log, max_lines=120) if task_log else []
        if exc_detail:
            stderr_lines.append(f"[X] {exc_detail}")
        if notes:
            stderr_lines.extend(notes)

        status = "ok" if exit_code == 0 else "failed"
        summary, errors = _summarize_operation(
            norm_action, norm_source, status, exit_code, stdout_lines, stderr_lines, task_lines
        )
        entry = {
            "ts": round(started_ts, 3),
            "id": task_id,
            "channel": op_channel,
            "source": norm_source,
            "action": norm_action,
            "command": cmd_str,
            "status": status,
            "exit_code": exit_code,
            "duration_s": round(max(0.0, time.monotonic() - started_mono), 2),
            "summary": summary,
            "errors": errors,
        }
        try:
            _record_operation(entry)
        except Exception:
            pass


def _infer_meta_action_source(command, scope=""):
    """Infer `(action, source)` for a WebUI task command or uninstall log."""
    cmd = str(command or "").strip()
    if "uninstall.sh" in cmd:
        return "module-uninstall", "module"
    m = re.search(r"(?:^|\s)(?:\S*/)?ancli\s+([a-z0-9_-]+)(?:\s+(.*))?$", cmd, re.IGNORECASE)
    if not m:
        return ("container", "module") if "container" in cmd else ("task", str(scope or "module"))
    sub = m.group(1).lower()
    rest = (m.group(2) or "").strip()
    if sub == "check":
        m_app = re.search(r"(?:^|\s)--app(?:=|\s+)([a-z0-9._-]+)", rest, re.IGNORECASE)
        if m_app:
            return "app-check", m_app.group(1)
        return "check", "module"
    if sub in ("install", "update", "uninstall", "config"):
        tok = next((t for t in rest.split() if t and not t.startswith("-")), "")
        return sub, str(scope or tok or "module")
    return sub, str(scope or "module")


def _scan_webui_tasks():
    """Scan remaining `.webui_*.log*` and uninstall task logs into normalized dicts."""
    boot_id = ""
    try:
        with open("/proc/sys/kernel/random/boot_id", "r", encoding="utf-8", errors="ignore") as fh:
            boot_id = fh.read().strip()
    except OSError:
        pass

    tasks = {}
    meta_files = sorted(glob.glob(f"{ANCLI_DIR}/.webui_*.log.meta") + glob.glob(_OP_UNINSTALL_GLOB))
    for meta_path in meta_files:
        try:
            with open(meta_path, "r", encoding="utf-8", errors="replace") as fh:
                meta = json.load(fh)
        except (OSError, ValueError):
            continue
        if not isinstance(meta, dict):
            continue
        tid = str(meta.get("id") or "")
        log_file = str(meta.get("logFile") or meta_path[:-5])
        exit_file = f"{log_file}.exit"
        raw_exit = ""
        if os.path.isfile(exit_file):
            try:
                with open(exit_file, "r", encoding="utf-8", errors="replace") as fh:
                    raw_exit = fh.read().strip()
            except OSError:
                raw_exit = ""
        meta_boot = str(meta.get("bootId") or "")
        restarted = bool(not raw_exit and meta_boot and boot_id and meta_boot != boot_id)
        if raw_exit == "0":
            status, exit_code = "ok", 0
        elif re.fullmatch(r"[0-9]{1,3}", raw_exit):
            status, exit_code = "failed", int(raw_exit)
        elif restarted:
            status, exit_code = "interrupted", None
        elif not raw_exit:
            status, exit_code = "running", None
        else:
            status, exit_code = "unknown", None

        ts_ms = 0
        if "_" in tid and tid.split("_", 1)[0].isdigit():
            ts_ms = int(tid.split("_", 1)[0])
        elif os.path.isfile(log_file):
            try:
                ts_ms = int(os.path.getmtime(log_file) * 1000)
            except OSError:
                ts_ms = 0
        action, source = _infer_meta_action_source(meta.get("command", ""), meta.get("scope", ""))
        log_lines = _read_tail_lines(log_file, max_lines=80)
        summary, errors = _summarize_operation(action, source, status, exit_code, [], [], log_lines)
        tasks[tid or log_file] = {
            "ts": round(ts_ms / 1000.0, 3) if ts_ms else 0.0,
            "id": tid or None,
            "channel": "webui",
            "source": source,
            "action": action,
            "command": _scrub_secret_text(meta.get("command", "")),
            "status": status,
            "exit_code": exit_code,
            "duration_s": None,
            "summary": summary,
            "errors": errors,
            "log_file": log_file if os.path.isfile(log_file) else None,
            "log_tail": log_lines,
        }

    # Include any non-empty standalone .webui_*.log missing a .meta file (older/crashed runs)
    for log_file in sorted(glob.glob(f"{ANCLI_DIR}/.webui_*.log")):
        if os.path.isfile(log_file + ".meta"):
            continue
        base = os.path.basename(log_file)
        m = re.fullmatch(r"\.webui_(\d+_\d+)\.log", base)
        if not m:
            continue
        tid = m.group(1)
        if tid in tasks:
            continue
        lines = _read_tail_lines(log_file, max_lines=60)
        if not lines:
            continue
        ts_val = round(int(tid.split("_", 1)[0]) / 1000.0, 3)
        errors = _extract_error_lines(lines, limit=8)
        status = "failed" if errors else "unknown"
        tasks[tid] = {
            "ts": ts_val,
            "id": tid,
            "channel": "webui",
            "source": "module",
            "action": "task",
            "command": "",
            "status": status,
            "exit_code": None,
            "duration_s": None,
            "summary": (errors[-1][:200] if errors else lines[-1][:200]),
            "errors": errors,
            "log_file": log_file,
            "log_tail": lines,
        }
    return tasks


def _format_ts_human(ts):
    try:
        val = float(ts or 0)
        if val <= 0:
            return "unknown"
        return datetime.datetime.fromtimestamp(val).strftime("%Y-%m-%d %H:%M:%S")
    except (OSError, OverflowError, ValueError):
        return "unknown"


def collect_logs_payload(tail=20, lines=10, failed_only=False, source=None, include_raw=False):
    """Gather offline-safe runtime status, app errors, and merged operation/WebUI logs."""
    cfg = load_config()
    installed = load_installed()
    cache = _load_update_cache()
    latest_map = cache.get("latest") or {}
    try:
        registry = _load_bundled_registry() or {}
    except SystemExit:
        registry = {}
    apps_reg = registry.get("apps") or {}
    _, version_code = _get_current_module_version()
    detected_proxy = _get_detected_proxy()
    status_info = {
        "ancli_version": VERSION,
        "version_code": version_code,
        "rootfs_ready": os.path.exists(f"{ROOTFS}/bin/bash") or os.path.exists("/bin/bash"),
        "proot_deployed": os.path.exists(f"{ANCLI_DIR}/bin/proot"),
        "installed_count": len(installed),
        "proxy_mode": cfg.get("proxy_mode", "system"),
        "proxy_url": cfg.get("proxy_url", ""),
        "detected_proxy": detected_proxy,
        "android_data": _android_data_mounted(),
        "container": container_status_payload().get("config", {}),
    }

    app_issues = []
    updates_available = []
    for aid, info in sorted(installed.items()):
        app = apps_reg.get(aid) or {"name": info.get("name", aid), "executable": info.get("executable", aid)}
        entry = latest_map.get(aid) or {}
        rec = _app_record(aid, app, True, info, entry)
        if rec.get("update_available"):
            updates_available.append({
                "id": aid,
                "name": rec.get("name"),
                "installed": rec.get("installed_version"),
                "latest": rec.get("cloud_version"),
            })
        problems = []
        if rec.get("cloud_error"):
            problems.append(f"cloud_error: {rec['cloud_error']}")
        if not rec.get("active"):
            problems.append("executable missing")
        if rec.get("integrity_ok") is False:
            problems.append("integrity check failed")
        if rec.get("version_probe_ok") is False:
            problems.append("version probe failed")
        if problems:
            app_issues.append({
                "id": aid,
                "name": rec.get("name"),
                "installed_version": rec.get("installed_version"),
                "problems": problems,
            })

    persisted = _read_operations()
    scanned = _scan_webui_tasks()
    merged = []
    seen_ids = set()
    for item in persisted:
        if not isinstance(item, dict):
            continue
        rec = dict(item)
        tid = rec.get("id")
        if tid and tid in scanned:
            seen_ids.add(tid)
            sc = scanned[tid]
            rec["log_file"] = sc.get("log_file")
            sc_tail = sc.get("log_tail") or []
            if sc_tail:
                rec["log_tail"] = sc_tail[-lines:] if (include_raw or rec.get("status") != "ok") else []
            # If the outer WebUI runner exited non-zero after Python exited (e.g. PRoot abort),
            # trust the outer exit status and merge error lines from the full task log.
            if sc.get("exit_code") is not None or sc.get("status") in ("interrupted", "running"):
                rec["status"] = sc["status"]
                rec["exit_code"] = sc.get("exit_code")
            merged_errs = list(rec.get("errors") or [])
            for err_line in sc.get("errors") or ():
                if err_line not in merged_errs:
                    merged_errs.append(err_line)
            if merged_errs:
                rec["errors"] = merged_errs[-8:]
        merged.append(rec)

    for key, sc in scanned.items():
        if sc.get("id") and sc["id"] in seen_ids:
            continue
        item = dict(sc)
        tail_lines = item.get("log_tail") or []
        item["log_tail"] = tail_lines[-lines:] if (include_raw or item.get("status") != "ok") else []
        merged.append(item)

    merged.sort(key=lambda x: (float(x.get("ts") or 0), str(x.get("id") or "")), reverse=True)
    for item in merged:
        item["time"] = _format_ts_human(item.get("ts"))

    if source:
        src_low = source.strip().lower()
        merged = [item for item in merged if str(item.get("source") or "").lower() == src_low]

    counts = {
        "total": len(merged),
        "ok": sum(1 for item in merged if item.get("status") == "ok"),
        "failed": sum(1 for item in merged if item.get("status") in ("failed", "interrupted")),
        "running": sum(1 for item in merged if item.get("status") in ("running", "unknown")),
    }
    if failed_only:
        merged = [
            item for item in merged
            if item.get("status") in ("failed", "interrupted", "running", "unknown") or bool(item.get("errors"))
        ]
    shown = merged[:max(1, int(tail))]

    dsh_log_ptr = None
    dsh_ptr_file = f"{ANCLI_DIR}/.dsh-web.logfile"
    if os.path.isfile(dsh_ptr_file):
        try:
            with open(dsh_ptr_file, "r", encoding="utf-8", errors="replace") as fh:
                target_ptr = fh.read().strip()
            if target_ptr:
                dsh_log_ptr = target_ptr
        except OSError:
            pass

    return {
        "ancli_version": VERSION,
        "status": status_info,
        "update_check": {
            "last_check": cache.get("ts", 0),
            "last_check_time": _format_ts_human(cache.get("ts", 0)),
            "succeeded": cache.get("succeeded", 0),
            "failed": cache.get("failed", 0),
            "updates_available": updates_available,
        },
        "app_issues": app_issues,
        "counts": counts,
        "operations": shown,
        "dsh_web_log": dsh_log_ptr,
    }


def cmd_logs(argv):
    """CLI handler for `ancli logs`: unified status, app errors, and operation history."""
    json_mode = "--json" in argv
    failed_only = ("--failed" in argv or "--errors" in argv)
    include_raw = "--raw" in argv
    tail = 20 if json_mode else 15
    lines = 10
    source = None
    for idx, arg in enumerate(argv):
        if arg in ("-h", "--help"):
            print("用法: ancli logs [--json] [--failed] [--source=<id>] [--tail=N] [--lines=N] [--raw] [--clear]")
            return 0
        if arg == "--clear":
            with _state_lock(OPERATIONS_LOG):
                cleared = _write_operations([])
            if cleared:
                print(json.dumps({"status": "ok", "cleared": True}) if json_mode else "[OK] 已清空操作流水记录。")
                return 0
            print(json.dumps({"status": "error"}) if json_mode else "[X] 清空操作记录失败。")
            return 1
        if arg.startswith("--tail=") or arg.startswith("--limit="):
            try:
                tail = max(1, min(200, int(arg.split("=", 1)[1])))
            except ValueError:
                pass
        elif arg.startswith("--lines="):
            try:
                lines = max(1, min(100, int(arg.split("=", 1)[1])))
            except ValueError:
                pass
        elif arg.startswith("--source=") or arg.startswith("--app="):
            source = arg.split("=", 1)[1].strip() or None
        elif arg in ("--source", "--app") and idx + 1 < len(argv):
            source = argv[idx + 1].strip() or None

    if json_mode:
        with _stdout_to_stderr():
            payload = collect_logs_payload(
                tail=tail, lines=lines, failed_only=failed_only, source=source, include_raw=include_raw
            )
        print(json.dumps(payload, ensure_ascii=False))
        return 0

    payload = collect_logs_payload(
        tail=tail, lines=lines, failed_only=failed_only, source=source, include_raw=include_raw
    )
    st = payload["status"]
    uc = payload["update_check"]
    proxy_desc = st.get("proxy_mode", "system")
    if st.get("detected_proxy"):
        proxy_desc += f" ({st['detected_proxy']})"
    elif st.get("proxy_url") and proxy_desc == "manual":
        proxy_desc += f" ({_scrub_secret_text(st['proxy_url'])})"

    print(f"\033[1;36m=== AnCLI 统一诊断与操作日志 (v{st['ancli_version']} / #{st['version_code']}) ===\033[0m")
    print(
        f"环境: rootfs={'就绪' if st['rootfs_ready'] else '未安装'} | "
        f"proot={'已部署' if st['proot_deployed'] else '缺失'} | "
        f"已安装={st['installed_count']} | 代理={proxy_desc}"
    )
    print(
        f"最近检查: {uc['last_check_time']} | 成功={uc['succeeded']} | 失败={uc['failed']} | "
        f"可更新={len(uc['updates_available'])}"
    )
    if uc["updates_available"]:
        upd_str = ", ".join(f"{u['id']}({u['installed']}->{u['latest']})" for u in uc["updates_available"])
        print(f"可更新应用: {upd_str}")

    if payload["app_issues"]:
        print("\n\033[1;33m[应用异常]\033[0m")
        for issue in payload["app_issues"]:
            print(f"  - {issue['id']} ({issue['name']}, v{issue['installed_version']}): {'; '.join(issue['problems'])}")

    counts = payload["counts"]
    print(
        f"\n\033[1;36m[操作、反馈与报错日志]\033[0m "
        f"(总计 {counts['total']} | 失败 {counts['failed']} | 进行中 {counts['running']})"
    )
    ops = payload["operations"]
    if not ops:
        print("  (暂无匹配记录)")
        return 0

    tag_map = {
        "ok": "\033[92mOK\033[0m",
        "failed": "\033[91mFAIL\033[0m",
        "interrupted": "\033[93mINTERRUPTED\033[0m",
        "running": "\033[96mRUNNING\033[0m",
        "unknown": "\033[93mUNKNOWN\033[0m",
    }
    for op in ops:
        st_label = tag_map.get(op.get("status"), str(op.get("status") or "?").upper())
        meta_bits = []
        if op.get("exit_code") is not None:
            meta_bits.append(f"exit={op['exit_code']}")
        if op.get("duration_s") is not None:
            meta_bits.append(f"{op['duration_s']}s")
        meta_suffix = f" ({', '.join(meta_bits)})" if meta_bits else ""
        print(
            f"[{op.get('time', '?')}] [{st_label}] [{op.get('channel', '?')}/{op.get('source', 'module')}] "
            f"{op.get('action', '?')}{meta_suffix} — {op.get('summary', '')}"
        )
        if op.get("command"):
            print(f"    cmd: {op['command']}")
        for err_line in op.get("errors") or ():
            print(f"    ! {err_line}")
        if (include_raw or op.get("status") != "ok") and op.get("log_tail"):
            print("    -- log tail --")
            for tline in op["log_tail"]:
                print(f"    | {tline}")
    return 0


# ---------------------------------------------------------------------------
# 交互式终端菜单与命令行入口 (Interactive UI & CLI Entry Point)
# ---------------------------------------------------------------------------

def show_menu():
    """启动交互式文本菜单，支持安装、更新、修复、卸载与语言切换。"""
    global LANG
    registry = load_registry()

    while True:
        installed = load_installed()
        print(f"\n\033[1;36m{_t('title')}\033[0m")
        apps = list(registry['apps'].keys())
        for i, app_id in enumerate(apps, 1):
            app = registry['apps'][app_id]
            mode_tag = f"\033[90m[{app.get('install_mode', 'proot')}]\033[0m"
            status = f"\033[92m{_t('installed')}\033[0m" if app_id in installed else ""
            print(f"[{i}] {app['name']} {mode_tag} - {app['description']} {status}")

        print(f"[c] {_t('check_opt')}")
        print(f"[r] {_t('repair_opt')}")
        print(f"[u] {_t('uninstall_opt')}")
        print(f"[l] {_t('lang_opt')}")
        print(f"[0] {_t('exit_opt')}")
        choice = input(f"\033[93m{_t('choose_opt')}\033[0m").strip()

        if choice == '0':
            break
        elif choice.lower() == 'l':
            # Toggle language
            LANG = "en" if LANG == "zh" else "zh"
            config = load_config()
            config["lang"] = LANG
            save_config(config)
            print(_t("lang_switched"))
        elif choice.lower() == 'c':
            print(f"\n\033[1;36m{_t('check_title')}\033[0m")
            with _track_operation("check", ["check"], channel="cli"):
                check_updates(registry)
        elif choice.lower() == 'r':
            with _track_operation("repair", ["repair"], channel="cli"):
                repair_env(registry)
        elif choice.lower() == 'u':
            print(f"\n\033[1;36m{_t('uninstall_menu_title')}\033[0m")
            print(f"[1] {_t('uninstall_specific')}")
            print(f"[2] {_t('uninstall_all')}")
            print(f"[3] {_t('uninstall_complete')}")
            print(f"[0] {_t('cancel')}")
            u_choice = input(f"\033[93m{_t('choose_opt')}\033[0m").strip()
            
            if u_choice == '1':
                if not installed:
                    print(f"\033[91m{_t('no_apps_installed')}\033[0m")
                    continue
                print(f"\n\033[1;36m{_t('select_app_uninstall')}\033[0m")
                installed_list = list(installed.keys())
                for i, app_id in enumerate(installed_list, 1):
                    app_name = registry['apps'].get(app_id, {}).get('name', app_id)
                    print(f"[{i}] {app_name}")
                sub = input(_t("enter_num_uninstall")).strip()
                if sub.isdigit() and 1 <= int(sub) <= len(installed_list):
                    target_id = installed_list[int(sub)-1]
                    with _track_operation("uninstall", ["uninstall", target_id], source=target_id, channel="cli"):
                        uninstall_app(target_id, registry)
            elif u_choice == '2':
                if not installed:
                    print(f"\033[91m{_t('no_apps_installed')}\033[0m")
                    continue
                confirm = input(f"\033[91m{_t('confirm_uninstall_all')}\033[0m").strip().lower()
                if confirm == 'y':
                    for app_id in list(installed.keys()):
                        with _track_operation("uninstall", ["uninstall", app_id], source=app_id, channel="cli"):
                            uninstall_app(app_id, registry)
                    print(f"\033[92m{_t('all_apps_uninstalled')}\033[0m")
            elif u_choice == '3':
                print(_t("uninstall_instructions"))

        elif choice.isdigit() and 1 <= int(choice) <= len(apps):
            app_id = apps[int(choice)-1]
            if app_id in installed:
                print(f"\n\033[96m{_t('manage_title', app_id)}\n[1] {_t('manage_update')}\n[2] {_t('manage_uninstall')}\n[3] {_t('manage_config')}\n[0] {_t('manage_cancel')}\033[0m")
                sub = input(_t("action_prompt")).strip()
                if sub == '1':
                    with _track_operation("update", ["update", app_id], source=app_id, channel="cli"):
                        update_app(app_id, registry)
                elif sub == '2':
                    with _track_operation("uninstall", ["uninstall", app_id], source=app_id, channel="cli"):
                        uninstall_app(app_id, registry)
                elif sub == '3':
                    with _track_operation("config", ["config", app_id], source=app_id, channel="cli"):
                        reconfigure_app(app_id, registry)
            else:
                with _track_operation("install", ["install", app_id], source=app_id, channel="cli"):
                    install_app(app_id, registry)
        else:
            print(f"\033[91m{_t('invalid_choice')}\033[0m")

def print_help():
    """打印当前语言对应的 `ancli --help` 命令行帮助文档。"""
    print(_t("help_text"))

# ---------------------------------------------------------------------------
# 主程序入口 (Entry Point)
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    # Ensure critical mount points exist in the container so host bindings (e.g. -b /storage) succeed
    for d in ["/storage", "/sdcard", "/data/adb"]:
        try:
            os.makedirs(d, exist_ok=True)
        except Exception:
            pass

    try:
        if len(sys.argv) > 1:
            action = sys.argv[1]
            app_id = sys.argv[2] if len(sys.argv) > 2 else None
            _mutating_config = (
                action == "config"
                and app_id not in ("--help", "-h", "--json")
                and (
                    "--set" in sys.argv[2:]
                    or any(a.startswith("--set=") for a in sys.argv[2:])
                    or (app_id and not app_id.startswith("-") and any("=" in a for a in sys.argv[3:]))
                )
            )
            _tracked = action in (
                "reset", "skills", "agent-init", "check-module", "download-module",
                "check", "install", "uninstall", "update", "repair",
            ) or _mutating_config
            _track_ctx = _track_operation(action, sys.argv[1:]) if _tracked else contextlib.nullcontext()

            with _track_ctx:
                if action in ("--help", "-h"):
                    print_help()
                    sys.exit(0)
                elif action == "--version":
                    print(f"AnCLI v{VERSION}")
                    sys.exit(0)

                elif action == "container":
                    container_command(sys.argv[2:])
                    sys.exit(0)

                elif action == "android":
                    android_command(sys.argv[2:])
                    sys.exit(0)

                elif action == "reset":
                    # Full reset is intentionally offline and requires an explicit
                    # flag. The WebUI adds --keep-log so the reset itself remains
                    # visible while every previous task log is removed.
                    if "--yes" not in sys.argv:
                        print("[X] Refusing full reset without --yes.")
                        print("    This deletes installed apps, secrets, config, memory and logs.")
                        sys.exit(2)
                    keep_log = None
                    reinstall = "--reinstall" in sys.argv[2:]
                    for arg in sys.argv[2:]:
                        if arg.startswith("--keep-log="):
                            keep_log = arg.split("=", 1)[1]
                            break
                    if "--json" in sys.argv:
                        with _stdout_to_stderr():
                            result = reset_environment(keep_log=keep_log, reinstall=reinstall, verbose=False)
                        print(json.dumps(result, ensure_ascii=False))
                        sys.exit(0 if result.get("status") == "ok" else 1)
                    result = reset_environment(keep_log=keep_log, reinstall=reinstall, verbose=True)
                    sys.exit(0 if result.get("status") == "ok" else 1)

                # 'list' reads the bundled catalog and local state only.
                # 'check' refreshes installed versions and each vendor's official version.
                # Install/update/config/repair use the same bundled catalog.
                if action == "list":
                    if "--json" in sys.argv:
                        revision = next((arg.split("=", 1)[1] for arg in sys.argv[2:]
                                         if arg.startswith("--catalog-revision=")), None)
                        list_apps_json(revision)
                        sys.exit(0)
                    registry  = _load_bundled_registry()  # offline-safe, no network
                    installed = load_installed()
                    latest_map = (_load_update_cache().get('latest') or {})
                    if not installed:
                        print(_t("no_apps_installed_msg"))
                    else:
                        print(f"\033[1;36m{_t('installed_apps_title')}\033[0m")
                        for aid, info in installed.items():
                            date      = info.get('installed_at', 'unknown')
                            local_ver = info.get('installed_version', 'unknown')

                            # Integrity check: verify binary exists inside PRoot
                            exec_name = info.get('executable', aid)
                            bin_exists = _binary_exists(exec_name)
                            status_tag = f"\033[92m{_t('app_active')}\033[0m" if bin_exists else f"\033[91m{_t('app_broken')}\033[0m"

                            # Update hint: prefer the upstream version from `ancli check`,
                            # else the registry's declared version (bundled fallback).
                            app_reg = (registry or {}).get('apps', {}).get(aid, {})
                            entry = latest_map.get(aid) or {}
                            cloud_ver = entry.get('version') or app_reg.get('version', 'unknown')
                            source = entry.get('source') or 'registry'
                            trusted = bool(info.get('version_verified')) or not app_reg.get('version_cmd')
                            update_tag = ""
                            if source != 'none' and _update_available(local_ver, cloud_ver, trusted):
                                update_tag = f" \033[93m{_t('app_update_available', cloud_ver)}\033[0m \033[90m({source})\033[0m"

                            verified_tag = "" if info.get('version_verified') or not app_reg.get('version_cmd') else " \033[90m(unverified — run 'ancli check')\033[0m"
                            print(f"  \033[92m{aid}\033[0m: {info.get('name', aid)} (v{local_ver}){verified_tag} {status_tag}{update_tag}")
                            print(_t("app_installed_at", date))
                            persisted_keys = info.get('configured_env') or list((info.get('env') or {}).keys())
                            if persisted_keys:
                                print(_t("app_config_keys", ', '.join(persisted_keys)))
                elif action == "shell":
                    rest = sys.argv[2:]
                    if not rest:
                        os.execvp("/bin/bash", ["/bin/bash", "-l"])
                    if rest[0].startswith("-"):
                        os.execvp("/bin/bash", ["/bin/bash", *rest])
                    os.execvp("/bin/bash", ["/bin/bash", "-lc", 'exec "$@"', "_", *rest])
                elif action == "skills":
                    # One shared global skills dir + per-tool links (idempotent).
                    if "--json" in sys.argv:
                        with _stdout_to_stderr():
                            result = setup_skill_dirs(verbose=False)
                            memory = setup_runtime_context(verbose=False)
                        print(json.dumps({"shared": SHARED_SKILL_DIR,
                                          "linked": result["linked"],
                                          "kept": result["kept"],
                                          "created": result["created"],
                                          "runtime_context": memory}, ensure_ascii=False))
                    else:
                        setup_skill_dirs()
                        setup_runtime_context()
                    sys.exit(0)
                elif action == "agent-init":
                    refresh = "--refresh" in sys.argv
                    finalize = "--finalize" in sys.argv
                    if "--json" in sys.argv:
                        with _stdout_to_stderr():
                            result = (finalize_runtime_context(verbose=False)
                                      if finalize else setup_runtime_context(verbose=False, refresh=refresh))
                        print(json.dumps(result, ensure_ascii=False))
                    else:
                        result = (finalize_runtime_context()
                                  if finalize else setup_runtime_context(refresh=refresh))
                    sys.exit(1 if result.get("status") == "error" else 0)
                elif action == "status":
                    # No catalog needed: loading one would add work before this status
                    # on stdout and break the WebUI's JSON.parse (observed on device).
                    if "--json" in sys.argv:
                        status_json()
                        sys.exit(0)
                    print(f"AnCLI v{VERSION}")
                    print(f"rootfs ready: {os.path.exists(f'{ROOTFS}/bin/bash')}")
                    print(f"proot deployed: {os.path.exists(f'{ANCLI_DIR}/bin/proot')}")
                    print(f"installed apps: {len(load_installed())}")
                    print(f"app-data channel: "
                          f"{'ready at ' + ANDROID_DATA_MNT if _android_data_mounted() else 'not mounted'}")
                    sys.exit(0)
                elif action == "doctor":
                    doctor_json()
                    sys.exit(0)
                elif action == "logs":
                    sys.exit(cmd_logs(sys.argv[2:]))
                elif action == "check-module":
                    sys.exit(check_module_command(sys.argv[2:]))
                elif action == "download-module":
                    channel = None
                    json_mode = "--json" in sys.argv
                    for arg in sys.argv[2:]:
                        if arg.startswith("--channel="):
                            channel = arg.split("=", 1)[1]
                    if json_mode:
                        with _stdout_to_stderr():
                            downloaded = download_module_update(channel)
                        print(json.dumps(downloaded or {"status": "error"}, ensure_ascii=False))
                    else:
                        downloaded = download_module_update(channel)
                    sys.exit(0 if downloaded else 1)
                elif action == "config" and app_id in ("--help", "-h"):
                    # 2026-11-13: Keep config help offline and independent of the
                    # registry; app-specific keys are listed by `ancli list --json`.
                    print_help()
                    sys.exit(0)
                elif action == "config" and (not app_id or app_id.startswith("-")):
                    # Global settings, not a per-app env dialog: no registry needed,
                    # so it is dispatched before the catalog and version-check paths.
                    settings_command(sys.argv[2:])
                    sys.exit(0)
                elif action == "check":
                    requested_app = next((arg.split("=", 1)[1] for arg in sys.argv[2:]
                                          if arg.startswith("--app=")), None)
                    app_ids = [requested_app] if requested_app else None
                    if requested_app and requested_app not in load_installed():
                        print(f"\033[91m[X] App is not installed: {requested_app}\033[0m")
                        sys.exit(2)
                    if "--json" in sys.argv:
                        cache = check_updates_json(app_ids)
                        # Non-zero when nothing could be resolved, so the WebUI's
                        # background log does not claim success on a dead network.
                        sys.exit(1 if (cache.get('failed') and not cache.get('succeeded')) else 0)
                    print(f"\033[1;36m=== AnCLI update check ===\033[0m")
                    result = check_updates(app_ids=app_ids)
                    if result.get('succeeded'):
                        print("\033[92m[OK] Update status refreshed. See 'ancli list' for the verdict.\033[0m")
                    elif result.get('failed'):
                        # Every upstream lookup failed: report it instead of a fake OK.
                        print(f"\033[91m[X] No official version could be resolved "
                              f"({result['failed']} lookup(s) failed).\033[0m")
                        print("\033[93m[!] Check your network/proxy, then retry.\033[0m")
                        sys.exit(1)
                    else:
                        print("\033[93m[i] Nothing to check (no installed apps).\033[0m")
                    sys.exit(0)
                else:
                    registry = load_registry()
                    ok = True
                    if action == "install" and app_id:
                        ok = install_app(app_id, registry)
                    elif action == "uninstall" and app_id:
                        ok = uninstall_app(app_id, registry)
                    elif action == "update" and app_id:
                        ok = update_app(app_id, registry)
                    elif action == "config" and app_id:
                        set_env = parse_set_env(sys.argv[3:])
                        reconfigure_app(app_id, registry, set_env if set_env else None)
                    elif action == "repair":
                        ok = repair_env(registry)
                    else:
                        print_help()
                    # Non-zero exit on a failed install/update/uninstall so the WebUI
                    # reports the failure instead of logging a bogus success.
                    if ok is False:
                        sys.exit(1)
        else:
            show_menu()
    except (KeyboardInterrupt, EOFError):
        print("\n\033[93m[!] Operation cancelled by user. Exiting.\033[0m")
        sys.exit(0)
