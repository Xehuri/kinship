# 更新日志

## [Unreleased]

## [0.2.0] - 2026-12-03

Kinship / 知己文字品牌批（2026-10-24）：产品名、作者名与公开域名的可见文本切换，技术标识、运行时路径与 `config.yaml` 保持不变。

### 修复

- **App 后台入口把服务器地址重置成 127.0.0.1（2026-11-18）**：`ServerConfig.init()` 在只有 `network_config_v1`、没有旧版 `server_url` 键时会无条件把 `BASE_URL` 重置为默认 `http://localhost:8768`；`DataCollectorService`、`ReminderStore`（5 秒节拍）、`NotificationHistoryBackfill` 启动/轮询时调用 `init()`，把 `MainActivity`/`TierRuntime` 已对齐的 hxy 地址打回 127.0.0.1，表现为「刚打开能用、过一会全部连接失败」。新增 `initServerBaseUrl(context)`（`init` + `hydrate`）并替换 5 个生产入口，补 `ServerBaseUrlInitTest` 覆盖「只有 tier 配置、无 `server_url`」及重复调用不回落；顺带校正两处陈旧的默认 URL 测试断言。提交 `e2dd758`。

### 新增

- **数据源状态工具链端到端上线（2026-12-01）**：
  - 后端：`POST /api/clients/state`（schema 1、64 KiB 上限、字段级长度上限、敏感键递归剔除、`state/client_states.json` 原子写、20 客户端/30 天裁剪、写失败 503）+ `GET /api/sources/status`（合并客户端上报、数据源目录与在线判定，附六项健康、编排器服务与 AI 运行时摘要，单采集器失败降级 unknown，5 秒缓存）；契约 `docs/dev/api-sources-status.md`；25 条新用例。
  - Android：`ClientStateReporter` 从采集主循环上报 13 个数据源的开关/规则与客户端设置，内容指纹变化或 5 分钟触发，发送失败只记日志；隐私口径剔除 token、密码、服务器地址、通知正文、剪贴板与输入内容；11 条 Robolectric 用例。
  - PC 采集端：`client_state.build_snapshot` + `Uploader.report_client_state` 上报 9 个数据源（3 基础 + 6 预览）与预览配置，60 秒节流，401 失效 token，不进入事件队列；25 条新用例，全套 530 passed / 8 skipped。
  - dsh 原生工具：`kinship-tools` 第五个工具 `ai_mcp_get_data_sources_status`（`client` / `detail` / `response_format`），bridge 增加 `dataSourcesStatus()`，`kinship-task-compat` 补别名；16 条新用例，391 tests / 32 files 全绿。
  - Loom MCP 工具：`ai-template/mcp/ai_mcp.py` 新增 `get_data_sources_status`（与 dsh 同一渲染口径，缺失字段降级「未知」），真实后端调用 200，51 条离线渲染检查与 dsh 夹具逐字节一致。
  - 提交：`ecd13e3`（后端）、`7fe64e1`（Android）、`3ee325a`（PC）、`6987095`（harness）、`a2860df`（ai-template MCP）。

- **事件模式空闲兜底帧要求画面变化超过阈值、且不再附带截图（2026-11-26）**：用户实测 16:00–20:00 屏幕没动也落了 237 帧、237 张几乎相同的截图（约 19 MB；当日 426 张 / 36.6 MB 里 idle 帧占 63%，而这批帧的画面变化率最大只有 0.0052，全部低于 0.02 阈值）。根源是事件模式下的空闲兜底按固定间隔无条件落帧（`idle` 属硬触发，绕过文本 hash 去重），并且每帧都带上截图。
  - 引擎（`desktop/pc-sensor/`）：事件模式的空闲兜底只在画面变化超过阈值（`min_change_ratio`，默认 0.02）时才落帧；**事件模式下的空闲兜底帧不再附带截图**（只留文本与元数据），固定间隔模式的定时帧照常附图。
  - 桌面端：「采集设置」的兜底间隔提示补「并且只在画面有明显变化时才落帧」，「上传截图」的说明补「截图跟随窗口切换、焦点变化、画面变化等事件帧；事件模式下空闲兜底帧不附截图」；`desktop/README.md` 的「采集设置」「随帧上传截图」两条、`desktop/AGENTS.md` 的截图规则与根 `AGENTS.md` 概览同步。
  - 说明：变化闸的基线是「最后一帧已落盘的画面」而不是上一次抓屏，所以慢变化会累计到超过阈值再落一帧；跳过的兜底帧不更新基线、不清待处理触发，避免吞掉被最小间隔挡住的软触发。`min_change_ratio` 设 0 等于关掉这道闸。
  - 验证：pc-sensor `pytest` **505 passed / 8 skipped**（+7 条兜底闸用例：画面没变跳过、画面变化落帧、阈值 0 后门、固定间隔不受影响、idle 帧不附图且事件帧仍带图、固定间隔定时帧照常附图、慢变化累计）；桌面 `npm run typecheck` exit 0、`npx vitest run` **557 passed**；e2e 未跑（需 xvfb 与构建产物）。

- **预览帧 id 全局唯一 + 后端幂等去重（2026-11-26）**：用户发现 `daily/<date>/pc_preview.jsonl` 里 `frame_id` 会重复（引擎重启后从 f1 重新计数，实测 203 行里 `f1` 出现两次）；上报队列失败重发也会造成同一帧写两次。
  - 引擎：帧记录新增全局唯一 `uid`（`<instance8>-<毫秒>-<序号>-<随机4位>`，instance 前缀取持久化 `instance_id` 前 8 位，缺失回退 `local`），`preview.history` / `preview.frame` 一并带 `uid`；上传载荷把 `frame_id` 改为该 uid，并保留原短号 `frame_local_id`。桌面 UI 仍用短号，语义未变。
  - 后端：`pc_preview` 按 `(agent_id, 事件日期, payload.frame_id)` 做**内存级幂等去重**（按日分桶 `OrderedDict`，每桶上限 20000 逐出最旧，进程内加锁），重复事件不写 JSONL、不写截图；响应新增 `deduped_count`（恒出现，空批次为 0），`count` 仍为实际写入数。截图文件名改用 uid：`screenshots/<HHMMSS>_<uid>.jpg`。
  - 说明：历史已写入的重复行无法回溯区分（旧 id 本身不唯一）；本次改动只保证此后新数据不重复。
  - 验证：pc-sensor `pytest` **498 passed / 8 skipped**（+13，含「同秒重启靠随机位不撞号」）；后端 `test_pc_preview_dedupe.py` 等 **52 passed**（同帧两次/同批重复/带图重复只留一张/不同 agent/跨日期/缺 id/上限淘汰）、`pc|preview|perception` 子集 136 passed；桌面无 TS 改动（未跑 e2e 变更）。
  - 提交：`31c6582`（引擎 uid）、`a84e809`（后端幂等去重与文件名），文档随本提交。

- **预览截图上传与每日 `screenshots/` 目录（2026-11-26）**：用户要求「现有了 `daily/2026-11-26/audio` 目录，再增加一个截图上传保存的目录」——在文本上传之外增加截图，并落到与 `audio/` 同级的每日目录。
  - 引擎：新增 `upload_images_enabled`（bool，默认关闭，且必须 `upload_enabled` 才生效）与 `upload_image_quality`（`full` 1280 宽约 80–150 KB / `thumb` 800 宽约 40–70 KB，默认 full）。开启后 `pc_preview` 载荷在原有 21 字段上追加 `image_mime` / `image_quality` / `image_bytes` / `image_base64`（full 复用采集时编码的 JPEG，thumb 与帧缩略图逐字节一致）。三条跳过规则：图片 >1 MiB、上报队列待发 >100 条、单条事件 >2 MiB 时跳过并写 `image_skip` 中文原因；跳过不影响文本上传。
  - 后端：`services/preview_store.save_image()` 写入 `daily/<date>/screenshots/<HHMMSS>_<frame_id>.jpg`（文件名清洗、JPEG 魔数校验、≤2 MiB、`O_EXCL` 原子写、重名 `-1`/`-2`）；`POST /api/pc/sync` 解码保存后**从 JSONL 去掉 base64**，只留 `image_file` / `image_bytes` / `image_quality` / `image_sha256`（摘要由服务端按实际字节重算）；保存失败写 `image_error` 但事件照常落盘；响应恒含 `image_count`。
  - 桌面：「采集设置 → 上传到服务器」新增「上传截图」开关与清晰度下拉，总开关关闭时禁用并提示「先开启上传到服务器」；状态行追加「截图 N 张 · 最近截图 时间」；`status.upload` 扩为十字段（新增 `images_enabled` / `image_quality` / `images_enqueued` / `last_image_at`），旧引擎缺字段时整组截图控件隐藏。
  - 验证：pc-sensor `pytest` **485 passed / 8 skipped**（+18）；后端 `test_pc_preview_image.py` 等 **42 passed**、`pc/preview/perception` 子集 126 passed；桌面 `typecheck` exit 0、`vitest` **557 passed**、`xvfb-run playwright` **18 passed / 2 skipped**；真引擎 stdio 冒烟确认 `status.upload` 十字段、截图开关/清晰度 patch 落盘与回显。
  - 提交：`1f7ca65`（后端截图落盘）、`37fd4ac`（引擎截图载荷）、`de8d8f0`（类型/校验/假引擎）、`2de26a0`（界面开关与状态）、`c20ba64`（e2e），文档随本提交。

- **OCR 触发默认值调整 + 预览数据可选上传（2026-11-25）**：用户要求「默认最少字符数为 0，最小行数为 7」「增加一个上传开关。将这些数据上传至服务端。需要上传状态，时间，内容等」。
  - 默认值：`ocr_min_chars` 40 → **0**（不按字符数判断）、`ocr_min_lines` 0 → **7**（可访问性树文本非空行数 < 7 就跑 OCR）；引擎归一化、桌面映射兜底、表单默认值与文档同步。
  - 可选上传（`upload_enabled`，默认关闭）：开启后引擎每成功存下一帧，就把文本与元数据（21 个字段：帧 id、时间、触发、应用、窗口标题、URL、结构化文本、OCR 文本、字数、文本来源、未跑 OCR 原因、元素数、变化率、对齐、合并次数、尺寸、是否截断）以 `type=pc_preview` 投递到现有 PC 采集上报队列。**不上传截图、缩略图或任何 base64 图像**；单条序列化 ≤16 KiB（超限按正文收缩并把 `truncated` 置 true）；去重命中不投递；投递异常只记日志、不影响存帧。关闭时不投递、统计保留。
  - 分层：`pc_sensor/preview/` 仍不 import `uploader`/`transport`/`manager`（零上传静态检查继续守 token），上传只经组合根注入的 `upload_sink`；`manager` 新增 `enqueue_preview` 与批次结果回调，`uploader` 增加可选 `on_batch_result`（不改 flush 行为）。
  - 后端：`POST /api/pc/sync` 识别 `type=pc_preview`，写入 `daily/<date>/pc_preview.jsonl`（不混进 `perception.jsonl`），响应新增 `preview_count`；新增 `services/preview_store.py`（非法日期 fail-loud、写失败返回 False）。
  - 状态与界面：`preview.status.upload` 暴露 `enabled / enqueued / pending / last_enqueue_at / last_upload_at / last_error`；「采集设置」新增「上传到服务器」开关与状态行（已上传帧数 · 队列 · 最近时间 · 最近错误），旧引擎无该字段时整组隐藏；隐私口径从「永不上传」改为「默认只保存在本机内存，可开启上传（只传文本与元数据，不上传截图）」，`SettingsView` / `SetupView` / 设置面板 / 引擎 `PRIVACY_NOTICE` 四处同步。
  - 验证：pc-sensor `pytest` **467 passed / 8 skipped**（+29，新增 `test_pc_preview_upload.py`）；后端 `test_pc_preview_ingest.py` **10 passed**、`pc/preview/perception` 子集 95 passed；桌面 `typecheck` exit 0、`vitest` **550 passed**（+9）、`xvfb-run playwright` **18 passed / 2 skipped**；真引擎 stdio 冒烟确认 `ocr.trigger` 默认 0/7、`upload` 六字段、`upload_enabled` patch 落盘与回显、stdout 全 JSON、退出码 0。
  - 提交：`990a417`（后端落盘）、`ec1031a`（引擎默认值与上传）、`f545428`（类型/校验/映射/假引擎）、`0f959d0`（设置界面与隐私文案）、`39d83be`（e2e），文档随本提交。

- **OCR 触发条件可配置（2026-11-19）**：用户反馈「增加 ocr 触发的条件配置。字数不太行，有些是链接，但不会触发，改成行数判断？」——原先只有 40 字门槛、终端名单与「读不到树」三种触发，链接/卡片类界面字数够但仍未覆盖内容时无法触发。
  - 引擎新增四项配置（`preview_config.json`，旧配置自动补默认）：`ocr_trigger_mode`（`auto` / `always`，默认 auto）、`ocr_min_chars`（0..4000，默认 40，0 表示不按字符数判断）、`ocr_min_lines`（0..400，默认 0 表示不启用，按可访问性树文本的非空行数算）、`ocr_force_processes`（≤20 项，额外强制 OCR 的进程名）。`_should_ocr` 改为七步：总是 OCR → 终端/强制名单 → 树文本为空 → 读不到树 → 字符数不足 → 行数不足 → 跳过。
  - 未触发原因写进帧字段 `ocr_skip`，例如「文本已够用：53 字 / 9 行（门槛 0 字 / 5 行）」「文本已够用：100 字（门槛 40 字）」「OCR 限流：距上次识别不足 8 秒，本帧跳过」，`preview.history` 摘要与 `preview.frame` 详情都带该字段；`preview.status.ocr.trigger` 回显当前四项配置。
  - 桌面端：「采集设置」新增「OCR 触发条件」四项即时保存控件（策略立即提交、数字 600ms 防抖、进程名单 700ms 防抖，旧引擎不支持时整组隐藏）；「OCR 文本」状态行显示触发摘要（自动时「少于 N 字 / 少于 M 行时跑 OCR」、总是 OCR、强制进程数）；「记录详情 → OCR 文本」在未触发时显示「本帧未跑 OCR：<原因>」。
  - 验证：`pytest` **438 passed / 8 skipped**（+26，新增 `test_pc_preview_ocr_trigger.py` 25 条 + IPC 1 条，含七步分支、两种 skip 文案、限流文案、status/history/frame 字段与零上传守线）；`npm run typecheck` exit 0；`vitest` **541 passed**（+17）；`xvfb-run playwright` **18 passed / 2 skipped**；真引擎 stdio 冒烟（status 回显 trigger、patch 四项后落盘与回显一致、重启加载、stdout 全 JSON、退出码 0）。
  - 提交：`4951eaf`（引擎配置与触发顺序）、`0104a63`（类型/校验/映射/假引擎）、`4b559d7`（设置界面与 skip 展示）、`e76c005`（e2e），文档随本提交。

- **设置页改为左侧栏标签分页 + 记录详情 OCR 修复（2026-11-19）**：上一轮把标签页放进了「数据预览」内部，用户纠正「我说的 tab 是左侧栏，不是数据预览」「按照左 tab 归类，分页」；并反馈「OCR 文本有内容，但记录详情里的 OCR 文本没有任何信息」。
  - 设置页：左侧栏就是标签栏。六个分区（网络 / PC 采集端 / 数据预览 / 启动与行为 / 关于 / 重置）按标签分页，DOM 里同时只存在一个 `.settings-section`；删除滚动高亮与锚点跳转（`onSettingsScroll`、`navLocked`、`navUnlockTimer`、`releaseNavLockSoon`、`NAV_ACTIVATION_OFFSET`），`jumpTo` 只切换页面并把内容区滚回顶部；底栏「还原采集端 / 保存采集端设置」只属于「PC 采集端」页。分区内所有 `id` / `aria` / `data-test` 保持不变。
  - 记录详情 OCR：OCR 列表每条新增「在详情中查看」——选中该帧、切到「记录详情」并把子标签直接定位到 OCR 文本；详情 OCR 子标签在「该帧没有 OCR 数据」与「有数据但没识别到文字」两种空态下给出原因（可访问性树文本够用时引擎会跳过 OCR），并提供「去 OCR 文本列表」入口。根因是 OCR 列表展示的是命中帧、详情展示的是当前选中帧（通常是没跑 OCR 的最新帧），两者不是同一帧。
  - e2e：分页用例改为断言「默认只有网络页、切数据预览只剩预览页且内容加宽、切 PC 采集端才出现底栏与健康条、切重置只剩重置页」；预览用例新增「OCR 条目直达详情 OCR 子标签」与「无 OCR 帧的空态原因 + 回列表入口」；修掉 `waitForSpaWindow` 在设置页视图尚未导航时的窗口选择竞态（此前偶发 `about:blank | chrome-error` 超时）。
  - 验证：`npm run typecheck` exit 0；`vitest` **524 passed**（+12）；`xvfb-run playwright` **18 passed / 2 skipped**；`npm run build` 成功。
  - 提交：`c8e0ae6`（渲染层分页 + OCR 直达详情）、`3e7a0a7`（e2e 与 helper 竞态修复），文档随本提交。

- **数据预览改为标签页 + OCR 文本独立视图 + 日志入口回归（2026-11-18）**：上一版把采集历史、记录详情、应用时长/剪贴板/活跃度都铺在同一页里，用户反馈「不要所有内容显示在一整页，要按照标签放 tab」；同时上一版删掉了独立的 OCR 文本列表、把「查看日志」收进了默认折叠的健康条详情，导致「一直没看到 OCR 内容、日志没了」。
  - 布局：分区变成「一行工具条 + 标签栏 + 单个面板」。工具条只留本机预览采集开关、实时徽标、计数行、立即采集、查看日志；标签固定为 采集历史 / 记录详情 / OCR 文本 / 应用时长 / 剪贴板 / 活跃度 / 采集设置，一次只渲染一个面板（`preview-panel-<key>`），面板内部滚动限高。工具条下内联的「更多设置」展开区删除，配置全部搬进「采集设置」。
  - 采集历史改整宽列表（时间/触发/进程/标题/摘要/字数/来源，面板内滚动），点任意一行选中并自动切到「记录详情」；详情面板顶部加「← 返回历史」。应用时长/剪贴板/活跃度各占一个标签，不再纵向堆叠。
  - OCR 文本标签（新增 `PreviewOcrPanel.vue`）：显示实际生效引擎与可用性、最近 N 帧中有多少条命中 OCR、命中帧列表（时间/触发/进程/标题/引擎/字数/耗时/截断徽标），点条目展开看全文；展开用新增的 `fetchFrameDetail(id)`（不改变当前选中帧与「跟随最新」）。无内容时按「OCR 数据源关闭 / 引擎设为关闭 / 引擎不可用 / 最近帧都没识别到文字 / 还没有采集」给出一条具体原因，避免只显示"暂无"。
  - 日志：数据预览工具条新增常驻「查看日志」按钮（`preview-open-logs` → `SettingsView.openLogViewer()`），健康条展开区里的入口保留。
  - 验证：`npm run typecheck` exit 0；`vitest` **512 passed**（+11）；`xvfb-run playwright` **18 passed / 2 skipped**；`npm run build` 成功；e2e 新增覆盖七标签与面板互斥、点历史行切详情、OCR 列表展开全文、查看日志打开面板并关闭。
  - 提交：`8c31325`（渲染层标签页/OCR 面板/日志入口）、`575cb45`（e2e），文档随本提交。

