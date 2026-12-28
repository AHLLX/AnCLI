## v1.3.0 (2026-12-29)

汇总自 `v1.2.678` 正式版以来的全部稳定改进（含 `v1.2.679-beta` 至 `v1.2.688-beta`）：

### 网络、系统代理与 VPN

- 统一宿主、模块更新器、容器安装器与 PRoot 的代理探测与路由：按 `settings global http_proxy` → 已连接 VPN 有效 `HttpProxy`（如 v2rayNG / Clash `127.0.0.1:10808`，优先匹配 `underlying` 含当前默认网络）→ 当前默认网络 `HttpProxy` 的优先级解析，兼容 CRLF 输出并忽略 `[null]` 占位代理。
- 确认无代理时立即清理两份代理缓存与继承的 HTTP/HTTPS/ALL/npm 代理变量，仅在系统探测不可用时回退一小时内缓存；修复 `install-network.sh` 忽略默认网络及 `network-test` 回写旧缓存的问题。
- 开机保留一小时内代理回退缓存，避免网络初始化早期误退回直连；移除 `container status` 与 `module-update.sh` 重复代理探测并保持 `container-config.json` 覆盖一致。

### WebUI 交互与自动升级

- 首屏直接复用入口探测返回的代理状态立即显示地址，并在后台执行带超时的连通性校验；修复未验证代理徽章误显已验证态的问题。
- 前台自动感知系统 VPN 与代理变化：监听 `visibilitychange`、`focus`、`online` 与 `navigator.connection` `change`，并在前台每 `2.5s` 检查轻量 `/proc/net/dev` 与 `settings global http_proxy` 指纹（未变化不触发 `dumpsys`/`curl`，切后台自动停止）；纯 TUN 模式 VPN 也可显示「VPN 已连接」。
- 修复 WebUI 内「下载并安装」附加不支持参数导致下载失败，以及自动安装仍等待物理音量键确认导致超时的问题：改由 5 分钟有效且绑定 `versionCode` 的一次性 `.webui_upgrade` 标记自动走安全“保留数据并修补”路径（管理器手动刷入仍保留音量键交互）。
- 优化 WebUI 浅色/深色主题、平板横屏紧凑双列卡片、手机双列/单行布局切换、应用图标分类日志、通知铃铛收敛及「更多」菜单卸载入口；修复「正式主线 / Beta 预览」通道切换延迟与回弹。

## v1.2.688-beta (2026-12-29)

- 优化从右上角控制中心/快捷设置直接开关系统 VPN 时的代理刷新体验：前台停留时监听 `focus` 与 `navigator.connection` `change` 事件，并每 `2.5s` 检查一次轻量的 `/proc/net/dev` 网卡列表与 `settings global http_proxy` 指纹（未变化时不调用 `dumpsys` 与 `curl`，切后台立即停止）；仅当实际模式、地址或 VPN 状态变化时才刷新徽章并后台验证。

## v1.2.687-beta (2026-12-29)

- 修复 Android 系统 VPN（如 v2rayNG/Clash）连接时 `Active default network` 仍停留在底层 Wi-Fi 导致忽略 VPN `HttpProxy`（如 `127.0.0.1:10808`）的问题：`ancli_env.sh` 与 `install-network.sh` 现优先选用已连接 VPN 的有效 `HttpProxy`（优先匹配 `underlying` 含当前默认网络的 VPN），忽略 `[null]` 占位代理，断开后自动回落当前默认网络。
- `ancli_env.sh` 在同一次 `dumpsys` 中同步导出 `ANCLI_VPN_STATE`，WebUI 切回或刷新页面时纯 TUN 模式系统 VPN 也可直接显示「VPN 已连接」。

## v1.2.686-beta (2026-12-29)

- 修复 WebUI 内点击「下载并安装」后仍等待物理音量键确认导致自动安装超时的问题：WebUI 调用 `ksud module install` 前写入 5 分钟有效且绑定 `versionCode` 的一次性标记 `/data/local/tmp/ancli/.webui_upgrade`，`customize.sh` 读取后立即销毁并自动走安全“保留数据并修补”路径（手动在管理器中刷入仍保留原有音量键交互）。

## v1.2.685-beta (2026-12-29)

- 修复 WebUI 设置 → 关于中切换「正式主线 / Beta 预览」通道时出现延迟与回弹的问题：本地缓存上次选择、屏蔽旧 `config --json` 回包覆盖、串行合并快速连点写入，并将分段按钮过渡时长从 `160ms` 缩短至 `80ms`。
- 补充更新通道切换回归测试，并在 `.webui-preview/README.md` 备注 Windows Chrome 无头模式 500px 最小视口宽度说明。

## v1.2.684-beta (2026-12-29)

- 优化 WebUI 首屏代理状态展示：复用入口探测返回的地址立即显示，并在后台执行带超时的连通性校验；切回页面或网络恢复时自动重新核验，避免旧请求覆盖新模式或新地址。
- 统一宿主与容器的系统代理探测：每次启动下载或更新均按 `Active default network` 核对代理（兼容 CRLF 输出），避免旧网络残留在 `dumpsys` 中导致误用；确认无代理时立即清理两份缓存与继承的 HTTP/HTTPS/ALL/npm 代理变量，仅在系统探测不可用时回退至一小时内的缓存。
- 修复 `install-network.sh` 忽略默认网络、回退继承代理变量及 `network-test` 回写旧缓存的问题；修复 `container status` 与 `module-update.sh` 的重复代理探测及容器配置覆盖一致性。
- 修复设置面板与语言切换时未验证代理徽章误显为已验证状态的问题，并同步更新 `AGENTS.md` 中的代理缓存说明。

## v1.2.683-beta (2026-12-29)

- 修复 WebUI 下载模块时附加不支持的参数导致下载立即失败的问题。
- 自动安装改为读取下载器实际校验的模块更新目录，拒绝共享存储中的同名包和越界路径。
- 旧版 WebUI 若提示“更新下载参数无效”，请先从 GitHub Release 下载本版 ZIP，在 KernelSU 管理器中保留数据升级。

## v1.2.682-beta (2026-12-29)

- 调整 WebUI 浅色和深色主题，压缩平板横屏双列卡片，按安装状态分组并按名称排序。
- 应用和全局任务通知集中到工具栏铃铛，点击应用状态点可查看日志，避免通知撑高整行。
- 修复恢复历史任务时终端标签渲染异常导致检查更新无法启动的问题，补充回归测试。

## v1.2.680-beta

- 修复手机双列和单行应用卡片布局，改善 Pad 双列卡片的正文与操作区排版。
- 将应用卸载入口收进卡片右上角“更多”菜单。
- 首次使用指南补充 Codex 等全屏 CLI 画面未刷新时的输入、调整终端尺寸和手动刷新提示。

## v1.2.679-beta

### WebUI 与网络下载

- 统一模块更新器、容器下载和 PRoot 请求的代理环境，直接调用模块更新器时也会加载当前代理模式。
- 开机保留一小时内的代理回退缓存，避免网络初始化期间错误退回直连。
- 日志来源使用应用图标分类，应用卡片支持双列和单行布局，并显示后台下载进度。

## v1.2.678

### Android 容器与 dsh 插件

- 安装、更新 dsh 或执行 `ancli repair` 时自动检查并补齐 pnpm，修复插件安装报 `spawn pnpm ENOENT` 和 Git 连接报 `missing config key GIT_CONFIG_KEY_0` 的问题。已有 dsh 用户升级后请执行 `ancli repair`，再重启 dsh 后端。
- dsh Web 启动、刷新和停止会核验会话，避免误用旧登录地址或误停新会话。浏览器认证地址与脱敏日志分开保存。
- 升级 PRoot 至 5.5.0，修复 Android 上的 TLS 对齐和多线程内存错误，改善 npm 安装与 Agent 命令执行的兼容性。

### 日志、网络与更新

- 新增 `ancli logs` 和 `ancli logs --failed --json`，汇总 CLI、WebUI 和模块任务。WebUI 支持按来源筛选并批量关闭，归档失败的任务可重试。
- 修复关闭系统代理后仍沿用旧地址、并发写入丢失日志及应用更新覆盖配置的问题。

## v1.2.678-beta (2026-12-15)

- dsh 插件热补丁在安装、更新和修复时检查并补齐 pnpm，修复凭证过滤导致 Git 子进程收到不完整配置的问题。

- 修复系统代理关闭后仍继承旧代理的问题。保留探测不可用时的限时缓存回退、手动代理、直连和本地地址绕过。
- DSH 启动、刷新与停止使用同一受管会话。启动跟踪本次任务，旧停止请求不能停止新会话，端口占用和旧日志不再单独触发就绪。浏览器交接地址与脱敏日志分开保存。
- Python 与宿主共用操作流水文件锁，按任务 ID 合并最终退出码并保留最近 200 条。修复失败任务重复归档、卸载误分类和宿主敏感信息输出。关闭任务及批量清理时保留归档失败项以便重试。
- 应用更新和检查按字段合并安装记录，保留并发修改的配置。

## v1.2.677-beta (2026-12-15)

### 新增统一操作流水与 `ancli logs` 一键诊断

- 新增 `/data/local/tmp/ancli/operations.jsonl`（滚动保留 200 条），统一持久化记录 CLI（含交互菜单）与 WebUI 的操作时间、来源、命令、耗时、退出码、结果摘要与错误行；自动脱敏 `--set`、密钥变量、URL 账密与 `?token=` 查询串，并过滤正常 `--json` 响应体避免误报。
- 新增 `ancli logs [--json] [--failed] [--source=<id>] [--tail=N] [--lines=N] [--raw] [--clear]`：一条命令聚合输出当前环境状态、应用更新/完整性异常、操作反馈流水与现存 `.webui_*.log*` / `.ancli-uninstall-*.log*` 尾部；Ubuntu rootfs 未安装时由 `system/bin/ancli` + `container-bootstrap.sh` 宿主脚本兜底。
- 补充 `container-bootstrap.sh`（容器安装/导入/移除/网络测试失败）与 `module-update.sh`（模块包下载校验）的宿主侧流水记录；WebUI 删除或“一键全关”任务前先调用 `archive-tasks` 归档尚未落盘或外层失败的任务日志。

### 优化 WebUI 通知栏与终端日志体验

- 顶部任务反馈通知（`.task-feedback`）增加来源图标、时间戳、状态高亮及可持久隐藏的 `×` 删除按钮，窄屏手机上保持操作按钮与关闭按钮单行右对齐；当更新检查已刷新成功（`lastCheck` 较新且 `check_failed === 0`）时自动消除过期的全局 `检查更新 · 失败` 通知，单应用更新检查归入各自 `app:<id>` 槽位。
- 底部终端日志（`#taskConsole`）新增来源分类筛选条（`全部`、`AnCLI 模块` 图标及各应用图标）与「一键全关」按钮，优化非嵌套标签交互，并在展示层将 `check --app=<id> --json` 与 `check-module --json` 渲染为可读版本对比摘要。

