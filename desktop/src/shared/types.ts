export type TransportMode = 'auto' | 'frp'

export interface EndpointCandidate {
  name: string
  url: string
  priority: number
}

export interface TransportConfig {
  mode: TransportMode
  endpointCandidates: EndpointCandidate[]
  currentEndpoint?: string
}

export type NetworkLayerType = 'direct' | 'frp' | 'p2p'
export type NetworkLayerTlsMode = 'system' | 'pinned' | 'insecure'

/**
 * Unified network layer. Ordered layers are probed top-down; the first healthy
 * layer supplies both the SPA origin and the PC-sensor server URL.
 *
 * P2P is reserved for a later transport iteration. The type exists so the
 * contract can grow without a schema break, but this build rejects every P2P
 * layer at save time with P2P_NOT_AVAILABLE.
 */
export interface NetworkLayer {
  id: string
  type: NetworkLayerType
  name: string
  address: string
  enabled: boolean
  tlsMode: NetworkLayerTlsMode
  fingerprint256?: string
  caPemPath?: string
}

export interface NetworkConfig {
  layers: NetworkLayer[]
  activeLayerId?: string
}

export type NetworkLayerProbeState = 'healthy' | 'unhealthy' | 'skipped' | 'untested'

export interface NetworkLayerStatus {
  id: string
  type: NetworkLayerType
  name: string
  address: string
  enabled: boolean
  tlsMode: NetworkLayerTlsMode
  state: NetworkLayerProbeState
  latencyMs?: number
  checkedAt?: string
  error?: string
  code?: string
}

export interface NetworkStateView {
  config: NetworkConfig
  statuses: NetworkLayerStatus[]
  activeLayerId?: string
  activeAddress?: string
  activeTlsMode?: NetworkLayerTlsMode
}

export interface NetworkApplyResult extends NetworkStateView {
  sensorSynced: boolean
  sensorError?: string
  error?: string
  code?: string
}

export interface WindowPreferences {
  minimizeToTray: boolean
  openAtLogin: boolean
}

export interface DesktopConfig {
  schemaVersion: 3
  /** Derived from the active network layer; never edited directly. */
  server: {
    url: string
    allowUntrustedCa: boolean
    tlsPin?: {
      host: string
      fingerprint256: string
      caPemPath?: string
    }
  }
  /** Derived from the active layer; kept for the sensor fallback contract. */
  transport: TransportConfig
  network: NetworkConfig
  window: {
    minimizeToTray: boolean
    openAtLogin: boolean
    lastHash?: string
    bounds?: {
      x?: number
      y?: number
      width: number
      height: number
    }
  }
}

export interface NetworkConfigSaveResult {
  transport: TransportConfig
  sensorSynced: boolean
  sensorError?: string
}

export interface SensorConfigView {
  enabled: boolean
  serverUrl: string
  agentId: string
  agentName: string
  username: string
  hasStoredPassword: boolean
  rememberPassword: boolean
  hasBackendToken: boolean
  idleThreshold: number
  windowEnabled: boolean
  idleEnabled: boolean
  screenEnabled: boolean
  sslVerify: boolean
  sslCaFile: string
}

export type SensorConfigPatch = Partial<
  Omit<SensorConfigView, 'hasStoredPassword' | 'hasBackendToken'>
> & {
  password?: string
  backendToken?: string
}

export type SensorState =
  | 'unconfigured'
  | 'stopped'
  | 'starting'
  | 'running'
  | 'runtime-missing'
  | 'crashed'
  | 'stopping'

export interface SensorStatus {
  state: SensorState
  enabled: boolean
  running: boolean
  loggedIn?: boolean
  instanceId?: string
  agentId?: string
  agentName?: string
  pid?: number
  queueSize?: number
  lastEventAt?: string
  lastError?: string
  authError?: string
  logPath?: string
}

export interface SensorLoginTestResult {
  success: boolean
  loggedIn: boolean
  message: string
  authError?: string
  status: SensorStatus
}

