#!/system/bin/sh
# ============================================================
# AnCLI 宿主机环境桥接脚本 (ancli_env.sh)
# 职责：由各工具包装脚本在进入 PRoot 前 source 加载，完成动态库隔离、
#       环境变量修复、代理自动/手动继承、DNS 缓存探测、虚拟网卡绑定与权限修复。
# ============================================================

# 1. 首要步骤：剥离 Termux 或其他 Android Shell 遗留的 LD_LIBRARY_PATH / LD_PRELOAD。
#    若不优先清除，后续任何动态链接命令（getprop、dumpsys、ip、proot 等）都会加载宿主冲突库并崩溃。
unset LD_LIBRARY_PATH LD_PRELOAD

# 2. 容器内基础环境变量（所有受管工具均运行在 Ubuntu PRoot 客体中）
export PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin:/root/.local/bin:/data/adb/ksu/bin:/data/adb/ap/bin:/system/bin:/system/xbin
export TMPDIR=/tmp
export HOME=/root
export GODEBUG=netdns=go
# 禁用 io_uring：Android 内核/PRoot 环境下 uv 与 bun 开启 io_uring 易触发系统调用失败
export UV_USE_IO_URING=0
export BUN_FEATURE_FLAG_IO_URING=0

# 3. Locale 与终端类型设置
#    Ubuntu 24.04 恒定内置 C.UTF-8，可消除 Python/Node 的缺失 locale 警告并保证 UTF-8 文件名正常
export LANG=C.UTF-8
#    adb shell 或部分 su 环境不传 TERM，会导致 Ink/React TUI（mimo/opencode/claude）启动崩溃
export TERM="${TERM:-xterm-256color}"

# 4. 同步 Android 系统时区，确保容器内 git 提交与日志时间戳与本机一致
TZ_SYS=$(getprop persist.sys.timezone 2>/dev/null)
[ -n "$TZ_SYS" ] && export TZ="$TZ_SYS"

# 5. 提高文件描述符上限：Node/Bun TUI 常并发拉起大量 worker/LSP，Android 默认 1024 极易耗尽
ulimit -n 65535 2>/dev/null || ulimit -n 16384 2>/dev/null || true

# 6. 清除 Termux 注入的环境变量，防止容器内二进制误寻宿主机 Termux 路径
unset TERMUX_VERSION PREFIX TERMUX_APP_PID TERMUX__PREFIX TERMUX__ROOTFS_DIR TERMUX_APK_RELEASE TERMUX_IS_DEBUGGABLE_BUILD TERMUX_MAIN_PACKAGE_FORMAT TERMUX__SE_PROCESS_CONTEXT TERMUX_APP__DATA_DIR TERMUX_APP__LEGACY_DATA_DIR TERMUX_APP__SE_INFO TERMUX_APP__SE_FILE_CONTEXT TERMUX__HOME

# 7. 修复 Git "dubious ownership" 报错：
#    /sdcard 下的文件属主为 Android UID，容器内不存在对应用户，Git >= 2.35 默认拒绝操作。
#    通过环境变量全局放行 safe.directory=*（容器本身处于无特权沙箱内，可接受该权衡）。
# dsh removes *KEY* from child environments. An indexed Git override then
# leaves COUNT=1 without KEY_0 and even git ls-remote fails before networking.
# Use Git's single-variable -c encoding, preserving caller-supplied options.
if [ "${GIT_CONFIG_COUNT:-}" = 1 ] && [ "${GIT_CONFIG_KEY_0:-}" = safe.directory ] && [ "${GIT_CONFIG_VALUE_0:-}" = '*' ]; then
    unset GIT_CONFIG_COUNT GIT_CONFIG_KEY_0 GIT_CONFIG_VALUE_0
fi
case "${GIT_CONFIG_PARAMETERS:-}" in
    *"'safe.directory'='*'"*) ;;
    *) export GIT_CONFIG_PARAMETERS="${GIT_CONFIG_PARAMETERS:+$GIT_CONFIG_PARAMETERS }'safe.directory'='*'" ;;
