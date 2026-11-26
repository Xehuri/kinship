import { UrlValidationError, isLoopbackHost, normalizeServerUrl } from '../main/lib/url'
import type { UrlErrorCode } from '../main/lib/url'
import { MAX_NETWORK_LAYERS, NETWORK_LAYER_TYPES, NETWORK_TLS_MODES } from './network'
import type {
  EndpointCandidate,
  NetworkConfig,
  NetworkLayer,
  NetworkLayerTlsMode,
  NetworkLayerType,
  PreviewCaptureMode,
  PreviewConfigPatch,
  PreviewOcrEngineId,
  PreviewOcrTriggerMode,
  PreviewSourceKey,
  PreviewUiaTestOptions,
  PreviewUploadImageQuality,
  SensorConfigPatch,
  TransportConfig,
  TransportMode,
  WindowPreferences,
} from './types'

const HTTP_PROTOCOLS: ReadonlySet<string> = new Set(['http:', 'https:'])
const TRANSPORT_MODES: ReadonlySet<string> = new Set(['auto', 'frp'])
const LAYER_TYPES: ReadonlySet<string> = new Set(NETWORK_LAYER_TYPES)
const TLS_MODES: ReadonlySet<string> = new Set(NETWORK_TLS_MODES)
const MAX_ENDPOINT_NAME_LENGTH = 64
const MAX_NETWORK_LAYER_NAME_LENGTH = 64
const MAX_NETWORK_LAYER_ID_LENGTH = 64
const MAX_ENDPOINT_PRIORITY = 10000
const DEFAULT_ENDPOINT_PRIORITY = 50
const FINGERPRINT_PATTERN = /^[0-9a-f]{64}$/

const SERVER_URL_MESSAGES: Readonly<Record<UrlErrorCode, string>> = {
  EMPTY_URL: '请输入服务器地址',
  UNSUPPORTED_SCHEME: '仅支持 http:// 或 https:// 地址',
  URL_HAS_CREDENTIALS: '服务器地址不能包含用户名或密码',
  URL_HAS_PATH: '服务器地址只能包含协议、主机和端口，不能带路径',
  INVALID_HOST: '服务器地址格式不正确',
  URL_INVALID: '服务器地址格式不正确',
}

export type ServerUrlValidationResult =
  | { readonly ok: true; readonly url: string }
  | { readonly ok: false; readonly code: UrlErrorCode; readonly message: string }

export type SensorConfigValidationResult =
  | { readonly ok: true }
  | { readonly ok: false; readonly message: string }

export type TransportValidationResult =
  | { readonly ok: true; readonly transport: TransportConfig }
  | { readonly ok: false; readonly message: string }

export function validateServerUrlInput(input: string): ServerUrlValidationResult {
  try {
    return { ok: true, url: normalizeServerUrl(input) }
  } catch (error) {
    if (error instanceof UrlValidationError) {
      return { ok: false, code: error.code, message: SERVER_URL_MESSAGES[error.code] }
    }
    throw error
  }
}

function readTransportMode(value: unknown): TransportMode | null {
  if (value === undefined) return 'auto'
  return typeof value === 'string' && TRANSPORT_MODES.has(value)
    ? (value as TransportMode)
    : null
}

function readCandidatePriority(value: unknown, label: string): number | string {
  if (value === undefined) return DEFAULT_ENDPOINT_PRIORITY
  if (typeof value !== 'number' || !Number.isInteger(value)) {
    return `端点 ${label} 的优先级必须是整数`
  }
  if (value < 0 || value > MAX_ENDPOINT_PRIORITY) {
    return `端点 ${label} 的优先级需在 0-${String(MAX_ENDPOINT_PRIORITY)} 之间`
  }
  return value
}