export interface PreviewSourceState {
  enabled: boolean
  available: boolean
  engine?: string
  detail?: string
}

export type PreviewSourceKey = 'screen' | 'ocr' | 'uia' | 'apps' | 'clipboard' | 'activity'

/** 采集模式：事件驱动（默认）或固定间隔（旧行为）。 */
export type PreviewCaptureMode = 'event' | 'interval'

/** 帧触发原因；引擎新增原因时桌面端按未知处理，不做类型收窄。 */
export type PreviewTrigger =
  | 'app_switch'
  | 'window_focus'
  | 'clipboard'
  | 'typing_pause'
  | 'visual_change'
  | 'idle'
  | 'manual'

/** 帧文本来源：可访问性树 / OCR / 混合 / 无。 */
export type PreviewTextSource = 'uia' | 'ocr' | 'hybrid' | 'none'

/** OCR 引擎标识；未知引擎按字符串透传，这里只列契约内取值。 */
export type PreviewOcrEngineId = 'auto' | 'winsdk' | 'tesseract' | 'rapidocr' | 'off'

/** 元素矩形：[左, 上, 右, 下]（只读，渲染层只读取不修改）。 */
export type PreviewElementRect = readonly [number, number, number, number]

/** OCR 触发策略：auto 按条件判断；always 每帧都跑（仍受引擎可用性与限流约束）。 */
export type PreviewOcrTriggerMode = 'auto' | 'always'

/** 截图上传质量：full 为采集时的全图 JPEG（1280 宽），thumb 为帧上已有的缩略图。 */
export type PreviewUploadImageQuality = 'full' | 'thumb'

/** OCR 触发条件（status.ocr.trigger）；旧引擎缺失该组。 */
export interface PreviewOcrTriggerConfig {
  readonly mode: PreviewOcrTriggerMode
  /** auto 模式下树文本字符数低于该值就跑 OCR；0 表示不按字符数判断。 */
  readonly minChars: number
  /** auto 模式下树文本非空行数低于该值就跑 OCR；0 表示不启用行数判断。 */
  readonly minLines: number
  /** 额外强制 OCR 的进程名（basename，最多 20 个）。 */
  readonly forceProcesses: readonly string[]
}

/** OCR 引擎能力项（status.ocr.engines）。 */
export interface PreviewOcrEngine {
  id: string
  label: string
  available: boolean
  detail: string
  lang: string
}

/** UI Automation 元素节点（status / 帧元素预览 / uia.test 共用）。 */
export interface PreviewUiaNode {
  role: string
  name: string
  value: string
  rect: PreviewElementRect | null
  depth: number
}

/** status.ocr：当前选中引擎、实际生效引擎与候选列表。 */
export interface PreviewOcrStatus {
  selected: string
  engine: string
  available: boolean
  detail: string
  engines: readonly PreviewOcrEngine[]
  /** OCR 触发条件；旧引擎缺失为 undefined（渲染层据此隐藏该组控件）。 */
  trigger?: PreviewOcrTriggerConfig
}

/**
 * status.upload：可选上传（默认关闭）的统计；旧引擎缺失该组。
 * 关闭上传时数字保留（引擎不清空统计），UI 仍可显示关闭前的累计值。
 */
export interface PreviewUploadStatus {
  readonly enabled: boolean
  /** 本次引擎进程启动以来投递成功的帧数。 */
  readonly enqueued: number
  /** 上报队列里待发条数（引擎 uploader 缓冲大小）。 */
  readonly pending: number
  /** 最近一次投递时间（ISO）；从未投递为空串。 */
  readonly lastEnqueueAt: string
  /** 最近一次包含预览事件的批次发送成功时间（ISO）；从未成功为空串。 */
  readonly lastUploadAt: string
  /** 最近一次投递/发送失败原因；成功发送后清空。 */
  readonly lastError: string
  /** 附带截图并投递成功的事件数；旧引擎缺字段按 0。 */
  readonly imagesEnqueued: number
  /** 最近一次带图投递时间（ISO）；从未带图投递为空串。 */
  readonly lastImageAt: string
  /** 引擎当前截图上传开关（`status.upload.images_enabled` 回显）；旧引擎缺字段时不设置。 */
  readonly uploadImagesEnabled?: boolean
  /** 引擎当前截图质量（`status.upload.image_quality` 回显）；非法值归 full，缺字段时不设置。 */
  readonly uploadImageQuality?: PreviewUploadImageQuality
}