- **桌面端「数据预览」UI 整治：采集历史 + 记录详情 + 实时推送 + UIA 定点读取（2026-11-18）**：针对「PC 采集端 · 连接状态一直占着画面」「好多重复的功能和选项」「看不到采集历史」「点读取 UIA 只能读到 Kinship 自己」这四条反馈，从信息架构到数据链路一起改。
  - 设置页不再吸顶：`SensorHealthStrip` 删掉 `position: sticky`（原来 `top:16px`、`z-index:30`，在 655px 视口里常驻约 87px），压成单行（状态点 + 摘要 + 详情/收起）并移入「PC 采集端」分区；删除 371 行的大卡 `SensorStatusCard.vue`，把服务器连接、待上传队列、最后上报、进程号、登录失败原因并入健康条展开区。「测试登录 / 重启采集端 / 查看日志 / 打开日志目录 / 进入数据预览」由各两套合并为各一处；左栏状态按钮与健康条改用同一份状态来源与措辞；采集端总开关文案改为「上报到服务器」，与预览的「本机预览采集」区分。数据预览分区与顶栏宽度放宽到 1180px。
  - 面板重写：2136 行单文件拆成编排层（389 行）+ `components/preview/` 六个子模块（工具条 / 历史列表 / 详情 / 辅助标签页 / 即时保存表单 / 共享格式化）。工具条含启用开关、采集模式、立即采集、实时徽标、更多设置（间隔、最小间隔、保留帧数、OCR 引擎、6 个数据源开关、隐私说明）、计数行；主体是「采集历史 + 记录详情」两栏（<900px 单列）；应用时长 / 剪贴板 / 活跃度收进底部标签页。配置改为即时保存（开关与下拉立即提交，数字输入 600ms 防抖，失败回滚），删掉单独的保存按钮与脏标记；源可用性原因内联到对应开关下，不再单独占一张状态卡。
  - 采集历史与详情（引擎新增 RPC）：`preview.history`（最近 N 条轻量摘要，含 `text_head` 120 字，不含缩略图与全文）、`preview.frame`（按 id 取完整记录，不存在返回 `invalid_params`）、`preview.capture`（立即采集一帧，trigger 固定 `manual`，失败给中文原因）、`preview.windows`（可见顶层窗口枚举，非 Windows 明确不可用）、`preview.status.max_frames`。帧上元素预览上限 40 → 120。
  - 实时：引擎每成功存一帧就推 `{"event":"preview.frame","data":<摘要>}`（复用 `status` 线程同一个线程安全 `LineWriter`；去重命中不推、写失败只记日志）→ 主进程 `axeuh:preview:event` 通道 → 渲染层插到历史头部。「跟随最新」默认开启，手动点选历史后自动关闭；兜底每 3 秒只拉摘要做对账，分区不可见即停。
  - UIA 定点读取：主按钮「读取 UIA（3 秒后）」倒计时后读前台窗口，留出切窗口时间；「选择窗口…」走 `preview.windows` 列出可见窗口（Kinship 自身标「本应用」），选中后按 `hwnd` 定点读取。桌面 IPC `testPreviewUia` 入参改为可选 `{ hwnd, maxElements }`（不传时行为不变），引擎侧补 hwnd 透传测试。
  - 验证：pc-sensor `pytest` **412 passed / 8 skipped**（基线 352/8，新增 60：历史/详情/立即采集/窗口枚举/事件/RPC/非 Windows 降级）；桌面 `npm run typecheck` 通过、`vitest` **501 条**（基线 448）、`xvfb-run playwright` 全绿；真实面用 Linux 下真引擎 stdio 冒烟（7 条请求 / 退出码 0 / stdout 纯 JSON / 无图形会话时 `preview.capture` 与 `preview.windows` 给中文原因而不是崩溃）。
  - 已知限制：历史缓冲即引擎帧环形缓冲（默认 20、可配 1..60），缩略图仍随帧保留，后续可拆 `max_images`；窗口枚举与 UIA 真实读取必须在真 Windows 上复核（Wine 的 `UIAutomationCore` 是桩实现）。
  - 提交：`2dee9ed`（引擎）、`2a3daaa`（主进程/preload/假引擎）、`057dc92`（渲染层）、`0ff303f`（e2e），文档随本提交。

- **修复 dsh 原生工具授权在 dsh 重启后永久失效（2026-11-18）**：dsh 的 `kinship-bridge` 只把后端地址 + service token 放在内存（不落盘是有意的安全设计），所以 dsh 一重启凭据就没了；但后端只在「boot / ai_backend 变更 / 建号 / dsh 健康探针 offline→online 跃迁」四个时机推送。15 秒间隔的健康探针很容易完全错过一次几秒的重启（没有离线采样 = 没有跃迁），于是工具面（手机通知、提醒板、TTS）一直报「Kinship 桥尚未收到后端的工具授权」，直到后端或 dsh 再重启。
  - 修复：`services/dsh_tool_auth.py` 新增在线心跳 `maybe_schedule_push()`——距上次尝试超过 `REFRESH_INTERVAL_S`（60 秒）就再推一次（幂等覆盖），无 service token 时按 `TOKEN_MISSING_BACKOFF_S`（600 秒）退避以免刷告警；`services/dsh_health.py` 改成**每次在线探测**都驱动这个心跳（跃迁时 `force` 立即推一次，行为不变）。数据路径推送保持只在跃迁时发生（bridge 会落盘 `paths.json`，重启自加载，不需要心跳）。
  - 影响面：任何 bridge 重启/热重载（内存凭据丢失）都能在一个心跳周期内自愈；最坏窗口 60 秒（原来可能是永久）。
  - 验证：先加 3 个失败用例（`test_online_heartbeat_repushes_tool_auth_after_interval`、`test_maybe_schedule_push_throttles_and_force_bypasses`、`test_maybe_schedule_push_backs_off_when_service_token_missing`），实现后转绿；dsh 子集 121 passed；真实面 QA 用真 HTTP 服务器当 bridge + 真 `DshClient` + 真 `probe_once` 跑通「跃迁推一次 → 清空 bridge 内存模拟重启 → 间隔内不推 → 越过间隔自愈 → 连续探测不刷请求」。
  - 现场证据：hxy 实例桥 `GET /v1/kinship/tool-auth` 返回 `configured:false`，其后端日志显示 12:57:48 成功推送后再无推送，而 dsh2 于 19:31:39 重启——正是「重启太快、探针没看到离线」的形状；主实例 13:36 重启较慢被探针采到，13:37:12 自动恢复，可作对照。
  - 部署：两个后端进程都需要重启才会加载新代码（`POST /api/screen/restart` 或 `systemctl restart axeuh-health` / `axeuh-kinship-hxy`）；重启后无需再手动做什么，心跳会自己把凭据补进 bridge。

- **同机多实例部署手册（2026-11-18）**：新增 [docs/ops/multi-instance.md](docs/ops/multi-instance.md)，把「同一台机器上为第二位使用者再部署一套 Kinship」写成可执行手册：共享/隔离矩阵、AI 根初始化、dsh 九个 `link:` 包与 bridge 环境变量、后端 unit 的环境变量与 BindPaths 私有挂载、无浏览器向导的 auth/onboarding 预置、Caddy + lego DNS-01 证书 + A/AAAA/ddns、验证清单与回滚。文档使用占位符，不含真实主机路径或凭据；实例实际值另存于实例根 `DEPLOY.md`（不入公开仓）。

- **数据预览升级：UI Automation 结构化文本 + 可切换 OCR + 事件驱动采集（2026-11-18）**：按 screenpipe 的采集思路重做本机预览——不按固定帧率录屏，而是事件触发采样；像素只是证据，真正给 AI 用的是同一时刻从操作系统读到的结构化文本。
  - UI Automation（新增 `desktop/pc-sensor/pc_sensor/preview/uia.py`）：读焦点窗口的应用名 / 窗口标题 / URL / 元素树（role/name/value/rect/depth）与拼接文本 hash；只读、不点击、不注入。每次读取在独立工作线程 + 1.5 秒超时隔离（超时只丢这一帧、worker 标 stale、下次重建）。三条安全线：`sys.stdout` 改道（`uiautomation` 会往 stdout 打字，脏行会破坏 stdio 协议）、`Logger.SetLogFile("")`（不在工作目录留 `@AutomationLog.txt`）、`comtypes.client.gen_dir = None`（不写磁盘代码缓存）。非 Windows 明确显示「UI Automation 仅 Windows 支持」。
  - 可切换 OCR（重写 `desktop/pc-sensor/pc_sensor/preview/ocr.py`）：`auto` / `winsdk` / `tesseract` / `rapidocr` / `off` 五档，状态里逐项给出可用性与中文原因；**选定具体引擎时不静默回退**。tesseract 默认 `--psm 3` + 2 倍灰度放大（本机 13–15px 中文界面文本相似度 0.647 → 0.835）；新增 RapidOCR（PP-OCRv4 + ONNX Runtime，离线、随安装包分发）。OCR 输入从「1280 宽 JPEG 全屏」改成「焦点窗口裁剪 + 原生分辨率」，并加像素指纹缓存与 8 秒最小间隔限流。
  - 事件驱动采集（重写 `desktop/pc-sensor/pc_sensor/preview/service.py`）：触发源为应用切换 / 窗口焦点 / 剪贴板 / 输入停顿 / 画面变化（3 秒 64×36 灰度探针）/ 空闲兜底 / 手动；硬检查点（app_switch、window_focus、clipboard、idle、manual）不受最小间隔限制、不参与去重，软触发（typing_pause、visual_change）受 3 秒去抖；同帧配对（采集前后焦点不一致则丢弃文本并标 `aligned=false`）；内容去重（软触发文本 hash 相同不写新帧，事件挂到上一帧并累加 `deduped_hits`）；`privacy.skip_processes` 命中整帧跳过（不采像素也不采文本）。
  - 桌面端：设置页「数据预览」新增 UI Automation 状态卡与「测试读取 UIA」按钮（一键诊断：app/title/url/元素数/耗时/失败原因 + 前 20 个节点，纯文本展示）、OCR 引擎下拉（选项与不可用原因来自引擎，不前端硬编码）、帧上的触发原因与文本来源徽标、`aligned=false` 提示、合并次数、结构化文本全文与元素表（最多 40 行）、`sources.uia` 开关、采集模式与「最小间隔 / 空闲兜底间隔」输入；新增通道 `axeuh:preview:uia-test`（`register()` sender-guard，独立 20 秒超时，因为读树需要 1–8 秒）。
  - 协议与打包：新增 `preview.uia.test`；`preview.status` / `preview.frames` / `preview_config.json` 按 v2 契约扩展（旧配置自动合并默认值，缺字段一律容忍）；运行时常驻从 75.5 MiB 升到 **295.1 MiB**（新增 comtypes/uiautomation 约 1.8 MiB + RapidOCR 全家桶约 215 MiB），`verify-pc-sensor-runtime.mjs` 上限 110 → 340 MiB，并新增 UIA DLL / ONNX Runtime / 模型文件 / `cv2.pyd` 必需资源断言（18 个 wheel）。
  - 验证：pc-sensor `pytest` **352 passed / 8 skipped**（新增 130：uia 30、ocr 69、触发器 34）；桌面 `npm run typecheck` 通过、`vitest` **448 条**（+30）、`xvfb-run playwright` **18 passed / 2 skipped**（skip 需真实后端）；真实面用 Linux 下真引擎 + 真 `mss` + 真 tesseract 跑通 stdio 全链路（ready / ping / status / uia.test / 采集 2 帧 OCR 465 字符 / 计数 / 优雅退出，stderr 为空），再用随安装包版本的依赖真跑 RapidOCR 得到 429 字符近乎无误的中文（4.1 秒/帧，第二帧命中像素缓存）；Windows 二进制侧用 Wine 验证运行时 Python 3.11.9 + comtypes 1.5.0 + uiautomation 2.0.29 可导入、`ControlFromHandle` 可调用。
  - 已知限制：Wine 的 `UIAutomationCore` 类型库是桩实现（`comtypes.client.GetModule` 断言失败，主线程同样失败，与线程模型无关），因此**可访问性树真实读取必须在真 Windows 上复核**（界面「测试读取 UIA」按钮就是为此准备）；RapidOCR 在本机 CPU 上约 1.8–4.1 秒/帧，靠「UIA 优先 + 8 秒限流 + 像素缓存」控制开销。
  - 提交：`7b0f9b1`（引擎）、`16235cb`（桌面端），文档随本提交。

- **PC 采集端并入桌面端：stdio JSON-RPC + 设置页数据预览（2026-11-18）**：按“桌面端单应用”重构——采集引擎作为桌面端内置子进程，双方改用 stdin/stdout 行分隔 JSON-RPC，**彻底放弃本机 HTTP 与 `pc_config` 网页**；数据预览做成桌面设置页分区，独立采集端 exe/托盘/网页退役。
  - 引擎：新增 `desktop/pc-sensor/pc_sensor/ipc.py`（方法分发、`ready`/`status` 事件、16 MiB 单行上限、EOF 优雅退出、错误码 `unknown_method/invalid_params/internal`）；`pc_sensor_app.py` 只保留 `--stdio`（`--data-dir`、`--parent-pid`），删除 FastAPI/uvicorn/中间件/CSP/静态页/托盘/开机自启/`agent_token`；`config.json` 只保留 `instance_id`。
  - 瘦身：运行时常驻从 85.5 MiB 降到 **75.5 MiB**（wheel 从 19 个减到 4 个：Pillow/psutil/mss/winsdk），`verify-pc-sensor-runtime.mjs` 同步删除 chart/托盘资产检查、下限 30 MiB；`stage-pc-sensor-runtime.mjs` 只复制 `app` 源码。
  - 桌面主进程：新增 `sensor-rpc.ts`（按行解析、超时、退出 reject、事件）；`sensor-supervisor.ts` 重写为 spawn `--stdio` + `ready` 20 秒握手 + RPC 方法映射 + 退避重启，删除端口探测/接管（`port-pool.ts`、`sensor-probe.ts`、`sensor-window.ts` 删除）；新增 `sensor-preview.ts` 做 snake_case→camelCase 映射；新增 7 个预览 IPC 通道与 preload API；托盘与设置页删除「采集端面板」入口。
  - 渲染层：设置页新增「数据预览」分区（`DataPreviewPanel.vue` + `useDataPreview.ts`）：隐私横幅、总开关/间隔/5 个源开关、采集状态、最新帧缩略图与同页灯箱、OCR 文本、应用时长占比、剪贴板、活跃度纯 CSS 柱状条；2 秒轮询且仅分区可见时运行，单接口失败只做卡片内行内提示；外部文本一律插值渲染（无 `v-html`）。
  - 验证：`pytest` 222 passed / 7 skipped（HTTP 用例随端点删除）；桌面端 typecheck 通过、`vitest` 418 条通过；`xvfb-run playwright` 18 passed / 2 skipped（假采集端改为 stdio fixture 子进程，新增预览渲染与 camelCase 数据用例）；真实面用 Linux 下真实 Python 引擎 + 真实 `mss`/tesseract/剪贴板跑通 17/17 断言（设置页出现真实帧、OCR 文本、剪贴板；引擎无独占监听/网络 socket；生产形态无 Playwright 调试端口时进程树零监听端口；父进程退出后引擎自行退出）。
  - 提交：`cf3ca0d`（引擎）、`8b25dfc`（桌面主进程/RPC/测试）、`7b3e407`（设置页数据预览分区），文档随本提交。

- **PC 端本地数据预览（2026-11-18）**：参照 screenpipe 的采集思路，给 PC 采集端新增一小组“只在本机可见”的数据源，用于评估哪些数据值得送进 AI 处理；**这些数据不进入上报链路**，只在配置页预览。
  - 采集端新包 `desktop/pc-sensor/pc_sensor/preview/`：截屏（mss → Pillow 回退）+ 64×36 灰度变化检测、OCR 引擎链 Windows.Media.Ocr(`winsdk`) → `tesseract` 命令 → 未接入、剪贴板（Windows ctypes / Linux xclip 回退，sha1 去重）、输入活跃度（`GetLastInputInfo` 分钟桶）、前台应用时间线（切换与驻留时长）、内存环形缓冲与线程安全快照；配置独立存 `preview_config.json`。
  - 接口：新增 8 个需 Bearer 的 `/pc-sensor/preview/{status,config,frames,frame/{id},apps,clipboard,activity,export}`，沿用既有认证中间件，未认证一律 401；除认证外内部错误统一 HTTP 200 + `ok=false`。
  - 页面：`static/pc_config.html` 新增第 6 个 tab「数据预览」——隐私横幅（仅本机、不上传）、总开关/间隔/5 个源开关、采集状态、最新帧缩略图 + 同页灯箱、OCR 文本、应用时长占比与最近切换、剪贴板、活跃度柱状条、手动导出 JSON；切到该 tab 才拉数据并每 4 秒刷新，离开即停。
  - 零上传与隐私：预览数据只存进程内存（仅配置落盘），预览包不引用 uploader/transport/manager、不发起对外请求；剪贴板默认关闭（隐私敏感），单条 2000 字符、帧全图和导出不含全图；窗口标题/OCR/剪贴板等外部内容进 DOM 前转义，属性上下文额外转义引号。
  - 降级如实：非 Windows 或无图形会话时逐源显示不可用与原因；OCR 引擎与截屏后端在「采集状态」展示；连续读不到前台窗口时提示缺少窗口管理器（`_NET_ACTIVE_WINDOW`），不再显示成“暂无切换”。
  - 打包：新增 wheel `mss==10.2.0` 与 `winsdk==1.0.0b10`（Windows 系统 OCR，运行时常驻 +42 MB）；`scripts/verify-pc-sensor-runtime.mjs` 体积上限 80 → 110 MiB。实测 `npm run stage:pc-sensor` 产出 19 个 wheel / 85.5 MiB 并 `RUNTIME_OK`、`NO_SECRETS_OK`。
  - 验证：pc-sensor `pytest` 224 passed / 7 skipped（既有 121 不变，新增 103）；真实面用 Xvfb 跑起采集端 + 真 tesseract + 真剪贴板，Playwright 对真实页面 35 项断言全通过（真实帧缩略图 naturalWidth=800、真实 OCR 文本、真实剪贴板、导出 JSON、既有 5 个 tab 回归、无 CSP 违规），另做注入恶意窗口标题/OCR 文本的 XSS 回归；零上传边界用假后端抓包验证：预览同时采到帧/OCR/剪贴板时，上传链路只出现既有 `pc_window` 事件，请求体无任何预览字段。提交：`c2f3bf9`（后端 + 打包）、`86f99da`（预览页），文档随本提交。

