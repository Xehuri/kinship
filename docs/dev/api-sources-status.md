# 数据源状态接口契约（GET /api/sources/status + POST /api/clients/state）

状态：已实施（2026-11-30 落地，2026-12-01 随五个提交上线）。本文是「AI 能精确看到数据源启用/规则/配置/在线状态」的
唯一契约真源：后端聚合接口、手机上报、PC 采集引擎上报、dsh 原生工具与 Loom MCP
工具都按本文实现。

## 背景与边界

- **在线情况**可以从现有数据推导：手机每 30 秒写一条 `type=heartbeat` 感知事件
  （`perception.jsonl`，`device_name` 标识设备），PC 采集引擎写 `_source=pc_sensor`
  事件；服务端六个数据源沿用 `GET /api/sources/health` 的口径。
- **开关 / 采集规则 / 配置只存在客户端本地**（手机 `SharedPreferences`：
  `sensor_toggles`、`data_collector`、`axeuh_prefs`；PC 采集引擎 `preview_config.json`
  与 `pc_sensor_config.json`）。后端原本看不到，必须由客户端周期上报。
- 本契约新增两个端点：
  - `POST /api/clients/state`：客户端上报「本机当前采集开关 + 规则 + 配置」快照。
  - `GET /api/sources/status`：给 AI 工具与前端的状态聚合（在线 + 开关 + 配置 + 服务端数据源）。
- **隐私/安全**：上报只含开关、规则、配置数值与标签，绝不包含 Token、密码、证书、
  服务器地址、通知正文、剪贴板内容、键盘输入内容、文件路径。后端对 `config` /
  `settings` 中形如 `token` / `password` / `secret` / `credential` / `private_key`
  的键做递归剔除（防御性兜底），并记录一条 warning（不记录值）。
- **不改变** `GET /api/sources/health` 的既有契约（固定六项、字段不变）。新端点是
  增量聚合面。

## 端点一：POST /api/clients/state

客户端上报本机状态快照。手机 App 与 PC 采集引擎都调它。

| 项 | 值 |
| --- | --- |
| 路径 | `/api/clients/state` |
| 方法 | `POST` |
| 鉴权 | 标准 `Authorization: Bearer <token>`（user / device / service token 均可） |
| 内容类型 | `application/json` |
| 请求体上限 | 64 KiB（UTF-8 序列化后）；超限返回 413 |
| 频率 | 手机：主循环 30 秒检查一次，内容变化立即上报，无变化至少每 5 分钟一次；PC：每 60 秒一次（内容变化或心跳） |

### 请求体

```json
{
  "schema": 1,
  "client_type": "phone",
  "client_id": "手机",
  "client_name": "手机",
  "app_version": "1.2.3",
  "platform": "android 15",
  "reported_at": "2026-11-30T00:45:00+08:00",
  "sources": [
    {
      "id": "gps",
      "name": "位置",
      "group": "采集与上传",
      "enabled": true,
      "running": true,
      "config": { "interval_ms": 300000, "accuracy_priority": "balanced" },
      "rules": [
        { "key": "interval", "label": "采集间隔", "value": "5 分钟" }
      ],
      "detail": ""
    }
  ],
  "settings": { "loop_ms": 30000 },
  "rules": [
    { "key": "upload_mode", "label": "上传模式", "value": "interval" }
  ]
}
```

字段约束：