esac

# 8. Fcitx5 中文输入法环境变量集成
export GTK_IM_MODULE=fcitx
export QT_IM_MODULE=fcitx
export XMODIFIERS=@im=fcitx

# Do not inherit a stale npm proxy from the root shell. npm's fetch stack does
# not consistently honor plain HTTP_PROXY in every packaged Node/npm version.
unset npm_config_proxy npm_config_https_proxy NPM_CONFIG_PROXY NPM_CONFIG_HTTPS_PROXY

# 9. 读取 AnCLI 全局代理配置（/root/.ancli-config.json），按模式分发处理：
#    - direct：强制直连，清空代理变量（跳过慢速 dumpsys 探测）
#    - manual：使用配置的 proxy_url（跳过系统探测）
#    - system（默认）：探测 Android 系统代理（每次核对默认网络，探测不可用时使用近期缓存）
_ancli_env_json_read_key() {
    _aej_file="$1"
    _aej_key="$2"
    [ -n "$_aej_key" ] && [ -f "$_aej_file" ] || return 1
    LC_ALL=C awk -v target="$_aej_key" '
    BEGIN {
        for (i = 0; i < 10; i++) hex[sprintf("%d", i)] = i
        hex["a"] = 10; hex["b"] = 11; hex["c"] = 12; hex["d"] = 13; hex["e"] = 14; hex["f"] = 15
        hex["A"] = 10; hex["B"] = 11; hex["C"] = 12; hex["D"] = 13; hex["E"] = 14; hex["F"] = 15
        bom = sprintf("%c%c%c", 239, 187, 191)
        buf = ""
    }
    {
        if (NR == 1) {
            if (substr($0, 1, 3) == bom) $0 = substr($0, 4)
            buf = $0
        } else {
            buf = buf "\n" $0
        }
    }
    function skip_ws(b, p, n,    c) {
        while (p <= n) {
            c = substr(b, p, 1)
            if (c == " " || c == "\t" || c == "\r" || c == "\n") p++
            else break
        }
        return p
    }
    function read_str(b, p, n,    c, r, h1, h2, h3, h4, cp) {
        p++
        r = ""
        while (p <= n) {
            c = substr(b, p, 1)
            if (c == "\"") {
                _rs_next = p + 1
                _rs_val = r
                return 1
            }
            if (c == "\\") {
                p++
                if (p > n) return 0
                c = substr(b, p, 1)
                if (c == "\"" || c == "\\" || c == "/") r = r c
                else if (c == "b") r = r "\b"
                else if (c == "f") r = r "\f"
                else if (c == "n") r = r "\n"
                else if (c == "r") r = r "\r"
                else if (c == "t") r = r "\t"
                else if (c == "u" && p + 4 <= n) {
                    h1 = substr(b, p + 1, 1); h2 = substr(b, p + 2, 1)
                    h3 = substr(b, p + 3, 1); h4 = substr(b, p + 4, 1)
                    if ((h1 in hex) && (h2 in hex) && (h3 in hex) && (h4 in hex)) {
                        cp = hex[h1] * 4096 + hex[h2] * 256 + hex[h3] * 16 + hex[h4]
                        if (cp >= 1 && cp < 128) r = r sprintf("%c", cp)
                        else if (cp >= 128 && cp < 2048) r = r sprintf("%c%c", 192 + int(cp / 64), 128 + (cp % 64))
                        else if (cp >= 2048) r = r sprintf("%c%c%c", 224 + int(cp / 4096), 128 + (int(cp / 64) % 64), 128 + (cp % 64))
                        p += 4
                    } else {
                        r = r "\\u"
                    }
                } else {
                    r = r "\\" c
                }
                p++
                continue
            }
            r = r c
            p++
        }
        return 0
    }
    END {
        n = length(buf)
        p = skip_ws(buf, 1, n)
        if (p > n || substr(buf, p, 1) != "{") exit 1
        depth = 0
        expect_key = 0
        while (p <= n) {
            p = skip_ws(buf, p, n)
            if (p > n) break
            c = substr(buf, p, 1)
            if (c == "{") {
                depth++
                if (depth == 1) expect_key = 1
                p++
            } else if (c == "}") {
                depth--
                if (depth <= 0) break
                expect_key = 0
                p++
            } else if (c == "[") {
                depth++
                expect_key = 0
                p++
            } else if (c == "]") {
                depth--
                expect_key = 0
                p++
            } else if (c == ",") {
                if (depth == 1) expect_key = 1
                p++
            } else if (c == "\"") {
                if (!read_str(buf, p, n)) exit 1
                str_val = _rs_val
                p = _rs_next
                if (depth == 1 && expect_key) {
                    p = skip_ws(buf, p, n)
                    if (p <= n && substr(buf, p, 1) == ":") {
                        p++
                        p = skip_ws(buf, p, n)
                        if (p <= n && substr(buf, p, 1) == "\"") {
                            if (!read_str(buf, p, n)) exit 1
                            if (str_val == target) {
                                printf "%s\n", _rs_val
                                exit 0
                            }
                            p = _rs_next
                            expect_key = 0
                        } else {
                            if (str_val == target) {
                                if (substr(buf, p, 4) == "null") {
                                    printf "\n"
                                    exit 0
                                }
                                exit 1
                            }
                            expect_key = 0
                        }
                    } else {
                        expect_key = 0
                    }
                }
            } else {
                expect_key = 0
                p++
            }
        }
        exit 1
    }' "$_aej_file" 2>/dev/null
}

