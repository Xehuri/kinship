# Kinship 采集引擎（PC Sensor）

运行在 Windows 上的 PC 状态采集引擎：采集前台窗口、无人/锁屏状态上报后端；
另有一组**默认只在本机内存**的数据预览源（屏幕帧 + UI Automation 结构化文本 + OCR、
剪贴板、输入活跃度、应用时长），在桌面端设置页里展示；预览数据可**选择**上传
（默认关闭，开启后只上传文本与元数据；可再单独开启「上传截图」随帧上传 JPEG）。

> 2026-11-18 起本组件不再是独立应用：它由 **Windows 桌面端**（`desktop/`）以子进程方式内置，
> 两者通过 **stdin/stdout 行分隔 JSON-RPC** 通讯，**不监听任何本机端口，也没有 `pc_config` 网页**。
> 独立的 `Kinship-PCSensor.exe`、托盘程序与 `build.bat` 已退役。

## 功能

- 前台窗口追踪（进程名 + 窗口标题）
- 无人检测（空闲超过阈值判定为无人）
- 屏幕锁屏 / 解锁检测
- 数据上报（`POST /api/pc/sync`）与 SPA 认证代理（`auth.token`）
- 本地数据预览（默认不上传）：事件驱动采集、屏幕帧 + 变化检测、**UI Automation
  结构化文本**、可切换 OCR 引擎、剪贴板、输入活跃度、前台应用时间线；可选上传
  （`upload_enabled`，默认关闭）把每帧的文本与元数据送进现有上报队列，可再单独开启
  上传截图（`upload_images_enabled`，默认关闭）随帧附带一帧 JPEG
- stdio JSON-RPC：配置读写、启停、登录测试、日志尾部、配对、预览数据（含采集历史 /
  单帧详情 / 立即采集 / 顶层窗口枚举）

## 运行方式

由桌面端启动（正常路径）：

```
<runtime>/python.exe <app>/pc_sensor_app.py --stdio --data-dir <数据目录> --parent-pid <桌面端 pid>
```

手动调试（需要本机 Python 3.11 + `pip install -r requirements.txt`）：

```bash
python pc_sensor_app.py --stdio --data-dir /tmp/pc-sensor-data
# 然后向 stdin 逐行写 JSON 请求，stdout 逐行读 JSON 响应/事件
```

| 参数 | 说明 |
|------|------|
| `--stdio` | 必填。以 stdio JSON-RPC 引擎形态运行（不带该参数会提示「独立采集端已退役」并以退出码 2 退出） |
| `--data-dir <dir>` | 可写数据目录（也支持 `--data-dir=<dir>`）。优先级：命令行 > `PC_SENSOR_DATA_DIR` > 程序目录 |
| `--parent-pid <pid>` | 每 2 秒检查一次父进程，父进程消失后自行退出（不杀父进程）；stdin EOF 同样触发退出 |
| `--silent` / `--no-tray` | 兼容旧启动参数，当前无作用（无托盘、无网页） |

数据目录下只写：`config.json`（`instance_id`）、`pc_sensor_config.json`（上报配置）、
`preview_config.json`（预览配置，首次使用预览时生成）、`pc-sensor.log`（2MB 轮转、保留 3 份）。

## stdio JSON-RPC 协议（v1）

- 传输：子进程 stdin/stdout，UTF-8，每行一条 JSON；单行上限 16 MiB；stderr 只留异常输出。
- 请求：`{"id": 1, "method": "status.get", "params": {}}`
- 响应：`{"id": 1, "ok": true, "result": {...}}` 或 `{"id": 1, "ok": false, "error": {"code": "...", "message": "..."}}`
- 事件：`{"event": "ready", "data": {...}}`（启动就绪）、`{"event": "status", "data": {...}}`（每 2 秒 + 状态变化）、`{"event": "preview.frame", "data": {...}}`（每存入一帧推一次，data 为 `preview.history` 的摘要条目）
- 错误码：`unknown_method` / `invalid_params` / `internal`；内部异常不会让进程退出。
- stdin EOF = 父进程已退出，引擎优雅收尾后退出。
- **stdout 只允许协议行**：依赖库（uiautomation、onnxruntime）会往 stdout 打日志，
  `preview/uia.py` 与 `preview/ocr.py` 在导入/推理期间把 `sys.stdout` 临时指向 stderr。