| 字段 | 必填 | 类型 | 约束 |
| --- | --- | --- | --- |
| `schema` | 是 | int | 只能为 `1`，否则 400 |
| `client_type` | 是 | string | `phone` \| `pc`，否则 400 |
| `client_id` | 是 | string | 1..64 字符；手机 = 设备名（`ServerConfig.effectiveDeviceName`），PC = `agent_id`（缺省 = 设备名）。改名视为新客户端 |
| `client_name` | 否 | string | 0..128 字符，展示名 |
| `app_version` | 否 | string | 0..64 字符 |
| `platform` | 否 | string | 0..64 字符，如 `android 15`、`windows 11` |
| `reported_at` | 否 | string | ISO 8601；服务端另记 `received_at`（东八区 ISO，服务器时间）。客户端时钟不可信，聚合只用 `received_at` 判断新鲜度 |
| `sources` | 是 | array | 0..64 项；每项 `id`/`name` 必填 1..64 字符，`group` 0..64 | 
| `sources[].enabled` | 否 | bool/null | 采集开关；缺省 = 未上报（聚合为 `null`） |
| `sources[].running` | 否 | bool/null | 采集器是否实际在运行（手机可给，PC 可给） |
| `sources[].config` | 否 | object | 自由 JSON 对象；序列化 ≤ 8 KiB/项 |
| `sources[].rules` | 否 | array | 0..32 项；每项 `{key,label,value}` 均为 1..128 字符的字符串 |
| `sources[].detail` | 否 | string | 0..500 字符，关闭/不可用原因 |
| `settings` | 否 | object | 客户端级配置；序列化 ≤ 16 KiB |
| `rules` | 否 | array | 客户端级规则，0..32 项，同 `sources[].rules` |

- `config` / `settings` 允许嵌套对象与数组，但只接受 JSON 可表示的值；后端按原样存。
- 未传 `sources` 视为客户端尚未上报开关（空数组），聚合时全部显示 `enabled: null`。
- 未知字段被忽略（向后兼容客户端旧版本/新版本）。
- 校验失败返回 400 `{"detail": "<字段> ..."}`；超限返回 413
  `{"detail": "上报内容超过 64 KiB"}`。

### 200 响应

```json
{
  "status": "ok",
  "client_type": "phone",
  "client_id": "手机",
  "received_at": "2026-11-30T00:45:02+08:00"
}
```

### 存储

- 路径：`<DATA_DIR>/state/client_states.json`（`DATA_DIR` 即 `config.DATA_DIR`，生产为
  `kinship-data/ai/data`）。单文件、模块级锁、临时文件 + `os.replace` 原子替换。
- 结构：

```json
{
  "schema": 1,
  "updated_at": "2026-11-30T00:45:02+08:00",
  "clients": {
    "<user_id>|<client_type>|<client_id>": {
      "user_id": "...",
      "client_type": "phone",
      "client_id": "手机",
      "client_name": "手机",
      "app_version": "1.2.3",
      "platform": "android 15",
      "reported_at": "2026-11-30T00:45:00+08:00",
      "received_at": "2026-11-30T00:45:02+08:00",
      "sources": [],
      "settings": {},
      "rules": []
    }
  }
}
```

- 同一 `(user, client_type, client_id)` 覆盖旧值。
- 每用户最多保留 20 个客户端；按 `received_at` 淘汰最旧。
- `received_at` 超过 30 天的条目在写入时清理。

## 端点二：GET /api/sources/status

AI 工具与前端读取的聚合视图。所有字段只读；单个数据源采集失败只降级该来源，不拖垮响应。

| 项 | 值 |
| --- | --- |
| 路径 | `/api/sources/status` |
| 方法 | `GET` |
| 鉴权 | 标准 `Authorization: Bearer <token>`（service token 可用；工具经 bridge 使用 service token） |
| 查询参数 | 无 |
| 缓存 | 进程内 5 秒 TTL，按 `user_id` 隔离；只减少重复扫描，不改变判定 |

### 200 响应