ANCLI_CONFIG="/data/local/tmp/ancli/rootfs/root/.ancli-config.json"
ANCLI_PROXY_URL=""
ANCLI_PROXY_MODE="system"
if [ -f "$ANCLI_CONFIG" ]; then
    ANCLI_PROXY_URL=$(_ancli_env_json_read_key "$ANCLI_CONFIG" proxy_url || true)
    ANCLI_PROXY_MODE=$(_ancli_env_json_read_key "$ANCLI_CONFIG" proxy_mode || true)
    [ -n "$ANCLI_PROXY_MODE" ] || ANCLI_PROXY_MODE="system"
fi
unset -f _ancli_env_json_read_key 2>/dev/null || true

# Rebuild proxy variables on every source, including a switch away from Wi-Fi.
unset http_proxy https_proxy all_proxy HTTP_PROXY HTTPS_PROXY ALL_PROXY
export no_proxy="localhost,127.0.0.1,::1,0.0.0.0"
export NO_PROXY="$no_proxy"
if [ "$ANCLI_PROXY_MODE" = "manual" ]; then
    if [ -n "$ANCLI_PROXY_URL" ]; then
        export http_proxy="$ANCLI_PROXY_URL" https_proxy="$ANCLI_PROXY_URL" all_proxy="$ANCLI_PROXY_URL"
        export HTTP_PROXY="$ANCLI_PROXY_URL" HTTPS_PROXY="$ANCLI_PROXY_URL" ALL_PROXY="$ANCLI_PROXY_URL"
    fi