- **ai-template 全量对齐生产（2026-11-17）**：公开模板从旧 A 方案与旧提示词更新到生产当前结构。记忆改为 Phase A（`PROTOCOL.md` 唯一规则源、`ledger/` + `notes/` + 6 个投影、`legacy/FROZEN.md`、`memory_finalize.py` 收尾门）；`agents/main.md` 改为合并版主提示词并删除根 `AGENTS.md` / `AGENTS-operations.md`，12 个角色提示词按生产更新并占位化；新增 `skills/` 三包（`comfyui-draw`、`qq-cli`、`playwright`，`loom-handover` 因依赖私有 CLI 不发布）；同步生产较新的 analysis 脚本（`fact_extractor`、`query*`、`memory_finalize`、`health_source`、`build_reports` 等）与测试；README、初始化指南、data 骨架同步。验证：模板 analysis 224 个测试通过，`py_compile`、YAML/JSON、相对链接检查通过，全模板隐私扫描零命中。提交：`17660e7`、`d5837d0`、`3632120`、`9089aed`。
- **dsh 排异 host 记忆插件 + 面板分页（2026-11-17）**：Kinship 会话此前会吃到 host 级 `dsh-auto-memory` 的记忆索引段（`memory:index`，实测约 3-4 KiB/请求）和 7 个 `memory_*` 工具，与 `ai/memory/` 自己的记忆体系并行；新增 preset 级排异插件把它减掉，并把面板拆成分页。
  - 机制：`kinship-isolation` 在 kinship preset 作用域注册同名空段遮蔽 host 提示词段（默认 `memory:index`），并调用 `ctx.tools.restrict({deny})` 隐藏名字匹配前缀的 host 工具（默认 `memory_`）；`tools.restrict()` 会拒绝尚未注册的名字，所以工具限制在 `tools/change` 上增量同步，不依赖 profile bundle 加载顺序。限制沿作用域链下传到子智能体，兄弟 preset 与主机会话不受影响。
  - 面板：`kinship-bridge` 新增内存态排异报告（`reportIsolation` / `clearIsolation`，按实例 id 清除，HMR 新旧实例不互相覆盖），由 `/api/kinship/ui/state` 的 `isolation` 字段暴露；`kinship-ui` 改成「概览 / 排异 / 计划 / 接入 / 设置」五个 tab，排异页显示每个段/前缀的状态（已遮蔽、已限制 N 个、等待注册、未匹配）与错误。
  - 验证：真实 dsh 服务栈（`SystemPrompt` + `ToolsService` + native executor + `dsh-scope` + 真实 auto-memory）上验证遮蔽/限制/启动顺序/兄弟 preset/卸载恢复；临时 `DSH_HOME` 启动真实 `dsh web` 后 `/api/kinship/ui/state` 返回 `isolation` 报告（`sections=[{memory:index, shadowed:true}]`、工具前缀 pending、0 错误），证明 preset Loader 路径与 bridge 通道可用；bridge 与面板路由单测覆盖 report/clear/state；`harness-plugins` 375 个用例 / 32 个文件、typecheck、build 全绿。提交：`0df55dc`。
  - 生效范围：preset 组合按会话冻结，已存在的 Kinship 会话保留旧组合，需新建会话/重新绑定后才生效；host 的 auto-memory 面板与你自己的 dsh 会话保持原样。

- **dsh 计划写回 + 模型可调用压缩 + QQ 入站修复（2026-11-16，W59）**：dsh 会话终于能把计划完成状态写回当日计划，补上 Loom 主会话的手动压缩工具，并修掉 QQ 入站投递与 `qq` CLI 的部署路径问题。
  - 计划写回（`kinship-plan`）：新增 `src/overlay.ts`（`createOverlayPlanSupport` / `ensureOverlay` / `note` / `done` / `readEffective`）与 `plan_overlay_read` 工具。`plan_note` / `plan_done` 在 v1 真源 `plan-{date}.json` 缺失、已 closed 或不含目标 id 时改写当日 `plan-{date}.overlay.json`：创建时 `base_version` 取母版 `version`、`coverage` 为 `merged_7` + 母版 anchor id 检查点（要求母版至少一个 anchor），done patch 为 `{status, evidence, done_at ISO}`、同一 id 只保留一个 op（已有 add 就地 patch、已有 update 合并、被 remove 的 id 拒绝），CAS 覆盖层 `version`，每次写追加一行 `source: "plan"` 的 `plan-ledger.jsonl`。返回的 mutation view 带 `source: "overlay"` 与覆盖层版本。`plan` 别名走同一处理器与同一回退。
  - 写回边界：v1 的 `plan_conflict` 仍是 conflict（不被吞掉）；`plan_commit` / `plan_close` 只写 v1；计划工具从不写母版；`verify=coverage` 仍未实现（覆盖层的 coverage 块只是排班检查点清单）。
  - 唤醒尾行恢复 Loom 文案：`planDoneHint` 重新输出 `完成后执行 plan done（date=…, id=…）`，合并补做条目逐条列 slot id（`plan done（… id=cov-a / cov-b）`）；`plan.build` / `plan.review` 仍写「完成后只写当日计划，不需要 plan done。」。理由是母版 id 现在可以经覆盖层写回（W58 的"不指派回写工具"是当时没有写回工具的权宜文案）。
  - `compact_context`（新包 `kinship-compact`，preset 的 compaction 组新增 `compact-context` 行）：dsh 的 `CompactionEngine.compactNow` 只能对 idle 会话执行，回合内调用返回 `busy`，所以工具登记请求后立即返回 `Compaction scheduled: it runs when this turn ends.`，由插件自己的轮询在回合结束后压一次；idle 调用直接压（`Compaction finished (~N history items).`），没有可压区间回 `No compactable history yet.`。请求按 session id 去重（后一次替换前一次）、`busy` 逐次重试、超 `maxWaitMs` / `maxAttempts` 丢弃并告警、dispose 清空，没有待办时不挂定时器；配置 `pollIntervalMs=500` / `maxWaitMs=600000` / `maxAttempts=600`。`kinship-compact` 是第六个 workspace 包，`npm run build` 的构建顺序与两个 profile 同步脚本都已更新。
  - QQ 入站：私聊中继 `ai/data/tasks/qq_private_relay.py`（数据侧，不入公开仓）改为走**脚本正规通道** `context.trigger_task`——由后端 ScriptRunner 按 `ai_backend` 路由到主会话，不再自己打 dsh bridge / Loom 的 HTTP；该脚本 frontmatter 用新增的 `trigger_rate_per_min: 20` 放宽 ScriptRunner 默认的 1 次/分钟限制（`backend/services/script_runner.py` 支持 per-script 覆盖，默认仍 1）。仓库根 `qq` wrapper 改用 `QQ_CLI_PYTHON`（缺省已安装 venv），替换已不存在的 `/opt/kinship/.venv-health/bin/python`。
  - 验证：真实面实测 2026-11-16 当天 overlay **v2**（`plan done` 的 `update` op + evidence + `done_at`）→ **v3**（`plan note` 追加 note），`plan-ledger.jsonl` 出现 `done` / `note` 两行；`compact_context` 的延迟执行完成后 compaction 快照 `status=active`、`covered_count=50`、摘要已发布；QQ 中继热加载后（日志 `投递通道: 脚本 trigger_task`）触发一次真实投递：后端日志 `触发任务: target=main-task`，主会话收到 `【脚本任务】QQ私聊转发` 消息；模型回复经修好的 `qq` CLI 发出。`harness-plugins` 316 个用例 / 28 个文件通过，`tsc --noEmit` 与 `npm run build` 绿。提交：`5ed8ec8`（写回 + 唤醒尾行）、`88f6460`（`compact_context`）、`f925741`（`plan done` 可省版本）、`c9e88ff`（`qq` wrapper）、`699f763`（W59 文档）、`4ce84e5`（QQ 中继改 `trigger_task` + per-script 频率）、`7d2a0c4`（rollout 补后端重启）。

- **dsh 计划调度：路径由 Kinship 后端经 API 推送（2026-11-15 晚，W58）**：dsh 侧不再需要显式配置计划根等路径——后端把自己知道的布局推给 bridge，调度器直接使用。
  - 链路：新增 `backend/services/dsh_paths.py`（`build_paths_payload` / `push_paths` / `schedule_push` / `last_push`，1s 合并、永不抛）与 `DshClient.push_kinship_paths`；bridge 新增 `POST/GET /v1/kinship/paths`（Bearer 同 bridge token、64 KiB、400 校验）落 `$DSH_HOME/kinship/paths.json`（0600、tmp+fsync+rename），并发 `kinship/paths` 事件、扩展 `kinshipBridge.paths()`。
  - 触发点：后端启动、`data_paths` 配置应用、切到 `ai_backend=dsh`、dsh 健康探针 `offline→online`（覆盖 dsh 重启）。
  - 调度器：启动读 `paths.json`、监听事件；`planRoot` 优先级改为 **推送的 `plan_root` → 行配置 → `KINSHIP_PLAN_ROOT` → `KINSHIP_AI_ROOT/data`**；根变则原地重启引擎，根同只刷新同步时间；被拒/空推送不掐运行中的引擎。`anchors` 默认改为空并从母版 `plan.build`/`plan.review` 派生物化时刻，`timezone` 以母版为准。
  - 面板：计划根行下新增来源提示（`kinship 后端推送（时间）` / `插件配置` / `env` / `默认（等待推送）` / `未解析` + 推送被拒原因），锚点/时区也标来源；snapshot `scheduler` 增 `planRootSource/pathsPushedAt/pathsSource/pathsProblem/anchorsSource`。
  - 唤醒文案修正：尾行不再指派 `plan note`（2026-11-15 生产实测 v1 账 closed/版本冲突时同样失败），改为“完成后无需回写计划…如需留痕，在回复里说明”；覆盖唤醒里旧的 `完成后 plan done。` 一并去掉。overlay 写入工具（`plan done`/`plan note` 真正可用）仍是待办。
  - 验证：backend `test_dsh_paths.py` 13 项 + 相关 148 项通过、全量套件失败数维持基线 40；harness-plugins 292 项（26 文件）+ typecheck/build 绿；隔离栈端到端：用“诱饵” `KINSHIP_PLAN_ROOT` 起 dsh（无队列）→ 推送到真实数据根 → 引擎原地重启、队列出现、23:34 唤醒投递；再次重启 dsh 后仍从 `paths.json` 取推送根（`planRootSource=pushed`）。

- **dsh 计划调度器（2026-11-15）**：新增 Host 级插件包 `harness-plugins/packages/kinship-plan-scheduler`，把 Loom 的计划调度器搬到 dsh。它读写同一份计划真源——`{planRoot}/plan/master.json` 母版、`{planRoot}/daily/{date}/plan-{date}.overlay.json` 当日覆盖层，并把 v1 `plan-{date}.json` 作为只读回退——所以切换运行时不会出现第二份排班。
  - 引擎移植：`plan/plan-scheduler.ts`（对账、`materializeMasterEntries` 物化、锚点定时器、看门狗、catchup/debt/horizon 三档、迟到 coverage 按日合并成一条补做、`plan.build`/`plan.review` 每天各最多一条、昨日遗留挂到今日 build 的 payload）与 `wake/queue.ts`（schema 2 持久队列、原子写、`.instance.json` 实例锁、失败重试一次 30s、`plan` 保留 48h / 归档 500 条、旧单条唤醒文件迁移）移植自 `loom-harness/packages/server/src/plan/plan-scheduler.ts` 与 `serve/wake-queue.ts`；`plan/legacy.ts` 是 dsh 适配层（两级 legacy 读取 + 母版与 legacy 合并）。
  - 投递：`kinship-bridge` 新增 `kinshipBridge.deliver(text)` 服务（先 `ensureBoundSession`，冷会话会被恢复；再以 user 消息、`next-turn` 注入绑定会话），调度器经它投递。唤醒行固定为 `【计划唤醒·<action>】HH:MM · <title>` + 指令 + `条目：<id>` + done 提示 + `不发用户通知，除非条目要求。`。
  - 面板：Kinship 页新增「计划排班」卡片——模式/计划根/状态目录/时区/锚点/健康状态、主排班表（启停、改时间、两步删除）、新增条目表单、立即对账（回显新增/更新/取消）、创建默认排班，以及唤醒队列预览；写操作走 owner-only 的四个 `/api/kinship/ui/plan*` 路由，每次带 `expectedVersion`，冲突返回 409 `master_conflict` 而不是覆盖。
  - 配置：新增 env 驱动的 `kinship-plan-scheduler` host 行——`KINSHIP_PLAN_MODE`（`live`/`shadow`/`off`）、`KINSHIP_PLAN_STATE_DIR`、`KINSHIP_PLAN_TIMEZONE`、`KINSHIP_PLAN_ANCHORS`、`KINSHIP_PLAN_WATCHDOG_MS`、`KINSHIP_PLAN_HORIZON_HOURS`、`KINSHIP_PLAN_CATCHUP_MAX_AGE_HOURS`、`KINSHIP_PLAN_DEBT_AFTER_HOURS`；状态根默认 `$DSH_HOME/kinship/state`，计划根回落 `KINSHIP_PLAN_ROOT` / `KINSHIP_AI_ROOT/data`。
  - 与 Loom 的有意差异：当日存在 v1 计划时仍排母版条目（Loom 会用旧计划整体替换当日视图，dsh 侧改为追加、撞 id 只记 `legacy_collision:<id>`）；唤醒尾行不指派回写工具（母版 id 不在当日 v1 账里，`plan done` 会找不到条目；`plan note` 在 v1 账 closed/版本冲突时同样失败，见上条 W58）；只实现 `plan` 唤醒来源（dsh 没有 flow/special/inbox 生产者，队列与渲染器仍认识它们）；状态根默认值不同。
  - 验证：`harness-plugins` 249 条单测 + 8 条集成测试通过、`tsc --noEmit` 通过；隔离测试栈用 `scripts/ui/plan-panel.mjs` 实测面板路由可读、写盘版本递增、禁用条目后 `next` 清空、2 分钟后的唤醒真的进了绑定会话。另按来源各跑一次真实唤醒：`anchor/coverage.run`（含昨日迟到 coverage 合并成的 `补覆盖` catch-up）、`long_term`（`next_check` 当日才排）、`review.daily` 均按点投递并进会话；真 GUI 交互（表单新增/启停/行内改时间/立即对账/两步删除）与重启后队列存活也在测试栈复验。据此修掉覆盖唤醒里「完成后 plan done」与尾部提示「plan note」自相矛盾的一句（`7aa542f`）。设计、配置表与差异清单见 `harness-plugins/packages/kinship-plan-scheduler/docs/DETAIL.md`。
- **harness 切换入口收敛 + dsh 冷会话自愈（2026-11-15，W53/W54）**：
  - 入口统一：`config.yaml` 顶层 `ai_backend` 成为唯一真源——`services/web_backend_selector` 删掉 `web_backend.json` 第二状态与写入面，`get_web_backend()` 恒等于 `get_ai_backend()`；后端启动时把遗留状态文件改名归档为 `web_backend.json.deprecated-<stamp>`；`POST /api/screen/backend` 退役返回 410（避免绕开配置写入的密码二次校验），`GET` 保留为只读回显并新增 `dsh` 取值；前端 `backend.ts` / `session.ts` / `useSubAgents.ts` 接受 dsh 标签。
  - 派生面统一：新增配置应用器 `ai_surface`（`apply_ai_surface` / `sync_ai_surface`），启动与热切换共用一份实现——dsh/loom 健康探针只在生效通道上运行（停止时缓存归 `unknown`，消除 dsh 模式下每 60s 的 `LoomHealth offline` 噪声），编排器只对齐 loom 单服务（切入 loom 自动拉起、切走自动停止），回滚不再需要重启后端。
  - 冷会话自愈：`kinship-bridge` 新增可选 `BridgeHost.resume`，经 dsh `sessionController.resolveAgent`（与 UI 打开会话同一条路径，含 preset 装配）恢复持久化绑定会话；`ensureBoundSession` 做请求期懒恢复 + 并发单飞，插件启动时预热带一次——重启 dsh 后不再需要人工在 UI 打开 Kinship 会话；恢复失败给出新 409 `bound_session_unavailable`（与 `bound_session_missing` 区分），`rebindOnMissing` 仅作回退。`adapter-contract` 增加 §3.1.1 冷启动恢复要求。
  - 验证：测试栈真实重启 dsh（保留 binding、不打开任何 UI）后 `/v1/health` 直接 `bound`、`/v1/session/messages` 200、后端发消息收到回复；测试栈热切换 `dsh↔loom` 的探针与编排器对齐、`/session/list` 仍指向绑定会话；生产部署（profile 同步 + 后端热重启 PID 2258115）后 `[AiSurface] ai_backend=dsh`、旧状态文件归档、`/health` dsh online / loom unknown、`/api/screen/backend` 三选项、POST 410、LoomHealth WARN 归零；backend 全量 pytest 与改动前基线逐条对齐（40 个失败集合完全相同，新增 13 条测试全过），harness-plugins 101 条测试 + typecheck/build 通过。
- **chatlog 在 dsh 下的单会话语义修正（2026-11-15，W55）**：`GET /api/screen/session/chatlog`（`ai/analysis/query_chatlog.py` 的数据面）在 `ai_backend=dsh` 时改为强制目标 = bridge 绑定会话：省略 `session_id` 直接查；显式传入不一致的旧 id 返回 409 并给出绑定 id（此前 `DshClient` 会静默归一，把内容错记到调用方传入的旧会话 id 上）；`include_children` 在 dsh 下标 `children_unsupported: true` 并跳过（此前会把父会话内容重复计入）。响应新增 `requested_session_id` / `resolved_by` / `children_unsupported` 三个只增字段，新增 3 条契约测试。
- **chatlog 可选通道与 Loom 离线历史（2026-11-15，W56）**：`GET /api/screen/session/chatlog` 新增可选 `backend=opencode|loom|dsh`（`query_chatlog.py` 新增 `--backend`），缺省仍跟随 `ai_backend`——即"一次脚本可查两路，不必切配置"。`loom` 腿新增离线读取层 `services/loom_session_log.py`，反向分块扫描 Loom 追加式主会话日志 `<AI_ROOT>/.loom/session/loom-main.jsonl`（不要求 Loom 进程在线；两小时窗约 0.05s、整月约 1.4s / 2 万轮次，超过 4000 条只回最近 N 条并标 `truncated`）；thinking/toolResult 不入轮次，assistant 只取 text + toolCall 名。响应再增 `backend` / `source`（`dsh_bridge` / `loom_jsonl` / `engine`）两个只增字段。新增 7 条离线读取单测 + 6 条契约用例。模板侧同步：`ai-template/analysis/query_chatlog.py` 与统一入口 `query.py` 都支持 `--backend`，数据检查/复盘规则改为"缺省=当前主会话，Loom 旧账用 `--backend loom` 离线查"，不再写死 main-task。
- **可选 dsh 运行时适配（2026-11-15）**：新增 `harness-plugins/` 参考适配层，包含 `kinship` preset、单会话 `kinship-bridge`、`kinship-plan` 与 `task`/`todowrite` 兼容工具；后端新增 `DshClient`、`dsh.*` 配置与 SSE hub。Loom 仍是默认完整工作流，`dsh` 是可选 BYO-harness 路径，需要手动安装、绑定会话与配置 token，不是开箱即用。选择与接入见 [docs/dev/ai-runtimes.md](docs/dev/ai-runtimes.md) 与 [docs/dev/adapter-contract.md](docs/dev/adapter-contract.md)。
- **dsh 实时流式与产品面补齐（2026-11-15，不动生产）**：
  - 新增 `backend/services/dsh_event_bridge.py`：把 dsh 原生 durable 事件与 live 助手流转译成前端已认得的 SSE 词表（`message.part.updated` / `message.updated` / `session.status` / `session.error` / `session.compacted`），逐帧注入 `sessionID`/`backend`；`DshEventHub` 改走该翻译器，不再直通原始类型。
  - `kinship-bridge` 在 `/v1/session/events` 同流追加 `kinship/assistant-stream` 实时帧（来自 `agent/assistant-stream`，seq 为落在 durable 事件之间的小数），并新增四个可选端点：`GET /v1/models`、`GET /v1/session/context`、`POST /v1/session/compact`、`GET /v1/session/compaction`。
  - 后端 `DshClient` 补 `get_available_models`（真实目录）、`get_active_model_context_window`、`summarize_session`（触发 `/compact` 命令，202 受理）、`get_session_compaction`（W51A 快照，历史页压缩分隔线对 dsh 生效）；`/api/screen/model` 的 dsh 分支只读展示当前路由、POST 明确拒绝（模型由 preset 决定）。
  - `/health` 新增 `dsh` 键与 `services/dsh_health.py` 探针（15s 周期、2s 超时、离线按 `ai_backend=dsh` 判 degraded，`status` 取值域不变）。
  - 配置声明：公开配置 schema 的 `ai_backend` 允许 `loom|dsh`；热重载 `apply_ai` 识别 `dsh.*`（重置单例、地址变更重建 hub）；onboarding 的 AI 助手步骤新增「Loom / dsh」通道选择（dsh 只写 `ai_backend` 与 `dsh.url`，不走 Loom 安装启动）。无运行时切换按钮。
  - 修复：`kinship-bridge` 消息投影按 dsh 0.2.2-rc.3 真实嵌套形状（`data.message`）读 `assistant/message`/`tool/result`；后端 reasoning 块识别 `reasoning`（原只认 `thinking`）。
  - 验证：真实 dsh 0.2.2-rc.3 临时实例上跑通挂载/绑定/实时流翻译/历史投影/压缩受理/模型目录/上下文窗口；`harness-plugins` 57 条测试、后端相关 327 条、前端单测 1409 条通过。生产运行时未启用 dsh、未重启服务、未改生产配置；前端产物已按 `build:atomic` 流程替换为 `assets/index-BuOPVKKc.js` / `assets/index-CDruPafZ.css`（`verify:dist` PASS，旧产物备份 `dist-backup-20261115-174416`，静态资源替换无需重启后端）。
