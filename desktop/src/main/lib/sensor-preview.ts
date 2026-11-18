import type {
  PreviewActivity,
  PreviewActivityBucket,
  PreviewAppEvent,
  PreviewAppRow,
  PreviewApps,
  PreviewClipboard,
  PreviewClipboardItem,
  PreviewConfigPatch,
  PreviewElementRect,
  PreviewFrame,
  PreviewFrameImage,
  PreviewFrames,
  PreviewOcr,
  PreviewOcrEngine,
  PreviewOcrStatus,
  PreviewSourceKey,
  PreviewSourceState,
  PreviewStatus,
  PreviewUiaInfo,
  PreviewUiaLast,
  PreviewUiaNode,
  PreviewUiaSnapshot,
  PreviewUiaStatus,
} from '../../shared/types'

// 采集引擎输出 snake_case 原始字段，桌面端统一转成共享 camelCase 类型（契约 §3）。
// 引擎可能是旧版本（缺新字段），这里所有读取都必须兜底，不得抛异常。

const PREVIEW_SOURCE_KEYS: readonly PreviewSourceKey[] = [
  'screen',
  'ocr',
  'uia',
  'apps',
  'clipboard',
  'activity',
]

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function readBoolean(value: unknown, fallback = false): boolean {
  return typeof value === 'boolean' ? value : fallback
}

function readString(value: unknown, fallback = ''): string {
  return typeof value === 'string' ? value : fallback
}

function readNumber(value: unknown, fallback = 0): number {
  return typeof value === 'number' && Number.isFinite(value) ? value : fallback
}

function readOptionalNumber(value: unknown): number | undefined {
  return typeof value === 'number' && Number.isFinite(value) ? value : undefined
}

function readOptionalString(value: unknown): string | undefined {
  return typeof value === 'string' && value.length > 0 ? value : undefined
}

function readArray(value: unknown): readonly unknown[] {
  return Array.isArray(value) ? value : []
}

/** 元素矩形 `[左, 上, 右, 下]`；非法形状统一归为 null。 */
function readRect(value: unknown): PreviewElementRect | null {
  if (!Array.isArray(value) || value.length !== 4) return null
  const left = readNumber(value[0], Number.NaN)
  const top = readNumber(value[1], Number.NaN)
  const right = readNumber(value[2], Number.NaN)
  const bottom = readNumber(value[3], Number.NaN)
  if (
    !Number.isFinite(left) ||
    !Number.isFinite(top) ||
    !Number.isFinite(right) ||
    !Number.isFinite(bottom)
  ) {
    return null
  }
  return [left, top, right, bottom]
}

function mapSourceState(value: unknown): PreviewSourceState {
  const record = isRecord(value) ? value : {}
  const state: PreviewSourceState = {
    enabled: readBoolean(record['enabled']),
    available: readBoolean(record['available']),
  }
  const engine = readOptionalString(record['engine'])
  if (engine !== undefined) state.engine = engine
  const detail = readOptionalString(record['detail'])
  if (detail !== undefined) state.detail = detail
  return state
}

function mapOcrEngine(value: unknown): PreviewOcrEngine | null {
  const record = isRecord(value) ? value : {}
  const id = readString(record['id']).trim()
  // 空 id 无法作为下拉选项，直接丢掉（引擎字段异常时也不会渲染出空选项）。
  if (id.length === 0) return null
  return {
    id,
    label: readString(record['label']),
    available: readBoolean(record['available']),
    detail: readString(record['detail']),
    lang: readString(record['lang']),
  }
}

function mapOcrStatus(value: unknown): PreviewOcrStatus | undefined {
  if (!isRecord(value)) return undefined
  const engines: PreviewOcrEngine[] = []
  for (const item of readArray(value['engines'])) {
    const engine = mapOcrEngine(item)
    if (engine !== null) engines.push(engine)
  }
  return {
    selected: readString(value['selected']),
    engine: readString(value['engine']),
    available: readBoolean(value['available']),
    detail: readString(value['detail']),
    engines,
  }
}