function normalizeCandidate(
  value: unknown,
  index: number,
  seenNames: Set<string>,
): EndpointCandidate | string {
  if (!isRecord(value)) return `第 ${String(index + 1)} 个端点格式不正确`

  const rawName = value.name
  const name = typeof rawName === 'string' ? rawName.trim() : ''
  if (name.length === 0 || name.length > MAX_ENDPOINT_NAME_LENGTH) {
    return `第 ${String(index + 1)} 个端点的名称需为 1-${String(MAX_ENDPOINT_NAME_LENGTH)} 个字符`
  }
  if (seenNames.has(name)) return `端点名称重复：${name}`

  const rawUrl = value.url
  const urlInput = typeof rawUrl === 'string' ? rawUrl.trim() : ''
  if (urlInput.length === 0) return `端点 ${name} 的地址为空`
  const validation = validateServerUrlInput(urlInput)
  if (!validation.ok) return `端点 ${name}：${validation.message}`
  if (validation.url.startsWith('http:')) {
    const host = new URL(validation.url).hostname
    if (!isLoopbackHost(host)) return `端点 ${name} 必须使用 https（仅 localhost 允许 http）`
  }

  const priority = readCandidatePriority(value.priority, name)
  if (typeof priority === 'string') return priority

  seenNames.add(name)
  return { name, url: validation.url, priority }
}

export function validateTransportConfig(value: unknown): TransportValidationResult {
  if (!isRecord(value)) return { ok: false, message: '网络配置格式不正确' }

  const mode = readTransportMode(value.mode)
  if (mode === null) return { ok: false, message: '传输模式只能是 auto 或 frp' }

  const rawCandidates = value.endpointCandidates
  if (rawCandidates !== undefined && !Array.isArray(rawCandidates)) {
    return { ok: false, message: '端点候选必须是数组' }
  }

  const candidates: EndpointCandidate[] = []
  const seenNames = new Set<string>()
  for (const [index, item] of (rawCandidates ?? []).entries()) {
    const candidate = normalizeCandidate(item, index, seenNames)
    if (typeof candidate === 'string') return { ok: false, message: candidate }
    candidates.push(candidate)
  }

  const rawCurrent = value.currentEndpoint
  if (rawCurrent !== undefined && rawCurrent !== null && typeof rawCurrent !== 'string') {
    return { ok: false, message: '当前端点格式不正确' }
  }
  const currentName = typeof rawCurrent === 'string' ? rawCurrent.trim() : ''
  if (currentName.length > 0 && seenNames.has(currentName)) {
    return {
      ok: true,
      transport: { mode, endpointCandidates: candidates, currentEndpoint: currentName },
    }
  }
  return { ok: true, transport: { mode, endpointCandidates: candidates } }
}

export function resolveTransportServerUrl(
  transport: TransportConfig,
  fallbackUrl: string,
): string {
  const selected = transport.currentEndpoint
  if (selected !== undefined) {
    const candidate = transport.endpointCandidates.find((entry) => entry.name === selected)
    if (candidate !== undefined) return candidate.url
  }
  return fallbackUrl.trim()
}

export type NetworkValidationCode =
  | 'P2P_NOT_AVAILABLE'
  | 'INVALID_NETWORK'
  | 'INVALID_LAYER'

export type NetworkValidationResult =
  | { readonly ok: true; readonly network: NetworkConfig }
  | { readonly ok: false; readonly code: NetworkValidationCode; readonly message: string }

export interface NetworkValidationOptions {
  readonly allowP2P?: boolean
}

function normalizeSharedFingerprint(value: unknown): string {
  if (typeof value !== 'string') return ''
  const normalized = value.replace(/[\s:]/g, '').toLowerCase()
  return FINGERPRINT_PATTERN.test(normalized) ? normalized : ''
}

function readLayerType(value: unknown): NetworkLayerType | null {
  return typeof value === 'string' && LAYER_TYPES.has(value)
    ? (value as NetworkLayerType)
    : null
}

function readTlsMode(value: unknown): NetworkLayerTlsMode | null {
  if (value === undefined) return 'system'
  return typeof value === 'string' && TLS_MODES.has(value)
    ? (value as NetworkLayerTlsMode)
    : null
}

