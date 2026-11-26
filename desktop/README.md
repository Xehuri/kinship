# Kinship Desktop

Windows 桌面端（Electron 45），把现有 Web SPA 包成原生窗口，并把 PC 感知采集器作为子进程内置。一个应用、一个窗口、一个托盘图标，服务器地址、证书信任与 SPA 登录都由本机统一完成。

## 概览

- 单窗口：主窗口加载 `${server}/mobile/`，页面内容仍由服务器提供；本地设置页作为覆盖层挂在同一窗口内，不创建第二个窗口。
- 首次启动配置有序网络层（直连 / FRP），按顺序探测并选择第一个健康层；同一地址同时用于网页与 PC 采集端。
- 内置 PC 采集端：随安装包携带 Python 3.11.9 运行时与固定版本 wheel，用户无需安装 Python；由桌面端启动、监管和回收。
- PC 采集端同时是 SPA 的认证代理：桌面端读取采集端持有的后端 Token 并注入页面，实现自动登录与无刷新续期，不需要在 SPA 里重复登录。
- 系统托盘常驻，提供主界面、服务器设置、重启采集端、日志目录和退出。
- 单实例锁：重复启动只会聚焦已有窗口。

## 窗口、菜单与主题

- 只有一个 `BrowserWindow`：远程 SPA 占据窗口自身的 `webContents`，本地设置页是覆盖整个内容区的 `WebContentsView`；打开设置只切换视图显隐，窗口数量不变。
- Windows 与 Linux 不显示默认的 File/Edit/View/Window 应用菜单；主窗口与设置视图都启用 `autoHideMenuBar`。托盘仍提供服务器设置、重启采集端与退出。macOS 保留系统标准菜单。
- 主窗口跟随 SPA 的 `html[data-theme]`：`dark` 映射深色原生标题栏与 `#0d0d14` 背景，`light` 映射浅色与 `#f5f7fa`，`glacier` 映射浅色原生标题栏与 `#e8f4fc` 内容背景（原生边框按浅色处理，页面内容仍是冰川蓝）。
- 主题由主进程向页面注入只读观察器读取，经 `console.log` 标记回传给主进程。远程主窗口仍无 preload、无 IPC，页面拿不到 Node/Electron API；页面理论上能伪造标记，影响仅限于窗口底色。
- 窗口创建时按系统偏好选择 `#0d0d14` 或 `#f5f7fa`；SPA 初始化前不改写 `nativeTheme.themeSource`。
- F5 或 Ctrl+R 重新加载页面；F12 或 Ctrl+Shift+I 仅在开发环境（未打包）打开 DevTools。
- 主窗口设置 `backgroundThrottling: false`，窗口在后台时 SSE、WebSocket 与计时器仍按实时节奏运行。

## 系统设置联动与模式切换

SPA 设置页的「系统设置」行仍使用 `axeuh://open-settings`，SPA 代码行为不变。

- Android：WebViewClient 拦截该 scheme，打开 Android 系统设置页。
- Windows 桌面端：主窗口在导航策略之前拦截同一 scheme，阻止导航，并在同一窗口内显示本地设置视图（`axeuh://bundle/index.html#/settings`）。设置视图不是独立窗口，也不会被当作外部链接。
- 设置视图的「返回主界面」只摘除覆盖层，远程 SPA 仍保持原有页面、滚动位置与登录状态。

## 自动登录与 Token 刷新

桌面端不在自己手里保存后端密码或长期凭据，认证由 PC 采集端代理：

1. PC 采集端用 `backend_token` 或账号密码完成一次后端认证，凭据与 Token 生命周期都归采集端管理。
2. 桌面端通过 stdio JSON-RPC `auth.token` 从采集引擎取得后端 Token 内存快照 `{ token, expires_in }`。
3. 桌面端通过 `executeJavaScript` 向主窗口 SPA 注入脚本：写入 `localStorage.mobile_token`，并派发 `CustomEvent('axeuh-token-refresh', { detail: token })`。
4. SPA 的 `useApi` 监听该事件，更新内存 Token、`localStorage` 与登录状态，页面不刷新、不重新登录。

