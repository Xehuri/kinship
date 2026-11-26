# Windows 桌面端 (desktop)

Electron 网页套壳 + 内置 PC 采集引擎（stdio JSON-RPC，无本机 HTTP/网页）。功能与构建细节见 `README.md`，本文件只给 agent 的工作约束。

## 技术栈

- Electron 45 + TypeScript
- 主进程用 `tsc` 编译；preload 用 `tsc` 类型检查、`esbuild` 打包为 CJS
- renderer 用 Vue 3 + Vite，测试用 Vitest
- 打包用 electron-builder 26，目标 NSIS / portable / zip

## 入口与结构

| 路径 | 职责 |
| ---- | ---- |
| `src/main/main.ts` | 应用入口、单实例锁、`userData`、协议注册 |
| `src/main/desktop-app.ts` | 启动编排、托盘、关闭到托盘、退出清理 |
| `src/main/app-controller.ts` | 配置、服务器地址、证书预检、窗口生命周期 |
| `src/main/ipc/handlers.ts` | IPC 注册与发送方校验 |
| `src/main/lib/*` | 采集引擎监管（stdio RPC 客户端/协议映射）、配置、TLS、日志、窗口状态 |
| `src/main/windows/*` | 主窗口、设置视图（单窗口覆盖层） |
| `src/main/shell/*` | `axeuh://` 协议、导航、权限、托盘、退出、Token 注入脚本 |
| `src/preload/preload.ts` | 设置视图 preload，暴露 `window.axeuh` |
| `src/renderer/*` | 本地 setup / settings / error Vue 应用 |
| `scripts/*` | stage / verify / no-secrets / icon |
| `e2e/*` | Playwright 用例 |

## 命令

```bash
npm run typecheck
npm run build
npm run test:unit
xvfb-run -a npm run test:e2e
npm run stage:pc-sensor
node scripts/verify-pc-sensor-runtime.mjs
node scripts/check-no-secrets.mjs
npm run dist:win
```

## 边界

- 只改 `desktop/`。不修改 backend、frontend、app。
- PC 采集端源码在仓库 `desktop/pc-sensor/`；`resources/pc-sensor/` 是 stage 产物，不手改。
- 不重复父级 `AGENTS.md` 的通用规则，只写桌面端特有约束。

## 硬规则