function invalidLayer(message: string): NetworkValidationResult {
  return { ok: false, code: 'INVALID_LAYER', message }
}

function normalizeNetworkLayer(
  value: unknown,
  index: number,
  options: NetworkValidationOptions,
): NetworkLayer | NetworkValidationResult {
  if (!isRecord(value)) return invalidLayer(`第 ${String(index + 1)} 个网络层格式不正确`)

  const rawId = typeof value['id'] === 'string' ? value['id'].trim() : ''
  if (rawId.length === 0 || rawId.length > MAX_NETWORK_LAYER_ID_LENGTH) {
    return invalidLayer(`第 ${String(index + 1)} 个网络层的 ID 需为 1-64 个字符`)
  }

  const type = readLayerType(value['type'])
  if (type === null) return invalidLayer(`网络层 ${rawId} 的类型必须是 direct、frp 或 p2p`)
  if (type === 'p2p' && options.allowP2P !== true) {
    return {
      ok: false,
      code: 'P2P_NOT_AVAILABLE',
      message: 'P2P 传输尚未接入，后续统一做',
    }
  }

  const rawName = typeof value['name'] === 'string' ? value['name'].trim() : ''
  if (rawName.length === 0 || rawName.length > MAX_NETWORK_LAYER_NAME_LENGTH) {
    return invalidLayer(`网络层 ${rawId} 的名称需为 1-64 个字符`)
  }

  const rawAddress = typeof value['address'] === 'string' ? value['address'].trim() : ''
  if (rawAddress.length === 0) return invalidLayer(`网络层 ${rawName} 的地址为空`)
  const addressValidation = validateServerUrlInput(rawAddress)
  if (!addressValidation.ok) {
    return invalidLayer(`网络层 ${rawName}：${addressValidation.message}`)
  }
  if (addressValidation.url.startsWith('http:')) {
    const host = new URL(addressValidation.url).hostname
    if (!isLoopbackHost(host)) {
      return invalidLayer(`网络层 ${rawName} 必须使用 https（仅 localhost 允许 http）`)
    }
  }

  const rawEnabled = value['enabled']
  if (rawEnabled !== undefined && typeof rawEnabled !== 'boolean') {
    return invalidLayer(`网络层 ${rawName} 的启用状态必须是布尔值`)
  }
  const enabled = type === 'p2p' ? false : (rawEnabled ?? true)

  const tlsMode = readTlsMode(value['tlsMode'])
  if (tlsMode === null) {
    return invalidLayer(`网络层 ${rawName} 的 TLS 模式必须是 system、pinned 或 insecure`)
  }

  const layer: NetworkLayer = {
    id: rawId,
    type,
    name: rawName,
    address: addressValidation.url,
    enabled,
    tlsMode,
  }

  if (tlsMode === 'pinned') {
    const fingerprint = normalizeSharedFingerprint(value['fingerprint256'])
    if (fingerprint.length === 0) {
      return invalidLayer(`网络层 ${rawName} 使用固定证书时必须提供 SHA-256 指纹`)
    }
    layer.fingerprint256 = fingerprint
    if (typeof value['caPemPath'] === 'string' && value['caPemPath'].trim().length > 0) {
      layer.caPemPath = value['caPemPath'].trim()
    }
  }

  return layer
}