刷新节奏：页面加载完成时同步一次；之后默认每 5 分钟轮询，只有 Token 变化时才再次注入。`AXEUH_TOKEN_POLL_MS`（毫秒，最小 100）可覆盖轮询间隔并关闭 30 秒节流，`AXEUH_QA=1` 同样关闭节流，仅用于测试。

安全边界：

- Token 只经子进程 stdin/stdout 的 JSON-RPC 与 `executeJavaScript` 传递，不写入 URL 查询串或 hash，不写入桌面端日志（日志最多记录 `expires_in`）。
- 该事件由桌面壳与 Android `WebTokenBridge` 共同派发（字符串 detail）；Android 在页面完成、回到前台、`auth_token` 变化时注入。
- 采集端未登录或后端 Token 为空时桌面端不注入，SPA 仍按原有逻辑要求手动登录。

## 架构

桌面端分四个部分：

| 部分 | 行为 |
| ---- | ---- |
| 主窗口 | 唯一的 `BrowserWindow`，`webContents` 加载 `${server}/mobile/`，无 preload，`sandbox: true`、`contextIsolation: true`、`nodeIntegration: false`；导航限制在服务器 origin 内 |
| 设置视图 | 同一窗口内的 `WebContentsView` 覆盖层，加载 `axeuh://bundle/index.html#/setup`、`#/settings`、`#/error`；唯一加载 preload 的 webContents，通过 `contextBridge` 暴露 IPC API |
| PC 采集引擎子进程 | `python.exe pc_sensor_app.py --stdio --data-dir <userData>/pc-sensor --parent-pid <electron pid>`，由 `SensorSupervisor` 启动、握手、重启和停止；与桌面端只经 stdin/stdout JSON-RPC 通讯（不监听端口），同时作为 SPA 的认证代理 |
| 托盘 | 显示服务器主机与采集端状态，动作包括打开主界面、服务器设置、重启采集端、打开日志、退出 |

设置视图按路由加载本地 Vue 应用。`axeuh://` 协议只在应用内注册，主窗口与设置视图共享同一个协议处理器，但只有设置视图获得 preload。退出时先停采集端，再执行窗口与会话清理，超时 8 秒。

## 安装

发行产物有三种，均为 Windows x64：

| 产物 | 用途 |
| ---- | ---- |
| `Kinship-Desktop-Setup-<version>-x64.exe` | NSIS 安装器，按用户安装，可选安装目录，创建桌面与开始菜单快捷方式 |
| `Kinship-Desktop-Portable-<version>-x64.exe` | 便携版，单文件启动，不写安装目录 |
| `Kinship-Desktop-<version>-x64.zip` | 解压即用目录版 |

要求 Windows 10 或 Windows 11 x64。安装包目前未签名，首次运行可能出现 SmartScreen 警告，需要用户确认后再运行。安装器是 per-user 模式，不申请管理员权限，默认安装到 `%LOCALAPPDATA%\Programs\Kinship Desktop`。

从旧版（`Axeuh-Health-Desktop-*`）升级：

1. 安装新版后，旧的 `%LOCALAPPDATA%\Programs\Axeuh Health Desktop` 目录及其卸载项仍会保留。
2. 运行 `powershell -ExecutionPolicy Bypass -File scripts\cleanup-legacy-install.ps1`（可先加 `-WhatIf` 预览），或手动卸载旧版，避免新旧两个 appId 同时运行、争用单实例锁与通知。
3. 脚本不读取也不删除 `%APPDATA%\Axeuh Health Desktop`；用户数据由新版继续使用。

## 首次启动

1. 配置网络层。添加直连或 FRP 层，只填协议、主机和端口（例如 `https://your-server.example:8768`），不要带 `/api` 或 `/mobile/` 路径。可以添加多层并上下排序；桌面端按顺序探测，第一个健康的层成为当前连接。HTTP 仅允许 localhost 用于本机开发。
2. 处理证书。公共 CA 签发的有效证书直接通过；自签名证书可检查后固定指纹，或在该层显式选择“跳过校验”（只对该层生效）。
3. 点击“保存并探测”。成功后会显示每层状态、延迟与当前层；全部失败时保留在第一步并展示失败原因。
4. 配置 PC 采集端。当前层地址会自动作为上报地址；填写认证方式和采集范围，认证支持账号密码或后端访问令牌。这里配置的凭据同时用于采集上报与 SPA 自动登录。
5. 点击“完成设置”。配置写入本机，主窗口打开 `${origin}/mobile/`，设置视图在同一窗口内收起；SPA 通过采集端 Token 自动登录，无需再次输入账号密码。