/** status.uia.last：最近一次 UIA 探测结果。 */
export interface PreviewUiaLast {
  app: string
  title: string
  url: string
  elements: number
  chars: number
  elapsedMs: number
  error: string
  /** 引擎实际给出的最近一次原因（与 error 并存，可能为空）。 */
  detail: string
}

/** status.uia：UIA 数据源能力与最近探测。 */
export interface PreviewUiaStatus {
  selected: string
  available: boolean
  detail: string
  last?: PreviewUiaLast
}

/** 帧上的 UIA 摘要信息。 */
export interface PreviewUiaInfo {
  app: string
  title: string
  url: string
  elements: number
  chars: number
  truncated: boolean
  elapsedMs: number
  detail: string
}

/** preview.uia.test 返回的快照（人工诊断用，nodes 最多 40 条）。 */
export interface PreviewUiaSnapshot {
  app: string
  title: string
  url: string
  hwnd: number
  windowRect: PreviewElementRect | null
  elements: number
  chars: number
  truncated: boolean
  elapsedMs: number
  textHash: string
  error: string
  text: string
  nodes: readonly PreviewUiaNode[]
}

export interface PreviewStatus {
  enabled: boolean
  intervalSeconds: number
  minIntervalSeconds?: number
  captureMode?: string
  /** 保留帧数（环形缓冲容量，引擎 `max_frames`）；旧引擎缺失为 undefined。 */
  maxFrames?: number
  platform: string
  privacy: string
  sources: Record<PreviewSourceKey, PreviewSourceState>
  counters: {
    frames: number
    skippedFrames: number
    ocrTexts: number
    clipboardItems: number
    appEvents: number
    activityMinutes: number
    /** 累计成功存储的帧数（引擎 `counters.frame_total`）。 */
    frameTotal: number
    /** UIA 文本命中次数（引擎 `counters.uia_texts`）。 */
    uiaTexts: number
    /** 内容去重命中的帧数（引擎 `counters.deduped_frames`）。 */
    dedupedFrames: number
    /** 隐私进程门跳过的帧数（引擎 `counters.skipped_privacy`）。 */
    skippedPrivacy: number
  }
  uia?: PreviewUiaStatus
  ocr?: PreviewOcrStatus
  /** 可选上传状态；旧引擎缺失为 undefined（渲染层据此隐藏上传分组）。 */
  upload?: PreviewUploadStatus
  lastFrameAt?: string
}

export interface PreviewOcr {
  engine: string
  ms: number
  lang: string
  chars: number
  truncated: boolean
  text: string
  /** 识别失败原因；成功时为空串或缺失。 */
  detail?: string
}

export interface PreviewFrame {
  id: string
  ts: string
  thumb: string
  width: number
  height: number
  changeRatio: number
  process: string
  title: string
  /** 触发原因，取值见契约 §3（app_switch / window_focus / ...）；旧引擎缺失为空。 */
  trigger?: string
  /** 触发细节（如 `chrome.exe → Code.exe`）。 */
  triggerDetail?: string
  /** 文本来源：uia / ocr / hybrid / none；旧引擎缺失为空。 */
  textSource?: string
  /** 最终文本（已规范化、截断到 4000 字符）。 */
  text?: string
  /** 最终文本字符数。 */
  textChars?: number
  /** 文本内容 hash（sha1 前 16 位）。 */
  textHash?: string
  /** 采集前后焦点是否一致；false 时文本被丢弃。 */
  aligned?: boolean
  /** 该帧被后续事件挂靠（内容去重命中）的次数。 */
  dedupedHits?: number
  /** 该帧的 UIA 摘要；无 UIA 数据时为 null。 */
  uia?: PreviewUiaInfo | null
  /** 元素预览（引擎侧最多 40 条）。 */
  elementsPreview?: readonly PreviewUiaNode[]
  ocr: PreviewOcr | null
}