```json
{
  "schema": 1,
  "generated_at": "2026-11-30T00:46:12+08:00",
  "clients": [
    {
      "client_type": "phone",
      "client_id": "手机",
      "name": "手机",
      "online": true,
      "state": "online",
      "last_seen": "2026-11-30T00:46:02+08:00",
      "last_seen_age_s": 10,
      "presence_source": "heartbeat",
      "presence": { "battery": 84, "foreground_app": "RustDesk", "locked": false },
      "report": {
        "received_at": "2026-11-30T00:45:02+08:00",
        "reported_at": "2026-11-30T00:45:00+08:00",
        "age_s": 70,
        "fresh": true,
        "app_version": "1.2.3",
        "platform": "android 15"
      },
      "sources": [
        {
          "id": "gps",
          "name": "位置",
          "group": "采集与上传",
          "known": true,
          "reported": true,
          "enabled": true,
          "running": true,
          "detail": "",
          "config": { "interval_ms": 300000 },
          "rules": [{ "key": "interval", "label": "采集间隔", "value": "5 分钟" }]
        }
      ],
      "settings": { "loop_ms": 30000 },
      "rules": [{ "key": "upload_mode", "label": "上传模式", "value": "interval" }]
    }
  ],
  "server": {
    "health": [
      { "id": "phone_health", "name": "手机健康数据", "status": "ok", "last_sync": "...", "records": 763, "detail": "..." }
    ],
    "services": [
      { "id": "kernel", "state": "ready", "reason_code": "", "detail": "" }
    ],
    "ai_runtime": {
      "backend": "dsh",
      "dsh": { "status": "online", "version": "0.1.0", "session_id": "...", "checked_at": 1795969763.6, "age_s": 3.8 },
      "loom": { "status": "unknown", "version": null, "checked_at": null, "age_s": null }
    }
  },
  "summary": {
    "phone_online": true,
    "pc_online": false,
    "phone_sources_enabled": 8,
    "phone_sources_disabled": 4,
    "phone_sources_unknown": 1,
    "pc_sources_enabled": 5,
    "pc_sources_disabled": 3,
    "pc_sources_unknown": 1,
    "server_sources_ok": 3,
    "server_sources_attention": 2
  }
}
```

### 客户端条目

- 手机、PC 各自可以有多台设备；`clients` 按 `client_type` 再按 `last_seen` 倒序。
- 每个客户端都有 `sources`：**目录 + 上报合并**后的完整列表，客户端未上报时为目录项加
  `enabled: null, reported: false`。
- `report` 为最近一次上报的元信息；从没上报过为 `null`。`age_s` 按 `received_at` 计算；
  `fresh = age_s <= 600`。
- `settings` / `rules` 无上报时为 `null`。
- `known`: `true` = 后端目录里定义的数据源；`false` = 客户端自报但目录没有（新版本客户端
  先于后端目录更新时的兼容路径）。
- 目录顺序固定，客户端自报的未知项按上报顺序追加在末尾。

### 在线判定（`state` / `online`）

| 客户端 | 首选证据 | online | stale | offline |
| --- | --- | --- | --- | --- |
| 手机 | `perception.jsonl` 最新 `type=heartbeat`（按 `device_name`） | ≤ 180 秒 | ≤ 1800 秒 | 超过 1800 秒或今天/昨天都没有心跳 |
| PC | 客户端状态上报 `received_at`，缺失时回退 `_source=pc_sensor` 事件 | ≤ 600 秒 | ≤ 3600 秒 | 超过 3600 秒或无任何事件 |
| 未知 | 扫描失败 | — | — | `state=unknown` |

- `online` 是 `state == "online"` 的布尔投影。
- `presence_source`：`heartbeat` / `pc_event` / `report` / `none`。
- 手机 `presence` 可含 `battery`（电量百分比）、`foreground_app`（前台应用显示名）、
  `locked`（是否锁屏），来自最新心跳；缺字段就不出现。
- PC `presence` 可含 `agent_name`、`last_event_at`。
- `last_seen` 为客户端最后证据时刻（东八区 ISO）；`last_seen_age_s` 为整数秒。

### summary 计数口径

- `phone_sources_*` / `pc_sources_*` 只统计该类型按 `last_seen` 倒序后的第一个客户端（多设备
  不累加，保证计数不超过目录规模 13/9）；`unknown` 计入 `*_sources_unknown`。
- `server_sources_ok` = 六行中 `status=="ok"` 的数量；`server_sources_attention` =
  `degraded`/`stale`/`offline` 的数量；`unknown` 视为尚无结论，不计入 attention。

### 服务端部分