设置页可再次修改网络层与采集端配置。保存网络层会更新活动地址，并按该层 TLS 模式同步 PC 采集端。

设置页的**左侧栏就是标签栏**：网络 / PC 采集端 / 数据预览 / 启动与行为 / 关于 / 重置 六个分区按标签分页，点哪个只渲染哪一页（DOM 里同时只存在一个 `.settings-section`），切换时内容区回到顶部；底部「保存采集端设置 / 还原采集端」只属于「PC 采集端」页，其它页不显示。这样不再是一条长滚动页加锚点跳转。

## 网络层与证书

- `network.layers` 是唯一真源，`server` / `transport` 由活动层派生，不在 UI 中单独编辑。
- 层类型为 `direct`、`frp`、`p2p`。P2P 仅保留类型占位，保存会被拒绝（`P2P_NOT_AVAILABLE`），不接入信令与数据面。
- 每层独立 TLS 模式：`system`（系统校验）、`pinned`（固定该主机叶子证书 SHA-256）、`insecure`（仅该层跳过校验，需显式确认）。
- 只有 `ERR_CERT_AUTHORITY_INVALID` 可以按“固定该叶子证书”的方式放行。主机名不匹配、证书过期、证书链无法解析等错误不会被绕过，吊销状态仍按 Chromium 默认策略处理。
- 检查并信任证书后，证书链写入 `<userData>/ca-bundle.pem`。Pinned 层的 PC 采集端使用该文件校验；`insecure` 层对应 `ssl_verify=false`，不会影响其他层。
- `userData` 在 Windows 上是 `%APPDATA%\Axeuh Health Desktop`。

## 重置

设置页底部的“重置”分区提供“重置所有参数”，用于把本机恢复到首次启动状态。入口只在设置视图可用，主进程会停止 PC 采集端、清除桌面配置（网络层、证书信任与 CA 证书、窗口与启动设置）、采集端账号/访问令牌与采集参数，以及旧 SPA 的存储、Cookie 和 Token 注入状态。

- 二次确认：第一步展示清除范围，第二步必须输入 `重置` 才能点击“确认重置”；取消、Esc 或点击遮罩不会调用重置接口。
- 日志保留：`<userData>/logs/desktop.log` 与采集端日志不会被删除。
- 完成后自动回到首次启动的“配置网络层”页面，需要重新添加网络层并配置 PC 采集端。此操作不可撤销。

## PC 采集端

桌面端的采集引擎源码唯一真源是 `desktop/pc-sensor/`。引擎由桌面端以内置子进程方式启动，两者只经 stdin/stdout 行分隔 JSON-RPC 通讯：**不监听本机端口、没有 `pc_config` 网页**。独立托盘版与 `Kinship-PCSensor.exe` 已退役。