export function validateNetworkConfig(
  value: unknown,
  options: NetworkValidationOptions = {},
): NetworkValidationResult {
  if (!isRecord(value)) {
    return { ok: false, code: 'INVALID_NETWORK', message: '网络配置格式不正确' }
  }

  const rawLayers = value['layers']
  if (!Array.isArray(rawLayers)) {
    return { ok: false, code: 'INVALID_NETWORK', message: '网络层列表必须是数组' }
  }
  if (rawLayers.length > MAX_NETWORK_LAYERS) {
    return {
      ok: false,
      code: 'INVALID_NETWORK',
      message: `网络层最多 ${String(MAX_NETWORK_LAYERS)} 个`,
    }
  }

  const layers: NetworkLayer[] = []
  const seenIds = new Set<string>()
  const seenNames = new Set<string>()
  for (const [index, item] of rawLayers.entries()) {
    const layer = normalizeNetworkLayer(item, index, options)
    if (!('ok' in layer)) {
      if (seenIds.has(layer.id)) {
        return invalidLayer(`网络层 ID 重复：${layer.id}`)
      }
      if (seenNames.has(layer.name)) {
        return invalidLayer(`网络层名称重复：${layer.name}`)
      }
      seenIds.add(layer.id)
      seenNames.add(layer.name)
      layers.push(layer)
      continue
    }
    return layer
  }

  const rawActive = value['activeLayerId']
  if (rawActive !== undefined && rawActive !== null && typeof rawActive !== 'string') {
    return { ok: false, code: 'INVALID_NETWORK', message: '当前网络层格式不正确' }
  }

  const network: NetworkConfig = { layers }
  const activeId = typeof rawActive === 'string' ? rawActive.trim() : ''
  const activeLayer = layers.find(
    (layer) => layer.id === activeId && layer.enabled && layer.type !== 'p2p',
  )
  if (activeLayer !== undefined) network.activeLayerId = activeLayer.id
  return { ok: true, network }
}

export type WindowPreferencesValidationResult =
  | { readonly ok: true; readonly preferences: WindowPreferences }
  | { readonly ok: false; readonly message: string }

export function validateWindowPreferences(value: unknown): WindowPreferencesValidationResult {
  if (!isRecord(value)) return { ok: false, message: '窗口设置格式不正确' }
  if (typeof value['minimizeToTray'] !== 'boolean') {
    return { ok: false, message: 'minimizeToTray 必须是布尔值' }
  }
  if (typeof value['openAtLogin'] !== 'boolean') {
    return { ok: false, message: 'openAtLogin 必须是布尔值' }
  }
  return {
    ok: true,
    preferences: {
      minimizeToTray: value['minimizeToTray'],
      openAtLogin: value['openAtLogin'],
    },
  }
}

export function validateSensorConfigPatch(
  patch: SensorConfigPatch,
): SensorConfigValidationResult {
  if (patch.idleThreshold !== undefined) {
    const threshold = patch.idleThreshold
    if (!Number.isInteger(threshold) || threshold < 30 || threshold > 3600) {
      return { ok: false, message: '无人判定阈值需在 30-3600 秒之间' }
    }
  }

  if (patch.agentId !== undefined) {
    const length = patch.agentId.trim().length
    if (length < 1 || length > 64) {
      return { ok: false, message: '设备 ID 需为 1-64 个字符' }
    }
  }

  if (patch.agentName !== undefined && patch.agentName.trim().length > 64) {
    return { ok: false, message: '设备名称不能超过 64 个字符' }
  }

  if (patch.password !== undefined && (patch.password.length < 1 || patch.password.length > 256)) {
    return { ok: false, message: '密码需为 1-256 个字符' }
  }

  if (
    patch.backendToken !== undefined &&
    (patch.backendToken.length < 1 || patch.backendToken.length > 512)
  ) {
    return { ok: false, message: '后端令牌需为 1-512 个字符' }
  }

  return { ok: true }
}

export function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

export function isHttpUrl(value: unknown): value is string {
  if (typeof value !== 'string') return false
  const trimmed = value.trim()
  if (trimmed.length === 0) return false
  try {
    return HTTP_PROTOCOLS.has(new URL(trimmed).protocol)
  } catch (error) {
    if (error instanceof TypeError) return false
    throw error
  }
}