- **dsh 生产接入手册与部署脚本（2026-11-15）**：新增 [docs/ops/dsh-production-rollout.md](docs/ops/dsh-production-rollout.md)（A 准备 / B 重启 / C 建会话与绑定 / D 热切 `ai_backend` / E 回滚，含验收与运行期规则）与 `harness-plugins/scripts/sync-profile.sh`（构建产物 → 指定 dsh profile 的可重复同步，替代手工拷贝）。同时把 Kinship 会话的指令隔离写清楚并加回归测试：`dsh-web-app` 已禁用根级 `agent-instructions`，`kinship` preset 不挂该行，因此该会话不读 `$DSH_HOME/AGENTS.md`、agents-home 链与项目 `AGENTS.md`，指令面只有 `ai/agents/main.md`。同日完成生产 A–D 段并在真实生产实例上验证：A（备份、env、profile bundle、包同步、`--dump-config`）、B（20:15 重启 `axeuh-dsh`，bridge 监听 18765、令牌文件生成）、C（20:17 绑定会话 `session-2f8b68aa-…`，cwd=`kinship-data/ai`）、D（20:20 热改 `ai_backend: dsh`，约 1 秒生效，后端进程未重启；DshClient 只读自检 online/bound/idle/1M 上下文；会话日志实测 0 处 `agent-instructions`）。同日 20:24 重启后端后 `/health.dsh=online`、Loom 被编排器判 blocked 停用；20:29 修正 W30 Web 通道状态文件（`web_backend.json` 仍指 loom）导致的"Web 聊天走 Loom、SSE 走 dsh"分裂——已把 Web 管线切到 dsh，两层选择器的坑写进手册第 7.1 节。20:36 再修会话面（W52）：`/session/list` 增 dsh 聚合腿、`current_session` 取 bridge 绑定会话、dsh 模式下本地条目一律归 dsh、全局 dsh 时忽略显式 loom/opencode 且 Loom 腿不探活——修掉"列表仍把旧 loom 会话当当前会话、前端显式请求 Loom"导致的发送失败；新增 4 条 `TestDshTakeover` 测试（先红后绿），相关 105 条子集通过，重启后端部署（PID 2218881）。

- **dsh Kinship 面板与插件展示（2026-11-15，不动生产）**：新增 `harness-plugins/packages/kinship-ui`（dsh Web 左侧栏 **Kinship** 页）与 `kinship-bridge` 的 owner-only JSON API `/api/kinship/ui/{state,config,token,bind}`。页面可查看桥接状态与绑定会话、显示/复制/轮换 Bearer token（环境变量来源拒绝轮换，409 `token_env_managed`）、在页面内改桥接配置（写 profile 配置后立即重载 bridge 行；面板是独立 Loader 行，所以重载不会把它踢回对话）、切换绑定会话，并直接给出 Kinship 侧 `config.yaml` 片段。插件元数据补齐 bundle 与两个插件行的 `locale/{zh,en}.json`（`meta.title`/`description`/`detail`）与 `icon.svg`。没有 Connection 的部署不注册路由（页面提示不可用），没有 `configEditor` 的部署只读。路由走 dsh Connection 的 exact Fetch 通道：未登录 401、非 owner 403、不接受 bridge Bearer token。验证：`harness-plugins` 78 条测试通过；隔离测试环境实测（Playwright 中英文截图、保存/回滚配置、token 显示、401 与方法校验）；生产未启用 dsh、未重启服务、未改生产配置。
- **claim 关系显式写入与修正（2026-11-07）**：新增 `stratum add claim-relation`（`derived_from` / `supersedes` / `contradicts`）与 `stratum revise claim`。02 日用关系写 `contradicts` / `supersedes`，03/04 写 `derived_from`；active claim 通过 `revise` 生成同层 draft 替换并自动写 `supersedes`，promote 后旧 claim 才失效。周报可据此修正日结论。版本仍为 `0.1.2`。
- **Loom 子会话兜底压缩（2026-11-04）**：主会话声明 `compaction.fallbackTokens` 后，task 子会话默认继承 session-level fallback 压缩，阈值按子会话模型窗口封顶（`min(fallbackTokens, contextWindow - min(maxOutput,4096))`）；子会话不注入水位提醒，手动压缩与 `compact_context` 仍面向主会话。水位提醒、主会话工具压缩/兜底、手动压缩与子会话兜底现在默认同时存在。boot `loom compaction` 日志新增 `subagentFallback` 字段。
- **v4 引导重构（2026-10-27）**：11 步 `welcome→account→dependencies→kernel→kernel_models→xiaomi→qq→moss→loom→clients→finish`，state v4；Xiaomi/QQ 独立前置步骤，MOSS 仅启用/地址/模型，Loom 仅端口/提供商/密钥并一次启动应用，finish 合并预检与启动校验并显示结束语。详见 [docs/dev/onboarding-v4-2026-10-27.md](docs/dev/onboarding-v4-2026-10-27.md)。
- **零配置首次启动引导（2026-10-26，历史）**：新增 10 步 onboarding（`welcome`→`account`→`dependencies`→`kernel`→`kernel_models`→`moss`→`loom`→`clients`→`preflight`→`finish`），支持无 `config.yaml`、无内核、无模型、无 MOSS、无 Loom 的最小启动。bootstrap 模式延迟调度器、音频 ingest、Health Cloud、Loom 探针、QQ、P2P 与配置 watcher，仅放行引导/认证/静态资源；`finish` 进程内激活服务面并进入 chat。前端缺失时后台从 release 自愈下载，日志记录来源、进度与校验结果。Loom token 自动发现且不回显，MOSS 外部 vLLM 校验可跳过，预检硬失败阻断、软失败需 `allow_degraded=true`。
  - 发行 `onboarding-v1.0.0`（manifest `2026.10.26-r4`）：frontend `axeuh-mobile-dist-1.3.0.tar.gz` sha256 `17415ef0ab240c1f6fba011cd30354dbc9a90719640f4d87a1a065a273903b9e`；kernel `axeuh-kernel-1.0.0-py312-any.tar.gz` sha256 `4e9c7b2afd1d4599fc1acbecf2d0c3fe65e2c7d5ffb562cfa3770045ecbcebeb`；Android `Kinship-Android-1.4.2-debug.apk` sha256 `3ae44b41ecc139a5cea54fbb22039f67eddfe0496ad3816d6ba9983022109ece`；Windows `Kinship-Desktop-Setup-1.0.0-x64.exe` sha256 `2fb156ec1c4dd144c2d05e4a7e657b40109bf3e04fdfb48ee3a5b9be8fd9f554`；manifest sha256 `acaa637c373fa029e54ccbd800cad008e021d3fb57d57abed7a74b7779c7b390`。
- **桌面端网络层设置与实时日志（2026-10-25）**：首次启动改为“网络层 -> PC 采集端”两步，设置页合并服务器/网络为一个有序层编辑器，支持增删改、启停、上下排序、探测/重探、手动选层、按层 `system`/`pinned`/`insecure` TLS 与证书检查信任；活动层同时驱动 SPA 与 PC 采集端。启动与行为开关改为立即保存，日志面板改为实时流（自动跟随、关闭即停止），P2P 仅显示“未接入”占位。setup/settings 视觉对齐生产 Web 的暖奶油/墨色/赭石与 8/6 px 圆角。
- **Android WebView token 复用（2026-10-25 13:49）**：新增 `WebTokenBridge`，以 `axeuh_prefs["auth_token"]` 为唯一真源，在页面完成/回前台/token 变化时向 SPA 注入 `localStorage.mobile_token` + `axeuh-token-refresh`；SPA 关闭登录层、重连 SSE/WS，并忽略 token 轮换后的过期 401；URL token 消费后立即剥离。生产前端 `assets/index-JEWFxoJ0.js` / `assets/index-MFa6qXpn.css`，备份 `dist-backup-20261025-134930`；APK 需手动安装（debug 签名）。详见 [docs/dev/android-webview-token-bridge-2026-10-25.md](docs/dev/android-webview-token-bridge-2026-10-25.md)。
- **桌面端重置所有参数（2026-10-25）**：设置页新增“重置”分区，清除服务器地址、证书信任与 CA 证书、网络端点、PC 采集端账号/令牌、采集参数与窗口设置，并回到首次启动设置；二次确认要求输入 `重置`，取消/遮罩/Esc 不触发重置，运行日志保留。
- **桌面端单窗口与 Token 自动登录**：设置视图作为子 `WebContentsView` 覆盖在主窗口上，系统设置行同窗打开桌面设置；PC 采集端作为认证代理，桌面端注入后端 Token 并支持无刷新续期，SPA 不需要重复登录。
- **桌面端采集端健康与日志**：设置页新增常驻连接/登录状态条、登录失败原因与“测试登录”、桌面端/PC 采集端日志查看器（最近 300 行），并把“返回主界面”固定到左侧导航顶部。

### 修复

- **Android App 已配置网络层仍登录 127.0.0.1（2026-11-18，commit `59a0315`）**：旧版 App 把服务器地址缓存在 `SettingsViewModel._serverUrl`，只在创建时从 `ServerConfig.BASE_URL` 初始化；而 `network_config_v1` 的选中层要等 `DataCollectorService` 里的 `TierRuntime` 异步 bootstrap 才写入 `ServerConfig`。登录门禁先于 bootstrap，于是即使网络页已配置第二个实例，登录仍请求默认 `http://localhost:8768`；服务端只能看到 `/health`，没有 `/login`。修复：新增纯函数 `preferredLoginBaseUrl()` 与 `hydrateServerBaseUrl()`，`MainActivity` 冷启动和 `SettingsViewModel` 初始化时先从网络层对齐 `ServerConfig.BASE_URL`，`performLogin` 每次现取地址而不使用缓存的 `_serverUrl`。新增 6 条单测，transport 130 条与 SettingsViewModel 20 条回归通过；debug APK 重建后真机验证：删除临时 `server_url` 仍能冷启动加载实例域名并登录。排查步骤见 [docs/ops/troubleshoot.md](docs/ops/troubleshoot.md) 症状 21 / H12；旧 APK 不可继续分发。
- **公开仓 CI 转绿（2026-11-18）**：两条独立根因。
  - 前端：`frontend/mobile/tests/unit/api/backend.test.ts` 的 `options` 回退期望仍是旧的两项清单，而实现契约已是 `opencode / loom / dsh`，导致 CI 的前端 job 长期红。只改这一条期望，实现零改动。
  - Stratum 契约：`ai-template` 4 个文件共 6 处把 `--type` 写成 `claim|card` / `claim|card|report|block`，真实解析器只接受单值，CI 的 stratum job 因此在 ubuntu 与 windows 双双失败。改为单值示例（`--type claim`）并注明 `card` / `report` / `block` 逐类查询。
  - 验证：`npm run test:unit` 129 文件 / 1409 通过 + 1 skipped，`npm run typecheck` 通过；`tools/check_stratum_commands.py` → `OK: 96 commands validated across 16 files`，`tools/check_stratum_prompts.py` → `OK`。

- **dsh profile 本地包被 pnpm 清理导致 Kinship 通道掉线（2026-11-17）**：主 dsh profile 安装 `dsh-state-notifier 0.7.0` 时，pnpm 把 `sync-profile.sh` 之前拷入、但未在 `package.json` 声明的六个 Kinship 插件包 + `kinship-harness-plugins` bundle 移入 `node_modules/.ignored/`（`Packages: +5 -7`）；profile 的 HMR 热重载后 `kinship-bridge` 无法解析，`127.0.0.1:18765` 关闭，后端 `/health.dsh` 从 00:50:55 起降级。只重启 dsh 无效（包仍未声明）。处置：备份 profile 三件套后，把七个包改成 `link:` 依赖（`dsh plugin --profile web add link:...`），并在 `cordis.patch.yml` 加注释触发 HMR 重新组合；同一个 dsh 进程内 18765 恢复监听、`/v1/health` 回到 `bound`、后端 12:30:15 起 `[DshHealth] online`。文档同步：[docs/ops/dsh-production-rollout.md](docs/ops/dsh-production-rollout.md) 新增第 9 节（机理/判据/link 安装/回滚），[harness-plugins/README.md](harness-plugins/README.md) 安装段加警告与命令，[docs/ops/troubleshoot.md](docs/ops/troubleshoot.md) 新增症状 19 与 H11。`link:` 依赖已用隔离 `DSH_HOME` 验证可经受后续 `pnpm add/remove`。
- **Loom 压缩死锁修复（2026-11-05，issue #7）**：压缩网络错误分类补齐 `IncompleteRead` / `connection error` / `upstream stream aborted`，413 归 overflow，用户 abort 优先；摘要输入改用摘要专用保守尺子（thinking 直渲染、token-aware 截断、两两分层 merge、`single` 总量超预算回退分块），`auto`/`single` 遇 overflow 自动降级 `chunked` 重试一次；`retry_pending` 增加 10 分钟冷却 + 窗口余量 fail-open（仅 failed，失败重试单次预算），worker started/retrying/failed/succeeded/noop/aborted 事件接入宿主日志。主请求触发阈值语义保持不变。
- **Stratum query 关系扩散（2026-11-05）**：`stratum query --follow` 增加一跳 card/claim/report 关系扩展；`report` 查询跟随 `report_cards` / `report_relations`。关系以 context 行返回，带 relation 与来源 ID。新增 `--sort time|relevance`：默认时间，`relevance` 让 primary 优先、因果关系优先于时间关系。本次不提升版本号，继续用 `0.1.2`。
- **因果链关系命令与旧脚本归档（2026-11-05）**：新增 `stratum add relation`（card-to-card，`triggered_by` / `precedes` / `supported_by` 等）；02 负责日链，03/04 负责 claim `derived_from`；旧 `build_relations.py` 归档到 `analysis/legacy-index-archive/`，不再从活动流程调用。
- **旧索引弃用与一次性导入（2026-11-05）**：02/03/04 默认流程移除旧 `data/index` 编目；旧索引不再写入、不再作为回退。新增 `scripts/import-legacy-index.sh` / `.ps1`，首次迁移通过 `stratum migrate-legacy` 导入一次；文档、prompt 检查和 CI 同步。
- **Stratum v0.1.1 接入收口（2026-11-05，issue #6）**：同步 v0.1.1 契约；`status --date`、`CMT-` base_commit 与 `lint` 进入 prompt；周报/双周报 3 到 7 条数量门在 ingest 前强制；CI 改为用真实 CLI parser 校验 prompt 命令；PowerShell 安装器补 `--user`、退出码检查、`-DryRun`、`-NoProxy`/`-Proxy` 与初始化确认；`stratum demo` 随包发布。
- **Loom 压缩配置静默忽略告警（2026-11-04，issue #4）**：`compaction.fallbackTokens` 与 `compaction.maxContextTokens` / `triggerRatio` / `summaryTimeoutMs` 同时声明时，legacy 键不会被 worker 路径读取；boot 新增 `loom compaction legacy keys ignored` WARN 点名被忽略的键与实际生效路径，`loom.example.yaml` 与 Loom 使用文档同步明确两条路径互斥。新增 boot 日志面回归用例。
- **长期运行边界修复（2026-11-04，issue #3）**：`state.md` 明确整文件覆盖并新增过期/超 3KB/日期分节体检；Loom 将网关 `413 payload too large` 归类为 context overflow，避免无意义重试；`/api/services` 为端口被外部进程占用的 Loom 增加 `external`/`note`，前端显示「外部运行（未受管）」而不改变接管策略。
- **Android 通知监听断连恢复（2026-11-03）**：系统保留通知读取授权但解绑 `NotificationListenerService` 时，采集器不再静默跳过；15s 宽限后按 60s 节流 `requestRebind()`，权限缺失或 2 分钟仍未恢复时弹可点击通知直达通知使用权设置，恢复后自动撤销。设置页「通知读取」在功能开启时按「权限 + 实际连接」判定，未连接显示「待处理」并可点击；通知页新增「打开通知使用权设置」入口。新增 `NotificationListenerRecovery` 纯策略与 9 条单测（commit `d03f78c`）。APK：`Kinship-notif-recovery-2026-11-03.apk`（debug）。
- **Android OTA 发布与路径修复（2026-11-04）**：`OTA_APK_DIR` 的相对默认值改为按项目根解析（此前按后端 cwd 解析，生产 OTA 恒返回 `no_apk`）；Android 升至 `versionCode 12 / versionName 0.1.1` 并发布到生产 OTA 目录。

### 变更

- **MOSS 旁路定位修正（2026-11-18）**：公开文档统一把 MOSS 深度音频理解写成**可选功能**（默认关闭，需自备 vLLM serve，用 `moss.enabled` 开启；未启用时 watcher 不启动、不产出文件），删除"转正执行中 / 七步完成 / 待两日回归 + 七天观察"等内部里程碑表述。涉及 `README.md`、`README.en.md`、`AGENTS.md`、`docs/dev/AI_SYSTEM.md`、`docs/dev/DATA_FORMAT.md`、`docs/dev/AUDIO_PIPELINE.md`、`docs/dev/PROJECT_MAP.md`、`docs/ops/OPERATIONS.md`、`docs/user/features.md`。运行机制不变：watcher 由后端编排器托管，`perception.jsonl` 不参与。

- **公开文档全量对齐运行面（2026-11-17）**：按「最新代码 + 当前正在运行的实例」复核并修正公开文档（`docs/`、根 README/AGENTS/CONTRIBUTING、各子系统 AGENTS 与 harness 文档；`ai-template/` 由另一会话处理，不在本轮范围）。关键对齐：
  - 运行时分两层写清：模板默认 `ai_backend: loom`；本机生产实例当前 `dsh`（`/health` 为 `healthy` + `dsh.status=online`，`axeuh-loom` 为 `failed`/`disabled` 仅回滚，`/health.loom.status=unknown` 属预期），不再把 dsh 写成“不在默认拓扑内”。
  - MOSS watcher 拓扑改准：watcher 由后端编排器 `moss_watcher` 子进程托管（`moss.enabled` 闸门），`axeuh-moss-watch.service` 已 `disabled`/`inactive`；`axeuh-moss.service`（vLLM `:8100`）仍独立常驻。
  - `docs/dev/API.md` 从代码重建：39 个路由模块、153 条路由声明（GET 75 / POST 73 / PUT 1 / DELETE 2 / WS 2），并给可复现核对命令；`/openapi.json`、`/docs`、`/redoc` 未注册（404）；`POST /api/screen/backend` 恒 410，切换只走 `PUT /api/system/config`。
  - 内核 pidfile 机制改准：pidfile 由后端握手成功后写入（含 token），内核自身不写；存活但非自己拉起的 pid 一律 `stale_kernel_detected`。
  - 前端拓扑改准：仓库只剩 `frontend/mobile/`，`preview/` 与 `vaudit/` 目录不在仓库（`main.py` 残留静态路由，实测 404）；导航按 `navV2.ts` 为桌面 6 项 / 移动端 4 项。
  - 部署键与引导语义：`ssl.*`、`opencode.enabled`、`api.baidu_map_ak` 属 `deployment`（HTTP 写 409 `deployment_required`），`launcher.*` 已从 schema 删除；`finish` 改为「预检 → 应用配置草稿 → 就绪审计（仅 `kernel` critical）→ 记录 completed」。
  - 公开面清理：移除公开文档里的真实主机路径；补登记 4 篇此前未入索引的文档。同日把 `harness-plugins/`、`tools/docs-check/`、`tools/check_stratum_*.py`、`SECURITY.md`、`NOTICE`、`frontend/LICENSE` 纳入导出白名单（见下一条）。
  - 验证：`python tools/docs-check/check_docs.py all` 通过（53 个 markdown）；`tools/kinship_export` 复扫后文档侧 secret/PII 命中为 0（剩余命中为外部的 `ai-template/README.md` 与两处后端代码）。