### 修复代理缓存复活导致的更新检查失败

- 修复 `src/module/ancli_env.sh` 与 `src/module/service.sh` 中 `.proxy_cache` 清空或失效后仍被 `.proxy_cache_last` 复活死代理的问题。

## v1.2.676-beta

### 升级 PRoot 至 v5.5.0 修复 glibc 2.39 多线程堆损坏

- 将 `scripts/build_proot_ci.sh` 构建的上游 PRoot 由 `v5.4.0` 升级至 `v5.5.0`（保留 ARM64/ARM `[ 439 ] = PR_faccessat2` 补丁及 `tls_align.c` 64 字节 `PT_TLS` 对齐守卫），补齐 `PR_clone3`（syscall 435）支持：解决 Ubuntu 24.04（`glibc 2.39`）在 Linux 5.15+ 内核下通过 `clone3()` 创建线程时，PRoot 未能识别 `CLONE_VM`/`CLONE_THREAD` 导致子线程复制过期 `Heap` 结构、跨线程 `brk()`/`mremap()` 状态分裂并触发 Node.js / `npm install -g @openai/codex` 崩溃（`malloc(): invalid size (unsorted)` / `double free or corruption (out)` / `SIGSEGV`）的问题。

## v1.2.675-beta

### 修复 ARM64 PRoot 静态二进制 PT_TLS 对齐不足问题

- 修复 CI 使用 Android NDK r27 静态链接 `proot` 时 `.tdata` 仅按 8 字节对齐，导致在 Android ARM64 Bionic 上启动即报错 `executable's TLS segment is underaligned: alignment is 8 (skew 0), needs to be at least 64 for ARM64 Bionic` 并以 `134 (Aborted)` 退出的严重问题：在 `scripts/build_proot_ci.sh` 中以 `-fno-emulated-tls -ftls-model=local-exec` 注入 64 字节对齐的真实 ELF TLS 段守卫，并在编译后对 `arm64` 与 `x86_64` `proot` 二进制自动校验 `PT_TLS` `p_align >= 64` 与 `skew == 0`。

## v1.2.673-beta

### 优化刷入清理提示与安装菜单

- 在 `src/module/customize.sh` 执行 `ancli_clean_for_reinstall()` 清理旧容器前先输出“正在清除旧容器、已安装工具与配置，请稍候...”进度提示，避免卸载大体积容器目录期间看似卡住。
- 当没有已保存容器配置（首次安装或刚执行完全部清理后），`选择容器安装方式` 仅展示 `1. 现在安装容器` 与 `2. 稍后在 WebUI 安装`，移除不适用的 `返回上一步（保留数据并停止刷入）` 及“保留配置”提示文案（保留原有配置的场景仍保留该返回选项）。

## v1.2.672-beta

### 修复容器内 wrapper 递归锁死与 agy 命令执行失败

- 修复工具 wrapper 与 `ancli` 入口的容器重入保护逻辑：当处于 `ANCLI_IN_CONTAINER=1` 或 `PROOT_TMP_DIR` 非空环境且容器内目标可执行文件（如被第三方覆盖失去 `+x` 权限的 `/usr/local/bin/dsh`）或 `ancli-core.py` / `python3` 缺失时，立即输出诊断并 `exit 126` 退出，严禁穿透执行 `proot` 触发嵌套 PRoot 锁死。
- 增强 `ancli repair` 与 `ancli doctor --json`：自动修复 `/usr/local/bin` 等容器 bin 目录及已安装工具（含容器内软链接目标）的 `0755` 可执行权限，并在 `installed_executables` 中报告容器入口与可执行权限状态。
- 修复 `agy` 在 PRoot 环境下执行 `run_command` 的兼容问题：在 `scripts/build_proot_ci.sh` 中为 `proot v5.4.0` 的 `sysnums-arm64.h` 与 `sysnums-arm.h` 补齐 `[ 439 ] = PR_faccessat2`，解决 Go `os/exec.LookPath("bash")` 调用 `faccessat2(..., AT_EACCESS)` 失败导致的 `exec: "bash": executable file not found in $PATH`；并在引导与开机同步脚本（`container-bootstrap.sh`、`service.sh`）中使用原子替换升级 `proot`。
- 安装、更新与 `ancli repair` 在检测到 `agy` 且用户未显式配置时，自动为 `/root/.gemini/antigravity-cli/settings.json` 写入 `"enableTerminalSandbox": false`（并同步补充至全局运行时上下文），规避 PRoot 下 Linux User Namespace 沙箱触发的 `invalid argument`。

## v1.2.671

### 修复网络代理 HTTPS 连通探测、VPN 检测与 WebUI 首启弹窗衔接

- 修复 `install-network.sh` 中 `ancli_detect_vpn()` 因传递完整 `dumpsys connectivity` 文本给 `/bin/printf` 触发 `Argument list too long` 而固定返回 `ANCLI_VPN=unknown` 的问题，改为流式 `awk` 检测。
- 将 `network-test` 的目标站（含 `google.com`、`cloudflare.com`、`baidu.com`、`qq.com`）连通探测由 ICMP `ping` 升级为经当前有效代理（或直连/VPN）的 HTTPS `curl` 探测，并调整 `container-bootstrap.sh` 先解析代理再探测站点，解决 HTTP 代理与 Fake-IP TUN 环境下 `google.com` 恒判不可达的问题。
- 修复 WebUI 首次进入时若同时存在未配置的全局记忆状态，`closeWelcomeGuide()` 后不会接续弹出 Agent 全局记忆选择窗，以及首屏聚焦隐藏按钮的问题。

## v1.2.670

### 修复 AGY 宿主动态入口暴露并增强大文件下载可靠性

- 恢复 `_write_wrapper_to_paths()`、安装/更新/修复路径、`customize.sh` 与 `service.sh` 的双路径动态注入（写前先删，写入 `/data/adb/ksu/bin` 与 `/data/adb/ap/bin`，不写 `/system/bin` 且不恢复假 `/system/bin/bash`），解决 `agy` 与已安装工具在 root Shell 无法直接执行及重启被清理的问题。
- 为 `agy` 新增仅基于 Python 标准库的 `manifest_archive` 安装与更新器：使用 `urllib.request`/`http.client` 强制 HTTP/1.1 规避代理 HTTP/2 stream `INTERNAL_ERROR`，支持有限重试与指数退避、`.part` 临时文件 `Range` 断点续传、SHA-512 与 `tar.gz` 结构校验后原子替换安装，并严格遵守 `proxy_mode`（`direct` 绝不切换代理）与 `NO_PROXY`。

## v1.2.669

### 改进刷入安装向导导航

- 在已有容器配置但容器尚未安装时增加清除容器与配置选项，清除前保留挂载检查和二次按键确认。
- 将容器安装方式改为可循环选择菜单，并为安装方式和容器规格增加返回上一步选项。

## v1.2.668

### 修复 KernelSU WebUI 首次加载与模块更新检查

- 将模块版本元数据同步到 WebUI 可读取的宿主目录，避免 KernelSU 受限命名空间把版本读取失败误报为网络问题。
- WebUI 默认使用宿主绝对 `ancli` 入口，容器未安装或 systemless PATH 尚未生效时仍可加载状态、应用列表、配置和模块更新检查。

## v1.2.667 (2026-11-20)

- Fix `dsh web` freezing in Android's background app cgroup by detaching `dsh-web-control.sh` to the root cgroup, preserving host proxy settings with `NO_PROXY`, and patching the `about:blank` OAuth popup for Android Chrome.
- Allow concurrent per-app installs/updates/uninstalls in the WebUI with independent card button locks and `fcntl.flock` protection on `installed.json`.
- Add `ancli shell` to enter the container's interactive Ubuntu Bash (`-l`) or run commands inside it, and sync `src/runtime-context/AGENTS.md`.
- Silence `Terminated` job noise and exit delays in PRoot wrappers by trapping `TERM`/`INT`/`HUP` and detaching `stdin` in background watchers.
- Clean up unused WebUI CSS rules and dead helper code; attach all four Ubuntu 24.04 arm64 offline container bundles (`minimal`, `standard`, `developer`, `full`) alongside the module ZIP.
- Comply with KernelSU module security review: add `LICENSE` (MIT), build `proot` from upstream source in CI (`scripts/build_proot_ci.sh`), verify `ubuntu-base` downloads against `SHA256SUMS`, remove the `/system/bin/bash` override, and stop writing files into `/data/adb/{ksu,ap}/bin`.

## v1.2.664-beta (2026-11-20)

- Run module update checks and verified ZIP downloads on the Android host so module updates remain available when the Ubuntu container has been removed.
- Avoid repeating the generic update-check error in the About dialog.

## v1.2.663-beta (2026-11-20)

- Allow a fresh container install to replace an exactly empty `rootfs/root` placeholder left after container removal; continue preserving any rootfs containing user data.

## v1.2.662-beta (2026-11-20)

- Hide the unconfigured global-memory value from offline import logs while keeping the post-import choice available.
- Make both global-memory choice cards use the same full width on tablets and phones.

## v1.2.661-beta (2026-11-20)

- Fix valid Ubuntu rootfs imports being rejected when tar output includes relative symlink targets; validate archive member paths separately from link annotations.

## v1.2.660-beta (2026-11-20)

- Support offline container import on older KernelSU managers without the WebUI file access API by resolving and size-checking the selected package in Download; preserve the original package after import.
- Shorten offline import guidance while keeping the GitHub Releases download link.

## v1.2.659-beta (2026-11-20)

- Identify offline container imports from ZIP content instead of the filename or extension; show a quick signature and size check before import, then verify the manifest, digest and architecture during import.

## v1.2.658-beta (2026-11-20)

- Remove the duplicate full environment download card from Settings; direct users to GitHub Releases from the first-use guide and container setup.
- Rename the full Ubuntu arm64 bundle to the version-neutral `AnCLI-Ubuntu-24.04-ARM64-Full-Environment.zip` and attach that same name to each module release.

## v1.2.657-beta (2026-11-20)

- Replace offline container path entry with a ZIP file picker in both install and Settings flows; copy the selected file through KernelSU IO before import.
- Fix false archive traversal rejection for valid `./` rootfs entries while continuing to reject absolute paths and `..` components.

## v1.2.656-beta (2026-11-20)

- Automatically pass a successfully downloaded and verified module ZIP to KernelSU for installation.
- Show KernelSU installation failures separately from download failures and tell the user to reboot after KernelSU accepts the update.

## v1.2.655-beta (2026-11-20)

- Detect live container PRoot processes from `/proc` names instead of matching the manager command text; wait briefly for transient status commands before export and report a real running-process blocker.
- Move container export/import into a dedicated Settings > Container page, separate from destructive reset and removal actions.
- Add a quick download for the Ubuntu 24.04 arm64 full development environment bundle and attach the same offline import package to each beta module release.