| method | 说明 |
|--------|------|
| `ping` | 版本、pid、平台、数据目录、实例标识 |
| `status.get` | 采集运行状态（running/enabled/logged_in/queue_size/current_endpoint…） |
| `config.get` / `config.set` | 读取（脱敏）/ 更新采集配置 |
| `sensor.start` / `sensor.stop` / `sensor.restart` | 启停采集器 |
| `sensor.test_login` | 重新测试后端登录（不改采集状态） |
| `auth.token` | 后端 Bearer Token 内存快照（供桌面端注入 SPA，不写日志、不落盘） |
| `logs.tail` | 读取运行日志尾部 |
| `pair.enroll` | 用 8 位配对码换取设备 Token |
| `preview.status` / `preview.config.set` / `preview.frames` / `preview.frame_image` / `preview.apps` / `preview.clipboard` / `preview.activity` | 本地数据预览 |
| `preview.history` | 采集历史摘要（新 -> 旧，`limit` 默认 30、夹紧 1–60）：`{total, capacity, frames}` |
| `preview.frame` | 按 `id` 取单帧完整记录；不存在或已淘汰 → `invalid_params` +「预览帧不存在或已被淘汰」 |
| `preview.capture` | 立即采集一帧（trigger 固定 `manual`）：`{ok, id, reason}`，失败给中文原因 |
| `preview.windows` | 枚举可见且有标题的顶层窗口（`limit` 默认 20、夹紧 1–50）；非 Windows 返回不可用 + 中文原因 |
| `preview.uia.test` | 手动读一次指定窗口（`hwnd`，0=前台）的可访问性树（界面「测试读取 UIA」按钮；返回快照或中文原因） |
| `shutdown` | 优雅退出 |

桌面端侧实现在 `desktop/src/main/lib/sensor-rpc.ts` 与 `sensor-supervisor.ts`。

## 配置

### `config.json`

| 字段 | 说明 |
|------|------|
| instance_id | 桌面端写入的实例标识（可选）：`ping` 回显，并作为预览帧 uid 的前缀（取前 8 位小写字母 / 数字，空或无效时用 `local`） |

> 旧的 `server_host` / `server_port` / `agent_token` 字段已废弃：引擎不监听端口，读到也会忽略。

### 采集配置 `pc_sensor_config.json`

| 字段 | 说明 |
|------|------|
| enabled | 是否启用 PC 感知采集（上报） |
| server_url | 后端服务器地址，建议使用带有效证书的域名，如 `https://example.com:8768` |
| endpoint_candidates | 可选多端点候选；按 priority 探测 `/health`，默认 IPv6 优先、frp 回退 |
| backend_token | 后端 Bearer Token（推荐，长期有效） |
| username | 后端登录用户名（未配置 `backend_token` 时使用） |
| remember_password | 记住密码（Windows DPAPI 加密保存，仅本机本账户可解） |
| idle_threshold | 空闲阈值（秒） |
| window_enabled / idle_enabled / screen_enabled | 各采集项开关 |
| ssl_verify / ssl_ca_file | TLS 校验与自定义 CA |
| agent_id / agent_name | 设备标识与显示名 |

配置由桌面端设置页写入并在保存后通过 RPC 生效；密码明文不落盘（只保留 DPAPI 密文），
`backend_token` 仍按既有明文落盘设计（公开导出前需复核）。

### 客户端状态上报（`POST /api/clients/state`）