- **公开导出白名单扩容 + 公开面脱敏（2026-11-17）**：`tools/kinship_export/allowlist.toml` 新增 `harness-plugins/` 与 `tools/docs-check/` 两条 tree，以及 `SECURITY.md`、`NOTICE`、`frontend/LICENSE`、`tools/check_stratum_commands.py`、`tools/check_stratum_prompts.py` 五个精确文件；导出闸门由红转绿。
  - 结果：`export --fail-closed` → `ok: true`，**2407 个文件**（含 `.github/` 两个 CI workflow）全部通过、**0 拒绝**，内容扫描 **0 命中**（此前 6 处：`ai-template/README.md` ×2、`backend/services/orchestrator/loom_spec.py`、`backend/tests/test_loom_client.py`、`harness-plugins/README.md` ×3、`harness-plugins/scripts/link-dsh.mjs`、`harness-plugins/tests/unit/kinship-ui-client.test.ts`）。
  - 为过闸做的脱敏（均无行为改动）：`loom_spec.py` docstring 去掉裸盘符样例（改为不带盘符的等价措辞，技术含义不变）；`test_loom_client.py` 夹具里的合成 QQ 号换成扫描器安全表中的值；`link-dsh.mjs` 的 dsh 包目录由硬编码 Node 前缀改为从 `process.execPath` 推导（本机推导结果与原常量逐字符相同，`DSH_PACKAGES_DIR` 覆盖不变）；`kinship-ui-client.test.ts` 夹具的 `stateDir` 改为 `/srv/...` 形态；`harness-plugins/README.md` 的 Node 安装路径改 `<NODE_PREFIX>` 占位；`ai-template/README.md` 的 Windows 占位路径改为白名单内的公开占位（`D:\Kinship\ai`）。
  - 文档同步：公开文档恢复指向 `harness-plugins/` 内部文件的链接（README/README.en/AGENTS/CONTRIBUTING/ai-runtimes/adapter-contract/dsh-production-rollout/PROJECT_MAP）；`frontend/mobile/README.md` 与 `AGENTS.md` 指向私有归档的两条断链改为纯文本说明。
  - 验证：导出树内 `python tools/docs-check/check_docs.py all` → `ok (53 markdown files)`；对导出树全部 160 个 markdown 做相对链接审计 → 0 断链；`verify --fail-closed` → `ok`（2407 files）；后端 `pytest tests/test_loom_client.py` 71 passed、`test_loom_spec/test_orchestrator_*` 44 passed；harness-plugins `tsc --noEmit` 通过、`vitest run tests/unit/kinship-ui-client.test.ts` 18 passed。

- **plan 工具三件改进（2026-10-28）**：新增 `user_intent`（`diff`/`revise` 写入、`read` 回显，只记录不参与 coverage）；`read`/`base` 支持 `status`/`kind` 过滤（`anchor` 别名，`details.__plan` 保持完整）；新增或改写 care 的 `done_when` 必须可核验（`HH:MM` 或 `window`），否则拒绝并建议 `kind=note`。详见 `docs/dev/loom-scheduling-redesign-2026-10-28.md` §5.1。
- **Loom 工具输出纯文本化（2026-10-28）**：`plan` / `long_task` / 网络搜索 / `task_fetch` 的模型输出不再回灌 JSON，改为紧凑纯文本，结构化数据保留在 `details`；`plan read/base` 新增 `include_instruction`（默认隐藏任务正文，`true` 或 id 数组按需展开），`leftovers` 收敛为昨日 `planned/blocked/carried` 且排除当日同 id 条目。详见 `docs/dev/loom-scheduling-redesign-2026-10-28.md` §5.1。
- **QQ 消息管线（2026-10-24/25）**：qq-mcp 从 Loom 撤下，23 个 QQ 操作统一走 `qq` CLI（`ai/skills/qq-cli/`）；未读水位与水群状态落到网关 SQLite（`/v1/read-state`、`/v1/water-state`）；群聊改为元数据提醒（定向 1 秒合并、自动提醒 60 秒/群），支持 water/mute、评分与空闲回退。
- **QQ 未读媒体**：`qq history --unread --compact` 自动经网关 `/v1/media` 下载图片/文件，正文附本地绝对路径；`--json` 每条消息附 `media` 数组。
- **产品名**：可见文本 `Axeuh Health Monitor` / `LiveLog-AI` / `Axeuh Mobile` / `Axeuh助手` → `Kinship`，`Axeuh Health Desktop` → `Kinship Desktop`，`Axeuh-PCSensor` → `Kinship Sensor`；PC 采集端 exe/spec 改为 `Kinship-PCSensor.exe` / `Kinship-PCSensor.spec`。Gradle 根项目名、appId、`productName`、包名已在本轮切换为 Kinship / `com.xehuri.kinship`；autostart、存储目录等技术标识保留。
- **作者/版权**：README、CONTRIBUTING、docs 与 public-sync 可见文本中的作者名 `Axeuh` → `Xehuri`；`com.axeuh.*`、`AXEUH_*`、`axeuh_kernel`、systemd `axeuh-*`、协议标签 `<Axeuh-home-system>`、`Axeuh_bot` 与仓库目录 `axeuh-health-monitor` 保留。
- **域名**：文档与服务入口的旧域名/组织域名已替换为占位示例 `example.com`（例如 `agent.example.com` / `signal.example.com`）；真实证书路径不写入公开变更日志。
- **public-sync**：历史映射已归档；公开仓地址为 `github.com/Xehuri/kinship`，GitHub 组织/仓库改名属外部动作。
- **前端交互修复（2026-10-24）**：外部发送 SSE 以 `session.queue` 建立用户轮次边界，修复新 AI 回复并入上一条回复；报告页按健康清单/日报/周报/复盘分组并移除 442 个标签 chip；文件预览改用完整 `row.path`、目录导航保留树状态；新增 `CodeSurface` 统一文件与 Markdown 代码显示；删除会话列表、摘要跳转、PC 聊天头部动作与设置页 AI 后端/重复入口；品牌副标题改为「知己」。已部署生产：`assets/index-BJ8e9P42.js` / `assets/index-WPbciDvZ.css`，旧产物备份 `dist-backup-20261025-000109`；后端已重启。详见 `docs/archive/frontend/frontend-ui-fix-2026-10-24.md`。
- **PC 右侧上下文栏（2026-10-25）**：按 demo 恢复 Chat 三栏布局，>=1180 常驻 320px 上下文栏，768-1179 页头触发器开合右抽屉，<768 保留移动浮层；`ContextInspector` 新增 embedded 模式，overlay 行为不变。另修复 Loom `: keepalive` 注释帧被前端当 JSON 解析的每 15s 报错。
- **设置页布局重构（2026-10-25 20:06）**：7 个设置 section 收进三组卡片（账户与偏好 / 数据与连接 / 系统与关于）；>=1024 双列卡片、移动单列；外观五字段 2/1 列自适应、强调色 2×2、顶部页边距跨列；数据源在宽卡内变双列小卡；修复 `.ax-shell button` reset 覆盖设置控件 padding/border/background 的级联缺陷；MiHealth 内容与卡片对齐。生产 `assets/index-ClJhwC_O.js` / `assets/index-MFa6qXpn.css`（设置路由 `SettingsView-BnO4yrGQ.js` / `SettingsView-Bx6sYfGe.css`），备份 `dist-backup-20261025-200603`；详见 `docs/archive/frontend/frontend-settings-redesign-2026-10-25.md`。
- **对话生产修复（2026-10-25 09:30）**：上下文栏新增 used/max 数值条与进度条；子智能体列表改为唯一滚动容器；压缩会话先弹确认；Web 发送对 Loom `session.queue` 信封去重；压缩分隔线只落在真实锚点页；压缩按钮移入「用量」节头；发送图标改 ArrowUp；删除「加载更早」，滚顶自动加载。新增 `GET /api/screen/model/context-window`（失败返回 null）。生产产物 `assets/index-NbkC67S6.js` / `assets/index-BDwBlMwO.css`，备份 `dist-backup-20261025-093046`；详见 `docs/archive/frontend/frontend-ui-fix-2026-10-25.md`。
- **前端 v2 部署（2026-10-24）**：前端切为 v2-only 壳层，桌面 5 项（对话/提醒/报告/文件/设置）、移动端 3 项（对话/报告/设置）；移除健康看板与 `/dashboard`（落 404），健康数据入口迁至报告页健康摘要条、GPS/声纹与设置页「健康数据」/「数据源」；生产产物 `assets/index-B2C_L_jB.js` 与 `assets/index-CiU9xJAX.css`，旧产物备份 `frontend/mobile/dist-backup-20261024-201153`。后端新增 `GET /api/sources/health`（Bearer 鉴权，未认证 401），`/api/mobile/reports` 增加 `size_bytes` / `kind`。

### 验证

- **零配置引导验证（2026-10-26）**：backend 2161 passed / 8 skipped / 13 既有环境失败（10 个缺 async pytest 插件、2 个 `auth_middleware.verify_token` 缺失、1 个 Windows 绝对路径在 Linux 的断言）；frontend typecheck + 111 文件 / 1208 用例通过；kernel 398 passed / 17 skipped / 15 既有对拍环境失败（`pypinyin` 缺失、Windows 硬编码路径、backend 对拍源缺失、`weak_split` 不存在）；docs-check OK。release `onboarding-v1.0.0` 资产 HTTP 200，manifest/前端/内核 SHA-256 匹配，frontend 顶层为 `dist/`，kernel `--help` 通过。
- **设置页布局重构验证（2026-10-25 20:06）**：单元 91 文件 / 973 用例通过；全量 49 个 Playwright 场景通过（settings layout/cascade 7 个）；真实数据 QA 53 张 PNG、20/20 冒烟、深浅色对比度均 ≥4.5、无横向溢出/焦点异常；生产 QA 0 problems、console/page/request/HTTP 错误均为 0。
- **Android WebView token 复用验证（2026-10-25）**：前端定向 32/32、全量 90 文件/965 用例通过；Android 定向 15/15；浏览器 QA 9/9；生产新 JS 200、旧 JS 404，`<KINSHIP_SERVICE>` PID 未变。Android 全量仍有 2 个与本次无关的既有 `NotificationCollectorTest` 失败。
- **记忆 P1 收口（2026-10-24）**：断链 59→0、PII 9→0、finalize errors 63→0；剩余 18 条体积 warning 归 P2。
- **前端交互修复验证（2026-10-25）**：typecheck 通过；83 文件 / 884 单测通过；14 个 UI E2E 通过；真实报告 234 条、`data` 目录下根级 `opencode.json` 预览通过；生产 QA `consoleErrors=0`、`failedResponses=0`。
- **对话生产修复验证（2026-10-25 09:30）**：typecheck 通过；88 文件 / 945 单测通过；全量 42 个 Playwright 场景通过（本轮相关 13 个）；后端定向 81 用例通过；生产 QA 1440/1024/390 显示 10.9% / 109,471 / 1,000,000，135 个子智能体仅列表滚动，压缩确认取消零请求，滚顶自动历史请求 1 次，`consoleErrors=0`、`failedResponses=0`。
- **桌面端 1.0.0 包（2026-10-24）**：`<RELEASE_BASE_URL>/Kinship-Desktop-1.0.0-x64.zip`（未签名）；280 单测 + 12 E2E 通过。
- **Android 通知监听恢复验证（2026-11-03）**：`NotificationListenerRecoveryTest` 9 条 + 既有 null-provider 用例通过；`:app:assembleDebug` 成功（APK 54.8 MB）；全量 690 单测 4 条既有失败（`NotificationCollectorTest` 2 条旧 HTTP 直发断言、`ServerConfigTest` / `PrefsContractSnapshotTest` 各 1 条）、15 skipped；无 adb 设备，真机恢复待安装后确认。
- **Android OTA 验证（2026-11-04）**：`/api/ota/info` 返回 `active`（0.1.1，54,341,170 bytes），下载 Range 请求返回 206（Content-Range 覆盖完整文件）；APK `versionCode=12 versionName=0.1.1`。

## [0.1.0] - 2026-10-29

公开首版，版本线从 0.1.0 重新起版；历史 1.x 记录保留。

### 新增

- **公开仓结构**：仓库拆为公开 `kinship`、私有 `kinship-kernel`、私有数据 `kinship-data` 三部分；公开树由 `tools/kinship_export` 的 fail-closed allowlist 生成。
- **组件许可**：后端/Loom 为 AGPL-3.0-only，客户端为 Apache-2.0，内核为 PolyForm Noncommercial 1.0.0，CircuitJS 独立为 GPL-2.0 插件仓。
- **AI 路径**：`data.ai_root` 成为单一 AI 根，未显式配置的 AI 子路径从它派生。
- **内核模型**：全部模型改由引导 `kernel_models` 步骤下载；内核发行包不含 `models/` 或 `.ckpt`。

### 变更

- **CircuitJS**：从公开树移出，构建前由 `frontend/mobile/scripts/fetch-circuitjs.mjs` 从 `kinship-circuitjs` 抓取并校验。
- **安全**：公开导出前完成测试夹具 PII 脱敏；`tools/public-sync` 退役。

## [1.7.0] - 2026-10-23

Windows 桌面端首次发布。Electron 网页套壳、内置 PC 采集端与本机证书信任一起落地，桌面端与独立采集端共用同一后端。

### 新增

- **Windows 桌面端（Electron 45）**：主窗口加载 `${server}/mobile/`；服务器地址与证书在本机设置页配置；PC 采集端作为子进程内置并由桌面端托管；托盘菜单、单实例锁、首次启动 / 设置 / 错误页；NSIS、便携版、zip 三件套。
- **PC 采集端桌面模式**：新增 `--no-tray`、`--data-dir`、`--parent-pid` 与 `POST /shutdown`，支持无托盘运行、独立数据目录、父进程看门狗和优雅退出。
- **本机证书信任**：自签名证书按主机与叶子证书 SHA-256 显式固定；证书链写入 `<userData>/ca-bundle.pem`，供 PC 采集端以 `ssl_verify=true` 使用。

### 变更

- **PC 采集端配置页**：改用本地 Chart.js（`static/vendor/chart.umd.min.js`）并收紧 CSP，不再引用外网 CDN。
- **文档**：新增 `desktop/README.md` 与 `desktop/AGENTS.md`，并同步根 AGENTS、PROJECT_MAP、安装文档和根 README。

### 安全

- **配置读取与客户端缓存（2026-10-27）**：已有用户时 `GET /api/system/config`、`/config/schema`、`/config/status` 与 `POST /config/validate` 统一要求 user Bearer；无用户 bootstrap 仍放行，首次配置 schema→validate→submit 不受影响。配置与 QQ 状态响应加 `Cache-Control: no-store`；前端登出/401 时清空配置快照与 onboarding QQ 状态，未登录隐藏配置编辑入口。
- 远程主窗口不加载 preload，保持沙箱与上下文隔离；IPC 只允许本地控制窗口调用。
- 只信任明确固定的证书，主机名不匹配、证书过期、链解析失败均不绕过。
- 禁止分发含本地配置的旧 `pc-sensor/dist/Axeuh-PCSensor.exe`。

## [1.6.3] - 2026-10-22

Loom 生产宿主收敛与记忆、QQ 两条外设链的集中落地。10-19 起 Loom 增加交互式 PTY 与退出唤醒；10-20 记忆 A 方案把主会话常驻压到 6 件，并补齐审计/写入/检索/巩固工具；10-21 QQ 网关收敛为单 WS + SQLite + MCP IPC 的常驻服务（默认关闭），同日 Loom 自动唤醒、converge 回执简化、单次/auto 压缩与内核/音频压缩、new-api、Loom 重试预算一起硬化；10-22 压缩升级为 ops+chat 双视角单摘要，文档侧新增 docs-check 门禁并完成 P0 安全/拓扑纠错。生产助手唯一宿主为 Loom `127.0.0.1:5100`，OpenCode 5096 退役。

### 新增

- **Loom 交互式 PTY（2026-10-19）**：新增 `pty_spawn` / `pty_write` / `pty_read` / `pty_list` / `pty_kill` 五件套（node-pty），支持长驻交互进程、输出缓冲、列表与按 PID 终止；`notifyOnExit` 默认 true，进程退出（含 timeout 自动杀）生成 `<pty_exited>` 并投回发起会话——空闲经 `SessionRegistry.deliverWake` 立即起唤醒轮，忙则入 durable send 队列、当前轮收尾后起新轮；env 剥离 `LOOM_` / `AXEUH_` 前缀，spawn cwd 限 workspace，权限/deny/net 走 D7 缝。
- **记忆 A 方案（2026-10-20）**：主会话常驻 11 件 / 190,156 B 压到 6 件 / 36,522 B（−80.8%）——`AGENTS.md`、`self/必读.md`、`self/persona-lite.md`、`profile/state.md`、`profile/core-lite.md`、`topics/INDEX.md`；批次/复盘四个实际 role 文件统一注入 5 件 core（`f541c350`）；`persona-lite` / `core-lite` 由 02 每日刷新。
- **记忆工具链（2026-10-20）**：`memory_write.py`（flock + temp + fsync + `os.replace`，append-log/append-scratch/upsert/mark/check/snapshot，同 key 不同文本旧条目标 `superseded` 并保留正文）、`memory_audit.py`（只读体检六件注入、超线、tag、投影新鲜度、摘要/索引上限、孤儿/legacy）、`memory_retrieve.py`（中文 2-gram + ASCII 分词、标题切段、0.55 relevance + 0.30 recency + 0.15 importance、字节预算、path:line）、`memory_consolidate.py`（daily 清 7 天前已收割/丢弃的 scratch 行，weekly 只报告；apply 先 snapshot、幂等）。
- **摘要 v2 + 批次索引（2026-10-20，fdf8fff6）**：`fact_extractor --update-summary` 按批分配字节预算、逐级压缩每段，当日摘要 ≤24 KB 且保留全部批次；新增 `批次索引-{date}.md`（每批一行：判断/首条观察/首段行号，≤4 KB），01/02 先读索引，再按疑点回读批次原文。
- **QQ 网关 P0（2026-10-21，721609f0）**：新增 `backend/services/qq_gateway/`（transport/store/router/render/media/forward/actions/delivery/ipc/service）与 `qq_mcp_server`；NapCat 单 WS、echo/pending、重连/心跳、SQLite 去重/inbox/outbox/action ledger、合并转发展开、媒体下载、发送/文件/戳/表情/历史；MCP 改走 `127.0.0.1:8770` + Bearer token 的 loopback IPC，不再直连 NapCat；`qq_gateway.enabled` 默认 false，按 lifespan 启动。
- **QQ 空间与收藏表情（2026-10-21，b35c1c38）**：新增 `qzone.py` / `qzone_client.py` / `qzone_parse.py`（动态、评论、回复、删除评论、点赞；独立 `allow_read` / `allow_send` / `allow_delete` 与写入限速）与 `stickers.py`（收藏表情列表/发送/保存/修改/删除）；IPC 暴露 `/v1/qzone/*` 与 `/v1/stickers/*`，MCP 工具扩到 23 个。
- **Loom 自动唤醒（2026-10-21）**：主会话 `converge` 支持可选 `wake`（倒计时 / 带时区 ISO / 本地时间 / `HH:MM` / `none`），最长 30 天；到点经 `deliverWake` 投 `【自动唤醒】` durable user 消息并起轮；sidecar `ai/.loom/state/session/wake/{sid}.json` 耐重启（过期未超 24 小时立即触发，超 24 小时丢弃）；侧会话/子智能体不可用；`server.autoWakeEnabled` 缺省启用，显式 false 关闭需重启。
- **Loom 单次/auto 压缩（2026-10-21，e35c36e0）**：worker 路径旧 compactable `toolResult` 先投影为占位符，`summaryMode: auto` 在预算内恰好一次摘要、超预算按消息边界递归拆分（`summaryMaxSplitDepth` 缺省 2，叶子回退 `summaryChunkTokens` 分块），成功后写 `coveredCount` / `tailIncluded` boundary，已覆盖前缀不重复压缩；`summaryReasoningEffort: low` 只覆盖摘要调用。

