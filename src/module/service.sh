#!/system/bin/sh
# ============================================================
# AnCLI 开机自启服务脚本 (service.sh)
# 触发时机：每次设备开机 late_start 阶段由 Magisk / KSU / APatch 自动执行。
# 职责：重建容器 DNS、校验核心权限、同步 Agent 凭证权限、部署 host bash 兼容层、
#       将已安装工具的包装器同步到动态 bin 目录并清理历史遗留 shim。
# ============================================================

ANCLI_DIR="/data/local/tmp/ancli"
ROOTFS="${ANCLI_DIR}/rootfs"
MODULE_DIR="${MODDIR:-/data/adb/modules/ancli}"
mkdir -p "$ANCLI_DIR" "$ANCLI_DIR/bin" 2>/dev/null || true
# 清理损坏或过期的代理缓存。保留一小时内的最近成功结果，给开机早期
# 网络尚未广播完成的调用使用。确认无代理时由 ancli_env.sh 负责清除缓存。
_proxy_cache_now=$(date +%s 2>/dev/null || echo 0)
for _proxy_cache_file in "$ANCLI_DIR/.proxy_cache" "$ANCLI_DIR/.proxy_cache_last"; do
    if [ -f "$_proxy_cache_file" ]; then
        read -r _proxy_cache_host _proxy_cache_port _proxy_cache_ts < "$_proxy_cache_file" 2>/dev/null || _proxy_cache_ts=0
        case "$_proxy_cache_ts" in ''|*[!0-9]*) _proxy_cache_ts=0 ;; esac
        if [ -z "$_proxy_cache_host" ] || [ -z "$_proxy_cache_port" ] || [ "$_proxy_cache_ts" -le 0 ] || \
           { [ "$_proxy_cache_now" -gt 0 ] && [ $((_proxy_cache_now - _proxy_cache_ts)) -gt 3600 ]; }; then
            rm -f "$_proxy_cache_file" 2>/dev/null || true
        fi
    fi
done
unset _proxy_cache_now _proxy_cache_file _proxy_cache_host _proxy_cache_port _proxy_cache_ts

# 延迟安装模式也必须保留宿主侧容器控制入口，避免 rootfs 尚未创建时
# WebUI 把“未安装”误报成“模块损坏”。
if [ -f "$MODULE_DIR/container-bootstrap.sh" ]; then
    cp -f "$MODULE_DIR/container-bootstrap.sh" "$ANCLI_DIR/container-bootstrap.sh" 2>/dev/null || true
    chmod 755 "$ANCLI_DIR/container-bootstrap.sh" 2>/dev/null || true
fi
if [ -f "$MODULE_DIR/module-update.sh" ]; then
    cp -f "$MODULE_DIR/module-update.sh" "$ANCLI_DIR/module-update.sh" 2>/dev/null || true
    chmod 755 "$ANCLI_DIR/module-update.sh" 2>/dev/null || true
fi
if [ -f "$MODULE_DIR/container-export.py" ]; then
    cp -f "$MODULE_DIR/container-export.py" "$ANCLI_DIR/container-export.py" 2>/dev/null || true
    chmod 755 "$ANCLI_DIR/container-export.py" 2>/dev/null || true
fi
if [ -f "$MODULE_DIR/ancli/container-profiles.json" ]; then
    cp -f "$MODULE_DIR/ancli/container-profiles.json" "$ANCLI_DIR/container-profiles.json" 2>/dev/null || true
fi
if [ -f "$MODULE_DIR/ancli/catalog-cache.json" ]; then
    cp -f "$MODULE_DIR/ancli/catalog-cache.json" "$ANCLI_DIR/catalog-cache.json" 2>/dev/null || true
fi
if [ -f "$MODULE_DIR/android-probe.sh" ]; then
    cp -f "$MODULE_DIR/android-probe.sh" "$ANCLI_DIR/android-probe.sh" 2>/dev/null || true
    chmod 755 "$ANCLI_DIR/android-probe.sh" 2>/dev/null || true
fi