采集管理器在运行期间**每 60 秒**向后端上报一次本机客户端状态快照（失败只记日志、
下个周期重试，不进入感知事件上报队列，也不影响待发 buffer）。快照包含契约规定的
九项数据源（前台窗口 / 空闲检测 / 锁屏状态 + 屏幕帧 / 界面结构 / OCR / 应用时长 /
剪贴板 / 输入活跃度）的开关、实际运行状态、配置与不可用原因，客户端级 `settings`
（预览总开关、上传三开关、隐私跳过进程**数量**、采集模式/间隔）与 OCR 触发条件的
中文规则条目，以及引擎版本与平台（`windows <release>` / `linux`）。

隐私口径：只上报开关、规则、配置数值与标签；**不含** Token、密码、证书、服务器
地址、窗口标题与进程名单内容（`privacy.skip_processes` 只报数量）。预览关闭或预览
服务未启动时，预览六项按「关闭 / 未上报」降级，不影响基础感知上报。契约真源见
仓库 `docs/dev/api-sources-status.md` 的「客户端上报内容 → PC（采集引擎）」。

## 本地数据预览（默认不上传）

预览数据**不写磁盘、默认不联网**：只保存在引擎进程内存，桌面端设置页「数据预览」
分区展示；用户可以关闭总开关或单个数据源。可选的「上传到服务器」开关默认关闭，
打开后只把每帧的**文本与元数据**送进现有 PC 上报队列；再单独打开「上传截图」
（`upload_images_enabled`，默认关闭）才会随帧附带一帧 JPEG（事件模式下的空闲兜底帧
不附图），见「可选上传」。

### 采集模型（借鉴 screenpipe 的取舍）

不是按固定帧率录屏，而是**事件触发的一次采样**，像素只是证据，真正被检索的是同一时刻
从操作系统读到的结构化文本：

| 触发 | 来源 | 硬度 |
|------|------|------|
| `app_switch` | 前台进程变化 | 硬（不受最小间隔限制） |
| `window_focus` | 同进程窗口标题变化 | 硬 |
| `clipboard` | 剪贴板新增内容 | 硬 |
| `typing_pause` | 输入空闲后恢复（`GetLastInputInfo`） | 软（受最小间隔限制） |
| `visual_change` | 每 3 秒 64×36 灰度探针超过阈值 | 软 |
| `idle` | 无任何触发时按 `interval_seconds` 兜底；画面变化需超过 `min_change_ratio` 才落帧 | 硬 |
| `manual` | 手动 / 接口 | 硬 |

- **文本优先**：先读 UI Automation 可访问性树（应用名 / 窗口标题 / URL / 元素树）；
  树文本为空 / 少于 `ocr_min_chars` 字符 / 少于 `ocr_min_lines` 个非空行、终端类应用
  （Windows Terminal、cmd、PowerShell、WezTerm 等）或读不到树时才回退 OCR；
  触发条件可配置（见「OCR 触发条件」）。默认 `ocr_min_chars=0`（不按字符数判断）、
  `ocr_min_lines=7`（非空行数少于 7 就跑 OCR）。`text_source` 标记
  `uia` / `ocr` / `hybrid` / `none`。
- **同帧配对**：采集前后各取一次焦点窗口，不一致就丢弃文本并在帧上标 `aligned=false`。
- **内容去重**：软触发的文本 hash 与上一帧相同则不写新帧，事件挂到上一帧（`deduped_hits` 累加）；
  硬检查点不去重，保证时间线有检查点。
- **空闲兜底双闸**：事件模式下没有触发时的 `idle` 兜底帧，要求画面变化超过
  `min_change_ratio`（默认 0.02；设 0 等于关掉这道闸），屏不动就不落帧；这类
  兜底检查点帧也不附带截图（截图只跟窗口切换 / 焦点 / 画面变化等事件帧走，上传
  载荷里写 `image_skip` 原因）。`capture_mode=interval` 的固定间隔采集不受这道
  变化闸约束，定时帧不是兜底检查点，照常附图。