### 变更

- **Loom converge 回执简化（2026-10-21）**：主会话只需 `status`，digest 自动派生、body 可省略；侧会话 digest 亦内部派生。
- **Loom 双视角压缩（2026-10-22，02714491）**：worker 默认对同一投影前缀跑 ops + chat 两趟独立摘要，按顺序流式输出并带 `perspective` 标签，拼成一条 `summaryText`（`## OPS STATE` + `## CHAT STATE`）同轮注入；只有一个 `coveredCount` 与 boundary，重放不变，持久化/API/UI 仍只见一个摘要。chat 六段用对话主语言输出；`summaryPerspectives` 缺席即 `["ops","chat"]`，`["ops"]` 立即回退旧单 ops 摘要（字节同形）；legacy 路径仍单份 9 段摘要。
- **资源硬化（2026-10-21，ed3decc5 / a99d610）**：内核新增 `kernel.cpu_affinity` / `kernel.nice`，spawn 后按 PID 施加 `sched_setaffinity` / `setpriority`（生产 `[2,3,4]` / 10）；`audio_compressor` 新增 `ffmpeg_threads` / `nice`（生产 2 / 10，enabled=false 未变）；new-api CPU 监控阈值置 0，避免高负载时保护性 503；Loom 重试预算改为 `errorRetries=6` / `errorRetryBackoffMs=2000`，失败回合 replay 3 次 / 30000 ms，`reasoningContentReplay=true`。
- **规律层 L1 机载（2026-10-20）**：新建 `profile/规律.md`（≤100 行，只放当前在用结论）与 `profile/规律-摘要.md`（1,289 B，宿舍置顶）；data-checker/reviewer 的 memory 列表追加摘要，批次每天先读并写核对行，复盘负责增删与例外单列。
- **Loom 运维编制件（2026-10-20，预收口）**：O1-O6 运维手册（RACI / 值班 SLA / 发布分级 / 预算 / 对外承诺 / 退出降级）、`loom_metrics.sh` 指标告警、`loom_backup.sh` 状态备份演练、构建期 `VERSION` 回退与 `resolveLoomVersion`、`/health` 暴露 Loom 健康与版本；发布口径固定为"不回退 4097"；W5 观察未完成、W6 未签核。
- **记忆检索定位收敛（2026-10-20）**：50 题基线（40 可答 + 10 不可答）文件级 hit@1 17.5% / hit@12 35.0%、MRR 0.235、无答案题 10/10 均有返回（无 abstention）；`memory_retrieve` 仅作辅助定位，自然语言/偏好/关系/日期以 `grep` + `read` 为主；v0.2 明确不做。

### 修复

- **Loom 压缩边界与重放（2026-10-21）**：截断的摘要流按瞬时错误重试；重放保留未覆盖尾段；`compact_context` 从实时 boundary floor 起算；手动压缩前先 hydrate 会话，避免空上下文压缩。
- **fact_extractor 健康视图 fail-fast（2026-10-22，29d5ba07）**：分片真源存在但 store 不可用（裸 `python3` 缺 pydantic）时不再回落空 samples，改为 `sys.exit` 提示使用 `<VENV_HEALTH>/bin/python`，杜绝事实文件静默零心率（10-22 批次 06 实证 697 行）。
- **会话状态轮询兜底（2026-10-22，7a48a743）**：新增 `watch_session_state.py`，CLI `--wait-for-next` 连不上时改轮询会话状态，避免监督链因单次连接失败断线。

### 移除

- **OpenCode 5096 退役（2026-10-20，3d32b59b）**：launcher 不再启动 5096、OpenCode hub 跳过；生产助手唯一宿主为 Loom `127.0.0.1:5100`，OpenCode `4097` 只跑自有会话、不接管助手、不作回退；AGENTS/README 与运维文档同步新拓扑。

### 验证

- 记忆 A：`ai/analysis` 全量 49 tests passed；`memory_audit check` 0 errors / 17 warnings；18:00 批次实测注入 5 件 core（36,451 chars），摘要 20,504 B、索引 3,152 B，批次文件 34,995 B。
- QQ 网关：P0 26 条测试；QZone/表情包/MCP 契约新增 120 条全绿；生产 shadow 态 `ss -tnp | grep :3001` 仅 gateway + relay 两条。
- 资源硬化：后端定向 43 tests passed；生产内核 PID `taskset=2-4` / `ni=10` / health 200；Loom 侧 typecheck + build 绿、197 files / 2,284 tests passed，真实 wire 含 `reasoning_content` 与 `reasoning_effort`。
- MOSS fp8 显存实测（2026-10-21，3e5bc856）：r6_moss_fp8 语义上下文 88 行 VRAM 采样与汇总，卡2 3060Ti fp8 常驻数据留档。

### 文档

- **docs-check 门禁（2026-10-22，127fab67）**：`tools/docs-check/check_docs.py` 仅标准库，`p0` 检查链接、明文凭据、`.bak`、public-sync manifest、内核 kinds 35；`all` 另含旧拓扑、端口表、配置覆盖、docs 索引；不进入公开镜像。
- **P0 安全/拓扑纠错（2026-10-22）**：中文 README 生产拓扑改为 Loom 5100（4f816a03）；根 AGENTS 修正环境路径与端口（5597846f）；backend AGENTS 删除明文账号密码，kernel-design/health 架构文档移除真实 userId 与旧 Windows 凭据路径（5c1f9feb）；kernel kinds 终值统一 35 并同步后端计数（489ae09f）；修复断链与配置 docstring 指针（bd2d2853）；AI_SYSTEM 与部署指南加历史快照 banner（978b6867）。

## [1.6.2] - 2026-10-19

手机历史消息孤儿 toolResult 错挂修复：13:04 的旧 read 工具卡出现在 13:12 最终纯文本回复下方，刷新后仍复现。分页把 toolCallId 位于页外的 toolResult 变成孤儿，转换层将孤儿 toolResult 挂到了最后一条 assistant。

### 修复
- 根因：`GET /api/screen/session/{id}/messages?backend=loom` 默认 `limit=50`，分页只取到 toolResult 而取不到其 toolCallId 对应的 toolCall；转换层原逻辑把孤儿 toolResult 归并到最后一条 assistant
- 修复（6ab18aad）：孤儿 toolResult 不再挂靠，按原始时间线位置保留为独立壳；正常配对的 toolResult/toolCall 归并行为不变

### 验证
- health 后端重启后经真实手机 API 复核：返回 28 条消息，最终 assistant 的 tool parts=0，独立 toolResult 壳 1 个，13:04 旧卡不再出现在 13:12 回复下

## [1.6.1] - 2026-10-12

离线补传错位日桶根因修复：`append_perception` 按写入墙钟分桶，手机侧持续补传使旧日语音分析行流入当天桶（10-12 桶实锤混入 839 条 10-11 事件；同机制漂移自 08-23 起每晚发生，全库共 1901 条），污染 AI 分析层全部按"目录日期=事件日期"读取的路径（事实提取/当日摘要/声纹审计/预览时间线/覆盖自检）。

### 修复
- `append_perception` 增显式 `date_str: Optional[str]=None`（口径同 `save_audio`"绝不使用服务器当前时间"）：None=今天桶（实时链零改动），事件日期=指定桶；非法值 ValueError 直达调用方（fail-loud 置于返 False 的宽 try 之外）。语音分析链传 `_base_dt`（start_epoch_ms 事件时刻，随 requeue 全程透传）；PC 迟到批按原始 `event.t_iso` 单规则解析（`_event_date`，解析失败告警回今天，无推断阶梯）
- 一次性归位工具 `scripts/rebucket_perception_misplaced.py`：仅移动 audio 指针日期≠桶目录的 voice 行；默认 dry-run、cp-a 备份、Σ行数守恒断言、幂等；重复守卫（目标日将保留行/计划内同 basename → 跳过原位保留，防历史重复分析行双重计数）。22:03-22:09 停机窗口内执行：归位 1901 行、守恒 632,544 行不变、43 文件备份 `ai/data/rebucket-backup-20261012-2208/`、守卫跳过 1（08-23 历史重复行，永久原位）
- `scripts/audit_orphan_audio.py` 只读孤儿审计（停机时点执行）：113 个落盘音频无行引用（10-09 内核故障日 39、停机/重试丢弃等 74）；音频原件均在，回填与否待用户拍板（`backfill_audio.py` 系退役本地链，不顺手执行）
- 起服复核：新内核 respawn（port 33959），首条实时语音正确落桶；全库错位仅剩守卫跳过 1 条；dry-run 复跑幂等零待移。门禁审查（ultrabrain）三条 BLOCKER 全数入序：apply 竞态→停机窗内执行 / 停机静默丢→孤儿审计报数 / 摘要重生成回吸污染→今晚禁 `--update-summary`，23:40 后重跑 10-11/10-12 全天事实
- 测试：新增 17 用例（store 分桶三态 / pipeline date_str 捕获 / pc 端点三事件 / 归位工具 12），全量 backend/tests 11F/752P，失败集=基线 11 条逐名，零新增

### 已知残留（登记不处置）
- 6 月起旧路径 schema 的 voice 行（`voice_unresolved`）指针不可解析，原位保留只报告
- 10-11/10-12 手写批次与摘要基于污染桶生成，日期归属不可信——裁决区勘误条待用户批准；10-11 复盘择日重做

## [1.6.0] - 2026-10-12

MOSS-N2 深度音频理解·影子管线上线（旁路提质，生产主链零改动）。依据 2026-10-11/12 研究战役定案（15 轮实验 + 46 段人耳基线，总纲 `docs/archive/research/research-audio-understanding-2026-10-12.md`），方案 `docs/moss-production-integration-plan.md`（Momus 评审一次通过，= axeuh-moss/axeuh-moss-watch 两 systemd 单元的批准件，用户 2026-10-12 批准）。

### 新增
- **MOSS 影子管线 `tools/moss-shadow/`**：`axeuh-moss.service`（vLLM serve MOSS-Audio-4B-Instruct fp16，驻 GPU 卡1——内核 10-07 已退 CPU 专为此预留，`:8100` 仅 loopback，xgrammar guided）+ `axeuh-moss-watch.service`（CPU watcher 订阅 `daily/{date}/audio/` 新落盘 chunk → 能量短路（均值<-50dBFS ∧ 语音占比<10% 直落 `_sc` 静音行不进模型，-50~-45 灰区仍进）→ N2 请求（证据块+HINT_MOSS+schema v1 逐字配方、max_tokens 896、temp 0）→ 旁路 `ai/data/daily/{date}/audio_deepdive.jsonl`（append-only，主键=audio 相对路径，游标自愈去重，backlog 单趟 30 丢最旧）。**perception.jsonl 一字不改**；watcher 挂掉生产零感知
- **合并层 `merge.py`**：R10 定案纯规则（LCS 包含度 τ=0.65 零过度合并工作点，两跑字节确定）+ R12 三件套（①ambient 叙事回放提取器常开、③N0 声学专问二段推理+佐证闸门、②v2b 禁上），冲突直写不裁决 → `audio_deepdive_merged.jsonl`
- **AI 层消费（P3 编辑集，ai/ 属 AI 自身配置经批准修改）**：`fact_extractor.py` 新增 `load_deepdive` + 语音时间线行 `└ MOSS:` 子行注入（**A/B 金标实证：无 deepdive 日期输出逐字节不变、命中日纯增量零删除**）；顺带 `load_perception` 行级容错加固（R7 崩面封死）；`规则-01-data-check.md` 新增 §1c 六条消费规则（deepdive 交叉源非裁判 / R7 不对称律 device_playback=证据·human=无信息 / uncertain 降档 / 短路行不作内容结论 / 缺数据≠无事件 / 孤证采信零容忍上报）；`01-data-check.md` 加优先读行。transcript 刻意不上事实行——逐字文本与声纹身份仍归内核
- **音频工作台 v2 `tools/audio-console/`**（研究战役配套）：133 段素材库 ×18 方案并排 + 人耳基线标注抽屉（`state/annotations.jsonl`，永久真值源）+ 类目草稿自动建议 + :8790（frpc 公网映射，token 持久化）
- **8G 部署包 `docs/moss-8g-deploy/`**：MOSS-Audio-4B fp8 消费卡（sm_89）部署指南 + selftest + schema，经 8795 公网直链分发外部测试者（回传待收）
- **门读数工具链**：`metrics.py`（P1/P3 四门口径钉死）、`backfill_report.py`（四表读数）、`overnight_orchestrate.sh`（回填循环+熔断→merge③ 分日→自动读数）、P3 七天观察 `reports/p3-observation-runbook.md`（全命令 dry-run 实测）

### 修复
- `docs/moss-8g-deploy/selftest.py` 音频传输形态：data-URL 前缀被 vLLM 0.31 当 base64 内容直解报 400（"Non-base64 digit found"）→ 改裸 base64（R5 实证形态）；README §5 同错表述一并修正；8795 分发包已热替换（sha256 更新，链接不变）

### 状态与决策门
- P1 累积 2026-10-12 13:18 起算；期中读数三门全过（错误率 0%、p90 18.2s、卡1 显存稳），满日正式报告 10-13 晨；10-13 起 P3 七天双源观察门计数（G1 覆盖≥95% / G2 批次媒体归因考古段数降≥30% / G3 孤证采信=0 / G4 无泄漏）
- **P4 转正（动后端：静音 chunk 钩子闭 S18 盲区 + `type=moss_deep` 镜像 + stitch 切换）另需用户签 `docs/moss-p4-formalization-spec.md` §九，未获执行批准**；规格含 max_chunk_s 硬切语义对账与"生产 config.yaml 无 stitch 子块"实查修正
- 语义唤醒永久搁置（F3/R3 判死）；MiMo 退纵深侦察位（自由文本形态，M2+JSON 归因掉 24pp 定案）；回滚全期有效：`systemctl stop <MOSS_SERVICE> <MOSS_WATCH_SERVICE>` + revert ai/ 文本 commits

## [1.5.3] - 2026-10-08

P1/P2/P3 架构收敛（第一性原理"一接口一实现"重构波）。计划 `.omo/plans/p1-p3-convergence.md`，取证与逐单元证据 `docs/archive/audit/2026-10-08/`。**待统一重启窗口生效**（systemctl 整 cgroup，内核 K1a/K2a 新码同批换新）。

### 移除/退役（破坏性变更，行为面均有契约测试锁定）
- **OpenCodeGateway 整层退役**（V6）：信封/mock/默认模型注入下沉 `opencode_client` 同名方法，session 域 router→client 两级；顺带 gateway 系 16 条基线 async 测试随迁移转绿
- **声纹注册库外层镜像退役**（V10）：`voiceprint_service.py` 整文件（283 行）删除，探针函数并入 kernel_client；跨进程直读内核 state-dir（W1，含向量红线绕行）根除；`/api/vaudit/voices` 改内核 registry 快照派生（幽灵质心残留自动净化）；main 启动镜像计数删（守 B5 启动纯度）
- **health 派生视图双写退役**（V9）：`export_legacy` 不再被写链调用（函数保留为迁移工具/懒引导种子读）；109 历史日分片零空洞核验；AI 侧 health 直读方迁分片 read_view（逐键对拍 109/109 一致）
- **云健康 round-trip 去除**（V8）：小米云任务子进程直写 store（canonical→线格式→canonical 降级再升级环删除）；`batch_to_sync_payload` 退役；附带修复 ScriptRunner wrapper 未注入 backend sys.path 的潜伏缺陷
- 散装调度循环清零（V13/V17）：unknown_cleanup 与 compressor 自扫收编 TaskScheduler `register_builtin` 内建回调任务（时间判定单实现、同日不双触发锁定）；perception 路由 import 副作用单例创建迁 lifespan（shutdown 补 stop_sweeper 限时 join）
- 野生跨进程文件操作根除（V15/K2a）：artifact 消费即删改 `DELETE /v1/artifacts/{id}`（幂等 200+启动清扫条款）

### 新增
- **内核契约 additive 双端点**：`GET /v1/voiceprint/registry`（全量元数据快照，`_REGISTRY_META_KEYS` 白名单保证向量永不出响应）、`DELETE /v1/artifacts/{id}`；caps 登记 35 kinds；§15 消费漂移三笔回写（emotion 停用/interrupted 归属外层 requeue/陌生人未接线登记）
- **唯一 reader/原语层**：`services/perception_reader.py`（六套 perception.jsonl 解析收编，真实数据 13 组 golden 逐字节一致）；`services/audio_codec.py`（ffmpeg 路径×4→1、mp3 裁剪×2→1、PCM→WAV×4→1 单实现）；`services/kernel_segment_session.py`（无缝流/直播流镜像降级基类，59+73 行双实现→单实现，锁语义零变化）；`ai/analysis/health_source.py`（AI 侧健康数据源适配层）
- model_config 单一真源（`MODEL_CONFIG_PATH` config 键，router 写=client 读，写后缓存真失效）；五处逃逸硬编码路径收编 config 属性（逐处新旧值相等断言，物理数据零迁移）；`/api/vaudit` 裁剪三接口→单实现（路径别名兼容，前端零改动）
- 测试网：契约/golden/表征/单测新增约 120 用例（session 32、crop 16、mirror-degrade 10、builtin-sched 8、artifact-DELETE 8、registry 14 等），全量 11F/690P（原始基线 27F/570P，全程零新增失败）

### 遗留决策（见审计 README §六）
陌生人 confirm/reject UI 接线（V20 可选）、compressor 启用与否、V13b 脚本内嵌时刻表去留、AI 规程 md 的 health 条款随迁改写、孤儿缓存文件清理

## [1.5.2] - 2026-10-08


后端接口面第一性原理裁剪（P0 死码清除）。审计取证见 `docs/archive/audit/2026-10-08/`（75 条路由/四方消费者覆盖表/内核契约三方对照），执行提交 `f87d437a..5287ad38`。**2026-10-08 10:30 已随服务重启生效**（launcher 1534312 起新码；端点面 OpenAPI 实测 81 条、死接口残留 0、notify sidecar 停写证实）。