export interface PreviewFrames {
  frames: PreviewFrame[]
  total: number
}

/**
 * 采集历史条目（`preview.history` / `preview.frame` 事件共用）：
 * 只含轻量摘要，不含 thumb / text / ocr.text / elements_preview。新 -> 旧。
 */
export interface PreviewFrameSummary {
  readonly id: string
  readonly ts: string
  readonly trigger: string
  readonly triggerDetail: string
  readonly process: string
  readonly title: string
  readonly textSource: string
  readonly textChars: number
  /** 文本摘要（引擎截断后的头部），列表用它显示一行预览。 */
  readonly textHead: string
  readonly ocrEngine: string
  readonly ocrChars: number
  readonly ocrMs: number
  readonly elements: number
  readonly aligned: boolean
  readonly dedupedHits: number
  /** 未跑 OCR 的原因（引擎 `ocr_skip`）；OCR 跑过或旧引擎缺失时为空串。 */
  readonly ocrSkipReason: string
}

/** `preview.history`：当前保存的帧（新 -> 旧）与环形缓冲容量。 */
export interface PreviewHistory {
  readonly total: number
  readonly capacity: number
  readonly frames: readonly PreviewFrameSummary[]
}

/** `preview.frame`：单帧完整记录（字段是 PreviewFrame 的超集，正文/OCR/元素必有键）。 */
export interface PreviewFrameDetail {
  readonly id: string
  readonly ts: string
  readonly thumb: string
  readonly width: number
  readonly height: number
  readonly changeRatio: number
  readonly process: string
  readonly title: string
  readonly trigger: string
  readonly triggerDetail: string
  readonly textSource: string
  readonly text: string
  readonly textChars: number
  readonly textHash: string
  readonly aligned: boolean
  readonly dedupedHits: number
  readonly uia: PreviewUiaInfo | null
  readonly elementsPreview: readonly PreviewUiaNode[]
  readonly ocr: PreviewOcr | null
  /** 未跑 OCR 的原因（引擎 `ocr_skip`）；OCR 跑过或旧引擎缺失时为空串。 */
  readonly ocrSkipReason: string
}

/** `preview.windows` 的窗口条目（枚举成功时的顶层可见窗口）。 */
export interface PreviewWindowEntry {
  readonly hwnd: number
  readonly title: string
  readonly process: string
  readonly pid: number
}

/** `preview.windows`：非 Windows / 枚举失败时 available=false + 中文 detail。 */
export interface PreviewWindows {
  readonly available: boolean
  readonly detail: string
  readonly windows: readonly PreviewWindowEntry[]
}

/** `preview.capture`：立即采集一帧的结果；ok=false 时 id 为空串。 */
export interface PreviewCaptureResult {
  readonly ok: boolean
  readonly id: string
  readonly reason: string
}

/** `axeuh:preview:event` 的载荷：事件只带摘要。 */
export type PreviewEventPayload = PreviewFrameSummary

/** `axeuh:preview:uia-test` 入参：hwnd=0 表示当前前台窗口。 */
export interface PreviewUiaTestOptions {
  hwnd?: number
  maxElements?: number
}

export interface PreviewAppRow {
  process: string
  title: string
  seconds: number
  share: number
}

export interface PreviewAppEvent {
  ts: string
  process: string
  title: string
  seconds: number
}

