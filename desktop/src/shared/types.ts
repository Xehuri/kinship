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
  }
  uia?: PreviewUiaStatus
  ocr?: PreviewOcrStatus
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
  ocrEngine?: PreviewOcrEngineId
  /** 空串表示跟随引擎默认语言。 */
  ocrLang?: string
  /** OCR 前放大倍率，0 表示引擎默认，范围 0..3。 */
  ocrScale?: number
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