# 1. 重建容器内 /etc/resolv.conf（系统重启后可能被重置）。
#    优先使用当前网络的真实 DNS（先查 getprop，再查 dumpsys connectivity DnsAddresses），
#    其后回落至国内友好解析器（223.5.5.5 / 119.29.29.29），最后才是 1.1.1.1 / 8.8.8.8。
#    绝不将 8.8.8.8 放在首位，避免在被屏蔽/污染的网络中导致域名解析失败。
if [ -d "$ROOTFS/etc" ]; then
    # 部分 ubuntu-base 镜像将 resolv.conf 设为符号链接，先删除以确保写入真实文件
    [ -L "$ROOTFS/etc/resolv.conf" ] && rm -f "$ROOTFS/etc/resolv.conf"
    : > "$ROOTFS/etc/resolv.conf"
    # 使用绝对路径：开机服务脚本默认的 PATH 极简
    _dns_net=$(/system/bin/dumpsys connectivity 2>/dev/null | grep -o 'DnsAddresses: \[[^]]*\]' | head -n 1 \
        | sed 's/.*\[//; s/\]//' | tr ',' '\n' | sed 's#^ */##; s/ //g')
    _dns_seen=""
    _dns_count=0
    for _dns_val in "$(/system/bin/getprop net.dns1 2>/dev/null)" "$(/system/bin/getprop net.dns2 2>/dev/null)" \
                    $_dns_net 223.5.5.5 119.29.29.29 1.1.1.1 8.8.8.8; do
        case "$_dns_val" in
            ''|0.*|*[!0-9.]*) continue ;;
        esac
        case " $_dns_seen " in
            *" $_dns_val "*) continue ;;
        esac
        echo "nameserver $_dns_val" >> "$ROOTFS/etc/resolv.conf"
        _dns_seen="$_dns_seen $_dns_val"
        _dns_count=$((_dns_count + 1))
        [ "$_dns_count" -ge 3 ] && break
    done
    # 若开机时 Wi-Fi/移动数据尚未就绪（_dns_net 为空），启动后台异步子 Shell 最多重试 5 分钟（10×30s），
    # 待网络就绪后自动用真实 DNS 覆写 resolv.conf，避免阻塞系统启动流程。
    if [ -z "$_dns_net" ]; then
        (
            _tries=0
            while [ "$_tries" -lt 10 ]; do
                sleep 30
                _tries=$((_tries + 1))
                _dns_retry=$(/system/bin/dumpsys connectivity 2>/dev/null \
                    | grep -o 'DnsAddresses: \[[^]]*\]' | head -n 1 \
                    | tr ',' '\n' | grep -oE '[0-9]{1,3}(\.[0-9]{1,3}){3}' | head -n 3)
                [ -z "$_dns_retry" ] && continue
                : > "$ROOTFS/etc/resolv.conf"
                _written=0
                for _ip in $_dns_retry; do
                    if [ "$_written" -lt 3 ]; then
                        echo "nameserver $_ip" >> "$ROOTFS/etc/resolv.conf"
                        _written=$((_written + 1))
                    fi
                done
                [ "$_written" -lt 3 ] && echo "nameserver 223.5.5.5" >> "$ROOTFS/etc/resolv.conf"
                echo "AnCLI: container DNS updated to the network resolvers: $(echo $_dns_retry)"
                break
            done
        ) &
    fi
fi

# 2. 同步模块内附带的 PRoot 二进制并确保可执行权限（避免更新前运行态占用或被清理工具重置）
_service_sync_binary() {
    _sb_src="$1"
    _sb_dst="$2"
    [ -f "$_sb_src" ] || return 0
    if [ -f "$_sb_dst" ] && command -v cmp >/dev/null 2>&1 && cmp -s "$_sb_src" "$_sb_dst" 2>/dev/null; then
        chmod 755 "$_sb_dst" 2>/dev/null || true
        return 0
    fi
    _sb_tmp="${_sb_dst}.new.$$"
    if cp -f "$_sb_src" "$_sb_tmp" 2>/dev/null && chmod 755 "$_sb_tmp" 2>/dev/null && mv -f "$_sb_tmp" "$_sb_dst" 2>/dev/null; then
        return 0
    fi
    rm -f "$_sb_tmp" 2>/dev/null || true
}
_service_arch=""
case "$(uname -m 2>/dev/null)" in
    x86_64|amd64) _service_arch="x86_64" ;;
    aarch64|arm64) _service_arch="arm64" ;;