- **省 CPU**：快速源 2 秒采样、探针 3 秒一次、OCR 最小间隔 8 秒 + 像素指纹缓存。

| 数据源 | 实现 | 默认 |
|--------|------|------|
| 屏幕帧 | mss（缺失回退 Pillow ImageGrab），64×36 灰度变化检测 | 开 |
| UI Automation 结构化文本 | `uiautomation` 2.0.29（懒导入、独立工作线程 + 超时隔离） | 开（仅 Windows） |
| OCR 文本 | 可切换：`auto` / `winsdk` / `tesseract` / `rapidocr` / `off` | 开，`auto` |
| 前台应用时间线 | 前台窗口轮询，切换与驻留时长 | 开 |
| 剪贴板文本 | Windows 原生 API；Linux 回退 xclip/wl-paste/xsel | **关**（隐私） |
| 输入活跃度 | Windows `GetLastInputInfo`，按分钟统计 | 开（非 Windows 不可用） |

### 采集历史与详情（RPC 字段）

界面右栏「采集历史 + 单帧详情」对应的四个方法，数据全部来自内存环形缓冲：

**`preview.history`**：`{"limit"?: int}`（默认 30，夹紧 1–60）→
`{"total": 当前帧数, "capacity": 环形缓冲容量(= 配置 max_frames), "frames": [FrameSummary, ...]}`，
`frames` 按**新 -> 旧**排列。`FrameSummary` 字段（顺序固定，不含
`thumb` / `text` / `ocr.text` / `elements_preview`，也不含 `_` 开头的内部字段）：

```
id, uid, ts, trigger, trigger_detail, process, title,
text_source, text_chars,
ocr_engine, ocr_chars, ocr_ms,
elements, aligned, deduped_hits,
text_head, ocr_skip
```

`id` 是会话内短号（`f1`、`f2`…，引擎重启后从 1 重新计数，桌面界面继续用它）；
`uid` 是全局唯一标识 `<instance8>-<epoch_ms>-<seq>-<rand4>`（`config.json` 的
`instance_id` 前 8 位小写字母 / 数字 + 帧采集毫秒时间戳 + 会话内序号 + 4 位随机
小写十六进制，实例缺失时前缀为 `local`），只用于上传与排查，**跨进程重启、同一秒
重启、跨设备都不会撞号**。`text_head` 是该帧融合文本的前
120 字（换行与连续空白压成单空格），用于列表行摘要；
没有文本时为空串。`elements` 来自 `uia.elements`（UIA 树真实节点数）。`ocr_skip` 是本帧
未跑 OCR 的中文原因（空串 = 跑过 OCR 或与触发判断无关），文案见「OCR 触发条件」。

**`preview.frame`**：`{"id": "<帧 id>"}`（必填非空）→ 该帧完整记录：`id / uid / ts / thumb /
width / height / change_ratio / process / title / trigger / trigger_detail / text_source /
text / text_chars / text_hash / aligned / deduped_hits / uia{...} / elements_preview[] /
ocr{engine,ms,lang,chars,truncated,text,detail} / ocr_skip`；帧不存在或已被淘汰返回
`error.code=invalid_params`、`message="预览帧不存在或已被淘汰"`。单帧元素表最多 120 条
（`elements_preview`），即使每个字段都顶到 UIA 的 2048 字符上限，单帧 JSON 约 2.1 MiB，
仍远低于 16 MiB 的单行协议上限（典型单帧约 10 KiB）。

**`preview.capture`**：`{}` → `{"ok": bool, "id": str, "reason": str}`，立即采集一帧
（`trigger` 固定 `manual`，硬检查点，不参与内容去重）。失败时 `ok=false`、`id=""`，
`reason` 是中文原因：`本地数据预览未启用` / `屏幕帧数据源已关闭` / `命中隐私进程名单，已跳过本次采集` /
`截屏失败: ...` / 截屏后端自己的说明（如「没有图形显示」）。