function mapUiaLast(value: unknown): PreviewUiaLast | undefined {
  if (!isRecord(value)) return undefined
  return {
    app: readString(value['app']),
    title: readString(value['title']),
    url: readString(value['url']),
    elements: readNumber(value['elements']),
    chars: readNumber(value['chars']),
    elapsedMs: readNumber(value['elapsed_ms']),
    error: readString(value['error']),
    detail: readString(value['detail']),
  }
}

function mapUiaStatus(value: unknown): PreviewUiaStatus | undefined {
  if (!isRecord(value)) return undefined
  const status: PreviewUiaStatus = {
    selected: readString(value['selected']),
    available: readBoolean(value['available']),
    detail: readString(value['detail']),
  }
  const last = mapUiaLast(value['last'])
  if (last !== undefined) status.last = last
  return status
}

export function mapPreviewStatus(raw: unknown): PreviewStatus {
  const record = isRecord(raw) ? raw : {}
  const rawSources = isRecord(record['sources']) ? record['sources'] : {}
  const sources = {} as Record<PreviewSourceKey, PreviewSourceState>
  for (const key of PREVIEW_SOURCE_KEYS) {
    sources[key] = mapSourceState(rawSources[key])
  }

  const rawCounters = isRecord(record['counters']) ? record['counters'] : {}
  const status: PreviewStatus = {
    enabled: readBoolean(record['enabled']),
    intervalSeconds: readNumber(record['interval_seconds']),
    platform: readString(record['platform']),
    privacy: readString(record['privacy']),
    sources,
    counters: {
      frames: readNumber(rawCounters['frames']),
      skippedFrames: readNumber(rawCounters['skipped_frames']),
      ocrTexts: readNumber(rawCounters['ocr_texts']),
      clipboardItems: readNumber(rawCounters['clipboard_items']),
      appEvents: readNumber(rawCounters['app_events']),
      activityMinutes: readNumber(rawCounters['activity_minutes']),
    },
  }
  const captureMode = readOptionalString(record['capture_mode'])
  if (captureMode !== undefined) status.captureMode = captureMode
  const minIntervalSeconds = readOptionalNumber(record['min_interval_seconds'])
  if (minIntervalSeconds !== undefined) status.minIntervalSeconds = minIntervalSeconds
  const uia = mapUiaStatus(record['uia'])
  if (uia !== undefined) status.uia = uia
  const ocr = mapOcrStatus(record['ocr'])
  if (ocr !== undefined) status.ocr = ocr
  const lastFrameAt = readOptionalString(record['last_frame_at'])
  if (lastFrameAt !== undefined) status.lastFrameAt = lastFrameAt
  return status
}

function mapOcr(value: unknown): PreviewOcr | null {
  if (!isRecord(value)) return null
  const ocr: PreviewOcr = {
    engine: readString(value['engine']),
    ms: readNumber(value['ms']),
    lang: readString(value['lang']),
    chars: readNumber(value['chars']),
    truncated: readBoolean(value['truncated']),
    text: readString(value['text']),
  }
  const detail = readOptionalString(value['detail'])
  if (detail !== undefined) ocr.detail = detail
  return ocr
}

function mapUiaNode(value: unknown): PreviewUiaNode {
  const record = isRecord(value) ? value : {}
  return {
    role: readString(record['role']),
    name: readString(record['name']),
    value: readString(record['value']),
    rect: readRect(record['rect']),
    depth: readNumber(record['depth']),
  }
}

function mapUiaNodes(value: unknown): PreviewUiaNode[] {
  return readArray(value).map(mapUiaNode)
}