elif [ "$ANCLI_PROXY_MODE" != "direct" ]; then
    PROXY_CACHE="/data/local/tmp/ancli/.proxy_cache"
    PROXY_LAST="/data/local/tmp/ancli/.proxy_cache_last"
    PROXY_HOST=""
    PROXY_PORT=""
    _proxy_probe_ok=0
    ANCLI_VPN_STATE="unknown"
    # Android's explicit HTTP proxy setting, active VPN proxy (e.g. v2rayNG/Clash
    # where Active default network stays on the underlying Wi-Fi/cellular), and
    # active physical network proxy are distinct sources.
    _proxy_setting=$(settings get global http_proxy 2>/dev/null | head -n 1 | tr -d '\r')
    case "$_proxy_setting" in
        ''|null|:0|0.0.0.0:0|*[!a-zA-Z0-9.:-]*|:*|*:|*:*:*) ;;
        *:*)
            _proxy_candidate_host=${_proxy_setting%:*}
            _proxy_candidate_port=${_proxy_setting##*:}
            case "$_proxy_candidate_port" in ''|0|*[!0-9]*) ;; *) PROXY_HOST="$_proxy_candidate_host"; PROXY_PORT="$_proxy_candidate_port" ;; esac
            ;;
    esac
    if [ -z "$PROXY_HOST" ]; then
        _dumpsys_probe=$(dumpsys connectivity 2>/dev/null | awk '
            { gsub(/\r/, "") }
            /Active default network:/ { active = $NF; id = ""; is_vpn = 0; under = ""; seen = 1; next }
            /NetworkAgentInfo|NetworkProviders/ { seen = 1 }
            /NetworkAgentInfo/ {
                has_net = 1
                id = $0
                sub(/^.*network\{/, "", id)
                sub(/\}.*/, "", id)
                is_vpn = ($0 ~ /ni\{VPN CONNECTED/ || $0 ~ /Transports: (VPN([| \t]|$)|[A-Z_]+\|VPN([| \t]|$))/) ? 1 : 0
                if (is_vpn) any_vpn = 1
                under = ""
                if (match($0, /underlying\{\[[^]]*\]\}/)) {
                    under = substr($0, RSTART + 12, RLENGTH - 14)
                }
            }
            /[Hh][Tt][Tt][Pp][Pp][Rr][Oo][Xx][Yy]:[[:space:]]*\[[^] ]+\]/ {
                if ($0 ~ /[Hh][Tt][Tt][Pp][Pp][Rr][Oo][Xx][Yy]:[[:space:]]*\[null\]/) next
                if (!first) first = $0
                if (id ~ /^[0-9]+$/) {
                    proxies[id] = $0
                    if (is_vpn) {
                        if (!vpn_first) vpn_first = $0
                        if (active ~ /^[0-9]+$/ && under != "") {
                            n = split(under, uarr, /[, \t]+/)
                            for (i = 1; i <= n; i++) if (uarr[i] == active) vpn_active = $0
                        }
                    }
                }
            }
            END {
                if (vpn_active != "") print vpn_active
                else if (vpn_first != "") print vpn_first
                else if (active == "" && first) print first
                else if (active in proxies) print proxies[active]
                if (any_vpn) print "__ANCLI_VPN_CONNECTED__"
                else if (has_net) print "__ANCLI_VPN_NOT_DETECTED__"
                if (seen) print "__ANCLI_CONN_SEEN__"
            }
        ')
        case "$_dumpsys_probe" in
            *__ANCLI_CONN_SEEN__*) _proxy_probe_ok=1 ;;
        esac
        case "$_dumpsys_probe" in
            *__ANCLI_VPN_CONNECTED__*) ANCLI_VPN_STATE="connected" ;;
            *__ANCLI_VPN_NOT_DETECTED__*) ANCLI_VPN_STATE="not_detected" ;;
        esac
        PROXY_INFO=$(printf '%s\n' "$_dumpsys_probe" | grep -v '^__ANCLI_' | head -n 1)
        if [ -n "$PROXY_INFO" ]; then
            PROXY_HOST=$(printf '%s\n' "$PROXY_INFO" | sed -n 's/.*[Hh][Tt][Tt][Pp][Pp][Rr][Oo][Xx][Yy]:[[:space:]]*\[\([^] ]*\)\].*/\1/p')
            PROXY_PORT=$(printf '%s\n' "$PROXY_INFO" | sed -ne 's/.*[Hh][Tt][Tt][Pp][Pp][Rr][Oo][Xx][Yy]:[[:space:]]*\[[^]]*\][[:space:]]*\([0-9]*\).*/\1/p')
            case "$PROXY_HOST" in ''|null) PROXY_HOST="" ;; esac
            case "$PROXY_PORT" in ''|0|*[!0-9]*) PROXY_PORT="" ;; esac
            [ -n "$PROXY_HOST" ] && [ -n "$PROXY_PORT" ] || { PROXY_HOST=""; PROXY_PORT=""; }
        fi
    fi
    if [ -n "$PROXY_HOST" ] && [ -n "$PROXY_PORT" ]; then
        mkdir -p /data/local/tmp/ancli 2>/dev/null || true
        # Publish complete records even when status and downloads start together.
        for _cache in "$PROXY_CACHE" "$PROXY_LAST"; do
            if printf '%s %s %s\n' "$PROXY_HOST" "$PROXY_PORT" "$(date +%s 2>/dev/null || echo 0)" > "$_cache.$$" 2>/dev/null; then
                chmod 644 "$_cache.$$" && mv -f "$_cache.$$" "$_cache" || rm -f "$_cache.$$"
            fi
        done
    elif [ "$_proxy_probe_ok" -eq 1 ]; then
        # dumpsys connectivity succeeded and confirmed no system proxy is active;
        # clear stale caches so switching off proxy / changing Wi-Fi takes effect immediately.
        rm -f "$PROXY_CACHE" "$PROXY_LAST" 2>/dev/null || true
    fi
    if [ -z "$PROXY_HOST" ] && [ "$_proxy_probe_ok" -eq 0 ] && [ -f "$PROXY_LAST" ]; then
        read -r LAST_HOST LAST_PORT LAST_TS < "$PROXY_LAST" 2>/dev/null
        case "$LAST_TS" in
            ''|*[!0-9]*) LAST_TS=0 ;;
        esac
        _last_now=$(date +%s 2>/dev/null || echo 0)
        case "$_last_now" in
            ''|*[!0-9]*) _last_now=0 ;;
        esac
        _last_age=$((_last_now - LAST_TS))
        if [ -n "$LAST_HOST" ] && [ -n "$LAST_PORT" ] && [ "$_last_now" -gt 0 ] && [ "$LAST_TS" -gt 0 ] && [ "$_last_age" -ge 0 ] && [ "$_last_age" -lt 3600 ]; then
            PROXY_HOST="$LAST_HOST"
            PROXY_PORT="$LAST_PORT"
            echo "[AnCLI] System proxy probe unavailable; reusing recent $PROXY_HOST:$PROXY_PORT." >&2
        fi
    fi
    if [ -n "$PROXY_HOST" ] && [ -n "$PROXY_PORT" ]; then
        export http_proxy="http://$PROXY_HOST:$PROXY_PORT"
        export https_proxy="http://$PROXY_HOST:$PROXY_PORT"
        export all_proxy="http://$PROXY_HOST:$PROXY_PORT"
        export HTTP_PROXY="http://$PROXY_HOST:$PROXY_PORT"
        export HTTPS_PROXY="http://$PROXY_HOST:$PROXY_PORT"
        export ALL_PROXY="http://$PROXY_HOST:$PROXY_PORT"
    fi