esac
if [ -n "$_service_arch" ] && [ -f "$MODULE_DIR/bin/$_service_arch/proot" ]; then
    _service_sync_binary "$MODULE_DIR/bin/$_service_arch/proot" "$ANCLI_DIR/bin/proot"
    if [ "$_service_arch" = "x86_64" ]; then
        for _loader in "$MODULE_DIR"/bin/x86_64/loader*; do
            [ -f "$_loader" ] || continue
            _service_sync_binary "$_loader" "$ANCLI_DIR/bin/${_loader##*/}"
        done
    fi
elif [ -f "$MODULE_DIR/bin/proot" ]; then
    _service_sync_binary "$MODULE_DIR/bin/proot" "$ANCLI_DIR/bin/proot"
fi
[ -f "$ANCLI_DIR/bin/proot" ] && chmod 755 "$ANCLI_DIR/bin/proot"

# 3. 确保 ancli-core.py 可执行权限
[ -f "$ANCLI_DIR/bin/ancli-core.py" ] && chmod 755 "$ANCLI_DIR/bin/ancli-core.py"

# 4. 修复各类 AI Agent 凭证与共享技能目录属主（移交 UID 2000 并收紧为 u+rwX,go-rwx），
#    防止首次以 root 启动写入的令牌导致后续普通 shell 会话报 Permission denied。
for _conf in ".config" ".claude" ".codex" ".gemini" ".local" ".agents" ".dsh" ".grok" ".mimocode"; do
    _full="$ROOTFS/root/$_conf"
    if [ -d "$_full" ]; then
        chown -R 2000:2000 "$_full" 2>/dev/null || true
        chmod -R u+rwX,go-rwx "$_full" 2>/dev/null || true
    fi
done

# 5. 确保 PRoot 隔离用的 hosts 文件存在且可读
if [ ! -f "$ANCLI_DIR/hosts" ]; then
    printf '127.0.0.1 localhost\n::1 localhost ip6-localhost ip6-loopback\n' \
        > "$ANCLI_DIR/hosts"
fi
chmod 644 "$ANCLI_DIR/hosts" 2>/dev/null || true

# 5.1 清理旧版本遗留的假 bash 覆盖（不再覆盖宿主 /system/bin/bash，但保留 KSU/AP 动态 bin 中的工具包装器）
for _legacy_bin in "$MODULE_DIR/system/bin" /data/adb/ksu/bin /data/adb/ap/bin; do
    [ -d "$_legacy_bin" ] || continue
    if [ -f "$_legacy_bin/bash" ] && head -n 8 "$_legacy_bin/bash" 2>/dev/null | grep -q 'AnCLI AGY host bash compatibility\|AnCLI proot shim'; then
        rm -f "$_legacy_bin/bash" 2>/dev/null || true
    fi
done

# 6. 每次开机同步主入口与工具包装器至 $ANCLI_DIR/bin、模块 system/bin 及 /data/adb/{ksu,ap}/bin
mkdir -p "$MODULE_DIR/system/bin" 2>/dev/null || true
if [ -f "$MODULE_DIR/system/bin/ancli" ]; then
    rm -f "$ANCLI_DIR/bin/ancli" 2>/dev/null || true
    cp -f "$MODULE_DIR/system/bin/ancli" "$ANCLI_DIR/bin/ancli" 2>/dev/null || true
    chmod 755 "$ANCLI_DIR/bin/ancli" 2>/dev/null || true
    for INSTANT_BIN in /data/adb/ksu/bin /data/adb/ap/bin; do
        [ -d "$INSTANT_BIN" ] || continue
        rm -f "$INSTANT_BIN/ancli" 2>/dev/null || true
        cp -f "$MODULE_DIR/system/bin/ancli" "$INSTANT_BIN/ancli" 2>/dev/null || true
        chmod 755 "$INSTANT_BIN/ancli" 2>/dev/null || true
    done