- 运行时：`resources/pc-sensor/runtime/`，Python 3.11.9 embeddable 包，版本与 SHA-256 固定在 `scripts/python-embed.lock.json`；依赖 wheel 固定在 `scripts/pc-sensor-requirements.txt`。
- 源码：`resources/pc-sensor/app/`，由 `npm run stage:pc-sensor` 从仓库 `desktop/pc-sensor/` 复制。
- 数据目录：`%APPDATA%\Axeuh Health Desktop\pc-sensor`，存放 `config.json`、`pc_sensor_config.json`、`pc-sensor.log`。
- 无独立托盘与网页：子进程只以 `--stdio` 运行，托盘与界面由桌面端提供。
- 配置字段：服务器地址、用户名与密码或后端访问令牌、无人判定阈值、窗口追踪、无人检测、锁屏检测、`ssl_verify`、`ssl_ca_file`、`agent_id`、`agent_name`。密码使用 Windows DPAPI 加密保存，明文不落盘。
- 启动与就绪：桌面端 spawn 引擎后等待其 `ready` 事件（20 秒超时），之后按 `status` 事件与请求响应维护状态；异常退出按退避策略重启。没有端口、没有外部实例接管。
- 认证代理：桌面端经 RPC `auth.token` 取得后端 Token 快照，再注入 SPA 供其自动登录与续期。引擎只返回内存中的 Token，不写日志；桌面端不保存后端密码，也不把 Token 放进 URL。
- 状态与测试：「PC 采集端」分区内是单行健康条（状态点 + 一句话摘要 + 详情/收起），默认只占一行，点「详情」展开服务器连接、待上传队列、最后上报、进程号与登录失败原因；动作（测试登录 / 重启采集端 / 查看日志 / 打开日志目录 / 进入数据预览）每个只出现一次。左栏底部的状态按钮是全局小指示，与健康条同源同措辞。“测试登录”走 RPC `sensor.test_login`，不改变采集状态。
- 本地数据预览（零上传）：设置页「数据预览」分区是「一行工具条 + 标签栏 + 单个面板」，不再把所有内容铺在一页里。工具条只有启用开关、实时徽标与计数、立即采集、查看日志；下面七个标签每次只渲染一个面板：
  - **采集历史**：最近 50 条采集记录（时间、触发原因、进程、窗口标题、文本摘要、字数、来源），整宽列表、面板内滚动；点任意一行选中并自动切到「记录详情」。
  - **记录详情**：缩略图与灯箱原图、元数据（变化率、尺寸、对齐、合并次数、UIA 应用/标题/网址/元素/耗时）、结构化文本 / OCR 文本 / 元素表三个子标签、「← 返回历史」。OCR 子标签展示的是当前选中帧的 OCR 结果；从 OCR 列表点「在详情中查看」会选中该帧并直接把子标签定位到 OCR 文本。该帧没有跑 OCR 时（可访问性树文本已够用时引擎会跳过）会说明原因并给「去 OCR 文本列表」的入口。
  - **OCR 文本**：实际生效引擎与可用性、当前触发策略（自动时显示「少于 N 字 / 少于 M 行时跑 OCR」、总是 OCR、强制进程数）、最近 N 帧中有多少条命中 OCR，以及命中帧的列表（时间/触发/进程/标题/引擎/字数/耗时），点条目展开看全文。没有内容时按「OCR 源关闭 / 引擎设为关闭 / 引擎不可用 / 最近帧都没识别到文字 / 还没有采集」给出具体原因。
  - **应用时长 / 剪贴板 / 活跃度**：各自一屏，不再纵向堆叠。
  - **采集设置**：采集模式、空闲兜底间隔、最小间隔、保留帧数、OCR 引擎、**OCR 触发条件**、六个数据源开关与可用性说明、隐私提示；改动即时保存（开关与下拉立即提交，数字输入 600ms 防抖），没有单独的保存按钮与脏标记。事件模式下空闲兜底帧只在画面明显变化（`min_change_ratio`，默认 0.02）时才落帧，且不附截图。
    - OCR 触发条件四项：策略（自动 / 总是 OCR）、最少字符数（默认 40，0 表示不按字符数判断）、最少行数（默认 0 表示不启用，按可访问性树文本的非空行数算）、强制 OCR 进程（逗号分隔，与内置终端名单合并）。自动模式下满足任一条件就跑 OCR：树文本为空 / 少于最少字符数 / 少于最少行数 / 进程在名单里；「总是 OCR」跳过判断、每帧都跑。
    - 未触发时引擎会在帧上写 `ocr_skip`（例如「文本已够用：53 字 / 9 行（门槛 0 字 / 5 行）」或 8 秒限流说明），「记录详情 → OCR 文本」直接显示「本帧未跑 OCR：<原因>」。
  - 实时：引擎每存一帧就推送 `{"event":"preview.frame","data":<摘要>}`，桌面端经 `axeuh:preview:event` 转给设置视图，新帧直接插到历史头部；「跟随最新」默认开启（手动点选历史后自动关闭），兜底每 3 秒拉一次摘要做对账。工具条右侧「实时/等待事件」徽标显示最近一次事件时间。
  - 立即采集：工具条「立即采集」走 RPC `preview.capture`（trigger 固定 `manual`），失败时显示引擎给的中文原因（未启用 / 屏幕源关闭 / 命中隐私名单 / 截屏失败）。
  - 上传到服务器（`upload_enabled`，默认关闭）：在「采集设置 → 上传到服务器」开启后，引擎每存下一帧就把**文本与元数据**（时间、触发、应用/窗口/网址、结构化文本、OCR 文本、字数、来源、未跑 OCR 原因、尺寸/变化率等，共 22 个字段）以 `type=pc_preview` 投递到现有 PC 采集上报队列，后端落盘 `daily/<date>/pc_preview.jsonl`。payload 里的 `frame_id` 是**全局唯一 uid**（`<instance8>-<毫秒>-<序号>-<随机4位>`，引擎重启也不重复），`frame_local_id` 才是会话内短号（桌面历史显示的那个，重启会从 f1 重计）；后端按 `(agent, 日期, frame_id)` 幂等去重，重发不会多写一行。文本部分单条序列化 ≤16 KiB（超限按正文收缩并置 `truncated`）。关闭时不投递、统计保留。
  - 随帧上传截图（`upload_images_enabled`，默认关闭，需先开启上传）：开启后每帧附带一张 JPEG，但**事件模式下的空闲兜底帧不附截图**（只留文本与元数据）；固定间隔模式的定时帧照常附图——`upload_image_quality=full` 为 1280 宽原图（约 80–150 KB），`thumb` 为 800 宽缩略图（约 40–70 KB）。后端解码后保存到 `daily/<date>/screenshots/<HHMMSS>_<frame_id>.jpg`（与 `audio/` 同级），`pc_preview.jsonl` 里只留 `image_file` / `image_bytes` / `image_quality` / `image_sha256`，**base64 绝不落盘**。图片 >1 MiB、上报队列积压 >100 条或单条事件 >2 MiB 时跳过截图并写 `image_skip` 原因。
  - 上传状态回显在 `preview.status.upload`：`enabled / images_enabled / image_quality / enqueued / pending / last_enqueue_at / last_upload_at / last_error / images_enqueued / last_image_at`，界面显示「已上传 N 帧 · 队列 N 条 · 最近时间 · 截图 N 张 · 最近截图时间 · 最近错误」，并可在同一分组里切换截图开关与清晰度。
  - 读取 UIA 不再只读到自己：主按钮「读取 UIA（3 秒后）」先倒计时 3 秒再读前台窗口，留出切窗口时间；「选择窗口…」走 RPC `preview.windows` 列出可见顶层窗口（进程 + 标题，Kinship 自身标「本应用」），选中后按该 `hwnd` 定点读取。
  - 数据来源与字段见 [`pc-sensor/README.md`](pc-sensor/README.md) 的「本地数据预览」。预览数据默认只存引擎内存，只有显式开启上传后才会按上面的字段上行；截图文件只由后端写入 `screenshots/`。