## v1.2.654-beta (2026-11-20)

- Align release version metadata and `ancli --version` fallback with `versionCode=66`.
- Harden container repair, mirror-aware Python setup, x86_64 loader preservation, bridge task shutdown, and DSH backend working-directory handling.
- Refine proxy/status settings and responsive WebUI behavior; preserve the container transfer and delete flows introduced in the previous beta.
- Update runtime guidance for PRoot sandbox limitations and safe package handling.

## v1.2.653-beta (2026-11-20)

- Add Settings > Reset > Container transfer with full-container export to Android Download and offline ZIP import.
- Add a separately confirmed action to delete the current Ubuntu rootfs while preserving the AnCLI module and host proxy/language/mirror preferences; refuse deletion while PRoot is active.
- Export/import ZIP manifests carry the Ubuntu container profile and memory state; package names identify the Ubuntu version, architecture, profile and full development environment.

## v1.2.652-beta (2026-11-20)

- Add a WebUI option to import a local offline Ubuntu container bundle from Android shared storage.
- Verify bundle format, SHA-256, archive paths, Ubuntu version and arm64 architecture before extraction; use the marked rootfs transaction and retain any existing container or checkpoint.
- Add a separate Ubuntu 24.04 arm64 full-profile import bundle containing no Agent apps and no configured global Agent memory.

## v1.2.651-beta (2026-11-19)

- Add KernelSU and APatch instant-access directories to the PRoot process PATH, so AGY's command runner can resolve the bundled `bash` compatibility shim and reach `ancli android` host commands.
- Keep `/system/bin` as a read-only fallback; do not depend on an overlay-mounted `/system/bin/bash` for the command runner.

## v1.2.650-beta (2026-11-19)

- Show “Update check” for installed apps without a known update; refresh only that app's official version before acting.
- Change the action to “Update” when a newer version is confirmed; require another tap and a fresh check before installing.
- Check DSH's installed npm package metadata, CLI entry point, executable, and version probe; expose a repair action after an interrupted update even when the official version lookup is unavailable.

## v1.2.649-beta (2026-11-19)

- Keep failed new-container installs as marked checkpoints instead of deleting partially installed packages and the Ubuntu rootfs stage.
- Resume a safe, abandoned checkpoint on the next install; report the target-profile packages already installed and still missing.
- Record the current profile and package-install phase in the rootfs checkpoint and explicitly state whether retry continues or removes content.

## v1.2.648-beta (2026-11-19)

- Keep settings and tab switching responsive by removing network work from tab changes; run the full proxy diagnostics only when the user taps Check.
- Use a lightweight proxy and VPN identification command at startup, then show that connectivity has not yet been verified.
- Force the detected proxy for curl, BusyBox wget, APT, Node.js setup, and npm package downloads; log the selected download route.

## v1.2.647-beta (2026-11-19)

- Complete Chinese and English wording for the flash installer, including recovery choices, profile selection, package setup, and final status.
- Generalize page two of the first-use guide to explain sandbox permission failures for any AI agent and how to switch that tool to Full Access.
- Automatically detect proxy and VPN state when WebUI opens, show the result in the header, and keep the container initialization network hint synchronized.
- Localize Ubuntu mirror names in both initialization and settings screens.

## v1.2.646-beta (2026-11-19)

- Flash installer now asks for Chinese or English before setup; it defaults to Chinese when volume-key input is unavailable.
- Generate installer and container profile helpers from `src/container-profiles.json`; package names shown in the flash menu, installed through APT, and shown in WebUI now share the same catalog.
- Embed the canonical profile catalog in the packaged WebUI as its offline fallback.

## v1.2.645-beta (2026-11-19)

- Extend the first-use guide with a second page explaining Codex `/permissions` → Full Access for Android PRoot sandbox and app-server mount-isolation errors.
- Stop the DSH Web backend in a detached task so the WebUI stays responsive; show a stopping state and report success, failure, or continued background cleanup accurately.
- Launch DSH's managed Web backend directly in its tracked PRoot session, avoiding the interactive terminal wrapper watchdog.
- Remove unmeasured container-size hints from installation and status screens.

## v1.2.644-beta (2026-11-18)

- Replace the large download speed test with parallel Ping latency cards for the Tsinghua, USTC, and Ubuntu official mirrors.
- Automatically detect network proxy state when opening Proxy settings and display the detected proxy address beside the network mode.
- Scroll to installation output when starting a container install; show an immediate spinner while confirming task termination.

## v1.2.644-beta (2026-11-18)

- Use Cloudflare's exact 50,000,000-byte download endpoint for network speed tests, with live byte progress and temporary-file cleanup.
- Place the speed-test control beside the container mirror selector and clarify that it measures the current route, not the selected Ubuntu mirror.
- Show proxy, VPN, domestic/international reachability, and HTTPS probe results with status indicators and an overall verdict.
- Make container profile and network selection respond immediately; save settings when installation starts.

## v1.2.642-beta (2026-11-18)

- Add a first-use guide showing `su`, then direct `codex` and `agy` launch commands in a root terminal.
- Fix the centered, clipped WebUI layout on portrait tablets.
- Recover stale terminal input state and safely stop Codex/PRoot descendants before restoring the terminal.

## v1.2.641-beta (2026-11-18)

- Explain Codex PRoot sandbox limitations before WebUI installation and direct CLI users to the manual `/permissions` Full Access setting.
- Document the tablet-verified Codex global `AGENTS.md` symlink target.

## v1.2.640-beta (2026-11-18)

- Start Codex with `--no-daemon` in its generated AnCLI wrapper to avoid the Android PRoot shared app-server socket failure.

## v1.2.639-beta (2026-11-18)

- Allow selecting and speed testing the Ubuntu container download mirror, with bounded temporary downloads and automatic cleanup.
- Refresh the app list immediately when container readiness changes.
- Improve network diagnostics, WebUI command discovery, and safe cancellation of installation tasks.

## v1.2.638-beta (2026-11-18)

- WebUI 首屏探测宿主命令的可执行绝对路径，并提示待重启的模块状态。
- 代理页支持手动刷新，分开展示 VPN、系统 HTTP 代理及国内外可达性；透明代理仅提示可能。
- 为容器及应用安装任务提供进程身份校验、二次确认停止和任务临时文件清理。

## v1.2.637-beta (2026-11-18)

- 在支持热安装的 KernelSU 中申请立即激活 WebUI；系统覆盖文件改变时安全回退到重启生效。
- 热安装后检查容器状态入口，已有 Agent 和桥接进程不被主动终止。

## v1.2.636-beta (2026-11-18)

- 容器规格选择增加第五项“返回上一级”，可重新选择立即安装或稍后安装。
- 修复首次选择 WebUI 安装时，状态查询创建空占位目录并误判为残留；保留含用户数据的目录。

## v1.2.635-beta (2026-11-18)

- 最小 Agent 环境包含 Node.js/npm、Python/pip 及下载工具；安装 npm 型 Agent 前自动修复旧环境。
- 默认安装 Node.js 24 LTS，按架构下载并验证固定 SHA-256；保留已安装的更高版本。
- 重新分层归档、编译与诊断工具，安装占用待实测。

## v1.2.634-beta (2026-11-18)

- 修复 WebUI 应用容器规格时沿用旧配置；安装请求携带选择并核对结果。
- 安装界面显示各规格完整软件包，说明缩小规格不会自动卸载已有包。
- 遇到旧版或未完成容器时可选择修补或确认清理后重新选择，取消和超时保留数据并停止。

## v1.2.633-beta (2026-11-18)

- 修复 APT 密钥兼容脚本行尾导致 Android shell 无法执行的问题。
- 刷入和 WebUI 初始化时检测系统或手动 HTTP 代理，并报告连通性结果。
- 新容器在临时目录安装，失败时清理本次半成品；未知的已有数据不会自动删除。

## v1.2.632-beta (2026-11-18)

- 修复 ARM64 PRoot 中 APT 错误判断 Ubuntu 密钥环不可读导致签名验证失败的问题，继续保留签名验证。
- 简化刷入时的容器规格列表和切换提示，减少重复输出。

## v1.2.631-beta (2026-11-18)

- 统一管理器与 WebUI 卸载行为，清理 AnCLI 容器、工具、配置、密钥与入口；覆盖更新保留容器。
- 容器尚未安装时，即使旧配置存在也显示音量键选择；按键不可用或未确认时延后安装。
- 模块更新 ZIP 下载到手机 Download 文件夹，校验通过后才交付，不覆盖同名不同内容文件。

## v1.2.630-beta (2026-11-18)

### 容器、桥接与 WebUI 改进

- 增加 Ubuntu 容器规格选择、安装配置和架构识别，支持 ARM64 与 x86_64 PRoot；容器和配置在普通重置时保留。
- 增加 Android 宿主环境探测与命令桥接，并更新 Agent 全局上下文模板。
- 改进 WebUI 后台任务恢复、输出和超时处理，修复空任务历史下无法启动安装及英文状态翻译不完整的问题。
- 安装日志及时显示命令，长时间运行时显示耗时；MiMo、Claude Code 和 OpenCode 根据架构选择安装资源，未支持的架构会明确拒绝。
- 在 x86_64 KernelSU AVD 上验证 Codex 和 OpenCode 安装及版本命令；ARM64 真机、所有工具及完整交互流程仍需验证。

## v1.2.623-beta (2026-11-16)

### Codex 退出与运行时上下文修复

- 修复 Codex TUI 断开后 wrapper、PRoot 和前台 Codex 子进程残留，导致终端无法返回 shell 的问题。收到 INT、TERM 或 HUP 时先恢复终端状态，再结束整个前台进程组。
- 为 Codex 建立 `/root/.codex/AGENTS.md` 全局上下文入口，并与 AnCLI 规范运行时上下文保持软链接；同时保留 Antigravity 的 `.gemini` 兼容入口。
- 保留用户已有的全局规则文件，项目目录中的 `AGENTS.md` 继续按工具规则优先加载。

## v1.2.622-beta (2026-11-16)

### WebUI 模块安装任务修复

- 修复“现在开始更新”执行后只留下任务元数据、没有日志和退出码，页面误显示“下载失败”的问题。
- 模块安装和下载后台任务统一使用 `nohup` 脱离 KernelSU WebUI 桥接会话，任务完成后能正确回收按钮状态。
- 修复设备热补丁时 `adb push` 目录多套一层导致官方应用图标缺失的问题。

## v1.2.621-beta (2026-11-16)

### Codex CLI 支持

- 新增 OpenAI Codex CLI registry 条目，使用官方 npm 包 `@openai/codex`。
- 支持安装、更新、卸载、真实版本探针和 npm 官方版本检查。
- 暴露 `OPENAI_API_KEY`、`OPENAI_BASE_URL` 与 HTTP/HTTPS/ALL 代理配置项。
- 应用卡片加入随模块打包的 OpenAI 官方图标，资源加载失败时回退到字母徽章。