function mapFrameUia(value: unknown): PreviewUiaInfo | null {
  if (!isRecord(value)) return null
  return {
    app: readString(value['app']),
    title: readString(value['title']),
    url: readString(value['url']),
    elements: readNumber(value['elements']),
    chars: readNumber(value['chars']),
    truncated: readBoolean(value['truncated']),
    elapsedMs: readNumber(value['elapsed_ms']),
    detail: readString(value['detail']),
  }
}

function mapFrame(value: unknown): PreviewFrame {
  const record = isRecord(value) ? value : {}
  return {
    id: readString(record['id']),
    ts: readString(record['ts']),
    thumb: readString(record['thumb']),
    width: readNumber(record['width']),
    height: readNumber(record['height']),
    changeRatio: readNumber(record['change_ratio']),
    process: readString(record['process']),
    title: readString(record['title']),
    trigger: readString(record['trigger']),
    triggerDetail: readString(record['trigger_detail']),
    textSource: readString(record['text_source']),
    text: readString(record['text']),
    textChars: readNumber(record['text_chars']),
    textHash: readString(record['text_hash']),
    // 旧引擎没有 aligned 字段：默认视为已对齐，避免误报“焦点已变”。
    aligned: readBoolean(record['aligned'], true),
    dedupedHits: readNumber(record['deduped_hits']),
    uia: mapFrameUia(record['uia']),
    elementsPreview: mapUiaNodes(record['elements_preview']),
    ocr: mapOcr(record['ocr']),
  }
}

export function mapPreviewFrames(raw: unknown): PreviewFrames {
  const record = isRecord(raw) ? raw : {}
  return {
    frames: readArray(record['frames']).map(mapFrame),
    total: readNumber(record['total']),
  }
}

export function mapPreviewFrameImage(raw: unknown): PreviewFrameImage {
  const record = isRecord(raw) ? raw : {}
  return {
    id: readString(record['id']),
    mime: readString(record['mime'], 'image/jpeg'),
    base64: readString(record['base64']),
  }
}

/** `preview.uia.test` 结果：既接受 `{ok, snapshot}` 信封，也接受裸快照。 */
export function mapPreviewUia(raw: unknown): PreviewUiaSnapshot {
  const record = isRecord(raw) ? raw : {}
  const rawSnapshot = record['snapshot']
  if (isRecord(rawSnapshot)) {
    // 信封里的 error 是引擎级原因；快照自身 error 优先（更具体）。
    return mapUiaSnapshot(rawSnapshot, readString(record['error']))
  }
  if (record['ok'] === false) {
    return emptyUiaSnapshot(combineUiaError(record) || 'UI Automation 读取失败')
  }
  if (Object.keys(record).length === 0) {
    return emptyUiaSnapshot('采集引擎未返回 UIA 快照')
  }
  return mapUiaSnapshot(record, '')
}

function combineUiaError(record: Record<string, unknown>): string {
  const error = readString(record['error']).trim()
  if (error.length > 0) return error
  return readString(record['detail']).trim()
}

function emptyUiaSnapshot(error: string): PreviewUiaSnapshot {
  return {
    app: '',
    title: '',
    url: '',
    hwnd: 0,
    windowRect: null,
    elements: 0,
    chars: 0,
    truncated: false,
    elapsedMs: 0,
    textHash: '',
    error,
    text: '',
    nodes: [],
  }
}

function mapUiaSnapshot(
  raw: Record<string, unknown>,
  fallbackError: string,
): PreviewUiaSnapshot {
  const error = combineUiaError(raw) || fallbackError
  return {
    app: readString(raw['app']),
    title: readString(raw['title']),
    url: readString(raw['url']),
    hwnd: readNumber(raw['hwnd']),
    windowRect: readRect(raw['window_rect']),
    elements: readNumber(raw['elements']),
    chars: readNumber(raw['chars']),
    truncated: readBoolean(raw['truncated']),
    elapsedMs: readNumber(raw['elapsed_ms']),
    textHash: readString(raw['text_hash']),
    error,
    text: readString(raw['text']),
    nodes: mapUiaNodes(raw['nodes']),
  }
}