**`preview.windows`**：`{"limit"?: int}`（默认 20，夹紧 1–50）→
`{"available": bool, "detail": str, "windows": [{"hwnd", "title", "process", "pid"}]}`。
只列可见且有标题的顶层窗口（ctypes `EnumWindows` + `IsWindowVisible` + 进程名），
按「进程名 + 标题」去重；非 Windows 或枚举失败时 `available=false` + 中文 `detail` + 空数组。

**事件 `preview.frame`**：每次**成功存入**一帧后引擎主动写一行
`{"event": "preview.frame", "data": FrameSummary}`，data 与 `preview.history` 条目同构
（`LineWriter` 线程安全写；写失败只记日志、不影响采集）；内容去重命中（只是把触发挂到
上一帧）**不推送**。

`preview.status` 另带 `max_frames`（int，1–60），供界面「保留帧数」控件回显；
`ocr.trigger` 透出当前触发配置：`{"mode", "min_chars", "min_lines", "force_processes"}`（snake_case）；
`upload` 透出可选上传的配置与状态（十字段，见「可选上传」）。

### 可选上传（`upload_enabled`，默认关闭）

默认关闭时引擎不为预览数据产生任何上报请求。打开后每**成功存入一帧**就投递一条
事件（内容去重命中不产生新帧，不投递），并复用现有上报队列（`POST /api/pc/sync`；
认证、重试、端点选择全部沿用既有实现，不新增端口/HTTP 客户端）。

事件形状（`payload` 只有文本与元数据；开启截图时再追加四个 `image_*` 字段）：

```json
{
  "type": "pc_preview",
  "t": "11:26:21",
  "t_iso": "<帧 ts>",
  "payload": {
    "frame_id": "a1b2c3d4-1795691234567-42-0f3a", "frame_local_id": "f42",
    "ts": "<帧 ts>", "process": "chrome.exe", "title": "窗口标题",
    "url": "https://…", "trigger": "app_switch", "trigger_detail": "Code.exe → chrome.exe",
    "text_source": "uia|ocr|hybrid|none", "text": "<融合文本，≤4000 字>", "text_chars": 1234,
    "ocr_engine": "winsdk", "ocr_text": "<OCR 文本，≤4000 字>", "ocr_ms": 25,
    "ocr_skip": "<未跑原因，可空>", "elements": 128, "change_ratio": 0.0312,
    "aligned": true, "deduped_hits": 0, "width": 1920, "height": 1080, "truncated": false
  }
}
```

- **`frame_id` 是全局唯一 uid**：`<instance8>-<epoch_ms>-<seq>-<rand4>`——`config.json`
  的 `instance_id` 前 8 位小写字母 / 数字（缺失或无效时前缀为 `local`）+ 该帧采集
  时刻的毫秒时间戳 + 会话内序号 + 4 位随机小写十六进制。后端按它落盘 / 去重；
  `frame_local_id` 是会话内短号（`f42`），便于和桌面「采集历史」对照。**引擎重启后
  短号会从 `f1` 重新计数，但 uid 因时间戳与随机段不会重复（包括同一秒内重启）**。
- **默认不附图**：截图开关关闭时事件里没有 `thumb`、没有整图 JPEG、没有任何 base64。
- 体积：`text` / `ocr_text` 各最多 4000 字；文本部分序列化（UTF-8）不超过 **16 KiB**，
  中文正文按三字节计容易超限，超限时继续收缩正文并把 `truncated` 置 true
  （`text_chars` 随之更新）。
- 后端落盘：`daily/<date>/pc_preview.jsonl`（日期由事件 `t_iso` 推导），
  不写进 `perception.jsonl`。
- 分层：预览包只调用组合根注入的投递回调，自己不引用上报链路、不发网络请求。
  未配置上报服务器地址时投递返回失败，`last_error` 给出原因，采集与存帧不受影响。