## v1.2.620-beta (2026-11-16)

### WebUI 渠道更新提示

- 检测到当前更新渠道有新版本时，在首页“设置”按钮旁显示带动画的更新箭头。
- 点击更新提示直接进入“关于”页，查看版本、Build、简介并下载更新包。
- 无更新、切换渠道或安装提交完成后自动清除提示，避免显示过期状态。

## v1.2.619-beta (2026-11-16)

### WebUI 官方应用图标

- 应用卡片优先显示随模块打包的官方品牌图标，首屏不再依赖远程图片服务。
- 图标资源加载失败、文件缺失或离线时，自动回退到原有的本地字母徽章。
- 覆盖 Aider、MiMo、Antigravity、Claude Code、OpenCode、Grok 和 DeepSeek Harness。

## v1.2.618-beta (2026-11-16)

### WebUI 安装任务与设置界面修复

- 修复模块更新安装任务错误追加 `--keep-log` 导致 shell 语句失效、按钮一直卡住的问题。
- 安装任务改用绝对 `ksud` 路径，并在页面重启后识别失联任务，避免旧任务永久占用桥接队列。
- 设置弹窗提高整体可用高度，延长 Tab 滑动动画并保留矮屏手机的滚动能力。
- 顶部栏和输出容器补齐深色主题下的圆角、边框和阴影层次。

## v1.2.617-beta (2026-11-16)

### WebUI 应用图标徽章

- 为应用列表中的 Aider、MiMo、Antigravity、Claude、OpenCode、Grok 和 DeepSeek Harness 添加本地品牌色图标徽章。
- 图标不依赖远程图片服务，离线首屏也能立即显示；未知应用自动使用通用回退图标。
- 保持手机和平板卡片布局、操作按钮和日志展开区域的尺寸关系不变。

## v1.2.616-beta (2026-11-16)

### WebUI 更新检查与下载修复

- 修复“检查更新”按钮因页面转义函数引用错误而停留在“正在检查”的问题。
- 无更新时明确显示当前版本和无需下载提示；有更新时显示版本、Build、Release 简介和下载按钮。
- 更新包改为容器内流式下载并校验 `module.prop`，WebUI 显示下载进度，完成后提供“现在开始更新”安装按钮。
- 继续保持检查和自动更新后台异步执行，兼容手机与平板设置弹窗滚动布局。

## v1.2.615-beta (2026-11-16)

### WebUI 首屏与交互重构

- 首屏直接并发加载状态与工具列表，路径探测、配置读取、日志恢复和官方版本检查延后到后台。
- 自动版本检查改为静默异步任务，不再锁定主操作按钮或污染输出面板；任务轮询缩短到 450ms。
- 移除安装下载的二次确认弹窗和渲染后点击抑制，安装按钮直接启动后台任务；卸载、重置、修复仍保留确认。
- 修正隐藏弹窗触摸拦截、设置页滑动动画和窄屏顶部控件溢出，兼容手机与平板比例。

## v1.2.614-beta (2026-11-15)

### WebUI startup acceleration, install confirmation dialog, ghost-click debounce, and rootfs state detection

- **WebUI startup speedup & zero-blocking concurrent loading**: Redesign WebUI initialization from sequential serial IPC to single-round parallel fetching (`Promise.allSettled` for status, app list, and config), offloading task history restoration, log trimming, and auto version checks to delayed background routines. WebUI now launches and responds in ~300ms without blocking.
- **WebUI install confirmation modal & ghost-click debounce**: Introduce an explicit installation confirmation dialog and 350ms post-render click debounce, preventing cumulative layout shift (CLS) from accidentally triggering application downloads during touch interactions.
- **Custom uninstall & repair confirmation dialogs**: Replace native browser `window.confirm()` with custom-styled modal dialogs (`uninstallAppOverlay` and `repairOverlay`). Prevents host WebView environments (e.g. KernelSU / APatch webviews that omit `WebChromeClient.onJsConfirm`) from silently discarding confirm calls and causing buttons to appear dead without any reaction or dialog.

## v1.2.613-beta (2026-11-15)

### PRoot isolation, assertion crash fix, AGY LookPath, and WebUI About/Beta update channel

- **PRoot proc assertion crash root-cause fix**: Completely eliminate `-b /dev/null:{ANCLI_DIR}/rootfs` binds that collided with PRoot's internal reverse path mapping and caused SIGABRT (`Assertion failed: comparison == compare_paths("/proc", base) (./path/proc.c: readlink_proc: 52)`, Terminated 143) when inspecting `/proc/*/fd`.
- **AGY & Go LookPath bash resolution**: Symlink `/usr/local/bin/bash -> /bin/bash` as the primary path inside the PRoot container, preventing `exec.LookPath` (syscall.Faccessat) from failing on secondary symlinks and eliminating `remote error: run bash: exec: "bash": executable file not found in $PATH`.
- **Hardened bash host compatibility & environment**: Update `bash-host-compat` to inspect container identity and `/etc/debian_version` so container invocations 100% execute GNU Bash, and persist `/etc/environment` for clean non-interactive shells.
- **WebUI About modal & Dual Update Channel (Stable / Beta)**: Add an About view in Settings displaying the AnCLI logo, GitHub repository link, and an interactive Update Channel switcher (`stable` vs `beta`). Allows the WebUI to discover and install pre-release builds while KernelSU manager strictly tracks the immutable stable catalog.
- **WebUI Clean Uninstall in Reset modal**: Add an explicit option to completely uninstall all managed CLI tools and the module itself cleanly without leaving orphaned container files.
- **Bilingual tool descriptions**: Format CLI tool descriptions with Chinese and English displayed on separate lines in the WebUI.
- **Agent memory guide onboarding & gentle probing**: Display a first-launch guidance dialog for the global memory template (`/root/.agents/AGENTS.md`) and relax initial probing to on-demand execution, avoiding heavy background workloads during standard conversational greetings.
- **Container PATH isolation & Shadowing fix**: Strip `/data/adb/ksu/bin` and `/data/adb/ap/bin` from container wrapper PATH, leaving a clean guest environment (`PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin:/system/bin`) to prevent nested PRoot lockups.
- **Suppress PRoot seccomp warnings**: Export `PROOT_NO_SECCOMP=1` before launching PRoot in wrappers and `system/bin/ancli`, skipping unsupported `PTRACE_O_TRACESECCOMP` probe and eliminating stderr noise that corrupted terminal ANSI cursor positions.

## v1.2.612 (2026-11-15)

### Agent PRoot environment & mobile WebUI enhancements

- Deploy `/usr/local/bin/ancli` inside the PRoot container during installation and repair so Agents can invoke `ancli doctor`, `status`, and `agent-init` directly without `command not found`.
- Extend AGY host bash compatibility deployment to `$MODPATH/system/bin/bash` (Dual-Injection Path A) so remote runners find bash in default `/system/bin` PATH.
- Inject `/system/bin` into guest container wrappers at fallback priority (`/usr/local/bin:/usr/bin:/bin:/data/adb/ksu/bin:/data/adb/ap/bin:/system/bin`), exposing safe host tools like `getprop` without overriding GNU binaries.
- Update `AGENTS.md` runtime memory template with PRoot sandbox limitations (prohibiting unprivileged user namespace / seccomp sandboxing), guest ancli entrypoint, and PATH priorities.
- WebUI: make version check completely asynchronous and non-blocking in background, silencing errors during startup and only showing failure badges when manually triggered.
- WebUI: center settings modal on mobile screens, fix bottom border-radius clipping under narrow viewport media queries, and add responsive viewport height.

## v1.2.611 (2026-11-14)

### Environment script optimization & code documentation

- Deduplicate `direct` and `manual` proxy branches in `ancli_env.sh` so non-system proxy modes skip redundant `dumpsys connectivity` probing.
- Remove duplicate `datetime` import in `ancli-core.py` and add `.pytest_cache/` to `.gitignore`.
- Add detailed Chinese comments and docstrings across `ancli-core.py` and core shell scripts (`ancli_env.sh`, `customize.sh`, `service.sh`, `uninstall.sh`, `install.sh`, `bash-host-compat`, `system/bin/ancli`).

## v1.2.610 (2026-11-13)

### Mobile WebUI layout

- Add a phone layout for the top bar, status cards, application actions, logs, and settings dialogs.
- Keep Chinese labels on one line and let narrow screens wrap actions without horizontal clipping.

## v1.2.609 (2026-11-13)

### Antigravity host command path

- Prepend the KernelSU/APatch wrapper directories inside the AGY host Bash compatibility entrypoint so `ancli` and managed tools remain discoverable when the runner inherits only `/system/bin`.

## v1.2.608 (2026-11-13)

### Antigravity host command compatibility

- Add a narrow POSIX `bash -c` compatibility entrypoint for AGY remote commands that start on the Android host before entering Ubuntu PRoot.
- Deploy the entrypoint during module installation, at boot, and from `ancli repair` without overlaying `/system/bin` or restoring the removed native backend.
- Report the host compatibility state through `ancli doctor --json` and the first-run runtime memory.

## v1.2.607 (2026-11-13)

### KernelSU official module maintenance

- Add a pinned KernelSU Modules release workflow for pull-request prechecks and immutable tag releases.
- Use the official `ancli-<versionCode>-<version>.zip` asset name and keep `update.json` aligned with it.
- Add the AnCLI KernelSU maintenance runbook and make the module display name `AnCLI`.

## v1.2.606 (2026-11-13)

### device-specific runtime memory

- Add a first-run protocol that requires the first Agent session to probe the device and run `ancli agent-init --finalize`.
- Write measured paths, Android host command availability, container tools, installed apps, and operation boundaries into the device-local runtime memory without secrets.
- Restore the pending module template after `ancli reset --yes`, while preserving finalized memory during ordinary repair and upgrades.

## v1.2.605 (2026-11-13)

### terminal input and Antigravity memory compatibility

- Keep PRoot in the foreground so MiMo and other full-screen terminal tools receive arrow keys through the active TTY; the lifecycle watchdog now terminates the foreground child when its launching terminal disappears.
- Link both `/root/.gemini/AGENTS.md` and `/root/.gemini/GEMINI.md` to the canonical runtime context, and replace empty legacy memory placeholders during repair.

## v1.2.604 (2026-11-13)

### bundled catalog and login version checks

- Remove the remote AnCLI registry URL and load the application catalog only from the flashed module.
- Check each installed tool's official release endpoint automatically when the WebUI opens, while retaining the cached result for offline display.
- Remove obsolete registry fetch/cache code, tests, and documentation; keep the app installer and version schema local and explicit.

## v1.2.603 (2026-11-13)

- Bind Agent wrappers to the launching terminal parent so abandoned PRoot and Agent processes are stopped when a terminal app is removed.
- Stop known Agent and PRoot processes in the Android-side reset preflight before deleting their files.

## v1.2.602 (2026-11-13)