fi

# Make npm registry/package downloads follow the same effective HTTP proxy as
# curl and pip. In direct mode both variables remain absent by design.
if [ -n "${https_proxy:-${http_proxy:-}}" ]; then
    export npm_config_proxy="${http_proxy:-$https_proxy}"
    export npm_config_https_proxy="${https_proxy:-$http_proxy}"
fi

# WebUI reads the same environment as new download commands, before DNS setup.
if [ "${ANCLI_PROXY_ONLY:-0}" = 1 ]; then return 0; fi

# 10. 容器 DNS 解析器探测与缓存（每小时刷新一次）
#     glibc 容器内部无法执行 Android 的 getprop/dumpsys，因此由宿主机侧探出真实 DNS
#     并写入 .dns_cache，供 `ancli repair` 与 `_write_resolv_conf()` 读取。
DNS_CACHE="/data/local/tmp/ancli/.dns_cache"
_dns_refresh=1
if [ -f "$DNS_CACHE" ]; then
    read -r _dns_ts _ < "$DNS_CACHE" 2>/dev/null
    case "$_dns_ts" in
        ''|*[!0-9]*) _dns_ts=0 ;;
    esac
    _dns_now=$(date +%s 2>/dev/null || echo 0)
    if [ "$_dns_now" -gt 0 ] && [ "$_dns_ts" -gt 0 ]; then
        _dns_age=$((_dns_now - _dns_ts))
        [ "$_dns_age" -ge 0 ] && [ "$_dns_age" -lt 3600 ] && _dns_refresh=0
    fi