### 移除（破坏性变更，均为四方零消费者死接口）
- **三个整文件路由删除**（U1）：`agents_remote.py`（旧远程 Agent 体系 /api/agents×5 + /ws/agent + /api/agent/download）、`tasks.py`（任务管理 API 全套 8 条，任务实际由调度器直跑不经 HTTP）、`scripts.py`（/api/scripts×4 无 UI 消费）；调度器/ScriptRunner 本体保留
- **session 域 8 条孤儿端点**（U2）：for-agent/current/bind-main-task/abort/stats/agent/{type}×2/active；gateway 类内双写 `get_active_sessions` 死定义删除；`session_history_saver.py` 死模块删除（生产触发点早已注释）
- **杂项死端点**（U3/U4）：health /source×2、/dates、/upload-db（旧安卓导入旁路）；auth /logout、/auth/check、/auth/revoke（改密吊销已自动生效）；tts /stop、/status；notification /poll；ota /check；speakers 单查 + /verify；wake_word 空函数 `invalidate_spotter` 全链
- **perception 死支**（U5）：JSON 版 /voice-session 入口（App 已迁 multipart）及不可达 text/stream_stitch 分支；通知 sidecar `notify_store.py` 双写停（get_notifications 生产零读取）；`save_profile/get_today_profile` 死函数
- **内核客户端死件**（U6）：`cancel_job/resubmit_interrupted/list_jobs`（interrupted 恢复实际由外层 requeue 承担，内核侧成死轨）；registry 四死方法（get/reset/device_ids/flush_device）；`energy_vad_segments`、`is_ready`；`services/storage/` 死包（import 不存在模块、全仓零引用）。`reset_kernel_client` 判定保留（测试单例隔离在用）
- **emotion 全链死码**（U7）：pipeline 顶层三键死读（emotion/speaker/silent，`_adapt_kernel_facts` 从不写）+ silent 死分支 + 情绪日志拼装 + `voiceprint_unk` pending/confirmed 不可达段（全仓零写方，实测 perception.jsonl 三天零出现）；ai 侧 `fact_extractor/check_voiceprint` 死键消费清理。**段内活键 `emotion`（SenseVoice）透传保留**

### 变更
- 内核契约漂移登记：`analyze.emotion` kind 消费方已停用（10-07），本版本随 U6/U7 把外层死读清零；P1 待回写契约 §15
- backend/AGENTS.md、main.py 注册表同步收敛

### 验证
- backend 142 文件 py_compile 零错误；17 个删除符号全仓残留 grep=0
- pytest 基线 30 failed/596 passed → **27 failed/570 passed，新增失败 0**（消失 4 条均为被裁死测试；余 27 条为预存 e2e/mock 环境问题）
- 生产连续性：全程未重启（8768/5096 LISTEN 正常）；死端点在下次重启后正式下线

## [1.5.1] - 2026-09-25

内核与外层彻底分离（架构终态）。计划 `kernel-outer-separation-wave`：A1-A7 内核补齐 / B1-B5 外层接线 / C1-C6 物理删除+文档，16 提交收官，回滚 tag `pre-outer-stripping`。

### 移除（破坏性变更）
- **backend/ 物理删除 17 个算法实现文件**（57b6601b）：本地 VAD/ASR/声纹/KWS/场景/切分/陌生人/cohort 等全部算法实现清零；`backend/models/` 历史 ML 权重整体出库删除
- `voiceprint_service.py` 由 1735 行瘦身为 337 行**纯注册库镜像**（仅 `sync_from_kernel`/计数/IO），`extract_embedding` / `score_all_v2` / `CohortManager` 全删
- `requirements.txt` / `pyproject.toml` 去除 ML 全家桶（torch/funasr/modelscope/pyannote/silero/sherpa/sklearn 运行时 import 实测清零，`[ml]` extra 删除）；后端启动不再预加载任何模型（冷 lifespan 0.03s，RSS 75MB）（671d31d4）
- 本地流式切分器 `audio_stream_segmenter` 删除（C5，924cea29）——逐帧静音切分**绝不回退本地**，唯一真源在内核

### 变更
- **降级语义改变**：内核不可达 = 显式降级（不唤醒 / 无缝流整块冲刷 / 评分跳过 / 作业 requeue 重试），不再有本地模型兜底（本地模型已物理删除）
- **唤醒链全量切内核**（376f976c）：四个本地算法点清零，声纹最后一条本地活路径切断；`/ws/audio-stream` 桥接内核 `/v1/stream`，KWS 检测上移内核（d3211990）
- **分析链彻底切内核**（e19bbf58）：residual 三件（aed/emotion/breath）切内核 kind、滑窗评分单请求、降级全家桶改 requeue、陌生人切 track 模式、cohort 自动采集开闸（write-through 恢复生长）
- 无缝流/直播流切分委托内核 WS `mode:"segment"` 通道（`segment_channel.py`），外层保留时间轴/水位/去重/holdback（924cea29）
- cohort 真相源迁内核 state-dir，外层 `ai/data/cache/cohort_*` 归档；陌生人清理改内核 cleanup 定时调用
- **调度 v3**（c90e6cbe）：5 窗 → 10 窗，术语定死"业务"，两级业务机制落地（批次白名单内自适应侧重）
- **审计五件套上线**（62b76437→d4c7f8f0）：审计采集器 v1（9 域机械检查 + 判据溯源 + 生效日 SKIP）、05 深度复盘规范、02:00 定时调度、CTX 域升级为树内逐会话画像、05 异常深入探索授权
- 通知文风两轮定稿（用户 09-24 拍板）：第一人称"有人味" + 强制分段落；业务调整：新闻推送砍财经、删账单小结
- 文档同步（C6，ee27ca72）：全仓 11 文件（根 AGENTS / README×2 / backend 及 services/routers AGENTS / docs/DATA_FORMAT 等）统一"外层零算法、一切音频计算走闭源内核"新口径

### 验证
- 测试基线：kernel 379+3sk / backend 623+8sk+2F（2F 为预存 e2e 缺 token，与本波无关）；启动链纯净性断言测试锁死"外层禁 import ML"（671d31d4）
- 2026-09-25 10:41 生产核查：重启后 job 零失败、cohort 恢复生长首样本出现、voiceprint 五键配置落地（3abe1530）
- 遗留观察项 ⓐ-ⓖ 低危自然观察（vaudit current 面板仍直读冻结旧 unknown 库待切内核等），账目见 `.sisyphus/plans/kernel-outer-separation-wave.md`

## [1.5.0] - 2026-09-23

### 新增
- **上传音质双档（WAV/FLAC）**（音质改造 T1-T7，`9150647b`→`a471e696`）：App 设置页「环境音频 → 上传格式」两档 ChoicePicker（FLAC 无损约省 46% 流量：2.76→1.50 GB/天），**每段采集现读、改完下一段生效、无需重启**。App 侧 `FlacFinalizer`：MediaCodec `audio/flac` 首选 + java-flac-encoder 0.3.8 兜底（Maven Central，LGPL-2.1），编码失败自动降级 WAV **绝不丢数据**
- **后端 magic 嗅探**（ab8e80a3/451abdd1）：multipart 按 `RIFF`+`WAVE` / `fLaC` 魔数判格式（不信任 Content-Type），解码统一 PCM 进无缝流（水位/去重/切分全格式无关），chunk 按上传格式封装落盘 `daily/{date}/audio/`；`perception.jsonl` 单 `audio` 指针指实际落盘文件
- **`audio.store.upload_ext` 配置键**（9c162c2d）：嗅探未知时回退默认扩展名（默认 `wav`），非法值归一
- **流量提醒**（d386f54d）：选 FLAC 显示省流估算，WAV 档显示日流量水位提醒

### 变更
- `_ensure_wav` 就地覆盖改为 `{stem}.analysis.wav` **旁路瞬态转码**（4dbf8247/16fd08d2）：原文件字节不变，`analyze_audio_file` 的 `finally` 当场清理，数据目录只留 `.wav`/`.flac` 原件——消除 B 类最高危（就地覆盖毁原件）
- `audio_compressor` 归档清单收双后缀（`.wav`+`.flac`），rmtree 前 `_safe_purge_audio_dir` 断言防丢，归档清单排除 `.analysis.wav`（22d136ff）
- 消费方全量双后缀兼容（e3088f40）：vaudit 四端点 MIME、preview 时间线、check_coverage 统计、mimo 分析器

## [1.4.9] - 2026-09-23

### 新增
- **axeuh_kernel 闭源音频内核（独立进程）——重构轨道 K**（总纲 `7ff68886`）：
  - K0（5eddc955）：内核骨架——FastAPI+uvicorn 独立进程 bind `127.0.0.1` 动态端口（`--port 0` spawn，pidfile `backend/data/kernel_state/kernel.pid`），Bearer+Origin 认证、封闭错误码、能力自描述，零 ML 依赖
  - K1（59564ca2）：声纹切片进内核——评分/池选纯数学 + `/v1/voiceprint` 六端点，黄金分逐位回归锁定与外层旧实现一致
  - K2（ddc557c7）：外层接通内核——speakers/cohort/preview 评分经 `kernel_client.py` 接线，语音助手 WS 删除
  - K3（6d718121→07308042）：作业通道 `kernel_job_client.py`——提交/查询长轮询+幂等键、原子持久化状态机、产物上传通道替代 base64、作业列表与取消、重启后中断作业重投
  - K4a-d（43bba41b/463340f3/24a616ff/307a43e1）：vad/asr/scene/diarize/voiceprint 五类作业接入、`/v1/stream` WS 实时流帧协议 + KWS 逐帧唤醒（`wakeup.hit` 桥回外层状态机）、声纹注册库双写收口修复分裂脑（方案 A）、唤醒词表编码走内核 `kws_encode`
  - K5（4cb636f3/7aac3614/34f60995）：契约文档 `docs/kernel-contract.md` 按事实定稿、`kernel/AGENTS.md` 新建、PyArmor 源码保护构建 + `EULA.md` 分发；ERes2NetV2 声纹权重随包落地修复 503（cee91b5d）
- **健康数据多源架构——重构轨道 H**（与 K 并行，总纲同 `7ff68886`）：
  - H1/H2（d0e8e3c3/5671ed1d）：`HealthStore` 分片原子写 + RLock + 派生视图单一写者（暗接入零行为变更 → 写路径切换，legacy 惰性种子防覆盖）
  - H3（eefdb90c）：修复两 bug——dashboard 步数改求和口径、upload-db 改走 HealthStore 单一写者
  - H4（31c65d94 等）：`health.primary_user` 配置键 + 109 天历史分片迁移（备份+演练后正式应用）
  - H5（d5ed5ff1）：小米云源架构——sources 抽象 + 云拉取适配（`mi_fitness_fetch.py` 收录）+ 源选择 exclusive/merge + 拉取任务（默认关）
  - H6（9cc4692c）：多用户隔离生效——去 default 降级、主用户派生视图接线、设备注册表自动建档
- **OpenCode loopback 认证**（4a809176）：HTTP Basic fail-open 接入，防本机进程劫持会话
- **voice 管线不变量自检**（bd398ef1）：音频段 vs voice 事件机械对账，崩溃/缺口第一时间暴露

### 变更
- `session_compactor` 收编走 gateway（d123f372），消除直连 OpenCode 旁路
- `_collect_voice` 恢复 vp `ws/max/pct` 与 env 三形态兼容（fac2e915）；perception voice 的 `text` 由只取首段改为拼接全部 segs（0e2c004b）
- 文档同步（028ed2cf→e1e3bb5f）：根/backend/services/routers AGENTS 补内核接线与 health 多源说明，设计总纲 K0-K5+H1-H6 进度全量收口

## [1.4.8] - 2026-09-21

### 新增
- **学习教练出题机制**（b4f5d8cc，09-16）：每日 08:00 `question` 模式挂载；09-22 由"一天一道"改为"一天 1~3 道、同考点成组"（e6682825）
- **错题本机制**（44cc1ca6，09-21）：科目×月份分片，挂载到学习教练
- 统一消息前缀规则（8b77733f，09-14）：`<Axeuh-home-system>` 信封只留 `current_datetime`，场景标识靠正文首行全角【场景】前缀

### 变更
- **App 设置页重建**（6f0b6a21/321b58a0，09-16）：交互换「列表行 + 二级页」，拆分声音与唤醒、合并通知开关；**设置改动即时生效**——分段时长与唤醒参数不再需要重启采集（32e8f1aa）
- **App 上传链统一**（5cc73d36/21fa41d8）：统一上传入口（采集器只入队、主循环统一发）、待发队列落盘、删除死代码；版本 1.2.0→1.3.0（935503a2）
- App 消除冷启动白屏 + 运行时 401 不再误跳设置页（9f9dc8b4）
- **规则-01 归属规则收敛为三条根规则**（d6bd993d，09-22）：删逐案补丁；事实层停止输出归属标签、sim 只报数值（95c7f44c）；数据边界收窄为"分析任务不碰源数据"、工程类可只读（f7ef9b9e）
- **AI 规范减重三波**（6f153498/fadb5e22）：清沿革话术、砍反例（21 条血案例归档）
- 身份定调（c1bd0d49，09-24）：生活助理定位 + "方方面面有人味"总纲
- `tasks_state.json` 移出版本控制（调度器运行时状态，81268574）；check_coverage 跨午夜溢出过滤 + 余额告警低位补报（2fc9e7d4）
- MiMo 换模型 mimo-v2.5 → v2.6-flash（62968716）；登记手环 `sleep_data` 跨日整段重复上报缺陷（P1，1eed1e2f）

## [1.4.7] - 2026-09-15

### 新增
- **上传音频无缝流**（fe3f32b0/317ea51c）：`audio_ingest_session` + `audio_ingest_registry` 按 `device_id` 维护一条虚拟连续流——时间连续（`B.start_ms <= A.end_ms + tolerance_ms`，默认 1000ms 覆盖 App 500ms 前滚重叠）即同一条流，**不在文件边界切分**；合并发生在音频层（累积 PCM 整段送 ASR，避免跨文件断句）；超容差/设备变化/时间倒流 → 先冲刷再开新流。配置键 `audio.stream.stitch.*`（容差/硬上限 120s/最短块 10s/静音端点 1.5s）
- **崩溃安全 checkpoint**（0e143ba2）：`PcmCheckpointWriter` 每 10 秒 flush+fsync 落 `audio_checkpoint/pending/`，收尾原子转 `upload_cache/`；启动时 `CheckpointRecovery` 恢复孤儿 `.part` 补传；未上传成功条目永不淘汰（LRU + 7 天 TTL + 500MB 上限）。可感知中断（停止/关开关/`onTaskRemoved`/`onDestroy`）当场补传已落盘条目（70c64435），进程被杀才依赖下次启动恢复
- **流式隔离**（0e143ba2）：环境音频与语音唤醒两条链路独立——`perception_store.save_audio(origin=...)` / `analyze_audio_file(origin=...)` 溯源，唤醒流音频落 `stream/{date}/audio/` 不进增量数据
- **端侧 KWS 本地命中**（f617fdd0）：App 本机唤醒命中后 `audio_start` 带 `local_hit=true` 并回填约 2 秒预滚，外层跳过服务端解码直入声纹进门验证
- 唤醒声纹验证窗口覆盖 pre-roll（cfe2e3ee）：修复"只说唤醒词不触发"
- 提示音改内置音效 `res/raw/start.mp3`/`end.mp3`（SoundPool，235c3ae4）+ 双音律动 + 「提示音/TTS 语音音量」滑块各带试听（c1e26d52）；电平峰值 -16/-18 dBFS 归一化到约 -1 dBFS（e48e93e9，响度约 6 倍）

### 变更
- **App 分段改纯固定时长**（07928af7/31a42a3c）：删除 VAD 端点切段（`RMS_THRESHOLD=8.0` 过低从不触发），App 端不含任何端点逻辑，语义连续性由后端无缝流负责
- `client_time` 毫秒精度 + 额外回传 `start_wall_ms`（75fcdf10），后端优先用它推算时间轴（08c84b5b）——修复秒级截断导致跨段裁剪多裁真实音频
- 冲刷尾块过滤纯静音残片（c8561824）：语音占比低于 `min_flush_speech_ratio`（默认 0.05）不产出 voice 条目
- FGS 类型去除 `dataSync`（6cd8b4a5）：治 Android 15 六小时配额杀常驻服务
- 唤醒后最短录音保护改为自录制态起算（默认 2.5s，65c16f88）
- public-sync 保留唤醒词「小贺同学」不清洗（857baaaf）；公开镜像随分发三类预编译产物（92c59262）

## [1.4.6] - 2026-09-14

### 新增
- **语音唤醒与语音指令采集**（`backend/services/wake_word_service.py` + `audio_config.py`）：常开 KWS 唤醒词「小贺同学」（sherpa-onnx `KeywordSpotter` 单例 + 每连接 `WakeWordState` 状态机 `detect→verify→record` + worker 线程，`feed()` 非阻塞、预滚环形缓冲、有界队列丢帧时显式 `reset_stream()`）。进门验证 = 声纹分 + AS-Norm 域切换；停止条件 = 声纹持续低分（3750ms）/ VAD 尾静音（2000ms）/ 硬上限（30min）；随后弱切分 → ASR → 前缀 → 投递主会话。`keywords_score=1.8` / `keywords_threshold=0.25`（2.5 经 17.4h 实测误报 0→2 否决）；词表 `ai/data/wake_word/keywords.txt`、模型 `ai/data/wake_word/sherpa-onnx-kws-zipformer-zh-en-3M-2025-12-20/`
- **TTS 设备路由**（`backend/services/device_channel_store.py` + `routers/tts.py`）：内存映射 `user_id -> {device_id: client_type + expires_at}`，滑动 TTL 3600s，最新发送者取得所有权；TTS 优先定向最近发消息设备，回退广播 `tts.fallback_client_types`（默认 `["web"]`），无目标连接时静默丢弃（按要求）。WS 握手新增 `device_id` + `client`（`web`/`native`，默认 `web`），HTTP 发消息读 `X-Device-Id`（+ 可选 `X-Client-Type`）
- **设备标识**：前端 `frontend/mobile/src/composables/useDeviceId.ts`（localStorage 持久化，URL `?device_id=` 优先）+ App `app/.../util/DeviceId.kt`（`SharedPreferences("axeuh_prefs")` UUID）；`component_manager` WS 注册表升级为 `user_id → device_id → client_type` 三级，新增 `send_to_device` / `broadcast_to_type`

### 变更
- **音频参数全量配置化**：新增顶层 `audio:` 节（`stream`/`vad`/`voiceprint`/`wake_word`/`assistant`）与 `tts:` 节，由 `backend/services/audio_config.py` 统一加载（`DEFAULT_AUDIO_CONFIG` + 深合并 + 进程级缓存）。VAD 阈值、声纹滑窗/cohort/注册门、音频流切分与队列等参数不再硬编码
- **声纹滑窗 1000/750 → 1500/750**：与 `audio.voiceprint.sliding` 及分析链路 two_step 对齐，含此前两处泄漏的 `1000.0` 硬编码
- **死配置清理**：`backend/config/config.py` 删除零生效的 `VOICEPRINT_VAD_THRESHOLD` / `VOICEPRINT_COHORT_MAX_SAMPLES`（`MIN_SNR` / `MIN_SPEECH_RATIO` / `MIN_DURATION` 因仍被 `_check_audio_quality` 引用而保留）
- **fallback 漂移修正**：`unknown_speaker_matcher.py` / `unknown_speaker_health.py` / `pyannote_segmenter.py` 的代码级默认值对齐 `DEFAULT_*_CONFIG`；`routers/preview.py` / `routers/speakers.py` 硬编码阈值改读配置
- **VAD 弱切分**：`vad_processor.py` 常量全部改读配置，新增配置门控（默认关闭）的弱切分后处理
- **文档同步**：根 `AGENTS.md`、`backend/AGENTS.md`、`backend/services/AGENTS.md`、`backend/routers/AGENTS.md`、`app/AGENTS.md`、`frontend/mobile/AGENTS.md` 与 CHANGELOG 同步本次变更

### 验证
- 唤醒词标定：真实音频全天复核，`threshold=2.5` 明显劣化，故采用 `0.25`
- 配置化：`audio.*` / `tts.*` 缺省回落等于历史硬编码值，唯一有意变化为滑窗 1500/750

## [1.4.5] - 2026-09-13