`preview.status.upload` 共十个字段（前三个是配置回显，其余是统计）：

| 字段 | 类型 | 来源 |
| --- | --- | --- |
| `enabled` | bool | 配置 `upload_enabled` |
| `images_enabled` | bool | 配置 `upload_images_enabled`（关闭后仍按配置回显，不是统计） |
| `image_quality` | `"full"` \| `"thumb"` | 配置 `upload_image_quality`（已归一化） |
| `enqueued` | int | 本次进程启动以来投递成功的帧数 |
| `pending` | int | 上报队列待发条数（组合根从队列取） |
| `last_enqueue_at` | str | 最近一次投递事件的时间（ISO，初始空串） |
| `last_upload_at` | str | 最近一次**包含预览事件的批次发送成功**时间 |
| `last_error` | str | 最近一次投递或发送失败的中文原因（成功发送后清空） |
| `images_enqueued` | int | 其中**附带截图且投递成功**的帧数（`image_skip` 跳过的不算） |
| `last_image_at` | str | 最近一次带图投递时间（ISO，初始空串） |

关闭开关后统计保留、不清零（`enqueued` / `images_enqueued` / 两个时间字段都不回退）。

#### 随帧上传截图（`upload_images_enabled`，默认关闭）

**只有 `upload_enabled=true` 且 `upload_images_enabled=true` 时才附图**；两者任一关闭
都保持上面的纯文本载荷。图片只走上报队列（与文本同一条 `pc_preview` 事件），
不会写盘、不会打印到日志、也不会出现在 stdout 事件里。

| 键 | 类型 | 默认 | 说明 |
| --- | --- | --- | --- |
| `upload_images_enabled` | bool | `false` | 是否随 `pc_preview` 一起上传截图；必须在 `upload_enabled=true` 时才生效 |
| `upload_image_quality` | str | `"full"` | `full`：采集时编码的整图 JPEG（1280 宽、质量 65，约 80–150 KB）；`thumb`：帧上已有的缩略图（800 宽、质量 55，约 40–70 KB） |

附图时 `payload` 在 22 个文本字段之后**追加**（顺序固定）：

```json
"image_mime": "image/jpeg",
"image_quality": "full",
"image_bytes": 118432,
"image_base64": "<JPEG base64>"
```

- `image_bytes` 是 JPEG **原始字节数**（不是 base64 长度）；`image_base64` 是标准
  base64（无换行）。
- `thumb` 的 base64 与帧上 `thumb` data URL 逗号后的部分**逐字节一致**（同一份 JPEG）；
  `full` 直接复用采集时编码的整图，不二次编码。

事件模式下的空闲兜底检查点帧（`trigger=idle`、`trigger_detail=空闲兜底`）**不附图**：
即使两个开关都开着也只投递文本与元数据，并写
`payload.image_skip="空闲兜底帧不附截图"`；截图只跟窗口切换 / 焦点 / 画面变化等
事件帧走。固定间隔模式（`capture_mode=interval`）的定时帧不是兜底检查点，照常附图。

跳过规则（任一命中 → **不附图片**，改为写 `payload.image_skip="<中文原因>"`，
其它字段与事件照常投递，按以下顺序求值）：

| 条件 | `image_skip` |
| --- | --- |
| 原始 JPEG 字节 > 1 MiB | `截图超过 1 MiB，本次跳过` |
| 上报队列待发条数 > 100（由组合根注入的状态回调提供；没有回调按 0） | `上报队列积压，本次跳过截图` |
| 含 base64 的整条事件序列化 > 2 MiB | `事件体积超过 2 MiB，本次跳过截图` |

本帧没有可用 JPEG（`full` 但调用方没给整图、缩略图缺失）时不附图片、也不写
`image_skip`，保持纯文本载荷。

### OCR 引擎