fi
if [ "$_dns_refresh" -eq 1 ]; then
    _dns_list=""
    for _dns_prop in net.dns1 net.dns2; do
        _dns_val=$(getprop "$_dns_prop" 2>/dev/null)
        case "$_dns_val" in
            ''|0.*|*[!0-9.]*) continue ;;
        esac
        case " $_dns_list " in
            *" $_dns_val "*) continue ;;
        esac
        _dns_list="$_dns_list $_dns_val"
    done
    if [ -z "${_dns_list// /}" ]; then
        # 新版 Android 将按网络隔离的 DNS 存放在 dumpsys connectivity 的 DnsAddresses 中
        _dns_list=$(dumpsys connectivity 2>/dev/null | grep -o 'DnsAddresses: \[[^]]*\]' | head -n 1 \
            | tr ',' '\n' | grep -oE '[0-9]{1,3}(\.[0-9]{1,3}){3}' | head -n 3 \
            | while read -r _dns_ip; do printf ' %s' "$_dns_ip"; done)
    fi
    _dns_list=$(echo "$_dns_list" | tr -s ' ')
    if [ -n "${_dns_list// /}" ]; then
        mkdir -p /data/local/tmp/ancli 2>/dev/null || true
        printf '%s%s\n' "$(date +%s 2>/dev/null || echo 0)" "$_dns_list" > "$DNS_CACHE" 2>/dev/null || true
        chmod 644 "$DNS_CACHE" 2>/dev/null || true
    fi
fi

# 11. 为 Go 程序（如 agy）预绑定 Clash TUN 虚拟 IP 段 (198.18.0.10~25) 到 lo 回环网卡，
#     防止 Go runtime 在遍历/绑定 TUN 虚拟地址时触发 socket bind 崩溃。
#     仅在尚未绑定过时执行循环，避免每次启动产生 16 次无效的 ip addr add 调用。
if ! ip addr show dev lo 2>/dev/null | grep -q "198\.18\.0\."; then
    for i in $(seq 10 25); do
        ip addr add 198.18.0.$i/32 dev lo 2>/dev/null || true
    done
fi

# 12. 修复凭证与配置目录顶层权限，确保普通 shell 用户（uid 2000）可进入与读写。
# 全量递归维护由 service.sh 与 ancli repair 负责，避免每次命令启动执行深度文件树递归扫描导致磁盘 I/O 阻塞。
ROOTFS="/data/local/tmp/ancli/rootfs"
# ubuntu-base 默认 /root 为 0700，必须放宽到 755 以便非 root 包装器进入目录
chmod 755 "$ROOTFS/root" 2>/dev/null || true
# 将凭证目录顶层移交 uid 2000 并收紧为仅属主可读写（u+rwX,go-rwx），root 仍可正常访问且其他 App 无法窃取 OAuth 令牌
for _conf_dir in /root/.config /root/.claude /root/.codex /root/.gemini /root/.local /root/.agents /root/.dsh /root/.grok /root/.mimocode; do
    if [ -d "$ROOTFS$_conf_dir" ]; then
        chown 2000:2000 "$ROOTFS$_conf_dir" 2>/dev/null || true
        chmod u+rwX,go-rwx "$ROOTFS$_conf_dir" 2>/dev/null || true
    fi
done