- 日志：桌面端日志在 `<userData>/logs/desktop.log`，采集端日志在 `<userData>/pc-sensor/pc-sensor.log`。入口有两处：数据预览工具条的「查看日志」按钮，以及「PC 采集端」健康条展开区。面板通过 `startLogStream` 实时追加（初始快照最近 300 行，桌面端 / PC 采集端两个标签），支持自动跟随、暂停跟随、手动刷新与打开日志文件夹；关闭面板或窗口会停止订阅。两边都不记录 Token 明文。

从独立托盘版迁移：

1. 退出旧的 `Kinship-PCSensor.exe` / `Axeuh-PCSensor.exe` / `python pc_sensor_app.py`（独立版已退役，不再提供下载与打包脚本）。
2. 启动桌面端，它会启动内置引擎；设置页「数据预览」分区可查看本机采集结果。

引擎的启动参数、stdio 协议、配置字段见 [`pc-sensor/README.md`](pc-sensor/README.md)。

## 故障排查：缺少内置 PC 采集端运行时

症状：保存设置时提示“缺少内置 PC 采集端运行时”，路径类似 `C:\Users\<用户>\AppData\Local\Temp\<随机目录>\resources\pc-sensor\runtime\python.exe` 或同一目录下的 `app\pc_sensor_app.py`。