### 新增
- **manifest 驱动的双仓同步器 public-sync**（`tools/public-sync/`，f3c84aae）：私有仓库 `axeuh-health-monitor` -> 公开镜像 `LiveLog-AI` 的确定性同步工具。Phase A `generate` 在空 staging 从零重建目标树 + fail-closed 校验 + 确定性校验（不触碰公开仓库）；Phase B `publish` 对账进公开仓库工作区（只操作跟踪文件）+ 重建 orphan 历史 + force-push（需人工复核后单独执行）。全程字节级清洗，作者名 `Axeuh` 原样保留。

### 变更
- **AGENTS.md 精简 290→136 行**（3f2712cc）：行为准则迁入 `memory/self`，主提示词只留必要规则。
- **ai-template 同步 AGENTS.md 精简版**（3562d381）：与实例侧精简对齐，模型占位符固定为 deepseek-flash。
- **public-sync 维护者文档**（e3a5f5ba）：新增 `docs/` 下同步指南、发布复核清单、凭证轮换清单、规则调和说明等；根 README 同步 ai-template 变更。

### 验证
- 同步器确定性：两次构建树哈希一致；发布后 staging 文件集 == 公开仓库跟踪集（孤儿对账）。

## [1.4.4] - 2026-09-11

### 变更
- **02 复盘提示词重构**：
  - git 提交改为**只提交本次复盘涉及的文件**（禁 `git add ai/` 全量），提交责任人统一为子智能体（主智能体验收）
  - 新增「增量裁定」机制：执行前读 `规则-01-data-check.md` 二区中「覆盖 02」条目（补齐规则文件覆盖但无人读取的缺口）
  - 批次文件改为**全量读取**（不再"主读摘要 + 按需打开"）
  - 错误处理合并：1c 只查产出「错误清单」→ 4b **统一修正**（批次文件直接改，唯一产物写回）；代码/工具问题改为**登记 `self/任务.md` 待办**，不当场改
  - 自优化机制去重（删与 1c 重复的"复查验证"）；`health.json` 口径统一（可只读）；通用化（步骤1b 领域进度 / 归属判定表 / 案例 / 考试日期）
  - 结构整理：标题步数校正、步骤 7b 前移为 6b、自检清单对齐正文
  - 移除 `voiceprint_result` 与 `yesterday` 参数（昨日改自算 `{date-1}`）及步骤4声纹检测（声纹已稳定，调度本就不传），同步 `AGENTS.md`/规则-01/`data/README.md` 引用
- **`复盘自优化流程.md` 并入 02**：降级为「深度洞察方法指南」后整体搬入 02 文末，删除独立文件并清理全部引用
- **03/04 回顾提示词清理**：
  - 修正理解文件路径（旧 `{date}-理解.md` → 兼容 `理解-{date}.md` / `理解-{date}-批次-{HH}.md`，此前会把新批次数据判为缺失）
  - 补 git 提交章节（只提交涉及文件）；03 新增「覆盖 03」增量裁定读取
  - 03 去重（health.json 口径三处合一）、清时效注释、通用化（扩展数据源枚举 / 学习 App 与科目）
  - 04 统一**禁读 perception.jsonl**（核心原则/边界/步骤/禁止行为/对比表），核验改用理解记录摘要 + 复盘
- **07-social-card 停用**：`07-social-card.md` → `07-social-card.md.dis`（保留内容，不再调度），文档引用同步
- **文档同步**：`docs/AI_SYSTEM.md` v2.0 → v2.1（目录树/数据流/关键文件表/02 工作流/归档段/反馈回路/调度时间按 yaml 校正）；`docs/ai-template-同步指南.md`、`ai/social/AGENTS.md`、`ai/data/README.md` 引用更新

## [1.4.3] - 2026-09-11

### 变更
- **01 提示词通用化**：领域任务外置 memory——删除 01 内嵌的"学习识别/提取"（步骤 4 学习归档 + 步骤 9 学习教练），01 降至 415 行、步骤 0~8 连续；新增步骤 8「执行 memory 声明的任务」通用挂载点（扫 `self/tasks/`，按 frontmatter 触发条件执行）
- **领域任务包机制**：新增 `ai/memory/self/tasks/学习教练.md`（自包含：触发 + 识别 + 产物 + 通知）+ `_template/task-领域包.md` 模板；主智能体不再传 `study_coach_mode`；新增领域 = 丢文件，提示词与调度永不改
- **分析规则外置**：01 的"分析规则"整节迁入 `agents/规则-01-data-check.md`（重构为"基础规则 + 增量裁决"完整规则库），01 保留引用
- **身份/人格外置**：新增 `ai/memory/self/身份.md`（署名 + 语气唯一真源），01 / 任务包 / AGENTS 引用
- **规范整理**：01 机械字段枚举去重（7 处 → 单一定义）、术语统一（确信度 → 置信度）、用户举例泛化、commit 字段数修正、主/子智能体身份声明改为"一体 + 分工"
- **文档同步**：`docs/AI_SYSTEM.md` 更新至 v2.0；`ai/AGENTS.md`、`ai/data/README.md`、`SELF-INDEX.md` 同步

## [1.4.2] - 2026-09-10

### 整理
- 仓库瘦身：`.gitignore` 全面补全（运行时数据/图片/密钥/备份/日志轮转）；删除未跟踪垃圾约 1.63GB（含 funasr emotion2vec 生成的 52.3 万个 `.npy`）；`git rm --cached` 移出运行时缓存/日志与学习图片共 2278 个文件
- 修复 `output_dir` 导致 `.npy` 堆积：移除 `backend/audio_processor.py` 中的 `output_dir="./outputs"`
- 去 demo 化：脚本 Context 引擎由 `demo/context.py` 迁至 `backend/services/scripts/context.py`，`script_runner.py` 候选路径同步更新；其余 demo 原型归档到 `archive/demo/`，实验音频/审计产物归档到 `archive/harvest/`
- git 历史重写：`git filter-repo` 两遍（移除历史中 >5MB 与 >2MB 的 blob），`.git` 体积从 1.8GB 降至 250MB；分支与标签保留，`git fsck` 通过

## [1.4.1] - 2026-09-09

### 变更
- **profile 双轨制重构（记忆体系 v2 完善）**：semantic 从"9 个按领域主题文件"重组为**活/死双轨**——
  - 活档案（会演化、多文件抗膨胀）：`people/` 人物一人一档（家人/同学朋友/待确认人物）+ `事项/` 进行中事项编年史（备考/系统建设/声音感知/插件/假期见面）
  - 死档案（基本稳定）：属性四文件（偏好与禁忌[并入音乐/游戏兴趣]/行为规律/健康基线/常去地点）
  - 7 个旧文件删除（行为模式/技术资产与兴趣/身份与家庭/健康事实/学业与备考/社交关系/行程记录），内容已瘦身迁移，git 历史保留
- **core.md 树状化**：画像概览+目录索引合一（L1 全景+导航），INDEX.md 删除；内容只列进行中事项与稳定概要
- **收割协议升级**：02 归属判定表 + 复盘自优化流程写入目标改为新档案路径，新增"指针纪律"（条目=浓缩+日期+复盘指针，正文不复制）
- 音乐偏好并入偏好与禁忌；家庭备忘/项目参考移 archive；反馈偏好明确为 05 运行配置（路径不变）

### 修复
- 历史文件 224 处旧 semantic 死链清理：已删主题链接移除 203 处、保留主题前缀修正 21 处、备考/human/state 旧路径重定向 36 处（62 文件，保留行内语境文字）
- AGENTS.md/docs 引用路径全面同步（agents 01/03/04/06 + AI_SYSTEM + README 中英）
- 设计文档引用修正指向 docs/（原 ai/memory/ 路径已失效）

## [1.4.0] - 2026-09-08

### 新增
- **声纹审计可视化工具**（`harvest_audit.py` 逐簇鉴定 / `harvest_timeline.py` 2D 时空 / `harvest_3d.py` 三维空间）+ `listen_audio.py` AI 听音工具（人工审计声纹能力根因）
- **声纹四层架构落地**（`unknown_speaker_matcher.py`）：会话累积滚动质心，替代单段即时判定；双闸门去除（5 项 config.yaml 改动，零代码修改可回退）
- **声纹审计平台 vaudit**：后端 `voiceprint_audit` API + `/vaudit` 静态托管 + 前端纯静态 3 文件（HTML/CSS/JS）四页签（cohort 页含实时质量参数面板：imp_mean/imp_std/池内相似度/AS-Norm 参照）
- **记忆体系 v2**（`ai/memory/`）：四分区重构——`self/`（AI 记事本：必读快照/任务/纠错/价值校准/认知/关系/执行日志）、`profile/`（用户画像，含 semantic 主题库）、`fact/`（两层检索索引：总目录 + 月度文件）、`archive/`（旧体系全量归档）；14 类新模板 + SELF-INDEX 导航；agents prompt 路径迁移 + v2 收割协议（归属判定表/ADD-UPDATE-NOOP/无增量零写入）+ 规则-01 增量裁决区；复盘自优化流程 v2 协议化；README/docs/AI_AGENTS 同步
- **fact 历史补全**：06/07/08/09 四个月度文件共 87 行，统一格式与复盘链接，日期连续完整
- **会话压缩器提醒**：上下文压缩成功后 15 分钟自动向主会话发送"加载 self 记忆"（持久化防重启丢失 + 短轮询精确定时）
- DeepSeek 余额告警器 + fact_extractor 支持 balance 感知数据（09-01，补录）

### 变更
- 01/02/03/04 子智能体启动前**强制完整读取 self**（除执行日志/复盘自优化流程），03 双周/04 周报额外精读执行日志
- cohort 采集规则：移除 PANNs speech_prob 门 + sim 门槛 0.05→**0.25**；compaction 改为按天均匀轮询（覆盖 12 天均衡分布）
- 逐字 sim 真实时间对齐：启用 ASR 逐字时间戳（CTC 60ms）替代均匀猜测映射，修复错位 26/36 字问题
- 未知人归档音频改用 `_rs/_rdur` 从 `audio_full` 重切（替代循环外 `_r_audio`）

### 修复
- **60s 整段污染**：VAD 稳态噪声剔除 + 样本时长硬上限（55s）；清理 cohort（active 136 条 / audit 201 条标记 rejected）
- **fact 历史内容修正**：07 月/08 月子智能体产出逐日核对——修正日期错位与虚构内容（07 月初段居家自学被误写为培训、08 月中旬电路内容前移）；07 月全月按复盘重写，补回开营摸底考（07-12 英语 33 分）与结营测试（07-26 阅读满分）；07-28 主人公归属修正（36 分为用户线上小测试、"差 1 分及格"为舍友非用户）
- cohort compaction 时间排序 bug：旧逻辑正序导致最新数据（8 月）被 7 月挤出 active
- 感知链路：恢复音频分析线程启动（模块化提取 voice_summary 时误删）+ `_run` 内 datetime import UnboundLocalError
- 归档段静默 except 改带日志（定位 12:22 后零归档，疑似归档段真实异常被吞）
- unknown_speaker 配置缓存 + 日志只打一次

### 验证
- 记忆重构：旧路径残留引用清零（scripts/AGENTS/docs 全扫描）；fact 87 行格式/链接/日期连续 100%
- 逐字 sim 对齐：26/36 错位字修正到真实时间轴

## [1.3.4] - 2026-09-04

### 修复
- **体检簇间融合链式误并 bug**（`unknown_speaker_health.py` `_merge_fragments`）：
  - 原实现 `while changed` 中同一簇合并后向量集膨胀，继续向后合并导致"链式串人"（A-B 合并后膨胀的 A' 继续误并 C）
  - 修复：每轮基于「本轮开始时的快照」做两两判定，每个簇每轮最多合并一次（`merged_ids` 标记），被并入簇立即从快照移除
  - 实证：修复前 `8959` 簇白天人(09-11时谈电商)与深夜人(23-04时吃夜宵)被链式并成 20 段同一身份（两人实际 sv_ratio 仅 0.07）；修复后正确分离
- **sv_ratio_match 阈值收紧**：`ratio_threshold` 0.5→**0.55**、`min_vectors` 3→**5**（同人高一致簇在 0.55 仍有 0.94-0.995 达标率，不同人仅 0.03-0.05，可分性良好）

### 变更
- **拆分已污染混杂簇**：对 3 个疑似混杂 confirmed 簇（8959/3698/1784，子结构组间质心 sim 0.43-0.51）执行 2 聚类拆分，重算各自质心/count/support_vectors/audio_files，写 `health_人工拆分` 审计
- 拆分后立即用修复后逻辑跑每日体检，深夜相关子簇与主深夜簇（3835, 119段）正确归并 → 形成 **count=175 单一深夜说话人簇**（内部 med=0.83，时段 01-06 时，组间 0.78 无混杂）

### 验证
- 库 342 → 345（拆分 3→6）→ 体检融合后 338 身份 / 10 confirmed
- 链式误并消除：修复后体检每轮每簇最多一次合并，无二次膨胀误并

## [1.3.3] - 2026-09-01

### 新增
- **支持向量集比例判定**（`sv_ratio_match`）：质心相似度不足 0.65 时，新 embedding 与已有向量集两两余弦 ≥0.5 占比 >50% → 仍合并。解决同一人短句 embedding 漂移（0.55-0.65）导致的碎片化
- **体检簇间融合**：每日体检自动检查库内所有 unk 对，向量集比例 >50% 判同一人 → 自动合并碎片簇（质心加权、向量集合并、status 取 confirmed 优先）
  - 实测：试点 51 段体育课音频，21 个 confirmed 碎片 → 1 个 236 段大人物（"体育课老师"正确聚合）

## [1.3.2] - 2026-09-01

### 变更
- 陌生人建档改为**两步切分**：VAD 子段 + score_all_v2 滑窗（1500ms/750ms）高分区域提取
  - 用户本人区域（score>0.5）剔除，不再混入陌生人库（根治"60s 整段混合 embedding"问题）
  - 每个候选人 = 单一说话人的连续话语区，独立 embedding 建档
- **动态 confirm 阈值**：10s 滑窗统计中间档(0.3-0.7)占比 >20% 判多人环境 → confirm_min_count 5(单人)/8(多人)
- unk 条目新增 `env_stats`（speaker_count_est / env_mode / mid_ratio / sample_conf）
- support_vectors 改为**归一化后存储**（修复范数问题导致体检跨簇相似度计算错误）
- 归档策略：默认归档**子段音频**（实际说话片段）而非 60s 整段，便于审计回听
- 清理污染库：400 条旧数据（整段混合样本）备份后清空重建，归档音频与审计日志保留溯源

## [1.3.1] - 2026-08-25

### 变更
- 移除陌生人建档的场景过滤（`require_scene`）：任何场景下满足 win_max/min_tokens/min_duration 即建档，避免场景识别不准漏掉真实对话
- 同步删除 `unknown_speaker_config.py` 默认配置、`config.yaml`、`verify_unknown_speaker.py` 中的场景过滤

## [1.3.0] - 2026-08-23

### 新增
- 陌生人识别（UnknownSpeaker）生命周期维护机制：
  - pending/confirmed 两级状态：新陌生人先 pending 观察，累计 ≥5 段稳定出现才升级为 confirmed（agent 才感知）
  - 支持向量集：每条 unk 保留最近 50 个段 embedding，用于双重确认与体检
  - 每日健康体检：支持向量集重聚，自动发现串扰（内部一致性低）、子簇分裂（两种声音并一簇）、质心漂移
  - `unknown_speaker_health.py` 新模块，挂入清理线程每日执行
- 声纹注册（enroll）改造：
  - VAD 切分 + 逐段 embedding + 逐段 SNR 过滤（`min_seg_snr`，默认 1.0dB）
  - 段间一致性过滤（`min_consistency`，默认 0.55）：剔除混入的他人声音/噪音段，防注册质心污染
- 陌生人建档余弦防护：`max_reg_sim`（默认 0.45），用最像注册人的窗口 embedding 对比，防止本人声音误建档

### 变更
- 陌生人 seg 级判定移入 `perception.py` 滑窗之后（修复用整段 sim 导致本人误判的 bug）
- pending 阶段的陌生人不再对外标记 unknown（保留溯源字段），仅 confirmed 才写 entry 级 unk 摘要
- 声纹库清理：删除 16 条旧迁移声纹（旧项目 Axeuh-home-system），仅保留重新注册的高质量质心

### 修复
- 本人声音被误建档为陌生人（2026-08-23 两次：19:08:28、19:39:30）根因：判定在滑窗前用整段 sim + 短段无防误判
- 注册质量检查误拒真实用户（SNR 门槛过高，19:27 本人录音被拒）

## [1.2.0] - 2026-07-19

### 新增
- 子智能体多级嵌套支持：`parentSessionId` 单级改为 `parentChain` 栈，任意层级可继续打开子智能体列表进入孙会话
- 会话 Token 用量显示：双路径更新（SSE `info.tokens` 实时 + API 消息历史加载），显示 coins 图标 + 格式化数字
- 会话 ID 复制功能：`copySessionId()` 通过 `navigator.clipboard.writeText` + 2 秒勾选反馈
- 测试沙箱 `frontend/refactor/` AGENTS.md 文档
- 子会话栏添加子智能体按钮（之前只有返回按钮，无法在子会话中再打开子智能体）

### 变更
- 前端 SSE 流式消息架构重构：废除 `_activePlaceholder` 模式，改为集中式 Store（SSE 直接修改 `messages.value`）
- 消息角色判定增强：新增兜底逻辑（有 parts 无 content = AI，有 content 无 parts = 用户）
- `initStreaming()` 替代 `configure()` 完成初始化
- 返回按钮文本动态化："返回主会话" → "返回 {父级标题} 会话"

### 修复
- SSE 历史消息回放过早触发 `finalizeStreaming`：`message.updated` 改为 no-op，最终化由 `session.idle` 统一触发
- 用户消息被显示为 AI 消息：`getMessageRole` 添加多层兜底判定

## [1.1.0] - 2026-06-20

### 新增
- 前端 UI 迁移：从单文件 SPA 迁移为模块化 Vue 3 + Vite + TypeScript 架构
  - 30+ 组件、11 个 composables、6 个 API 模块
  - 完整的单元测试 (Vitest) 和 E2E 测试 (Playwright) 覆盖
- 声纹识别功能 (funasr ERes2NetV2)
- OTA 自更新机制
- 多用户隔离认证

### 变更
- 认证中间件重构：统一 Token 校验、移除 localhost 豁免
- 配置系统重构：config.yaml + config.local.yaml 双层覆盖（注：该双层覆盖层后续已移除，现为单层配置；历史保留）
- 移除硬编码密钥，全部纳入配置管理
- GPS 覆盖层全屏显示、预览 Canvas 连续绘制

### 修复
- 修复 OTA 路由认证绕过问题
- 修复音频采集器 UnicodeDecodeError
- 修复定时任务脚本执行路径问题

### 技术债务
- 后端 config.py 中部分遗留属性待清理
- Android App 仍需手动注册 BroadcastReceiver

## [1.0.0] - 2026-05-27

### 新增
- FastAPI 后端初始版本
  - 感知数据接收 (心率/GPS/步数/音频/屏幕/通知)
  - 健康数据同步与查询
  - TTS 语音合成 (MiMo API)
  - WebSocket 实时通信
  - 定时任务调度 (apscheduler)
- Android 数据采集 App (Jetpack Compose)
  - 传感器数据采集 (心率/GPS/步数/音频/屏幕/通知/电量)
  - WebView 嵌入前端 SPA
  - 前台 Service 持续采集
- WebView 前端 SPA (单文件架构)
  - AI 聊天 (流式输出)
  - 健康看板 (7 种图表)
  - 文件浏览、报告查看、系统设置
- AI 分析系统 (OpenCode)
  - 定时数据检查 (每2小时)
  - 每日复盘与报告生成
  - 异常检测
- Windows 远程 Agent
  - 远程截图/文件操作/命令执行
- 一键启动脚本 (start.bat / launcher.py)
