#!/system/bin/sh
# Sourced by installer scripts. Android VPNs need not expose an HTTP proxy;
# never claim their absence means the device has no network.
ancli_install_network() {
    _ancli_mode="${1:-system}"
    _ancli_manual="${2:-}"
    _ancli_candidate=""
    _ancli_host=""
    _ancli_port=""
    _ancli_proxy=""
    _ancli_probe_ok=0
    unset http_proxy https_proxy all_proxy HTTP_PROXY HTTPS_PROXY ALL_PROXY npm_config_proxy npm_config_https_proxy NPM_CONFIG_PROXY NPM_CONFIG_HTTPS_PROXY
    case "$_ancli_mode" in
        direct)
            export no_proxy="localhost,127.0.0.1,::1,0.0.0.0" NO_PROXY="localhost,127.0.0.1,::1,0.0.0.0"
            echo ">> 网络：直连模式。"
            return 0 ;;
        manual) _ancli_candidate="$_ancli_manual" ;;
        *)
            _ancli_setting=$(settings get global http_proxy 2>/dev/null | head -n 1 | tr -d '\r')
            case "$_ancli_setting" in
                ''|null|:0|0.0.0.0:0|*[!a-zA-Z0-9.:-]*|:*|*:|*:*:*) ;;
                *:*) _ancli_candidate="$_ancli_setting" ;;
            esac
            if [ -z "$_ancli_candidate" ]; then
                _ancli_dumpsys=$(dumpsys connectivity 2>/dev/null | awk '
                    { gsub(/\r/, "") }
                    /Active default network:/ { active = $NF; id = ""; is_vpn = 0; under = ""; seen = 1; next }
                    /NetworkAgentInfo|NetworkProviders/ { seen = 1 }
                    /NetworkAgentInfo/ {
                        id = $0
                        sub(/^.*network\{/, "", id)
                        sub(/\}.*/, "", id)
                        is_vpn = ($0 ~ /ni\{VPN CONNECTED/ || $0 ~ /Transports: (VPN([| \t]|$)|[A-Z_]+\|VPN([| \t]|$))/) ? 1 : 0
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
                        if (seen) print "__ANCLI_CONN_SEEN__"
                    }
                ')
                case "$_ancli_dumpsys" in
                    *__ANCLI_CONN_SEEN__*) _ancli_probe_ok=1 ;;
                esac
                _ancli_info=$(printf '%s\n' "$_ancli_dumpsys" | grep -v '^__ANCLI_CONN_SEEN__$' | head -n 1)
                if [ -n "$_ancli_info" ]; then
                    _ancli_host=$(printf '%s\n' "$_ancli_info" | sed -n 's/.*[Hh][Tt][Tt][Pp][Pp][Rr][Oo][Xx][Yy]:[[:space:]]*\[\([^] ]*\)\].*/\1/p')
                    _ancli_port=$(printf '%s\n' "$_ancli_info" | sed -n 's/.*[Hh][Tt][Tt][Pp][Pp][Rr][Oo][Xx][Yy]:[[:space:]]*\[[^]]*\][[:space:]]*\([0-9][0-9]*\).*/\1/p')
                    case "$_ancli_host" in ''|null) _ancli_host="" ;; esac
                    case "$_ancli_port" in ''|0|*[!0-9]*) _ancli_port="" ;; esac
                    [ -n "$_ancli_host" ] && [ -n "$_ancli_port" ] && _ancli_candidate="$_ancli_host:$_ancli_port" || { _ancli_host=""; _ancli_port=""; }
                fi
            fi
            ;;
    esac
    if [ -z "$_ancli_candidate" ]; then
        export no_proxy="localhost,127.0.0.1,::1,0.0.0.0" NO_PROXY="localhost,127.0.0.1,::1,0.0.0.0"
        if [ "$_ancli_mode" = manual ]; then
            if [ "${ANCLI_SKIP_PROXY_CONNECTIVITY_TEST:-0}" = 1 ] || [ "${ANCLI_ALLOW_EMPTY_MANUAL_PROXY:-0}" = 1 ]; then
                return 0
            fi
            echo ">> 网络：手动代理未配置，无法使用代理。"
            return 1
        fi
        echo ">> 网络：未发现系统 HTTP 代理；使用设备当前网络（VPN 仍可能生效）。"
        return 0
    fi
    _ancli_scheme="http"
    case "$_ancli_candidate" in
        http://*) _ancli_scheme="http"; _ancli_address=${_ancli_candidate#http://} ;;
        https://*) _ancli_scheme="https"; _ancli_address=${_ancli_candidate#https://} ;;
        *) _ancli_address=$_ancli_candidate ;;
    esac
    _ancli_address=${_ancli_address%/}
    # Accept host:port only. Do not evaluate configuration or print credentials.
    case "$_ancli_address" in
        ''|*[!a-zA-Z0-9.:-]*|:*|*:|*:*:*) echo ">> 网络：代理地址不受支持，请在 WebUI 中检查配置。"; return 1 ;;
        *:*) ;;
        *) echo ">> 网络：代理地址无效。"; return 1 ;;
    esac
    _ancli_host=${_ancli_address%:*}; _ancli_port=${_ancli_address##*:}
    case "$_ancli_port" in ''|*[!0-9]*) echo ">> 网络：代理端口无效。"; return 1 ;; esac
    if [ -z "$_ancli_host" ] || [ "$_ancli_host" = "null" ] || [ "${#_ancli_port}" -gt 5 ] || [ "$_ancli_port" -lt 1 ] || [ "$_ancli_port" -gt 65535 ]; then
        echo ">> 网络：代理地址无效。"; return 1
    fi
    _ancli_proxy="${_ancli_scheme}://$_ancli_host:$_ancli_port"
    export http_proxy="$_ancli_proxy" https_proxy="$_ancli_proxy" HTTP_PROXY="$_ancli_proxy" HTTPS_PROXY="$_ancli_proxy" npm_config_proxy="$_ancli_proxy" npm_config_https_proxy="$_ancli_proxy"
    unset all_proxy ALL_PROXY
    export no_proxy="localhost,127.0.0.1,::1,0.0.0.0" NO_PROXY="localhost,127.0.0.1,::1,0.0.0.0"
    [ "${ANCLI_NETWORK_VERBOSE:-0}" = 1 ] && echo ">> HTTP 代理：$_ancli_proxy"
    if [ "${ANCLI_SKIP_PROXY_CONNECTIVITY_TEST:-0}" = 1 ]; then
        echo ">> 网络：已识别 HTTP 代理；快速识别模式未测试连通性。"
        return 0
    fi
    echo ">> 网络：已检测 HTTP 代理，正在测试连接..."
    if command -v curl >/dev/null 2>&1; then
        if curl -fsSI --proxy "$_ancli_proxy" --connect-timeout 4 --max-time "${ANCLI_PROXY_TEST_TIMEOUT:-8}" "${ANCLI_PROXY_TEST_URL:-https://mirrors.tuna.tsinghua.edu.cn/}" >/dev/null 2>&1; then
            echo ">> 网络：代理连接测试成功。"
        else
            echo ">> 网络：代理连接测试失败，将继续尝试下载；请检查代理监听和网络。"
        fi
    else
        echo ">> 网络：系统没有 curl，无法预检代理，将直接尝试下载。"
    fi
    return 0
}