export function normalizeSensorPatch(value: unknown): SensorConfigPatch {
  if (!isRecord(value)) return {}

  const patch: SensorConfigPatch = {}
  if (typeof value.enabled === 'boolean') patch.enabled = value.enabled
  if (typeof value.rememberPassword === 'boolean') patch.rememberPassword = value.rememberPassword
  if (typeof value.windowEnabled === 'boolean') patch.windowEnabled = value.windowEnabled
  if (typeof value.idleEnabled === 'boolean') patch.idleEnabled = value.idleEnabled
  if (typeof value.screenEnabled === 'boolean') patch.screenEnabled = value.screenEnabled
  if (typeof value.sslVerify === 'boolean') patch.sslVerify = value.sslVerify

  const serverUrl = value.serverUrl
  if (isHttpUrl(serverUrl)) patch.serverUrl = serverUrl.trim()

  const agentId = value.agentId
  if (typeof agentId === 'string' && agentId.trim().length > 0) patch.agentId = agentId.trim()

  const agentName = value.agentName
  if (typeof agentName === 'string' && agentName.trim().length > 0) {
    patch.agentName = agentName.trim()
  }

  const username = value.username
  if (typeof username === 'string' && username.trim().length > 0) {
    patch.username = username.trim()
  }

  const sslCaFile = value.sslCaFile
  if (typeof sslCaFile === 'string') patch.sslCaFile = sslCaFile.trim()

  const idleThreshold = value.idleThreshold
  if (typeof idleThreshold === 'number' && Number.isFinite(idleThreshold)) {
    const rounded = Math.round(idleThreshold)
    if (rounded > 0) patch.idleThreshold = rounded
  }

  const password = value.password
  if (typeof password === 'string' && password.length > 0) patch.password = password

  const backendToken = value.backendToken
  if (typeof backendToken === 'string' && backendToken.length > 0) {
    patch.backendToken = backendToken
  }

  return patch
}

// 预览配置只接受契约字段：enabled、intervalSeconds、minIntervalSeconds、captureMode、
// maxFrames、ocrEngine、ocrLang、ocrScale、ocrTriggerMode、ocrMinChars、ocrMinLines、
// ocrForceProcesses、uploadEnabled、uploadImagesEnabled、uploadImageQuality、
// privacySkipProcesses、sources；其余键一律丢弃。
const PREVIEW_SOURCE_KEYS: readonly PreviewSourceKey[] = [
  'screen',
  'ocr',
  'uia',
  'apps',
  'clipboard',
  'activity',
]
const PREVIEW_CAPTURE_MODES: ReadonlySet<string> = new Set<PreviewCaptureMode>([
  'event',
  'interval',
])
const PREVIEW_OCR_ENGINES: ReadonlySet<string> = new Set<PreviewOcrEngineId>([
  'auto',
  'winsdk',
  'tesseract',
  'rapidocr',
  'off',
])
// OCR 触发策略（契约 §2.2：auto / always）
const PREVIEW_OCR_TRIGGER_MODES: ReadonlySet<string> = new Set<PreviewOcrTriggerMode>([
  'auto',
  'always',
])
// 截图上传质量（契约 §2.1：full / thumb）；非法值丢弃，不下发未知取值。
const PREVIEW_UPLOAD_IMAGE_QUALITIES: ReadonlySet<string> =
  new Set<PreviewUploadImageQuality>(['full', 'thumb'])