原因：便携版（portable exe）启动时会把资源自解压到 `%TEMP%\<随机目录>`。Windows 杀毒软件可能把 `python.exe` 或 `pc_sensor_app.py` 当作可疑文件隔离，自解压也可能因权限或磁盘问题不完整；直接在压缩包内运行、或从会被清理的临时目录运行，同样会出现该错误。

处理顺序：

1. 优先改用 NSIS 安装版。安装版使用固定的安装目录，不依赖 `%TEMP%` 自解压，最稳定。
2. 或把 zip 解压到本地固定目录后再运行，不要直接从压缩包内启动，也不要放在会被系统清理的临时目录。
3. 将应用目录（包含 `resources\pc-sensor`）加入 Windows 安全中心或第三方杀毒软件的排除项，避免 `python.exe`、`pc_sensor_app.py` 被隔离。
4. 删除 `%TEMP%` 下旧的随机解压目录后重新启动，排除残留文件干扰。

新构建的便携版固定解压到 `%TEMP%\KinshipDesktop`，运行时位于 `%TEMP%\KinshipDesktop\resources\pc-sensor\runtime\python.exe`；旧版本仍使用随机目录或 `%TEMP%\AxeuhHealthDesktop`。

桌面端按以下顺序查找运行时，取第一个同时存在 `runtime\python.exe` 与 `app\pc_sensor_app.py` 的目录：

1. 环境变量 `AXEUH_PC_SENSOR_ROOT`（相对路径按应用目录解析）
2. 应用资源目录 `resources\pc-sensor`
3. `%APPDATA%\Axeuh Health Desktop\pc-sensor-runtime`
4. `%LOCALAPPDATA%\Programs\Kinship Desktop\resources\pc-sensor`
5. `%LOCALAPPDATA%\Programs\Axeuh Health Desktop\resources\pc-sensor`（旧版安装目录）
6. 应用目录的上一级 `pc-sensor`

采集端配置现在会先写入本机，再启动采集端。因此即使运行时缺失，服务器地址与采集端设置也会保存；补装或修复运行时后重启桌面端即可，无需重新填写。

## 构建

前置条件：Node.js 20+、npm，以及能访问 Python 官方下载源和 PyPI 的网络。

```bash
cd desktop
npm ci
npm run stage:pc-sensor
npm run build
npm run dist:win
```

- `npm ci` 安装锁定依赖。
- `npm run stage:pc-sensor` 下载 Python 3.11.9 embeddable 包与固定 wheel，解压到 `resources/pc-sensor/runtime/`，复制采集端源码到 `resources/pc-sensor/app/`，并生成 `manifest.json`。该目录被 gitignore。
- `npm run build` 编译主进程（tsc）、打包 preload（esbuild）、构建 renderer（Vite）。
- `npm run dist:win` 依次执行 stage、build，并生成 NSIS、portable、zip 三件套到 `release/`。

在 Linux 上构建 Windows 包：

- Wine 方案可用。便携 Wine 11.20 实测可完成构建：

  ```bash
  PATH=/tmp/wine-portable/wine-11.20-amd64-wow64/bin:$PATH \
  WINEPREFIX=/tmp/wine-portable/prefix \
  WINEDEBUG=-all \
  WINEDLLOVERRIDES=mscoree,mshtml= \
  npm run dist:win
  ```

- Docker 方案可用 `electronuserland/builder:wine` 镜像，在容器内执行同样的命令。
- Windows 原生构建同样可行，且 NSIS 安装器相关步骤最稳定。

## 产物校验

```bash
node scripts/verify-pc-sensor-runtime.mjs   # 运行时结构、PE32+、扩展模块、_pth、Chart.js
node scripts/check-no-secrets.mjs           # 拒绝配置、日志、备份、旧 exe、私钥与个人域名
node scripts/verify-win-artifacts.mjs       # 三件套文件名、大小、zip 内容、asar 内容
npm run typecheck
npm run test:unit
xvfb-run -a npm run test:e2e
```