- Replace the module and WebUI branding with the black terminal and Android robot logo.
- Skip only unavailable Android bind aliases such as `/sdcard` when generating wrappers, removing the noisy PRoot warning while keeping all available physical trees mapped.
- Document that dsh's default workspace is the container HOME `/root`; users can set `/sdcard` or `/sdcard/code` as the default working directory.

## v1.2.601 (2026-11-13)

- Keep one Ubuntu/PRoot execution backend and remove the unused native wrapper path.
- Add visual WebUI settings for language, theme, default working directory, proxy mode, and manual proxy URL.
- Show the active backend, Android data channel, effective directory, and proxy mode in the settings dialog.
- Keep the WebUI settings and `ancli config` on the same global keys: `lang`, `default_cwd`, `proxy_mode`, and `proxy_url`.
- Simplify terminal menu labels and status text, while leaving command details in `ancli --help` and logs.
- Preserve WebUI task logs as selectable terminal tabs and restore them after reopening the page.
- Start `dsh web` with `--no-open`, wait for its authenticated URL, reuse an existing port-3080 service, and show a proxy preflight before downloads.
- Generate the guest-global runtime context at `/root/.agents/AGENTS.md`; keep project development rules in the repository `AGENTS.md`.
- Keep Android data access through `/mnt/ancli-data`, proxy/DNS handling in the host wrapper, and browser opening through the host bridge.
- Keep manager updates aligned across `module.prop`, `update.json`, the core version, the registry version, and the `ancli-v1.2.601.zip` asset.

## v1.2.5

### Hazard cleanup

- **`scripts/prepare_release.py` was the hole that shipped v1.2.4 with the wrong core version.**
  It pinned `VERSION = "v1.2.4"` and rewrote only three of the five places a version lives
  (`module.prop`, `update.json`, `CHANGELOG.md`) — never `src/ancli-core.py`'s `VERSION` nor
  `registry.json`'s top-level field. It now takes `vX.Y.Z` from argv (default: re-sync the current
  version), derives `versionCode` from the current one and refuses a non-increasing value, writes
  all five from that single source, and resolves paths from the repo root so it no longer depends
  on the caller's working directory.
- **`registry.json`'s top-level `version` had silently drifted to `1.2.3`.** Nothing reads it, which
  is precisely why it rotted unnoticed; it is now written by the release script and asserted by a
  test, alongside a new assertion that `prepare_release.py` carries no version literal of its own.
- **Docs pointed at files that do not exist.** `README.zh.md` told users to download
  `ancli-module.zip` (that is the *temp* name `src/install.sh` writes to `/data/local/tmp`, not a
  release asset); `README.md` pinned `ancli-v1.2.3.zip`; `ARCHITECTURE.md` announced v1.2.2 and
  `COMPATIBILITY.md` v1.2.3. They now use `ancli-v<version>.zip` or a version-agnostic title, so a
  release no longer has to remember to edit prose.
- **The WebUI preview harness stubbed `ancli_version: '1.2.3'`**, so local screenshots showed a
  version the device never reports. `.webui-preview/build.js` now reads `module.prop`.

### A full-screen TUI no longer leaves the terminal dead

- Exiting `mimo` or `agy` left the caller's shell unusable: typed characters stopped echoing, Enter
  only moved the cursor and no command ran until a fresh terminal was opened. Both are full-screen
  TUIs that put the tty in raw mode, and the wrapper used to `exec` proot — so once the tool died
  there was no process left to put termios back, and the parent shell inherited a raw tty.
- Both generated wrapper templates (proot and native) now save `stty -g` before launching the tool,
  restore it from the shell's `EXIT` trap, and run the tool as a child instead of `exec`ing it. The
  wrapper has to outlive the tool for the terminal to be repairable.
- Verified against the generated wrapper on a real device: a guest that leaves the tty raw
  (`tty.setraw(0)`) no longer changes the host termios — `stty -a` digests are identical before and
  after, while the old `exec` template left the tty raw. `dsh --version` still exits 0 through the
  new wrapper, and `sh -n` passes for every regenerated wrapper.

### A stable path to other apps' data (`/mnt/ancli-data`)

