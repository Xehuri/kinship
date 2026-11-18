import type {
  PreviewActivity,
  PreviewActivityBucket,
  PreviewAppEvent,
  PreviewAppRow,
  PreviewApps,
  PreviewClipboard,
  PreviewClipboardItem,
  PreviewConfigPatch,
  PreviewFrame,
  PreviewFrameImage,
  PreviewFrames,
  PreviewOcr,
  PreviewSourceKey,
  PreviewSourceState,
  PreviewStatus,
} from '../../shared/types'

// 采集引擎输出 snake_case 原始字段，桌面端统一转成共享 camelCase 类型（契约 §3）。

const PREVIEW_SOURCE_KEYS: readonly PreviewSourceKey[] = [
  'screen',
  'ocr',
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

function readOptionalString(value: unknown): string | undefined {
  return typeof value === 'string' && value.length > 0 ? value : undefined
}

function readArray(value: unknown): readonly unknown[] {
  return Array.isArray(value) ? value : []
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
  const lastFrameAt = readOptionalString(record['last_frame_at'])
  if (lastFrameAt !== undefined) status.lastFrameAt = lastFrameAt
  return status
}

function mapOcr(value: unknown): PreviewOcr | null {
  if (!isRecord(value)) return null
  return {
    engine: readString(value['engine']),
    ms: readNumber(value['ms']),
    lang: readString(value['lang']),
    chars: readNumber(value['chars']),
    truncated: readBoolean(value['truncated']),
    text: readString(value['text']),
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