| id | 实现 | 说明 |
|----|------|------|
| `auto` | 顺序降级 `winsdk → rapidocr → tesseract` | 默认；不可用的引擎自动跳过 |
| `winsdk` | Windows.Media.Ocr（内置 `winsdk`） | 跟随系统语言包；缺少语言包时给出原因 |
| `tesseract` | 系统 `tesseract` 命令（`--psm 3`、默认 2 倍灰度放大） | 可用 `PC_SENSOR_TESSERACT` 指定路径；语言默认 `chi_sim+eng` |
| `rapidocr` | RapidOCR（PP-OCRv4 移动模型，ONNX Runtime CPU，随安装包分发、离线） | 中文界面文本明显优于 tesseract；模型懒加载，首次约 1 秒 |
| `off` | 关闭 OCR | 只用可访问性树文本 |

选中具体引擎时**不回退**（选了 Tesseract 就一定跑 Tesseract），不可用/失败时在状态里给中文原因。
OCR 输入优先用「焦点窗口区域 + 原生分辨率」的图（拿不到合理窗口矩形才用全屏），
`ocr_scale` 可再放大（0 = 引擎默认：tesseract 2.0、其它 1.0）。

### OCR 触发条件

触发判断按以下固定顺序执行（第 1 条是模式短路，第 2–6 条命中任一条就跑 OCR，都不命中才跳过）：

1. `ocr_trigger_mode=always`：每帧都跑（仍受引擎可用性与 8 秒限流约束）；
2. 进程名（basename、不区分大小写）在内置终端名单或 `ocr_force_processes` 里；
3. 可访问性树文本为空；
4. 读不到树（`snapshot is None`）；
5. `ocr_min_chars > 0` 且树文本字符数低于门槛（默认 0 表示不按字符数判断）；
6. `ocr_min_lines > 0` 且树文本非空行数低于门槛（默认 7：非空行数少于 7 就跑 OCR）；
7. 都不命中 → 跳过 OCR。

行数 = 树文本规范化后按换行切分、过滤空行后的行数（UIA 文本每个节点一行，`\n` 连接）。
跳过时帧记录写 `ocr_skip`：

- 文本足够：`文本已够用：{chars} 字 / {lines} 行（门槛 {minChars} 字 / {minLines} 行）`；
  `min_lines=0` 时省略行数部分与行数门槛，形如 `文本已够用：{chars} 字（门槛 {minChars} 字）`；
- 8 秒限流：`OCR 限流：距上次识别不足 8 秒，本帧跳过`；
- 其它情况（OCR 源关闭、引擎关闭、同帧配对失败、跑了但没识别到字）为空串。

`preview.config.set` 的 patch 接受 `ocr_trigger_mode` / `ocr_min_chars` / `ocr_min_lines` /
`ocr_force_processes` / `upload_enabled` / `upload_images_enabled` / `upload_image_quality`
（snake_case），非法值回退默认。

### `preview_config.json`

