# Kinship 采集引擎（PC Sensor）

运行在 Windows 上的 PC 状态采集引擎：采集前台窗口、无人/锁屏状态上报后端；
另有一组**只在本机内存**的数据预览源（屏幕帧 + OCR、剪贴板、输入活跃度、应用时长），
在桌面端设置页里展示，不上传服务器。

> 2026-11-18 起本组件不再是独立应用：它由 **Windows 桌面端**（`desktop/`）以子进程方式内置，
> 两者通过 **stdin/stdout 行分隔 JSON-RPC** 通讯，**不监听任何本机端口，也没有 `pc_config` 网页**。
> 独立的 `Kinship-PCSensor.exe`、托盘程序与 `build.bat` 已退役。

## 功能

- 前台窗口追踪（进程名 + 窗口标题）
- 无人检测（空闲超过阈值判定为无人）
- 屏幕锁屏 / 解锁检测
- 数据上报（`POST /api/pc/sync`）与 SPA 认证代理（`auth.token`）
- 本地数据预览（零上传）：屏幕帧 + 变化检测、OCR 文本、剪贴板、输入活跃度、前台应用时间线
- stdio JSON-RPC：配置读写、启停、登录测试、日志尾部、配对、预览数据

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
- 事件：`{"event": "ready", "data": {...}}`（启动就绪）、`{"event": "status", "data": {...}}`（每 2 秒 + 状态变化）
- 错误码：`unknown_method` / `invalid_params` / `internal`；内部异常不会让进程退出。
- stdin EOF = 父进程已退出，引擎优雅收尾后退出。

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
| `shutdown` | 优雅退出 |

桌面端侧实现在 `desktop/src/main/lib/sensor-rpc.ts` 与 `sensor-supervisor.ts`。

## 配置

### `config.json`

| 字段 | 说明 |
|------|------|
| instance_id | 桌面端写入的实例标识（可选），仅用于状态回显 |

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

## 本地数据预览（零上传）

预览数据**不进上报链路、不写磁盘、不联网**：只保存在引擎进程内存，桌面端设置页
「数据预览」分区展示；用户可以关闭总开关或单个数据源。

| 数据源 | 实现 | 默认 |
|--------|------|------|
| 屏幕帧 | mss（缺失回退 Pillow ImageGrab），64×36 灰度变化检测 | 开（20 秒一帧） |
| OCR 文本 | Windows.Media.Ocr（`winsdk`）→ `tesseract` 命令 → 未接入 | 开 |
| 前台应用时间线 | 前台窗口轮询，切换与驻留时长 | 开 |
| 剪贴板文本 | Windows 原生 API；Linux 回退 xclip/wl-paste/xsel | **关**（隐私） |
| 输入活跃度 | Windows `GetLastInputInfo`，按分钟统计 | 开（非 Windows 不可用） |

### `preview_config.json`

| 字段 | 默认 | 说明 |
|------|------|------|
| enabled | `true` | 是否启用本地预览采集（与上报开关无关） |
| interval_seconds | `20` | 屏幕帧 + OCR 间隔，5–600 秒 |
| min_change_ratio | `0.02` | 画面变化阈值（0–1） |
| max_frames | `20` | 内存保留帧数（1–60） |
| max_clipboard | `30` | 内存保留剪贴板条数（1–100） |
| sources | screen/ocr/apps/activity=true，clipboard=false | 各源开关 |

> **OCR 引擎**：Windows 10 1809+ 自带 `Windows.Media.Ocr`，桌面端安装包已内置 `winsdk`，离线可用；
> 系统缺少语言包时自动降级到 `tesseract`（需自行安装含 `chi_sim`），都没有时桌面端显示「OCR 未接入」并给出原因。
> 内置 `winsdk` 会让运行时常驻体积增加约 42 MB。

## 打包

桌面端构建时由 `desktop/scripts/stage-pc-sensor-runtime.mjs` 生成
`desktop/resources/pc-sensor/`（`runtime/` = Windows Python 3.11.9 + 固定 wheel，
`app/` = 本目录源码），再由 `electron-builder` 打进安装包。不再有独立 exe 打包脚本。

## 隐私与安全

- 引擎不监听任何端口；全部交互只经父进程的 stdin/stdout。
- 预览数据零上传、只存内存；剪贴板默认关闭；屏幕帧与 OCR 文本随进程退出消失。
- 密码不落盘（DPAPI 密文），Token 不写日志；`auth.token` 只返回内存快照。
- 结束进程只按 PID；不要用 `pkill` / `killall`。