const MIN_PREVIEW_INTERVAL_SECONDS = 1
const MAX_PREVIEW_INTERVAL_SECONDS = 3600
// 软触发去抖窗口（契约 v2：1..60 秒）
const MIN_PREVIEW_MIN_INTERVAL_SECONDS = 1
const MAX_PREVIEW_MIN_INTERVAL_SECONDS = 60
// 保留帧数（环形缓冲容量，1..60；引擎侧同名配置 `max_frames`）
const MIN_PREVIEW_MAX_FRAMES = 1
const MAX_PREVIEW_MAX_FRAMES = 60
// OCR 放大倍率（契约 v2：0..3，0 表示引擎默认）
const MIN_PREVIEW_OCR_SCALE = 0
const MAX_PREVIEW_OCR_SCALE = 3
// OCR 触发条件（契约 §2.2）：字符数 0..4000、行数 0..400、强制进程最多 20 项，每项 1..80 字符
const MIN_PREVIEW_OCR_MIN_CHARS = 0
const MAX_PREVIEW_OCR_MIN_CHARS = 4000
const MIN_PREVIEW_OCR_MIN_LINES = 0
const MAX_PREVIEW_OCR_MIN_LINES = 400
const MAX_PREVIEW_OCR_FORCE_PROCESSES = 20
const MIN_PREVIEW_OCR_FORCE_PROCESS_LENGTH = 1
const MAX_PREVIEW_OCR_FORCE_PROCESS_LENGTH = 80
const MAX_PREVIEW_OCR_LANG_LENGTH = 64
const MAX_PREVIEW_SKIP_PROCESSES = 32
const MAX_PREVIEW_SKIP_PROCESS_LENGTH = 120
const DEFAULT_PREVIEW_FRAMES_LIMIT = 10
const MAX_PREVIEW_FRAMES_LIMIT = 50
const DEFAULT_PREVIEW_APPS_LIMIT = 10
const MAX_PREVIEW_APPS_LIMIT = 50
const DEFAULT_PREVIEW_CLIPBOARD_LIMIT = 20
const MAX_PREVIEW_CLIPBOARD_LIMIT = 100
const DEFAULT_PREVIEW_ACTIVITY_MINUTES = 60
const MAX_PREVIEW_ACTIVITY_MINUTES = 1440
// 采集历史：引擎侧默认 30、clamp 1..60（契约 §1.1）
const DEFAULT_PREVIEW_HISTORY_LIMIT = 30
const MAX_PREVIEW_HISTORY_LIMIT = 60
// 窗口枚举：引擎侧默认 20、clamp 1..50（契约 §1.4）
const DEFAULT_PREVIEW_WINDOWS_LIMIT = 20
const MAX_PREVIEW_WINDOWS_LIMIT = 50
// 帧标识：引擎生成的非空短字符串（与帧图通道保持一致的上限）
const MAX_PREVIEW_FRAME_ID_LENGTH = 64
// UIA 单次读取返回的节点上限（引擎侧 UIA_TEST_NODE_LIMIT_MAX=200，默认 40）
const MIN_PREVIEW_UIA_ELEMENTS = 1
const MAX_PREVIEW_UIA_ELEMENTS = 200