- A root shell started from Termius (or any app) inherits that app's mount namespace, where Android
  masks `/data/data` with a tmpfs (`mode 751`, only the app's own dirs) — which is why agents there
  reported "3 packages" while the same shell from `adb shell` saw 752 and `test -x` worked. This is
  the parent namespace, not proot, so no amount of extra `-b` binds fixes it.
- Every generated wrapper (proot and native) now runs an idempotent, root-only
  `mount --bind /data /mnt/ancli-data` before launching. A non-recursive bind does not inherit
  submounts, so the mask is left behind; `/mnt` is already bound into the container, so
  `/mnt/ancli-data/data/<pkg>` is the real tree. `ensure_android_data()` re-checks it from
  `ancli repair`, and `ancli status` / `status --json` report it as `android_data`.
- Verified on device: the bind lists 752 packages, `umount`/cleanup leaves no mount behind, and the
  wrappers only mount when `/proc/mounts` has no entry for the path.

### Configurable default working directory

- Tools launched from `/` (a fresh Termius session, `su` then `mimo`) are redirected to a small
  directory, because a TUI that walks `/` scans the whole rootfs plus the `/data` and `/sdcard`
  bindings and hangs. That directory was hard-wired to `/root`; it is now configurable:
  `ancli config --set default_cwd=/sdcard/projects` (empty resets to `/root`).
- `ancli config` with no app id shows the global settings (`--json` for the WebUI); the value is
  validated as an absolute path that the container can actually reach — bind roots such as
  `/sdcard` pass without a disk check because they only exist at run time.
- The WebUI gained a **设置** button/dialog for the same value. It reads it with `config --json` and
  writes it with `config --set`.
- Wrappers read `default_cwd` from `/root/.ancli-config.json` at launch (sed, no JSON parser in sh)
  and fall back to `/root` when it is unset or unusable, so changing the setting does not require
  regenerating wrappers or running `ancli repair`.
- Verified on device: `config --json` reports the value, `/nope/missing` is rejected with exit 1,
  and `cd / && dsh --version` prints "using the configured default directory: /sdcard". The WebUI
  was rendered headless to confirm the dialog.

## v1.2.4

### Release checks (found while cutting and flashing this build)

- The core's `VERSION` string still said `1.2.3` while `module.prop`/`update.json` said `v1.2.4`, so
  the manager would have shown v1.2.4 and `ancli --version` / the WebUI 1.2.3. Bumped, and a test now
  asserts that `module.prop`, `update.json` and the core `VERSION` move together.
- `customize.sh` announced a hardcoded version — the v1.2.4 flash log printed "Installer v1.2.3". It
  now reads `version=` from `module.prop`, and the same test rejects a literal in that banner.
- Installed and rebooted on a real device: module `v1.2.4`/`10`, `ancli --version` → 1.2.4, tool
  wrappers intact in the KernelSU path, `resolv.conf` written with the network's real resolvers, no
  `git`/`bash`/`curl` shims, config dirs owned by the shell user, and `.update_cache.json`,
  `installed.json`, `secrets/`, the skills links and the dsh cookie patch all survived the upgrade.

### `dsh web` opens and authenticates on Android

- **The WebUI now loads instead of answering "authentication required".** `dsh web` authenticates by
  setting an HttpOnly `SameSite=Strict` cookie on the token URL and redirecting to `/`. Chrome treats
  a navigation started by an external app — exactly what an Android Intent is — as cross-site, so the
  Strict cookie is dropped on that redirect: the address bar shows `/` and the page says
  *"dsh web authentication required"*. Typing the URL, or launching from a desktop browser (where the
  URL arrives as a command-line argument), works — which is why upstream never sees it. AnCLI patches
  the single packaged file carrying that attribute to `SameSite=Lax`
  (`patch_dsh_web_cookie()`), which still withholds the cookie from cross-site POSTs. `ancli repair`
  re-applies it, and so does installing or updating dsh, because npm overwrites the file. Verified on
  device: the file went from `SameSite=Strict`×1 to `SameSite=Lax`×1.
- **The hand-off no longer raises the "Open with" chooser** and no longer lands in a WebView-based
  browser that drops the cookie: it targets a known browser by package (`am start -p …`, Chrome,
  Chrome beta, Edge, Firefox, Brave, Samsung Internet, Vivaldi, Opera), then falls back to the generic
  intent and `--user 0`. The device that reported this has no default browser set, so every hand-off
  used to show a chooser; Chrome and Via are both installed there and Via does not carry the cookie.
- **The URL watcher exits with its tool**, including when the parent is a zombie: a stuck proot
  previously left the watcher and the wrapper shell alive long after `dsh web` had died.

### browser hand-off fixed (`dsh web` now opens the phone's browser)

- **`dsh web` no longer stalls in the terminal.** The container-side `xdg-open` called
  `/system/bin/am`, which cannot execute in the glibc guest (`cmd: inaccessible or not found`), so it
  exited 0 while opening nothing — the failure was silent because the npm `open` package treats a
  zero exit as success. Three layers now fix it:
  1. the container shim only appends the URL to `/data/local/tmp/ancli/.open_url`;
  2. the generated wrapper runs a watcher that drains that queue with `am start` on the host (and
     echoes the URL back to stderr if opening fails — no more silent failure);
  3. the wrapper exports `BROWSER=/usr/local/bin/xdg-open`, because npm `open` prefers its own
     vendored freedesktop `xdg-open` over PATH and otherwise dies with
     `xdg-open: no method available for opening 'http://…'` (rc 3). Verified on device: the drain
     fired, `am start` succeeded, and `dumpsys activity activities` shows Chrome holding
     `Intent { act=android.intent.action.VIEW dat=http://127.0.0.1:3083/?token=… }`. A `sensible-browser`
     shim is deployed alongside for tools that look for it.
- Documented the two traps that made this look like a server problem: `dsh web`'s URL carries a
  **per-run token** (a bookmarked bare `127.0.0.1:3080` answers "authentication required"), and a
  previous `dsh web` still holding the port makes the next launch exit with `EADDRINUSE`.

### WebUI rebuilt (clean layout, verified by rendering)

### Fixed
- **`ancli status --json` could return unparseable JSON.** The action fell through to the branch that
  fetches the cloud registry first, so a retry diagnostic (`[!] Retry 1/3: …`) landed on stdout ahead
  of the payload and the WebUI's `JSON.parse` failed — the status strip silently kept stale values.
  `status` is now dispatched before the registry fetch (it needs no registry) and its dead duplicate
  branch is gone.
- **The page scrolled sideways.** Long unbreakable content (configured-key lists, JSON in the output
  panel) pushed the layout wider than the viewport; grid children now shrink (`min-width: 0`) and long
  values wrap instead of being clipped.
- Install/update/uninstall/config no longer leave every button enabled mid-run (a double tap could
  start two jobs), and the running action can no longer be re-triggered by a stale render.

### Changed
- **Layout and visual language rebuilt** on a neutral surface palette with one bronze accent, hairline
  borders and a single soft shadow — the previous "liquid glass" blur on every card is gone (only the
  sticky bar and the dialog sheet blur, and the blur is dropped while the soft keyboard is open, which
  is where it used to cost frames).
- **Status strip** now answers the useful questions at a glance: rootfs / proot / installed count /
  **updates available** (the module version moved to the header, where it was already shown).
- **Tool rows**: status monogram, name plus state chips (installed · verified, update → vX, broken,
  native), one-line description, then a muted detail line for the official version + source and the
  configured keys. An updateable tool gets an accent rail and an accent action button.
- **Output panel**: capped at the last 500 lines with a line counter, auto-scroll toggle, copy-all and
  clear. `status/list --json` payloads are no longer dumped there (they go through a quiet path and
  only surface on failure), the WebUI bridge connects with a single log line, and ANSI codes are
  stripped as before.
- **Config dialog** became a bottom sheet: keyboard/mouse dismissible (`Esc`, backdrop, ×), body scroll
  lock, provider presets as a scrolling chip row, hints no longer duplicate the placeholder, and the
  proxy fields fold into an "高级 · 代理设置" section.
- Accessibility: `:focus-visible` rings, `aria-live` status regions, `prefers-reduced-motion` respected,
  safe-area insets for notches and the keyboard.

### Verification
- Rendering reviewed with a new local harness (`.webui-preview/`, `window.ksu` stubbed with device
  payloads): light, dark, dialog and console screenshots, which is how the sideways overflow and the
  duplicated hint text were caught. Deployed to the device (module `webroot/index.html`, 0644, no BOM,
  LF) and the page loads against the live bridge.

### reboot-verified boot fixes + real DNS inheritance

### Boot script (verified across three real reboots)
- **DNS now uses the network's real resolvers.** `getprop net.dns1/2` is empty on modern Android, so
  the previous hardcoded 8.8.8.8 lead is gone: `service.sh` reads `DnsAddresses` from
  `/system/bin/dumpsys connectivity`, writes China-friendly fallbacks immediately (at `late_start`
  the network is usually not up yet), then **retries in a background subshell** and rewrites the file
  with the real resolvers once they appear. Measured on device: right after boot
  `223.5.5.5/119.29.29.29/1.1.1.1`, ~75 s later `43.239.172.1/43.239.172.2/223.5.5.5`.
- **The container can reach the real DNS too.** The core runs in the glibc guest where Android's
  `getprop`/`dumpsys` cannot execute at all (verified: `No such file or directory`/`not found`), so
  the host-side `ancli_env.sh` probes the resolvers (props, then `dumpsys` → `DnsAddresses`) and
  caches them in `.dns_cache` (hourly); `_get_android_dns()` reads that cache first and IPv4 wins.
  `ancli repair` therefore writes `192.168.1.1`/`43.239.172.x` instead of public fallbacks.
- **Stale host shims are removed from both injection paths.** Confirmed gone after reboot:
  `/data/adb/ksu/bin/{git,bash,curl}` and the module's own `system/bin/bash` (a leftover that
  `exec`'d the ksu shim this release stopped populating). The module's remaining `system/bin`
  entries are real app wrappers.
- **Ownership repair covers the new config dirs at boot** (`.agents`, `.dsh`, `.grok`, `.mimocode`
  in addition to `.config`/`.gemini`/`.claude`/`.local`): all four now show `shell:shell 0700` after
  a reboot. Wrappers stayed usable (`dsh --version`, `claude --version`, `ancli --version`), the
  module stayed enabled and `installed.json`/`.update_cache.json`/skills links survived.

### Findings documented
- **`dsh tui` does not exist.** Device run: `dsh: profile "tui" does not exist; create it with 'dsh
  plugin --profile tui add <package>'`. Upstream `PROFILE_TEMPLATES` ships only
  `acp/web/headless/sdk/sdk-minimal`, no package declares a terminal app bundle, and npm publishes
  no TUI bundle for the scope — the `dsh tui` lines in the CLI `--help` are stale. pnpm was therefore
  **not** installed (it buys nothing without a TUI package); README documents the Web UI /
  `dsh headless` as the real interfaces.
- **KernelSU's `su -c` resolves only the first command** through `/data/adb/ksu/bin`, which is why a
  chained `dsh --version; claude --version` reports the second as missing while each works alone.
  Recorded in AGENTS.md so future device verification is not misread.

### app install hardening + shared agent skills

### Install / update hardening
- **Failed installs now fail loudly.** After the installer command succeeds, AnCLI checks that the
  tool is really there (its `version_cmd` answers *or* the binary exists in the container); if
  neither holds it reports failure with a non-zero exit instead of "successfully installed". This is
  exactly the check that would have caught the first `dsh` attempt, where the `||` fallback
  installed the CLI under Node 18 and every later run crashed.
- **GitHub-release downloads use `curl -fL --retry 3 --retry-delay 2`** (mimo, claude-code,
  opencode): a 404/HTML error page or a flaky link now aborts the install instead of being unpacked
  as if it were a tarball, and transient failures are retried.
- **claude-code verifies its published checksum**: the installer downloads the asset under its real
  name, fetches `SHASUMS256.txt` from the same release and runs
  `sha256sum -c --ignore-missing` before extracting (verified on device: intact → rc 0, tampered →
  rc 1). mimo/opencode publish no checksum file, so they get the fail-fast/retry treatment only.
- Temporary archives are removed on every path, and the `curl` auto-install fallback now carries the
  permissive apt flags the container actually needs (minimal keyring + half-configured systemd).

### Shared agent skills
- Every agent CLI reads skills from its own directory, but five of six also read `~/.agents/skills`.
  New `ancli skills` (also run by `ancli repair` and the WebUI's 修复环境 button) creates
  `/root/.agents/skills` and symlinks each tool's own skills path to it — `~/.claude/skills`,
  `~/.grok/skills`, `~/.mimocode/skills`, `~/.config/opencode/skills`, `~/.dsh/skills`. A tool
  directory that already holds your own skills is left untouched and reported as `kept`; an empty
  placeholder is replaced. Verified on device (all five links resolve to the shared root).
- The config-ownership repair (core `_fix_config_permissions` + `service.sh`) now covers `.agents`,
  `.dsh`, `.grok` and `.mimocode` too, so skills and config stay readable/writable for both root and
  the shell user across upgrades.
- README documents the per-tool skill matrix (global and project-scoped paths, formats, and the
  fact that Aider has no skill system and uses `CONVENTIONS.md` / `--read` instead).

### DeepSeek Harness app + WebUI official-version detection

### New app
- **DeepSeek Harness (`dsh`)** joins the registry: installed from the official npm package
  `@deepseek-ai/dsh` after bootstrapping a modern Node (the container's apt Node is 18, `dsh`
  needs `^22.19 || >=24`). Registry entry exposes `DEEPSEEK_API_KEY`/`DEEPSEEK_BASE_URL` plus the
  proxy trio, probes `dsh --version`, and resolves its official latest version from the npm
  registry. `dsh web` serves the Web UI on `127.0.0.1:3080` and reaches the phone's browser through
  AnCLI's existing `xdg-open` bridge; `dsh headless "task"` runs one-shot tasks. DSH reads exactly
  the proxy variables the AnCLI wrapper already exports, and its `$DSH_HOME` (`/root/.dsh`) survives
  module upgrades.
- Version detection learned two things the new app needed: **scoped npm names** are queried as one
  path segment (`@deepseek-ai%2Fdsh`) and **prereleases are compared as prereleases** —
  `0.1.7-rc.2 < 0.1.7-rc.3 < 0.1.7` — instead of being flattened to `0.1.7`, which would have
  frozen the update badge for a project that only ships `-rc.N`.
- **Device-verified**: `dsh --version` → `0.1.7-rc.2` (Node v24.21.0 bootstrapped into `/usr/local`),
  `dsh web --no-open` listens on `127.0.0.1:3080` and answers from the phone shell too (HTTP 401
  without the token URL it prints), wrappers land in `/data/local/tmp/ancli/bin` and
  `/data/adb/ksu/bin`, and `ancli check` reports it as up to date from the npm registry.
- **Why not `apt`**: the container cannot verify archive signatures (minimal keyring) and its
  `systemd` package has been half-configured since bootstrap, so an `apt-get … && npm …` chain dies
  at the first step and falls through to the `||` alternative — which is how the first attempt
  installed `dsh` under Node 18 and crashed on start. The entry now unpacks the official Node
  tarball (`.tar.gz`, because `xz` is absent) straight into `/usr/local`. Downloads try
  npmmirror first: nodejs.org measured ~17 KB/s from the device, the mirror finished in seconds.

### Device-verified deploy path
- Hot-patching a running module works **from inside the container**, not from a `su` one-liner: the
  KernelSU mount namespace used by `su -c` denies writes to `/data/local/tmp/ancli/*` and
  `/data/adb/modules/ancli/*` even with SELinux permissive, while the proot child (same kernel
  objects) writes them fine. Verified by replacing `bin/ancli-core.py`, both registry copies,
  `bin/ancli_env.sh` and `webroot/index.html`, and by deleting the stale `.webui_last.log` residue —
  so the WebUI page *can* be updated without a reflash as long as the write goes through the
  container.

### WebUI could not detect official versions

### Bug Fixes
**The WebUI never knew a tool's real version (root cause)**
- **Root Cause**: `installed_version` was written as the *registry's* declared version (or, in
  older records, the AnCLI framework version itself — the device showed `mimo v1.2.2` while
  `mimo --version` printed `0.1.10`). Two consequences: the recorded value always equalled the
  comparison target, so no update ever appeared, and records like `1.2.2` compared "newer" than
  a real tool version (`grok 1.0.0` vs `1.1.7`), silently suppressing genuine updates.
- **Fix**: install/update/`check` now probe the tool itself (`version_cmd` in the registry) inside
  the container and store that, with a `version_verified` flag. Legacy records are treated as
  untrusted: a differing official version counts as an update until the first `check` rewrites them.

**"Official latest version" was a hand-maintained number**
- **Root Cause**: `cloud_version` came from a static `version` field in `registry.json`, and
  `ancli list --json` read only the local cache (no network). On the real device every installed
  tool looked up to date while anthropics/claude-code had already moved 2.1.226 → 2.1.283.
- **Fix**: new `latest` registry spec resolved at check time from the vendor's own endpoint —
  GitHub Releases, PyPI, npm, a JSON release manifest (`agy`) or a text channel pointer (`grok`,
  GCS mirror fallback). Results are cached 6 h in `/data/local/tmp/ancli/.update_cache.json`;
  `ancli list --json` merges the cache (offline-safe) and the WebUI shows the source of every
  version. Registry versions refreshed: aider 0.86.2, mimo 0.1.14, agy 1.2.12, claude-code
  2.1.283, opencode 1.18.32, grok 1.0.41.

**Failed updates were reported as success**
- **Root Cause**: `update_app()` returned nothing and `ancli update` always exited 0, so a failed
  download ("curl: Couldn't connect to server") still ended as WebUI "✓ 完成" — the stale version
  and no-op update looked fine.
- **Fix**: install/update/uninstall propagate their result and exit non-zero on failure with an
  explicit message; the WebUI logs a red `退出码: N（命令失败，未生效）`.

### Features
- `ancli check [--json]`: refreshes the cloud registry, the installed versions and the official
  latest versions in one pass.
- The **更新 button always pulls the vendor's latest channel** (that is what `update_cmd` is:
  GitHub `releases/latest/download/...`, the vendor installer or `pip --upgrade`) and re-resolves
  the official version right after a successful update, so the status is honest without waiting for
  the next full check. Its tooltip shows the exact upstream command; clicking it when the badge says
  "up to date" is a supported force re-pull.