`verify-win-artifacts.mjs` 需要已经生成 `release/` 产物。`check-no-secrets.mjs` 只扫描已暂存的 `resources/pc-sensor/`，不会读取安装包内部。

## 目录结构

```
desktop/
├── src/main/           Electron 主进程
│   ├── main.ts         应用入口、单实例锁、userData
│   ├── desktop-app.ts  启动编排、托盘、关闭到托盘
│   ├── app-controller.ts 配置、服务器、证书预检、窗口生命周期
│   ├── ipc/            IPC 注册与发送方校验
│   ├── lib/            采集引擎监管（stdio RPC）、配置、TLS、日志、窗口状态
│   ├── windows/        主窗口、设置视图
│   └── shell/          axeuh 协议、导航、权限、托盘、退出
├── src/preload/        preload，仅设置视图加载
├── src/renderer/       本地 Vue 应用（setup/settings/error）
├── src/shared/         类型、常量、IPC 通道
├── scripts/            stage、verify、no-secrets、图标生成
├── resources/          icon.png/icon.ico；pc-sensor/ 由 stage 生成
├── tests/              Vitest 单元测试
├── e2e/                Playwright 端到端测试
├── electron-builder.yml
└── package.json
```

以下目录不入库：`resources/pc-sensor/`、`dist/`、`release/`、`node_modules/`、`.cache/`、`test-results/`、`playwright-report/`。

## 已知限制与安全注意

- 安装包未签名，SmartScreen 会提示；没有自动更新，升级需要重新下载安装。
- 桌面端版本由 `desktop/package.json` 的 `version` 决定（当前 0.1.0，与仓库根 `VERSION` 0.1.0 一致）；两者独立演进，不需要强行对齐。
- 设置页的“启动与行为”开关可编辑并立即保存：`minimizeToTray` 默认开启，关闭窗口只隐藏到托盘；关闭该开关后关闭会销毁主窗口，但托盘存在时应用与采集端继续运行。`openAtLogin` 在 Windows 上使用 `app.setLoginItemSettings`，便携版以 `PORTABLE_EXECUTABLE_FILE` 为目标；Linux/macOS 为空操作。重置会清除登录项。
- 网络层、探测、日志流与窗口行为的通道和类型见 [`docs/network-layer-ipc.md`](docs/network-layer-ipc.md)。P2P 仅保留类型占位（UI 显示“未接入”），本轮不接入信令与数据面。
- 在 Wine 下可以构建产物，但不支持在 Wine 中安装 NSIS 安装器。安装验证请在 Windows 上进行。
- 不得分发 `desktop/pc-sensor/dist/Axeuh-PCSensor.exe`（旧）或 `desktop/pc-sensor/dist/Kinship-PCSensor.exe`（新）。两种单文件 exe 都会内嵌本机 `config.json` 与 `pc_sensor_config.json`，可能携带 token、密码和服务器地址。
- PC 采集端的 `backend_token` 沿用现有 `pc_sensor_config.json` 明文存储设计；优先使用账号密码 + “记住密码”（DPAPI）。如必须使用长期 Token，请依赖本机账户权限保护数据目录。
- 公开导出 allowlist 已拒绝 `desktop/pc-sensor/dist`（单文件 exe 内嵌本机配置，不公开分发）；示例配置中的真实域名已改为占位符。运行 `tools/kinship_export` 前仍须复核。
- 主窗口加载远程页面，必须保持无 preload、沙箱开启。任何 preload 都只允许挂在本地设置视图。
- 后端 Token 只经采集端内存快照注入 SPA：不落日志；Android 通过 `WebTokenBridge` 派发同一事件，后续刷新只经 WebView `evaluateJavascript` 注入；bootstrap URL 的 token 由 SPA 消费后立即剥离。
- 证书信任只对明确固定的主机与叶子证书生效，不做全局 `--ignore-certificate-errors` 式放行。
- 从旧版升级后旧安装目录、卸载项与快捷方式不会自动消失；需要时运行 `scripts/cleanup-legacy-install.ps1`。`%APPDATA%\Axeuh Health Desktop` 始终保留。