export function normalizePreviewPatch(value: unknown): PreviewConfigPatch {
  if (!isRecord(value)) return {}

  const patch: PreviewConfigPatch = {}
  if (typeof value.enabled === 'boolean') patch.enabled = value.enabled

  // 可选上传开关（默认关闭）：只接受布尔值，其它类型一律丢弃。
  if (typeof value.uploadEnabled === 'boolean') patch.uploadEnabled = value.uploadEnabled

  // 截图上传开关（默认关闭，仅 uploadEnabled=true 时生效）：同样只接受布尔值。
  if (typeof value.uploadImagesEnabled === 'boolean') {
    patch.uploadImagesEnabled = value.uploadImagesEnabled
  }

  // 截图质量枚举：只接受 full / thumb，非法值丢弃（由引擎回退默认 full）。
  const uploadImageQuality = value.uploadImageQuality
  if (
    typeof uploadImageQuality === 'string' &&
    PREVIEW_UPLOAD_IMAGE_QUALITIES.has(uploadImageQuality)
  ) {
    patch.uploadImageQuality = uploadImageQuality as PreviewUploadImageQuality
  }

  const interval = value.intervalSeconds
  if (typeof interval === 'number' && Number.isFinite(interval)) {
    const rounded = Math.round(interval)
    if (rounded >= MIN_PREVIEW_INTERVAL_SECONDS && rounded <= MAX_PREVIEW_INTERVAL_SECONDS) {
      patch.intervalSeconds = rounded
    }
  }

  const minInterval = value.minIntervalSeconds
  if (typeof minInterval === 'number' && Number.isFinite(minInterval)) {
    const rounded = Math.round(minInterval)
    if (
      rounded >= MIN_PREVIEW_MIN_INTERVAL_SECONDS &&
      rounded <= MAX_PREVIEW_MIN_INTERVAL_SECONDS
    ) {
      patch.minIntervalSeconds = rounded
    }
  }

  const captureMode = value.captureMode
  if (typeof captureMode === 'string' && PREVIEW_CAPTURE_MODES.has(captureMode)) {
    patch.captureMode = captureMode as PreviewCaptureMode
  }

  const maxFrames = value.maxFrames
  if (typeof maxFrames === 'number' && Number.isFinite(maxFrames)) {
    const rounded = Math.round(maxFrames)
    patch.maxFrames = Math.min(
      MAX_PREVIEW_MAX_FRAMES,
      Math.max(MIN_PREVIEW_MAX_FRAMES, rounded),
    )
  }

  const ocrEngine = value.ocrEngine
  if (typeof ocrEngine === 'string' && PREVIEW_OCR_ENGINES.has(ocrEngine)) {
    patch.ocrEngine = ocrEngine as PreviewOcrEngineId
  }

  const ocrLang = value.ocrLang
  if (typeof ocrLang === 'string' && ocrLang.trim().length <= MAX_PREVIEW_OCR_LANG_LENGTH) {
    // 空串是合法值：表示回到引擎默认语言。
    patch.ocrLang = ocrLang.trim()
  }

  const ocrScale = value.ocrScale
  if (typeof ocrScale === 'number' && Number.isFinite(ocrScale)) {
    patch.ocrScale = Math.min(MAX_PREVIEW_OCR_SCALE, Math.max(MIN_PREVIEW_OCR_SCALE, ocrScale))
  }

  const ocrTriggerMode = value.ocrTriggerMode
  if (typeof ocrTriggerMode === 'string' && PREVIEW_OCR_TRIGGER_MODES.has(ocrTriggerMode)) {
    patch.ocrTriggerMode = ocrTriggerMode as PreviewOcrTriggerMode
  }

  const ocrMinChars = value.ocrMinChars
  if (typeof ocrMinChars === 'number' && Number.isFinite(ocrMinChars)) {
    patch.ocrMinChars = Math.min(
      MAX_PREVIEW_OCR_MIN_CHARS,
      Math.max(MIN_PREVIEW_OCR_MIN_CHARS, Math.round(ocrMinChars)),
    )
  }

  const ocrMinLines = value.ocrMinLines
  if (typeof ocrMinLines === 'number' && Number.isFinite(ocrMinLines)) {
    patch.ocrMinLines = Math.min(
      MAX_PREVIEW_OCR_MIN_LINES,
      Math.max(MIN_PREVIEW_OCR_MIN_LINES, Math.round(ocrMinLines)),
    )
  }

  const rawForceProcesses = value.ocrForceProcesses
  if (Array.isArray(rawForceProcesses)) {
    const processes: string[] = []
    const seen = new Set<string>()
    for (const item of rawForceProcesses) {
      if (typeof item !== 'string') continue
      const name = item.trim()
      if (
        name.length < MIN_PREVIEW_OCR_FORCE_PROCESS_LENGTH ||
        name.length > MAX_PREVIEW_OCR_FORCE_PROCESS_LENGTH
      ) {
        continue
      }
      // 引擎按小写比对进程名：去重也用小写键，避免同一进程两种写法。
      const key = name.toLowerCase()
      if (seen.has(key)) continue
      seen.add(key)
      processes.push(name)
      if (processes.length >= MAX_PREVIEW_OCR_FORCE_PROCESSES) break
    }
    // 空数组是合法值：表示只用内置终端名单。
    patch.ocrForceProcesses = processes
  }

  const rawSkipProcesses = value.privacySkipProcesses
  if (Array.isArray(rawSkipProcesses)) {
    const processes: string[] = []
    for (const item of rawSkipProcesses) {
      if (typeof item !== 'string') continue
      const name = item.trim()
      if (name.length === 0 || name.length > MAX_PREVIEW_SKIP_PROCESS_LENGTH) continue
      if (!processes.includes(name)) processes.push(name)
      if (processes.length >= MAX_PREVIEW_SKIP_PROCESSES) break
    }
    // 空数组是合法值：表示清空隐私门。
    patch.privacySkipProcesses = processes
  }

  const rawSources = value.sources
  if (isRecord(rawSources)) {
    const sources: Partial<Record<PreviewSourceKey, boolean>> = {}
    for (const key of PREVIEW_SOURCE_KEYS) {
      const enabled = rawSources[key]
      if (typeof enabled === 'boolean') sources[key] = enabled
    }
    if (Object.keys(sources).length > 0) patch.sources = sources
  }

  return patch
}