# Inspect connected NetworkAgentInfo records without copying full dumpsys output into
# argv (Android dumpsys connectivity often exceeds ARG_MAX /bin/printf limits).
ancli_detect_vpn() {
    _vpn_state=$(dumpsys connectivity 2>/dev/null | awk '
        /NetworkAgentInfo/ {
            found = 1
            if ($0 ~ /ni\{VPN CONNECTED/ || $0 ~ /Transports: (VPN([| \t]|$)|[A-Z_]+\|VPN([| \t]|$))/) {
                vpn = 1
            }
        }
        END {
            if (vpn) print "connected"
            else if (found) print "not_detected"
            else print "unknown"
        }
    ') || _vpn_state="unknown"
    [ -n "$_vpn_state" ] || _vpn_state="unknown"
    printf 'ANCLI_VPN=%s\n' "$_vpn_state"
}

_ancli_run_curl_head() {
    _arc_url="$1"
    if command -v curl >/dev/null 2>&1; then
        if [ -n "${_ancli_proxy:-}" ]; then
            curl -fsSIL -A "Mozilla/5.0" --max-redirs 2 --proxy "$_ancli_proxy" --connect-timeout 4 --max-time 6 "$_arc_url" >/dev/null 2>&1
        else
            curl -fsSIL -A "Mozilla/5.0" --max-redirs 2 --noproxy '*' --connect-timeout 4 --max-time 6 "$_arc_url" >/dev/null 2>&1
        fi
        return $?
    fi
    if [ -n "${ANCLI_DIR:-}" ] && [ -x "$ANCLI_DIR/bin/proot" ] && [ -f "$ANCLI_DIR/rootfs/usr/bin/curl" ]; then
        if [ -n "${_ancli_proxy:-}" ]; then
            "$ANCLI_DIR/bin/proot" -r "$ANCLI_DIR/rootfs" -b /dev -b /proc -b /sys /usr/bin/env PATH=/usr/bin:/bin /usr/bin/curl -fsSIL -A "Mozilla/5.0" --max-redirs 2 --proxy "$_ancli_proxy" --connect-timeout 4 --max-time 6 "$_arc_url" >/dev/null 2>&1
        else
            "$ANCLI_DIR/bin/proot" -r "$ANCLI_DIR/rootfs" -b /dev -b /proc -b /sys /usr/bin/env PATH=/usr/bin:/bin /usr/bin/curl -fsSIL -A "Mozilla/5.0" --max-redirs 2 --noproxy '*' --connect-timeout 4 --max-time 6 "$_arc_url" >/dev/null 2>&1
        fi
        return $?
    fi
    return 127
}

# A successful HTTPS request verifies reachability for this execution context,
# not whether all traffic uses a VPN or which upstream proxy handled it.
ancli_probe_route() {
    _route_target="${ANCLI_ROUTE_TEST_URL:-https://mirrors.tuna.tsinghua.edu.cn/}"
    if command -v curl >/dev/null 2>&1; then
        if curl -fsSI --noproxy '*' --connect-timeout 3 --max-time 5 "$_route_target" >/dev/null 2>&1; then echo 'ANCLI_ROUTE=reachable'; else echo 'ANCLI_ROUTE=failed'; fi
    elif [ -n "${ANCLI_DIR:-}" ] && [ -x "$ANCLI_DIR/bin/proot" ] && [ -f "$ANCLI_DIR/rootfs/usr/bin/curl" ]; then
        if "$ANCLI_DIR/bin/proot" -r "$ANCLI_DIR/rootfs" -b /dev -b /proc -b /sys /usr/bin/env PATH=/usr/bin:/bin /usr/bin/curl -fsSI --noproxy '*' --connect-timeout 3 --max-time 5 "$_route_target" >/dev/null 2>&1; then echo 'ANCLI_ROUTE=reachable'; else echo 'ANCLI_ROUTE=failed'; fi
    else
        echo 'ANCLI_ROUTE=unknown'
    fi
}

# Probe target sites concurrently over HTTPS via the active proxy (or direct/VPN
# when no HTTP proxy is configured), because HTTP proxies and Fake-IP TUNs do
# not forward ICMP echo requests (`ping`).
ancli_probe_ping_sites() (
    _has_curl=0
    if command -v curl >/dev/null 2>&1 || { [ -n "${ANCLI_DIR:-}" ] && [ -x "$ANCLI_DIR/bin/proot" ] && [ -f "$ANCLI_DIR/rootfs/usr/bin/curl" ]; }; then
        _has_curl=1
    elif ! command -v ping >/dev/null 2>&1 || ! command -v timeout >/dev/null 2>&1; then
        echo 'ANCLI_PING=unavailable'
        return 0
    fi
    _ping_dir=$(mktemp -d "${ANCLI_DIR:-/tmp}/.netprobe.XXXXXX") || { echo 'ANCLI_PING=unavailable'; return 0; }
    trap 'rm -f "$_ping_dir/baidu" "$_ping_dir/qq" "$_ping_dir/google" "$_ping_dir/cloudflare"; rmdir "$_ping_dir" 2>/dev/null || true' EXIT HUP INT TERM
    _ping_site() {
        if [ "$_has_curl" = 1 ]; then
            if _ancli_run_curl_head "$3"; then echo ok > "$_ping_dir/$1"; else echo failed > "$_ping_dir/$1"; fi
        else
            if timeout 4 ping -c 1 -W 2 "$2" >/dev/null 2>&1; then echo ok > "$_ping_dir/$1"; else echo failed > "$_ping_dir/$1"; fi
        fi
    }
    _ping_site baidu www.baidu.com https://www.baidu.com/ &
    _ping_site qq www.qq.com https://www.qq.com/ &
    _ping_site google www.google.com https://www.google.com/generate_204 &
    _ping_site cloudflare www.cloudflare.com https://cp.cloudflare.com/ &
    wait
    for _ping_name in baidu qq google cloudflare; do
        _ping_value=$(cat "$_ping_dir/$_ping_name" 2>/dev/null || echo unknown)
        printf 'ANCLI_PING_%s=%s\n' "$_ping_name" "$_ping_value"
    done
)