export interface PreviewApps {
  available: boolean
  current: { process: string; title: string; seconds: number } | null
  events: PreviewAppEvent[]
  today: PreviewAppRow[]
  totalSeconds: number
}

export interface PreviewClipboardItem {
  id: string
  ts: string
  chars: number
  truncated: boolean
  text: string
}

export interface PreviewClipboard {
  available: boolean
  enabled: boolean
  items: PreviewClipboardItem[]
}

export interface PreviewActivityBucket {
  minute: string
  activeSeconds: number
}

export interface PreviewActivity {
  available: boolean
  idleSeconds: number
  minutes: PreviewActivityBucket[]
}

export interface PreviewConfigPatch {
  enabled?: boolean
  intervalSeconds?: number
  /** 软触发去抖窗口（1..60 秒）；硬触发不受限。 */
  minIntervalSeconds?: number
  /** 采集模式：事件驱动（event）或固定间隔（interval）。 */
  captureMode?: PreviewCaptureMode
  /** 保留帧数（环形缓冲容量，1..60）；对应引擎 `max_frames`。 */
  maxFrames?: number
  ocrEngine?: PreviewOcrEngineId
  /** 空串表示跟随引擎默认语言。 */
  ocrLang?: string
  /** OCR 前放大倍率，0 表示引擎默认，范围 0..3。 */
  ocrScale?: number
  /** OCR 触发策略：auto（按条件判断）或 always（每帧都跑）。 */
  ocrTriggerMode?: PreviewOcrTriggerMode
  /** auto 模式下触发 OCR 的最少字符数（0 表示不按字符数判断），范围 0..4000。 */
  ocrMinChars?: number
  /** auto 模式下触发 OCR 的最少非空行数（0 表示不启用），范围 0..400。 */
  ocrMinLines?: number
  /** 额外强制 OCR 的进程名（basename，最多 20 个）。 */
  ocrForceProcesses?: readonly string[]
  /** 是否把预览文本与元数据上传到服务端（默认关闭）；对应引擎 `upload_enabled`。 */
  uploadEnabled?: boolean
  /** 是否随上传一起发送截图（默认关闭，仅 `uploadEnabled=true` 时生效）；对应引擎 `upload_images_enabled`。 */
  uploadImagesEnabled?: boolean
  /** 截图质量：full（全图）或 thumb（缩略图）；对应引擎 `upload_image_quality`。 */
  uploadImageQuality?: PreviewUploadImageQuality
  /** 命中即跳过整帧的进程名列表（隐私门）。 */
  privacySkipProcesses?: string[]
  sources?: Partial<Record<PreviewSourceKey, boolean>>
}

export interface PreviewFrameImage {
  id: string
  mime: string
  base64: string
}

export interface LogFileView {
  path: string
  lines: string[]
  error?: string
}

export interface LogsReadResult {
  desktop: LogFileView
  sensor: LogFileView
}

export type LogSource = 'desktop' | 'sensor'

export interface LogStreamEvent {
  source: LogSource
  type: 'snapshot' | 'append' | 'reset'
  path: string
  lines: string[]
  error?: string
  reset?: boolean
}

export interface CertInfo {
  host: string
  port: number
  subject: string
  issuer: string
  validFrom: string
  validTo: string
  fingerprint256: string
  selfSigned: boolean
  error?: string
  /** 服务器完整证书链（PEM），仅 inspect/trust 流程返回。 */
  caPem?: string
}

export interface ServerTestResult {
  ok: boolean
  latencyMs?: number
  health?: boolean
  mobile?: boolean
  error?: string
  code?: string
  cert?: CertInfo
}

export interface Bootstrap {
  appVersion: string
  electronVersion: string
  platform: string
  firstRun: boolean
  config: DesktopConfig
  sensorConfig: SensorConfigView
  sensorStatus: SensorStatus
}

export type IpcResult<T> =
  | { ok: true; data: T }
  | { ok: false; error: string; code?: string }