fi
if [ -f "$MODULE_DIR/module.prop" ]; then
    cp -f "$MODULE_DIR/module.prop" "$ANCLI_DIR/module.prop" 2>/dev/null || true
    chmod 644 "$ANCLI_DIR/module.prop" 2>/dev/null || true
fi
for wrapper in "$ANCLI_DIR/bin/"*; do
    name="${wrapper##*/}"
    case "$name" in
        proot|loader|loader-*|ancli-core.py|ancli|ancli_env.sh|registry.json|installed.json|hosts) continue ;;
        git|bash|curl) continue ;;
        .*) continue ;;
    esac
    [ -f "$wrapper" ] || continue
    rm -f "$MODULE_DIR/system/bin/$name" 2>/dev/null || true
    cp -f "$wrapper" "$MODULE_DIR/system/bin/$name" 2>/dev/null || true
    chmod 755 "$MODULE_DIR/system/bin/$name" 2>/dev/null || true
    for INSTANT_BIN in /data/adb/ksu/bin /data/adb/ap/bin; do
        [ -d "$INSTANT_BIN" ] || continue
        rm -f "$INSTANT_BIN/$name" 2>/dev/null || true
        cp -f "$wrapper" "$INSTANT_BIN/$name" 2>/dev/null || true
        chmod 755 "$INSTANT_BIN/$name" 2>/dev/null || true
    done
done
for INSTANT_BIN in /data/adb/ksu/bin /data/adb/ap/bin; do
    [ -d "$INSTANT_BIN" ] || continue
    for shim in git curl; do
        if [ -f "$INSTANT_BIN/$shim" ] && head -n 2 "$INSTANT_BIN/$shim" 2>/dev/null | grep -q "AnCLI proot shim"; then
            rm -f "$INSTANT_BIN/$shim" 2>/dev/null || true
        fi
    done
done

# 7. 清理模块自身 system/bin 下可能残留的旧版宿主机 shim，防止挂载后全局劫持系统命令
for shim in git bash curl; do
    mod_shim="$MODULE_DIR/system/bin/$shim"
    if [ -f "$mod_shim" ] && grep -qE 'AnCLI proot shim|exec /data/adb/(ksu|ap)/bin/' "$mod_shim" 2>/dev/null; then
        rm -f "$mod_shim" 2>/dev/null && echo "AnCLI: removed stale module shim $mod_shim"
    fi
done

# 8. 启动 Android 宿主桥接守护服务（在 PRoot 外部真实执行，供容器内 Agent 通过 IPC 调用宿主命令）
_bridge_dir="$ANCLI_DIR/.bridge"
rm -rf "$_bridge_dir"
mkdir -p "$_bridge_dir/reqs"
chmod 777 "$_bridge_dir" "$_bridge_dir/reqs" 2>/dev/null || true
touch "$_bridge_dir/active"
chmod 644 "$_bridge_dir/active" 2>/dev/null || true

nohup /system/bin/sh -c '
    _b=/data/local/tmp/ancli/.bridge
    echo $$ > "$_b/pid"
    rm -f "$_b"/reqs/*.run "$_b"/exit_*.tmp 2>/dev/null || true
    while [ -f "$_b/active" ]; do
        for _req in "$_b"/reqs/req_*.sh; do
            [ -f "$_req" ] || continue
            mv "$_req" "${_req}.run" 2>/dev/null || continue
            _run="${_req}.run"
            _base="${_req##*/}"
            _id="${_base#req_}"
            _id="${_id%.sh}"
            _out="$_b/out_$_id"
            _err="$_b/err_$_id"
            _exit="$_b/exit_$_id"
            /system/bin/sh "$_run" > "$_out" 2> "$_err"
            _rc=$?
            printf "%s\n" "$_rc" > "$_exit.tmp" && mv -f "$_exit.tmp" "$_exit"
            rm -f "$_run"
        done
        /system/bin/sleep 0.1 2>/dev/null || sleep 1
    done
    rm -f "$_b/pid" "$_b"/reqs/*.run "$_b"/exit_*.tmp 2>/dev/null || true
' </dev/null >/dev/null 2>&1 &