- `server.health`：直接复用 `services.source_health.collect_all(user_id)["sources"]` 的六行
  （口径、状态枚举、`records`/`last_sync` 语义见 `docs/dev/api-sources-health.md`）。
- `server.services`：编排器快照的公开字段子集 `{id, state, reason_code, detail}`；读取失败时
  为空数组并记 warning，不返回 500。
- `server.ai_runtime`：`backend` 取 `config.ai_backend`；`dsh` / `loom` 取各自 health 模块的
  `get_*_health()` 缓存（不触发探测）。非当前运行时的键保持 `unknown` 语义，不假装在线。

### 数据源目录（后端 `services/source_catalog.py`）

手机（13 项，顺序固定）：

| id | name | group |
| --- | --- | --- |
| foreground | 前台应用 | 系统状态 |
| notification | 通知 | 采集与上传 |
| health | 健康与手环 | 采集与上传 |
| audio | 环境音频 | 采集与上传 |
| wake_word | 语音唤醒 | 采集与上传 |
| gps | 位置 | 采集与上传 |
| wifi | WiFi/网络 | 系统状态 |
| bluetooth | 蓝牙 | 系统状态 |
| screen_state | 屏幕状态 | 系统状态 |
| input_content | 输入内容 | 采集与上传 |
| battery | 电量与充电 | 采集与上传 |
| upload | 感知数据上传 | 采集与上传 |
| cache | 离线缓存 | 采集与上传 |

PC（9 项，顺序固定）：

| id | name | group |
| --- | --- | --- |
| window | 前台窗口 | 基础感知 |
| idle | 空闲检测 | 基础感知 |
| screen_lock | 锁屏状态 | 基础感知 |
| screen | 屏幕帧 | 数据预览 |
| uia | 界面结构 | 数据预览 |
| ocr | OCR 文本 | 数据预览 |
| apps | 应用时长 | 数据预览 |
| clipboard | 剪贴板 | 数据预览 |
| activity | 输入活跃度 | 数据预览 |

目录只定义 `id/name/group`；`enabled`、`config`、`rules` 全部来自客户端上报。

### 错误码

| 状态码 | 响应 | 触发条件 |
| --- | --- | --- |
| 401 | `{"detail": "未授权访问，请先登录"}` | 缺少/无效 Bearer Token（全局中间件） |
| 500 | `{"detail": "数据源状态检查失败"}` | 聚合组装本身异常；单个来源异常只降级该来源 |

`POST /api/clients/state` 追加：

| 状态码 | 响应 | 触发条件 |
| --- | --- | --- |
| 400 | `{"detail": "<字段> <原因>"}` / `{"detail": "请求体不是合法 JSON"}` | schema/client_type/长度/单来源 config ≤8 KiB/settings ≤16 KiB 等字段校验失败 |
| 413 | `{"detail": "上报内容超过 64 KiB"}` | 请求体（UTF-8 序列化）超过 64 KiB |
| 503 | `{"detail": "客户端状态存储失败"}` | 状态文件原子写失败（临时不可用，客户端按可重试处理） |

`POST /api/clients/state` 写盘失败返回 503 而非 500，语义是「临时不可用、可重试」；
客户端失败不落离线缓存，按 5 分钟节奏重试（内容变化立即重试），不阻塞采集主循环。

## 客户端上报内容（实现口径）

### 手机（Android）

上报入口：`DataCollectorService` 主循环（每 `loop_ms`，默认 30 秒）调用
`ClientStateReporter.reportIfNeeded(...)`；服务启动时强制上报一次。实现层在 IO 线程发
`POST /api/clients/state`，失败只记日志（不落离线缓存、不阻塞采集）。

`client_id` = `ServerConfig.effectiveDeviceName`（`device_name`，缺省 `Build.MODEL`）。
`app_version` 读已安装包的 `versionName`（本模块未开启 `buildConfig` 生成，值与
`BuildConfig.VERSION_NAME` 相同）；`platform` = `android <RELEASE>`。
`sources[].running` 的简化口径是 `enabled && 采集服务在运行`（`input_content` 另要求无障碍
服务可用）；`battery` / `upload` / `cache` 是管线开关，没有独立采集器，`running` 与
`enabled && 服务在运行` 等价。