| 字段 | 默认 | 说明 |
|------|------|------|
| enabled | `true` | 是否启用本地预览采集（与上报开关无关） |
| capture_mode | `event` | `event` 事件驱动 / `interval` 固定间隔（旧行为） |
| interval_seconds | `60` | 事件模式=空闲兜底间隔（画面变化需超过 `min_change_ratio` 才落帧）；固定间隔模式=采集间隔，5–600 秒 |
| min_interval_seconds | `3` | 软触发去抖，1–60 秒 |
| min_change_ratio | `0.02` | 画面变化探针阈值（0–1） |
| max_frames | `20` | 内存保留帧数（1–60）：既是环形缓冲容量，也是 `preview.history` 的 `capacity` 与界面「保留帧数」控件上限；超出后最旧的帧被淘汰，其 `preview.frame` 返回「预览帧不存在或已被淘汰」 |
| max_clipboard | `30` | 内存保留剪贴板条数（1–100） |
| ocr_engine | `auto` | `auto` / `winsdk` / `tesseract` / `rapidocr` / `off` |
| ocr_lang | `""` | 空串=引擎默认；如 `chi_sim+eng`、`zh-Hans` |
| ocr_scale | `0` | OCR 前放大倍率，0=引擎默认，0–3 |
| ocr_trigger_mode | `auto` | `auto` 按条件判断 / `always` 每帧都跑 OCR |
| ocr_min_chars | `0` | 树文本字符数低于该值跑 OCR，0–4000；0 表示不按字符数判断 |
| ocr_min_lines | `7` | 树文本非空行数低于该值跑 OCR，0–400；默认 7（0 表示不启用行数门槛） |
| upload_enabled | `false` | 可选上传：打开后每存一帧把文本与元数据送进现有上报队列（默认不含截图） |
| upload_images_enabled | `false` | 可选上传截图：随帧附带一帧 JPEG，**必须在 `upload_enabled=true` 时才生效**（见「可选上传」） |
| upload_image_quality | `full` | 截图质量：`full`（采集时编码的 1280 宽整图）/ `thumb`（帧上 800 宽缩略图）；非法值回退 `full` |
| ocr_force_processes | `[]` | 额外强制 OCR 的进程名（`chrome.exe` 这种 basename），最多 20 项，去空白、小写、去重 |
| sources | screen/ocr/uia/apps/activity=true，clipboard=false | 各源开关 |
| privacy.skip_processes | `[]` | 命中的进程整帧跳过（如密码管理器），最多 50 个 |

> 体积说明：内置 `winsdk`（约 42 MiB）+ UI Automation（`uiautomation` + `comtypes`，约 1.8 MiB）
> + RapidOCR（`onnxruntime` + `opencv-headless` + 模型，约 215 MiB）后，staged 运行时约 295 MiB，
> 安装包相应变大；这些依赖换来的是「不依赖 OCR 也能读到结构化文本」与「中文 OCR 可切换」。

## 打包

桌面端构建时由 `desktop/scripts/stage-pc-sensor-runtime.mjs` 生成
`desktop/resources/pc-sensor/`（`runtime/` = Windows Python 3.11.9 + 固定 wheel，
`app/` = 本目录源码），再由 `electron-builder` 打进安装包。不再有独立 exe 打包脚本。

依赖钉版本写在 `desktop/scripts/pc-sensor-requirements.txt`（staging 只认 `name==version`），
`desktop/scripts/verify-pc-sensor-runtime.mjs` 会校验必需资源（UIA DLL、ONNX Runtime、模型文件、cv2）
与体积区间（30–340 MiB）。

## 隐私与安全

- 引擎不监听任何端口；全部交互只经父进程的 stdin/stdout。
- 预览数据默认只存内存、不上传；剪贴板默认关闭；屏幕帧、结构化文本与 OCR 文本随进程退出消失。
- 可选上传（`upload_enabled`）默认关闭：打开后只上传文本与元数据（时间、触发、
  应用/窗口/网址、结构化文本、OCR 文本、字数、来源），默认**不上传截图或缩略图**；
  如需随帧上传截图，必须再单独开启「上传截图」（`upload_images_enabled`，默认关闭），
  开启后每帧附带一张 JPEG（1 MiB 上限 / 队列积压 / 事件 2 MiB 三条规则会跳过附图）；
  状态里 `upload.enqueued / images_enqueued / pending / last_upload_at / last_image_at /
  last_error` 可核对。
- UI Automation 只读，不点击、不注入；读取带超时与线程隔离，卡住只会丢这一帧。
- `privacy.skip_processes` 命中时整帧跳过（不采像素、不采文本），状态里计数 `skipped_privacy`。
- 密码不落盘（DPAPI 密文），Token 不写日志；`auth.token` 只返回内存快照。
- `comtypes` 的磁盘代码缓存已关闭（`gen_dir = None`），`uiautomation` 的文件日志已关闭（`SetLogFile("")`）。
- 结束进程只按 PID；不要用 `pkill` / `killall`。