export function clampPreviewFramesLimit(value: unknown): number {
  return clampInteger(value, 1, MAX_PREVIEW_FRAMES_LIMIT, DEFAULT_PREVIEW_FRAMES_LIMIT)
}

export function clampPreviewAppsLimit(value: unknown): number {
  return clampInteger(value, 1, MAX_PREVIEW_APPS_LIMIT, DEFAULT_PREVIEW_APPS_LIMIT)
}

export function clampPreviewClipboardLimit(value: unknown): number {
  return clampInteger(value, 1, MAX_PREVIEW_CLIPBOARD_LIMIT, DEFAULT_PREVIEW_CLIPBOARD_LIMIT)
}

export function clampPreviewActivityMinutes(value: unknown): number {
  return clampInteger(
    value,
    1,
    MAX_PREVIEW_ACTIVITY_MINUTES,
    DEFAULT_PREVIEW_ACTIVITY_MINUTES,
  )
}

/** `axeuh:preview:history:get` 的 limit：默认 30，clamp 1..60。 */
export function clampPreviewHistoryLimit(value: unknown): number {
  return clampInteger(value, 1, MAX_PREVIEW_HISTORY_LIMIT, DEFAULT_PREVIEW_HISTORY_LIMIT)
}

/** `axeuh:preview:windows:get` 的 limit：默认 20，clamp 1..50。 */
export function clampPreviewWindowsLimit(value: unknown): number {
  return clampInteger(value, 1, MAX_PREVIEW_WINDOWS_LIMIT, DEFAULT_PREVIEW_WINDOWS_LIMIT)
}

/** 帧标识：去掉首尾空白后必须是非空短字符串，否则返回 null（调用方回 INVALID_INPUT）。 */
export function normalizePreviewFrameId(value: unknown): string | null {
  if (typeof value !== 'string') return null
  const id = value.trim()
  if (id.length === 0 || id.length > MAX_PREVIEW_FRAME_ID_LENGTH) return null
  return id
}

/**
 * `axeuh:preview:uia-test` 的可选入参：hwnd 必须是非负整数（0 = 前台窗口），
 * maxElements 取整后 clamp 1..2000。非法值一律丢弃（旧调用方不传参 = 旧行为）。
 */
export function normalizePreviewUiaTestOptions(value: unknown): PreviewUiaTestOptions {
  if (!isRecord(value)) return {}
  const options: PreviewUiaTestOptions = {}

  const hwnd = value.hwnd
  if (typeof hwnd === 'number' && Number.isInteger(hwnd) && hwnd >= 0) {
    options.hwnd = hwnd
  }

  const maxElements = value.maxElements
  if (typeof maxElements === 'number' && Number.isFinite(maxElements)) {
    const rounded = Math.round(maxElements)
    options.maxElements = Math.min(
      MAX_PREVIEW_UIA_ELEMENTS,
      Math.max(MIN_PREVIEW_UIA_ELEMENTS, rounded),
    )
  }

  return options
}

function clampInteger(value: unknown, min: number, max: number, fallback: number): number {
  if (typeof value !== 'number' || !Number.isFinite(value)) return fallback
  const rounded = Math.round(value)
  if (rounded < min) return min
  if (rounded > max) return max
  return rounded
}