`source → enabled` 映射：

| source id | 开关 | 读取来源 |
| --- | --- | --- |
| foreground | `foreground_enabled` | `DataCollectorService.isForegroundEnabled` |
| notification | `notification_enabled` | 同上 |
| health | `health_enabled` | 同上 |
| audio | `audio_enabled` | `isAudioEnabled`（`data_collector` 文件） |
| wake_word | `local_kws_enabled` | `isLocalKwsEnabled`；服务端关键词表另见 `/api/screen/wake_word/keywords` |
| gps | `gps_enabled` | `isGpsEnabled` |
| wifi | `wifi_enabled` | `isWifiEnabled` |
| bluetooth | `bluetooth_enabled` | `isBluetoothEnabled` |
| screen_state | `screen_state_enabled` | `isScreenStateEnabled` |
| input_content | `input_content_enabled` | `isInputContentEnabled` |
| battery | `battery_enabled`（默认开） | `isBatteryEnabled` |
| upload | `upload_enabled`（默认开） | `isUploadEnabled`（`data_collector`） |
| cache | `cache_enabled`（默认开） | `isCacheEnabled`（`data_collector`） |

配置/规则放各自 `sources[].config` 与 `sources[].rules`（示例值，键名与客户端 prefs 一致）：

- `gps`：`interval_ms`、`accuracy_priority`、`min_displacement_m`、`max_accuracy_m`、
  `fix_timeout_ms`、`reverse_geocode`。
- `health`：`upload_mode`、`interval_ms`、`schedule_times`、`db_path_present`（只给是否配置，
  **不报路径**）。
- `audio`：`segment_ms`、`upload_batch_ms`、`format`。
- `wake_word`：`local_kws`、`keywords`（用户词表，逗号分隔；空串表示用默认词）、
  `score`、`threshold`、`interval_ms`。
- `system_state` 三项（`foreground` / `wifi` / `bluetooth` / `screen_state`）各自 `config`
  里只放与本项相关的间隔/权限状态；共享的 `system_state_interval_ms` 放在 `settings`。
- `notification`：`upload_enabled`、`sensitive_apps`（敏感应用**包名**列表，配置项；不含通知
  正文）、`notify_ms`。
- `input_content`：`accessibility_available`（权限是否可用，布尔）。
- `settings`：`loop_ms`、`notify_ms`、`health_interval_ms`、`gps_interval_ms`、
  `system_state_interval_ms`、`hint_tone_volume`、`tts_volume`、`widgets_enabled`。

### PC（采集引擎）

上报入口：`pc_sensor/manager.py` 主循环每 60 秒调用一次
`Uploader.report_client_state(snapshot)`（新增方法，复用现有 token/端点选择/TLS 上下文，
`POST /api/clients/state`）；失败按可恢复失败处理（下轮重试，不重复入上报队列）。
组合根 `pc_sensor_app.py` 注入 `preview_status_provider`（`PreviewService.status()`）与
`preview_config_provider`（`PreviewService.config()`）。

`client_id` = `agent_id`（缺省设备名）；`client_name` = `agent_name`（缺省设备名）；
`app_version` = 组合根传入的引擎版本（`pc_sensor_app.py` 的 `VERSION`）；`platform` 默认按
`sys.platform` 映射：`windows <release>`（Windows）/ `linux`（其他平台），不得硬编码 windows。

`source → enabled` 映射：

| source id | 开关 | 口径 |
| --- | --- | --- |
| window | `window_enabled` | 引擎配置 |
| idle | `idle_enabled` | 引擎配置 |
| screen_lock | `screen_enabled` | 引擎配置 |
| screen | `preview.sources.screen.enabled` | 预览状态 |
| uia | `preview.sources.uia.enabled` | 预览状态 |
| ocr | `preview.sources.ocr.enabled` | 预览状态 |
| apps | `preview.sources.apps.enabled` | 预览状态 |
| clipboard | `preview.sources.clipboard.enabled` | 预览状态 |
| activity | `preview.sources.activity.enabled` | 预览状态 |