- Version probes do not trust the exit code: `grok --version` prints the version but exits 126 on
  device, and some tools print it on stderr — a version found in the output wins, with a
  stderr-merged retry.
- WebUI: **检查更新 (check)** button, "官方最新/参考版本 + 来源" line, "可更新" highlighting on the
  update button, "未核实" markers for legacy records, and an automatic check when the cache is
  older than 6 h. Old module builds (no `check_ttl` in the payload) are detected and told to update.

### Other Fixes
- **Bundled registry deployed to the path the core reads**: `customize.sh` wrote
  `$ANCLI_DIR/registry.json` while the core reads `$ANCLI_DIR/bin/registry.json`; both are now
  written and the newest-mtime copy wins, so a stale leftover can no longer shadow a fresh registry.
- **`--json` stdout stays parseable**: registry retries, corrupted-state warnings and blocked-command
  notices are redirected to stderr during `list --json` / `check --json`.
- **WebUI background log is per-run**: concurrent actions used to share `.webui_last.log` and
  interleave each other's output; the tail offset now advances by UTF-8 bytes, so logs are no
  longer duplicated/garbled.

### Verified on device (2026-09-27, KernelSU)
`ancli check` on a real device that had been stuck showing "up to date" reported, and
`installed.json` was migrated in place without touching API keys:

| Tool | Installed (probed) | Official latest | Source |
| :--- | :--- | :--- | :--- |
| MiMo Code | 0.1.10 (was recorded as 1.2.2) | 0.1.14 | `github:XiaomiMiMo/MiMo-Code` |
| Antigravity CLI | 1.1.27 (was 1.2.2) | 1.2.12 | vendor manifest |
| Claude Code | 2.1.226 | 2.1.283 | `github:anthropics/claude-code` |
| Grok CLI | 1.0.0 (was 1.2.2) | 1.0.41 | vendor channel |

### Independent review fixes (same release)
Two adversarial reviews (one on the new code, one on the untouched code) ran against
this diff; every finding below was reproduced, then fixed and covered by a test:

**Data-loss / correctness**
- **`ancli check` no longer overwrites the install database from a stale snapshot.**
  It ran for minutes while the WebUI could install/update in parallel; writing back the
  snapshot taken at the start rolled records back or deleted an app installed in the
  meantime. Probes and the env migration are now merged field-by-field into a fresh read.
- **`save_installed` uses `os.replace`**: the old remove-then-rename had a window where a
  crash lost the whole database (records *and* configured key names).