function mapAppRow(value: unknown): PreviewAppRow {
  const record = isRecord(value) ? value : {}
  return {
    process: readString(record['process']),
    title: readString(record['title']),
    seconds: readNumber(record['seconds']),
    share: readNumber(record['share']),
  }
}

function mapAppEvent(value: unknown): PreviewAppEvent {
  const record = isRecord(value) ? value : {}
  return {
    ts: readString(record['ts']),
    process: readString(record['process']),
    title: readString(record['title']),
    seconds: readNumber(record['seconds']),
  }
}

export function mapPreviewApps(raw: unknown): PreviewApps {
  const record = isRecord(raw) ? raw : {}
  const rawCurrent = record['current']
  const current = isRecord(rawCurrent)
    ? {
        process: readString(rawCurrent['process']),
        title: readString(rawCurrent['title']),
        seconds: readNumber(rawCurrent['seconds']),
      }
    : null
  return {
    available: readBoolean(record['available']),
    current,
    events: readArray(record['events']).map(mapAppEvent),
    today: readArray(record['today']).map(mapAppRow),
    totalSeconds: readNumber(record['total_seconds']),
  }
}

function mapClipboardItem(value: unknown): PreviewClipboardItem {
  const record = isRecord(value) ? value : {}
  return {
    id: readString(record['id']),
    ts: readString(record['ts']),
    chars: readNumber(record['chars']),
    truncated: readBoolean(record['truncated']),
    text: readString(record['text']),
  }
}

export function mapPreviewClipboard(raw: unknown): PreviewClipboard {
  const record = isRecord(raw) ? raw : {}
  return {
    available: readBoolean(record['available']),
    enabled: readBoolean(record['enabled']),
    items: readArray(record['items']).map(mapClipboardItem),
  }
}

function mapActivityBucket(value: unknown): PreviewActivityBucket {
  const record = isRecord(value) ? value : {}
  return {
    minute: readString(record['minute']),
    activeSeconds: readNumber(record['active_seconds']),
  }
}

export function mapPreviewActivity(raw: unknown): PreviewActivity {
  const record = isRecord(raw) ? raw : {}
  return {
    available: readBoolean(record['available']),
    idleSeconds: readNumber(record['idle_seconds']),
    minutes: readArray(record['minutes']).map(mapActivityBucket),
  }
}

/** 桌面端 camelCase patch 转成引擎 config.set 的 snake_case 参数。 */
export function toPreviewConfigPatch(patch: PreviewConfigPatch): Record<string, unknown> {
  const result: Record<string, unknown> = {}
  if (patch.enabled !== undefined) result['enabled'] = patch.enabled
  if (patch.intervalSeconds !== undefined) result['interval_seconds'] = patch.intervalSeconds
  if (patch.minIntervalSeconds !== undefined) {
    result['min_interval_seconds'] = patch.minIntervalSeconds
  }
  if (patch.captureMode !== undefined) result['capture_mode'] = patch.captureMode
  if (patch.ocrEngine !== undefined) result['ocr_engine'] = patch.ocrEngine
  if (patch.ocrLang !== undefined) result['ocr_lang'] = patch.ocrLang
  if (patch.ocrScale !== undefined) result['ocr_scale'] = patch.ocrScale
  if (patch.privacySkipProcesses !== undefined) {
    // 契约 §1 的配置结构是 `privacy.skip_processes`，这里按同一层级下发。
    result['privacy'] = { skip_processes: [...patch.privacySkipProcesses] }
  }
  if (patch.sources !== undefined) {
    const sources: Record<string, boolean> = {}
    for (const key of PREVIEW_SOURCE_KEYS) {
      const enabled = patch.sources[key]
      if (enabled !== undefined) sources[key] = enabled
    }
    result['sources'] = sources
  }
  return result
}