- 单窗口：只能有一个 `BrowserWindow`（远程 SPA 的 `webContents`）；设置页是同一窗口内的 `WebContentsView` 覆盖层，不得再创建独立设置窗口。打开/返回设置只显隐视图。
- 远程主窗口绝对不能挂 preload，必须保持 `sandbox: true`、`contextIsolation: true`、`nodeIntegration: false`；preload 只允许挂在本地设置视图。
- 主窗口主题同步由注入的只读观察器经 console 标记回传，不挂 preload；不要恢复默认应用菜单。
- IPC 只允许设置视图调用，发送方校验不能放宽到主窗口或其他 webContents。
- 网络层：`desktop-config.json` schemaVersion=3 的 `network.layers` 是唯一真源，`server`/`transport` 由活动层派生。启动时按顺序探测 direct/frp 层（GET `/health`），选第一个健康层并同步同一 origin 给 SPA 与 PC 采集引擎；主窗口加载失败只对剩余层重试一次。P2P 仅类型占位，保存返回 `P2P_NOT_AVAILABLE`。旧 `NETWORK_CONFIG_GET/SAVE` 仅兼容 transport 表单。契约见 `docs/network-layer-ipc.md`。
- 设置页 UI：setup 与 settings 共用 `NetworkLayersEditor`，网络保存后才允许进入 PC 采集端步骤；启动开关走 `WINDOW_PREFS_SAVE` 立即保存；日志面板走 `LOGS_STREAM_START/STOP` + `LOG_EVENT` 实时追加，关闭即停止；P2P 只显示“未接入”占位，不进入保存列表。
- `axeuh://open-settings` 由 Android 与桌面端分别处理：桌面端主窗口必须在导航策略之前拦截，不得导航到该 scheme，也不得当作外部链接打开；桌面端在同一窗口内显示设置视图。
- Token 桥：PC 采集引擎是 SPA 的认证代理。桌面端经 stdio JSON-RPC `auth.token` 取后端 Token 快照，再经 `executeJavaScript` 写 `localStorage.mobile_token` 并派发 `CustomEvent('axeuh-token-refresh', { detail: token })`；只在 Token 变化时注入。桌面端 Token 不得进入 URL 查询串/hash，不得写日志；Android bootstrap URL 除外（SPA 消费后立即剥离），并应通过 `WebTokenBridge` 在 `onPageFinished`、`onResume` 与 `auth_token` 变化时派发同一事件（字符串 detail），桌面端行为不变。
- TLS 信任必须绑定主机与叶子证书 SHA-256，只放行 `ERR_CERT_AUTHORITY_INVALID`；主机名、有效期、链解析错误不得绕过。
- 密码明文不落盘，采集端只用 DPAPI 密文或后端访问令牌。
- **本机零 HTTP**：桌面端与采集引擎之间不得使用 HTTP/端口通讯；一切交互走子进程 stdin/stdout 行分隔 JSON-RPC（方法表见 `desktop/pc-sensor/README.md`）。不得引入本机监听端口、网页或独立设置窗口。
- 采集引擎 `backend_token` 仍是现有明文落盘设计；优先账号密码 + DPAPI；公开导出前复核示例域名。
- 独立采集端 exe、托盘与 `pc_config` 网页均已退役，不得恢复；采集引擎只以 `--stdio` 形态由桌面端启动。
- 结束进程只按 PID，禁止 `pkill` / `killall`。
- 采集引擎只使用内置 runtime（`resources/pc-sensor/runtime`），不依赖系统 Python。
- staged 运行时的 `python311._pth` 必须包含 `..\app`，否则采集端源码不可导入。
- `resources/pc-sensor/`、`dist/`、`release/`、`.cache/` 不入库。
- 报“缺少内置 PC 采集端运行时”先查杀毒隔离、便携版解压完整性与 `%TEMP%\KinshipDesktop`；配置已先落盘，修复运行时后重启即可。
- 提交时只 `git add` 明确路径，禁止 `git add -A`。
- 重置所有参数只允许从设置视图发起，必须二次确认（第二步输入 `重置`），且不得删除运行日志。
- 数据预览（默认不上传）：`src/main/lib/sensor-preview.ts` 只做字段映射，预览数据只经 IPC 交给设置视图；不得写入磁盘（引擎侧只有 `preview_config.json`）、不得新增本机端口，渲染层必须用文本插值、禁止 `v-html`。**唯一例外**是用户显式开启的「上传到服务器」（`uploadEnabled` → 引擎 `upload_enabled`，默认关闭）：把每帧的文本与元数据经现有 PC 采集上报通道发到后端 `daily/<date>/pc_preview.jsonl`（文本部分 ≤16 KiB）。新增字段要同步 `PreviewUploadStatus`、映射器、假引擎与测试。
- 截图上传是上传功能的**二级开关**（`uploadImagesEnabled` → `upload_images_enabled`，默认关闭，且必须 `uploadEnabled` 才生效）：开启后每帧附带一张 JPEG，`uploadImageQuality` 为 `full`（1280 宽）或 `thumb`（800 宽）；**事件模式下的空闲兜底帧不附截图**（只留文本与元数据，且只在画面明显变化时才落帧），固定间隔模式的定时帧照常附图。后端把图片保存到 `daily/<date>/screenshots/<HHMMSS>_<frame_id>.jpg`，JSONL 只留 `image_file` / `image_bytes` / `image_quality` / `image_sha256`，**base64 绝不落进 JSONL**；引擎侧跳过时写 `image_skip` 原因。旧引擎没有 `images_enqueued` 时整组截图控件隐藏。开关/质量必须在 `status.upload.images_enabled` / `image_quality` 回显，否则重开面板状态会丢。
- 隐私文案不得再承诺「永不上传」或「不上传截图」：统一口径是「默认只保存在本机内存；上传需显式开启，截图还要再单独开启」。相关文案分布在 `SettingsView.vue` 的分区说明、`SetupView.vue` 的提示、`PreviewSettingsPanel.vue` 的隐私块与引擎 `PRIVACY_NOTICE`，改一处要同步其余。
- 预览 IPC 一律走 `register()`（sender-guard），不得裸 `ipcMain.handle`；新增/修改通道要同步 `src/shared/ipc.ts`、`src/preload/preload.ts`、`src/shared/validation.ts`（patch 白名单）与 `tests/main/scaffold.test.ts`。
- 预览数据源与字段以 `pc-sensor/README.md` 的「本地数据预览」为准：引擎侧 `snake_case`、桌面侧 `camelCase`，映射器必须容忍缺字段（旧引擎/旧配置不能崩）。新增数据源键（如 `uia`）要同时改 service 白名单、`PreviewSourceKey` 类型、映射器与界面开关。
- UIA 手动测试走 `axeuh:preview:uia-test`（RPC `preview.uia.test`，入参 `{ hwnd?, maxElements? }`）：引擎单次读树硬超时 1.5 秒（超时只丢这一次、worker 标 stale 下次重建），桌面 IPC 预算给到 20 秒，不能按普通预览请求的短超时直接判失败；返回 `ok=false` 是「引擎可用但读不到树」，界面要显示中文原因而不是报 IPC 错误。`hwnd=0` 表示读当前前台窗口——界面必须先给用户切窗口的时间（3 秒倒计时）或用 `preview.windows` 让用户选目标窗口，否则点按钮时前台就是 Kinship 自己。
- 预览历史与实时：引擎用环形缓冲保存最近 `max_frames`（默认 20、上限 60）条完整帧；列表走 `preview.history`（轻量摘要，不含缩略图/全文）、详情走 `preview.frame`（按 id 取完整记录），**不要把含 base64 缩略图的 `preview.frames` 放进轮询**。新帧事件是 `{"event":"preview.frame","data":<摘要>}` → 主进程 `PREVIEW_EVENT` 通道（`axeuh:preview:event`，只 main→renderer），渲染层收到后插到列表头部；兜底轮询只拉摘要、间隔不少于 3 秒、分区不可见即停。`preview.capture`（trigger=`manual`）是「立即采集」入口，失败必须原样显示引擎的中文 `reason`。
- OCR 引擎下拉的选项来自引擎 `preview.status` 的 `ocr.engines`（含每项可用性与原因），不要在前端硬编码引擎清单；保存只传 `ocrEngine`。
- 数据预览分区是「一行工具条 + 标签栏 + 单面板」：标签固定为 采集历史 / 记录详情 / OCR 文本 / 应用时长 / 剪贴板 / 活跃度 / 采集设置，一次只渲染一个面板（`preview-panel-<key>`），**不要再把设置项内联展开在工具条下**，也不要把多个数据源纵向堆在一页。点历史行要切到「记录详情」；「采集设置」承载全部配置（模式/间隔/保留帧数/OCR 引擎/OCR 触发条件/六个数据源开关）。
- OCR 触发条件是引擎侧配置，桌面只做表单与回显：策略 `ocrTriggerMode`（auto/always）、`ocrMinChars`（0..4000）、`ocrMinLines`（0..400）、`ocrForceProcesses`（≤20 项，每项 ≤80 字符）。patch 必须映射到引擎的 `ocr_trigger_mode` / `ocr_min_chars` / `ocr_min_lines` / `ocr_force_processes`；`status.ocr.trigger` 缺失（旧引擎）时整组隐藏且不得下发未知键。引擎未触发 OCR 时会写帧字段 `ocr_skip`，记录详情的 OCR 空态必须优先展示它（`本帧未跑 OCR：<原因>`），不要只显示"该帧没有 OCR 数据"。
- **设置页左侧栏就是标签栏**：六个分区（网络 / PC 采集端 / 数据预览 / 启动与行为 / 关于 / 重置）按标签分页，DOM 里同时只允许存在一个 `.settings-section`；不要恢复「整页锚点滚动 + 滚动高亮」（`onSettingsScroll`/`navLocked` 一类）实现。`jumpTo` 只切页 + 内容区回顶；底栏「保存采集端设置 / 还原采集端」只在「PC 采集端」页渲染。分区 `id`（`#section-<id>`）、`aria-labelledby` 与既有 `data-test` 不得改。
- OCR 文本标签的条目必须能「在详情中查看」（`preview-ocr-open-detail`）：选中该帧 + 切到记录详情 + 子标签定位到 OCR 文本。记录详情的 OCR 子标签只反映**当前选中帧**，所以空态必须给原因（该帧没跑 OCR / 识别不到文字）并给「去 OCR 文本列表」入口，不能只写"暂无"。
- 「查看日志」除了健康条展开区，数据预览工具条必须常驻一个入口（`preview-open-logs` → `SettingsView.openLogViewer()`），因为默认折叠的入口用户找不到。

## 验证

```bash
npm run typecheck
npm run test:unit
xvfb-run -a npm run test:e2e
node scripts/verify-pc-sensor-runtime.mjs
node scripts/check-no-secrets.mjs
```

改了打包或窗口安全配置时，还要跑 `node scripts/verify-win-artifacts.mjs` 检查 `release/` 三件套。