每项 `running` 用 `preview.sources.<id>.available`（`screen_lock` 用引擎 `running`）：
开关打开但引擎不可用时 `enabled=true, running=false`，`detail` 带不可用原因。

`config` / `rules`：

- `window` / `idle` / `screen_lock`：`enabled` 本身就是开关；`idle` 的 `config` 含
  `idle_threshold`（秒）。
- `screen`：`capture_mode`、`interval_seconds`、`min_interval_seconds`、
  `min_change_ratio`、`max_frames`。
- `ocr`：`engine`（选中引擎）、`engine_active`（实际生效）、`available`、
  `trigger`（`mode` / `min_chars` / `min_lines` / `force_processes`）。
- `uia`：`engine`、`available`。
- `clipboard`：`max_clipboard`。
- `apps` / `activity`：无额外配置。
- `settings`：`preview_enabled`、`upload_enabled`、`upload_images_enabled`、
  `upload_image_quality`、`privacy_skip_processes`（数量，不报进程名）、
  `capture_mode`、`interval_seconds`。
- `rules`（客户端级）：`ocr_trigger_mode`、`ocr_min_chars`、`ocr_min_lines` 的中文标签化条目。

## 工具面

### dsh 原生工具（`kinship-tools`）

- 工具名：`ai-mcp_get_data_sources_status`
- 别名：`mcp_ai_mcp_get_data_sources_status`（`kinship-task-compat` 默认别名表新增）
- 参数：

| 参数 | 类型 | 默认 | 说明 |
| --- | --- | --- | --- |
| `client` | enum `all`/`phone`/`pc` | `all` | 只看某一侧 |
| `detail` | enum `summary`/`full` | `full` | `summary` 只给客户端在线与开关计数；`full` 给每个开关的开关态、规则与配置 |
| `response_format` | `markdown`/`json` | `markdown` | `json` 返回后端原始信封 |

- 数据来源：`kinshipBridge.dataSourcesStatus()` → `GET /api/sources/status`。
- 失败路径沿用 `kinship-tools` 现有约定：无 bridge / 未推 tool-auth / 后端错误都返回中文
  文本且 `ok:false`，不抛异常。
- markdown 输出至少包含：生成时间、每个客户端的在线态/最后在线/上报新鲜度、逐开关
  `[开]/[关]/[未上报]` + 规则/配置摘要、服务端六行健康状态、编排服务状态；`summary`
  模式只输出客户端在线与计数 + 服务端一行摘要。

### Loom MCP 工具（`ai-template/mcp/ai_mcp.py` 与私有 `ai/mcp/ai_mcp.py` 同步）

- 工具名：`get_data_sources_status`
- 参数与输出同上；调用 `GET /api/sources/status`，错误句沿用 `_handle_api_error`。
- 两份文件（公开模板与私有运行时）内容保持同步，只允许文件头的项目名注释不同。

## 验收

- 后端：`backend/tests/test_client_state_api.py`（上报校验/覆盖/剔除敏感键/原子落盘/
  聚合合并/在线阈值/未知来源降级），`pytest backend/tests/test_client_state_api.py`。
- harness：`harness-plugins/tests/unit/kinship-tools.test.ts` 与
  `harness-plugins/tests/unit/tool-auth.test.ts` 扩展；`npm run verify`。
- 手机：`app/src/test/java/.../ClientStateReporterTest.kt`；`./gradlew :app:testDebugUnitTest --tests '*ClientStateReporter*'`。
- PC：`desktop/pc-sensor/tests/test_client_state_report.py`；`python -m pytest tests -q`。
- 真实面：带真实 service token 调 `POST /api/clients/state` + `GET /api/sources/status`，
  校验手机心跳在线与模拟上报的开关精确合并；dsh 侧用 bridge 客户端实调一次。