- **Re-installing an app keeps its configuration** (`ancli install <id>` used to blank
  `env` and the wrapper's secrets line → "logged out" tools).
- **A failed upstream lookup keeps the last known-good version** (and the WebUI retries
  after 15 min instead of freezing the loss for 6 h).

**WebUI configuration was stored percent-encoded (pre-existing, device-confirmed)**
- `config` now `unquote`s values, and a migration decodes values already written to disk
  and rewrites the secrets files. Evidence: `secrets/claude.env` held
  `ANTHROPIC_BASE_URL=https%3A%2F%2Fapi.deepseek.com%2Fanthropic`, so Claude Code/MiMo
  received a literal, unusable URL. Runs automatically on `ancli check` / `ancli repair`.

**Security / blast radius**
- **Registry `version_cmd` runs automatically (WebUI load), so it is now strictly validated**:
  first token must be the app's own executable, and no shell operator is allowed — a
  tampered registry can no longer turn "open the WebUI" into an arbitrary command chain.
- **Version probes can no longer read a version out of an error banner** (the stderr pass is
  limited to "stdout empty and the tool succeeded" and parsed conservatively) — that would
  have stored e.g. `20.11.0` and hidden every real update.
- **Host shims (`git`/`bash`/`curl`) are no longer synced into `/data/adb/ksu/bin`** by
  `service.sh`, and a boot pass removes shims an older version copied there (they shadowed
  those commands for every root shell and other modules). Confirmed on device.
- **Credential directories are owner-only** (`chown 2000` + `u+rwX,go-rwx` instead of
  world-readable `755`).
- **State files are root-owned 0644**: `installed.json` and `.update_cache.json` no longer carry a
  world-write bit — AnCLI is a root tool (`su -c ancli …` or the manager's WebUI bridge), so the
  shell user only ever needs to read them. Secrets keep 0600 + shell-uid ownership because wrappers
  run as the shell user. Both writes also go through `os.replace` now, so a crash cannot leave the
  database or the cache missing.

**Boot / network**
- **`service.sh` no longer overwrites the container DNS with 8.8.8.8/1.1.1.1 on every boot**:
  it now prefers the real Android DNS servers (like `customize.sh` and `_write_resolv_conf`),
  falling back to public resolvers only if none exist. This is what made apt/pip/curl — and
  now `ancli check` — time out on networks where 8.8.8.8 is blocked.
- `ancli_env.sh` exports `no_proxy=localhost,127.0.0.1,::1` (local model/MCP endpoints are
  no longer pushed through a remote proxy) and falls back to the **last known-good proxy**
  when the system proxy is momentarily unadvertised instead of connecting directly.

**Honesty / diagnostics**
- `ancli check` exits non-zero when *no* upstream lookup succeeded (previously "✓ 完成" on a
  dead network); `ancli uninstall` returns the tool's own result; `--json` stays parseable
  even if a child process writes to fd 1 (`_stdout_to_stderr` now redirects the descriptor).
- `fetch_registry` fails fast and loudly on 4xx instead of retrying a broken URL and silently
  serving a stale cache; offline fallback logs say whether the *fetched cache* or the
  *bundled registry* was used.
- The registry reports unknown `latest.source` values instead of silently treating them as
  static, four-segment versions compare correctly, and hand-edited cache types can no longer
  crash the CLI.

**Other**
- Downloaded installer scripts are removed from the container after use; the soft-uninstall
  placeholder now prints "Run: ancli repair" instead of a raw 127; the interactive menu gained
  `[c] Check for updates`; the WebUI sweeps `.webui_*.log` files older than 2 h.
- Every app now exposes `HTTP_PROXY`/`HTTPS_PROXY`/`ALL_PROXY` as optional config, matching what
  the README already promised for TUN-only setups (previously no app exposed them).
- Tests: 115 cases, fully hermetic (a network guard fails any test that reaches out), including
  regression coverage for every finding above.

---

## AnCLI v1.2.3 — Hotfix Batch & Release (2026-08-08)

### Runtime Fixes
- **proot reverted to official static build**: the termux build (faccessat2 fix) dynamically links `libtalloc.so.2` + `libandroid-shmem.so`, which do not exist on a pure Android host — the module installer kept failing with `CANNOT LINK EXECUTABLE`. Official 5.4.0 static proot (402KB, zero external deps) restores clean installs.
- **agy / grok back to proot mode**: the current agy release (1.1.11) is dynamically linked (188MB); native direct-exec fails with `No such file or directory` (no `/lib64/ld-linux-aarch64.so.1` on Android). Removed `"native": true` from the registry — wrappers now run inside the container again. Verified on device: `agy --version` → 1.1.11.
- **Known limitation documented**: bash `[ -x ]` (faccessat2) still misreports on aarch64 proot; workaround (sh wrapper / `java -cp` direct call) recorded in README and device AGENTS.md.

### WebUI Config Presets
- Added verified Anthropic-compatible endpoints (from official docs) for Claude Code config: DeepSeek `https://api.deepseek.com/anthropic`, 智谱 GLM `https://open.bigmodel.cn/api/anthropic`, Kimi `https://api.moonshot.cn/anthropic`, OpenRouter `https://openrouter.ai/api`.
- Kimi/OpenRouter use `ANTHROPIC_AUTH_TOKEN` (UI warns to leave `ANTHROPIC_API_KEY` empty); registry `claude-code` gained the `ANTHROPIC_AUTH_TOKEN` optional field.
- Removed dead UI fields (OPENAI_*/GEMINI_/ANTIGRAVITY_/DEEPSEEK_/GROK_*/MIMO_ hints and EXTRA_KEYS) left over from deleted config features.

---

## AnCLI v1.2.2 — Security Hardening & Architecture Refactor

### Security Fixes
**API Key Secure Storage (High)**
- **Root Cause**: API keys (e.g. `ANTHROPIC_API_KEY`) were embedded as plaintext `export` lines inside world-readable (chmod 755) wrapper scripts at `/data/local/tmp/ancli/bin/` and `/data/adb/ksu/bin/`, exposing credentials to any process with filesystem read access.
- **Fix**: Introduced a dedicated `secrets/` directory (`chmod 700`) with per-tool secrets files (`chmod 600`). Wrapper scripts now `source` the secrets file at runtime instead of embedding keys inline. Existing users' keys are automatically migrated on the next `ancli repair` or `ancli config` run.

**Shell Injection Defense for env var Values (Medium)**
- **Root Cause**: User-supplied env var values (API keys) were interpolated into wrapper scripts with single-quote wrapping (`export KEY='value'`). A value containing a single quote would break the shell syntax and could be exploited for injection.
- **Fix**: Replaced manual quoting with Python's `shlex.quote()` for all env var values in both wrapper scripts and secrets files.

**SSL Verification Scoped to Per-Request Context (Medium-High)**
- **Root Cause**: `ssl._create_default_https_context = ssl._create_unverified_context` globally disabled certificate verification for all network calls in the process, removing all MITM protection.
- **Fix**: Removed the global monkey-patch. Registry fetches and installer downloads now create a local `ssl._create_unverified_context()` context passed only to their specific `urlopen()` calls, preserving security for all other SSL operations.

### Architecture Improvements
**Registry-Driven Installer Dispatch**
- Replaced the hardcoded `if app_id == "agy"` / `if app_id == "grok"` branches in `_install_proot()` with a generic `_install_pipe_script()` function driven by three new registry fields: `install_method`, `installer_url`, and `installer_script_env`. New apps requiring script-based installation no longer need Python code changes — only a registry entry update.

**`ancli list` Decoupled from Network**
- `ancli list` previously triggered a full registry fetch from GitHub on every invocation. It now reads only from local disk cache (`_load_local_registry_cache()`), making it instantaneous and offline-safe. Write operations (install/update/config/repair) still fetch the latest cloud registry.

### Other Fixes
- **Fcitx5 Conditional Install**: `customize.sh` now checks the Android system locale (`getprop persist.sys.locale`) and only installs Fcitx5 + Chinese addons (~50 MB) on CJK-locale devices (zh/ja/ko). Non-CJK devices skip these packages entirely.
- **Scoped proot Kill on Uninstall**: `uninstall.sh` now uses `pkill -f "proot.*ancli/rootfs"` instead of `killall proot`, avoiding accidental termination of unrelated proot sessions (e.g. Termux-proot).
- **Version Sync**: `ancli-core.py` `VERSION`, `customize.sh` banner, and `registry.json` version all unified to `v1.2.2`.
- **Secrets Cleanup on Uninstall**: `remove_wrapper()` now also deletes the associated `secrets/{executable}.env` file to prevent stale credential files on disk.

---

## AnCLI v1.2.1 — Physical Keyboard Input Method & Host Environment Sandboxing

### What's New
**Fcitx5 Input Method Support for Physical Keyboards**
- **Bootstrap Package Addition**: Added `fcitx5` and `fcitx5-chinese-addons` to the default bootstrapping package list in `customize.sh` during module installation.
- **Environment Integration**: Configured standard input method variables (`GTK_IM_MODULE=fcitx`, `QT_IM_MODULE=fcitx`, `XMODIFIERS=@im=fcitx`) inside `ancli_env.sh` to solve the issue where users using external physical keyboards (Bluetooth/USB) on Android tablets/phones cannot input Chinese or non-English characters directly in terminal-based TUI tools (like Aider, MiMo).

### Bug Fixes
**Host Environment Variable Isolation for Container Binaries**
- **Root Cause**: Containerized binaries (like Go-based `agy`) inherit Termux environment variables (like `PREFIX` and `TERMUX_VERSION`) from the host shell. Go's runtime or execution hooks detect these and incorrectly attempt to run host-side Termux paths (like `/data/data/com.termux/files/usr/bin/bash`), which do not exist inside the isolated container.
- **Fix**: Added explicit `unset` commands in `ancli_env.sh` to scrub all Termux-specific variables before entering the container, ensuring containerized binaries run in a clean, standard Linux environment and look up the container's own standard `/bin/bash` in `$PATH`.

---

## AnCLI v1.1.1 — Storage Bind Fix

### Bug Fixes
**MiMo/Aider `chdir` Failure on Internal Storage**
- **Root Cause**: When executing from `/storage/emulated/0/...` (which `/sdcard` symlinks to), `proot` failed to locate the directory inside the Ubuntu rootfs because only `/sdcard` was explicitly bound.
- **Fix**: The PRoot wrapper generator now explicitly binds `-b /storage` alongside `-b /sdcard`, ensuring all nested and symlinked storage paths resolve correctly within the guest container without triggering `proot warning: can't chdir`.

**Node.js / Bun TTY Input Hangs (Black Screen/Garbage Chars)**
- **Root Cause**: Node.js and Bun use modern `io_uring` polling by default, which PRoot's syscall interception mechanism on Android does not support properly. This caused interactive TUIs (like MiMo Code and Claude Code) to freeze their event loop and fail to read standard input, echoing raw ANSI codes like `^[[3~`.
- **Fix**: Injected `export UV_USE_IO_URING=0` and `export BUN_FEATURE_FLAG_IO_URING=0` into the execution wrappers, forcing standard `epoll` fallback and completely restoring flawless keyboard interactivity for Node-based tools.

**Core Engine Updates Failing to Propagate to Existing Apps**
- **Root Cause**: The `ancli repair` command previously skipped wrapper regeneration if a wrapper file already existed, preventing core engine bug fixes (like the storage and `io_uring` fixes above) from applying to already-installed applications.
- **Fix**: `ancli repair` now unconditionally regenerates all wrappers for installed apps, guaranteeing they always run on the latest AnCLI engine logic without requiring a reinstall.

---

## AnCLI v1.1.0 — Global Instant Access & UX Polish
### What's New
**True "No Reboot" Global Execution for KernelSU**
- **Root Cause**: KernelSU's SELinux policy enforces a strict prohibition on creating new files within `/data/adb/ksu/bin` after boot, which previously blocked `ancli install` from establishing instant-access wrappers.
- **Pre-seeded Placeholders**: The module installer (`customize.sh`) now pre-creates executable placeholders for all registry apps during the flash stage (when SELinux is permissive). These placeholders transparently route commands to the actual PRoot wrappers, achieving true instant global access without a reboot.
- **Boot-time Sync**: `service.sh` now automatically syncs and overwrites placeholders with real PRoot wrappers upon every boot, cementing long-term stability.
- **Clarified Logs**: Replaced the misleading "Requires Reboot" warning during installation with accurate status reporting.

**Revamped Uninstallation & App Management UX**
- **Expanded App Store Menu**: The main `ancli` TUI now features a dedicated, highly visible `[u] Uninstall an app` option to prevent feature-discovery issues.
- **Comprehensive Purge Options**: The uninstallation submenu now provides structured choices:
  1. Remove a specific app.
  2. Batch-remove all installed apps (while keeping the Ubuntu container safe).
  3. Safe-destruct guide: Provides explicit terminal commands (`rm -rf`) for users who wish to entirely obliterate the AnCLI framework from their storage.
- **Clarified Manager Descriptions**: Updated `module.prop` to explicitly reassure users that uninstalls triggered from the Magisk/KernelSU Manager are **Soft Uninstalls** (data and configs are safely preserved).

---

## AnCLI v1.0.2 — Auth Credential Fix & Code Hardening
### Bug Fixes

**agy Stops Working After Terminal Restart (Root Cause Fixed)**
- **Root Cause**: On first launch, `agy` writes OAuth tokens as root into `/root/.config/`, `/root/.gemini/`, etc. inside the PRoot container. When the terminal app is killed and restarted, subsequent runs execute as the `shell` user (UID 2000), which cannot read root-owned credential files, causing `agy` to behave as if never logged in.
- **Fix 1 — Wrapper on every launch**: The generated wrapper script now calls `chown -R 2000:2000 + chmod -R 755` on all credential dirs (`/root/.config`, `/root/.gemini`, `/root/.claude`, `/root/.local`) before exec-ing proot, so permissions are always correct regardless of who ran the previous session.
- **Fix 2 — service.sh on every boot**: `service.sh` now also resets those directory permissions on every boot, covering the case where the phone was rebooted between sessions.

**Duplicate `/sdcard` Bind Mount**
- When `$PWD` is inside `/sdcard`, the wrapper previously bound `/sdcard` twice (once explicitly and once via `-b "$PWD"`), causing undefined proot behavior. Now uses a shell `case` guard to skip the `$PWD` bind when it is already under `/sdcard`.

**Code Cleanup & Hardening**
- Removed duplicate comment block in `generate_proot_wrapper`.
- Removed redundant `GODEBUG=netdns=go` double-injection (was set via both `export` and env-var argument to proot).
- `save_installed`: switched `chown shell:shell` to numeric `chown 2000:2000` for reliability inside proot where the `shell` username may not exist in `/etc/passwd`.
- `repair_env`: added ROOTFS path sanity guard before any recursive `chmod`/`chown` to prevent accidental host filesystem modification if path is empty.
- `repair_env`: wrapper recreation check now mirrors `_write_wrapper_to_paths` logic (checks `os.path.isdir` on parent), preventing false-positive repairs for absent KSU/AP paths.
- `remove_wrapper`: now also removes the `ANCLI_DIR/bin/<executable>` copy.
- Wrappers now also written to `ANCLI_DIR/bin/` enabling direct `sh /data/local/tmp/ancli/bin/<cmd>` invocation that bypasses `noexec` without requiring module paths.

---

## AnCLI v1.0.1 — Data Preservation & Uninstall Protection

### What's New

**Container & Python Packages Preservation during Uninstall**
- **Historical note**: v1.0.1 briefly added interactive TTY detection to `uninstall.sh`; this was
  later removed because manager uninstalls are non-interactive and must have one deterministic policy.
- **Non-Interactive Mode Protection (Magisk/KSU tap)**: When uninstalling the module from KernelSU/Magisk/APatch managers, the script now **safely preserves** the Ubuntu container, precompiled binaries, downloaded Python packages (like `gitpython`), and configurations (`installed.json`) by default.
- **Historical note**: the v1.0.1 interactive menu was later removed; the current script always keeps
  data unless `/data/local/tmp/ancli_force_purge` exists.
- **Forced Purge override**: Users can force a complete silent purge in manager uninstall by creating a file flag at `/data/local/tmp/ancli_force_purge`.

**Dynamic Host CWD Propagation**
- Expose current working directory ($PWD) directly to PRoot wrappers, solving startup hangs in Node.js-based AI agents like **mimo** when run from container's chroot system root directory.

---

## AnCLI v1.0.0 — Unified CLI Environment Manager (Initial Release)

### What's New

**Dual-Injection Systemless Architecture**
- Dynamic, reboot-persistent injection: Writes binary wrappers to both **Path A** (`/data/adb/modules/ancli/system/bin/` for post-reboot overlays) and **Path B** (`/data/adb/ksu/bin/` or `/data/adb/ap/bin/` for instant execution without rebooting).
- Implemented **File Ownership Override** logic: Automatically purges and overwrites conflicting wrapper paths and temporary locks (`installed.json.tmp`) to bypass Android's root ownership bugs during package upgrades.

**NPM-Free Standalone Binaries**
- Node.js-based terminal agents (Claude Code, OpenCode) and MiMo Code are fetched directly as precompiled native Linux-arm64 binaries.
- Completely bypasses standard `npm`/`nodejs` installations, eliminating Node.js multi-threading `libuv` / `ptrace` filesystem worker threads conflicts (`ENOENT` / `EACCES`) on Android 15.

**Container Virtualization Optimizations**
- **Eliminated Nested PRoot Conflict**: Replaced nested PRoot wrapper encapsulation inside the guest container with native subprocess execution.
- **Python Installer Bypass**: Provides a native Python urllib downloader pipeline to download installers directly, bypassing CMD/PowerShell ADB character escaping bugs (`|`, `--`).
- **HTTP Proxy Propagation**: Dynamically forwards host proxy variables (`http_proxy`/`https_proxy`) into the PRoot guest container for seamless packages downloads under local VPN or PC proxy environments.

**Security Hardening**
- Strictly enforces safety validation using an expanded `ALLOWED_CMD_PREFIXES` whitelist (`pip`, `npm`, `apt-get`, `apt`, `curl`, `rm`, `agy`, `bash`, `sh`).
- Restricts input character validation on dynamic environment variables to prevent shell command injection.
