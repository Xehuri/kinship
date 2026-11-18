import { computed, reactive, ref, watch } from 'vue'
import type { Ref } from 'vue'
import type {
  PreviewCaptureMode,
  PreviewOcrEngineId,
  PreviewSourceKey,
  PreviewStatus,
} from '../../../../shared/types'
import type {
  PreviewPatch,
  PreviewSaveResult,
  PreviewTone,
} from '../../composables/useDataPreview'
import { PREVIEW_SOURCE_ITEMS, statusViewOf } from './preview-shared'

/** 数字输入校验通过后延迟多久提交（避免每敲一个键就发一次 patch）。 */
export const PREVIEW_NUMBER_DEBOUNCE_MS = 600
/** 工具条右侧「已保存 / 保存失败」提示的保留时长。 */
export const PREVIEW_SAVE_MESSAGE_MS = 5000
export const PREVIEW_INTERVAL_DEFAULT = 20
export const PREVIEW_MIN_INTERVAL_DEFAULT = 3
export const PREVIEW_MAX_FRAMES_DEFAULT = 20

export const PREVIEW_INTERVAL_MIN = 5
export const PREVIEW_INTERVAL_MAX = 600
export const PREVIEW_MIN_INTERVAL_MIN = 1
export const PREVIEW_MIN_INTERVAL_MAX = 60
export const PREVIEW_MAX_FRAMES_MIN = 1
export const PREVIEW_MAX_FRAMES_MAX = 60

export interface PreviewFormState {
  enabled: boolean
  captureMode: PreviewCaptureMode
  ocrEngine: string
  intervalSeconds: string
  minIntervalSeconds: string
  maxFrames: string
  sources: Record<PreviewSourceKey, boolean>
}

interface Range {
  readonly min: number
  readonly max: number
}

function parseNumber(raw: string): number {
  const value = Number(raw)
  return Number.isFinite(value) ? value : Number.NaN
}

function rangeError(raw: string, range: Range, label: string): string {
  const value = parseNumber(raw)
  if (!Number.isFinite(value)) return `${label}需为数字`
  if (value < range.min || value > range.max) {
    return `${label}需在 ${range.min}-${range.max} 之间`
  }
  return ''
}

/**
 * 预览配置的即时保存表单。
 *
 * - 开关 / 下拉：改动立即提交 patch；
 * - 数字输入：校验通过后 600ms 防抖提交；
 * - 提交结果落到工具条右侧一行浅色状态（`preview-save-message`）。
 *
 * 表单只在本机内存里：不落盘、不缓存。首次拿到 status 时回填，之后以用户
 * 操作优先；保存失败时用最近一次服务端状态回滚。
 */
export function usePreviewConfigForm(options: {
  readonly status: Readonly<Ref<PreviewStatus | null>>
  readonly save: (patch: PreviewPatch) => Promise<PreviewSaveResult>
}) {
  const form = reactive<PreviewFormState>({
    enabled: false,
    captureMode: 'event',
    ocrEngine: 'auto',
    intervalSeconds: String(PREVIEW_INTERVAL_DEFAULT),
    minIntervalSeconds: String(PREVIEW_MIN_INTERVAL_DEFAULT),
    maxFrames: String(PREVIEW_MAX_FRAMES_DEFAULT),
    sources: {
      screen: false,
      ocr: false,
      uia: false,
      apps: false,
      clipboard: false,
      activity: false,
    },
  })

  const saveMessage = ref('')
  const saveTone = ref<PreviewTone>('success')
  const saving = ref(false)
  const seeded = ref(false)

  let debounceTimer: ReturnType<typeof setTimeout> | null = null
  let messageTimer: ReturnType<typeof setTimeout> | null = null
  let queue: Promise<void> = Promise.resolve()
  let localRevision = 0

  const maxFramesSupported = computed(() => {
    const view = statusViewOf(options.status.value)
    return view !== null && typeof view.maxFrames === 'number'
  })

  const intervalError = computed(() =>
    rangeError(
      form.intervalSeconds,
      { min: PREVIEW_INTERVAL_MIN, max: PREVIEW_INTERVAL_MAX },
      '采集间隔',
    ),
  )
  const minIntervalError = computed(() =>
    rangeError(
      form.minIntervalSeconds,
      { min: PREVIEW_MIN_INTERVAL_MIN, max: PREVIEW_MIN_INTERVAL_MAX },
      '最小间隔',
    ),
  )
  const maxFramesError = computed(() => {
    if (!maxFramesSupported.value) return ''
    return rangeError(
      form.maxFrames,
      { min: PREVIEW_MAX_FRAMES_MIN, max: PREVIEW_MAX_FRAMES_MAX },
      '保留帧数',
    )
  })

  function seed(next: PreviewStatus): void {
    const view = statusViewOf(next)
    form.enabled = next.enabled
    form.captureMode = next.captureMode === 'interval' ? 'interval' : 'event'
    const selected = next.ocr?.selected
    form.ocrEngine = typeof selected === 'string' && selected.length > 0 ? selected : 'auto'
    const interval = Number(next.intervalSeconds)
    form.intervalSeconds = String(Number.isFinite(interval) ? interval : 20)
    const minInterval = Number(next.minIntervalSeconds)
    form.minIntervalSeconds = String(
      next.minIntervalSeconds !== undefined && Number.isFinite(minInterval) ? minInterval : 3,
    )
    const maxFrames = view === null ? undefined : view.maxFrames
    form.maxFrames = String(
      typeof maxFrames === 'number' && Number.isFinite(maxFrames) ? maxFrames : PREVIEW_MAX_FRAMES_DEFAULT,
    )
    for (const item of PREVIEW_SOURCE_ITEMS) {
      form.sources[item.key] = next.sources[item.key]?.enabled === true
    }
  }

  watch(
    options.status,
    (next) => {
      if (seeded.value || next === null) return
      seed(next)
      seeded.value = true
    },
    { immediate: true },
  )

  function scheduleMessageClear(): void {
    if (messageTimer !== null) clearTimeout(messageTimer)
    messageTimer = setTimeout(() => {
      messageTimer = null
      saveMessage.value = ''
    }, PREVIEW_SAVE_MESSAGE_MS)
  }

  async function runSave(patch: PreviewPatch, revision: number): Promise<void> {
    saving.value = true
    const result = await options.save(patch)
    saving.value = false
    if (result.ok) {
      saveTone.value = 'success'
      saveMessage.value = '已保存'
      if (result.status !== undefined && revision === localRevision && debounceTimer === null) {
        seed(result.status)
      }
    } else {
      saveTone.value = 'danger'
      saveMessage.value = `保存失败：${result.error}`
      const current = options.status.value
      if (current !== null && revision === localRevision) seed(current)
    }
    scheduleMessageClear()
  }

  /** 串行提交，保证后一次 patch 覆盖先一次的结果。 */
  function submit(patch: PreviewPatch): void {
    const revision = localRevision
    saveMessage.value = ''
    queue = queue.then(() => runSave(patch, revision)).catch(() => undefined)
  }

  function setEnabled(value: boolean): void {
    form.enabled = value
    localRevision += 1
    submit({ enabled: value })
  }

  function setCaptureMode(value: PreviewCaptureMode): void {
    form.captureMode = value
    localRevision += 1
    submit({ captureMode: value })
  }

  function setOcrEngine(value: string): void {
    form.ocrEngine = value
    localRevision += 1
    submit({ ocrEngine: value as PreviewOcrEngineId })
  }

  function setSource(key: PreviewSourceKey, value: boolean): void {
    form.sources[key] = value
    localRevision += 1
    submit({ sources: { [key]: value } })
  }

  function commitNumbers(): void {
    debounceTimer = null
    if (intervalError.value.length > 0) return
    if (minIntervalError.value.length > 0) return
    if (maxFramesError.value.length > 0) return
    const patch: PreviewPatch = {
      intervalSeconds: parseNumber(form.intervalSeconds),
      minIntervalSeconds: parseNumber(form.minIntervalSeconds),
    }
    const withFrames: PreviewPatch = maxFramesSupported.value
      ? { ...patch, maxFrames: parseNumber(form.maxFrames) }
      : patch
    localRevision += 1
    submit(withFrames)
  }

  function scheduleNumberSave(): void {
    if (debounceTimer !== null) clearTimeout(debounceTimer)
    debounceTimer = setTimeout(() => {
      commitNumbers()
    }, PREVIEW_NUMBER_DEBOUNCE_MS)
  }

  function setIntervalSeconds(value: string): void {
    form.intervalSeconds = value
    scheduleNumberSave()
  }

  function setMinIntervalSeconds(value: string): void {
    form.minIntervalSeconds = value
    scheduleNumberSave()
  }

  function setMaxFrames(value: string): void {
    form.maxFrames = value
    scheduleNumberSave()
  }

  function dispose(): void {
    if (debounceTimer !== null) {
      clearTimeout(debounceTimer)
      debounceTimer = null
    }
    if (messageTimer !== null) {
      clearTimeout(messageTimer)
      messageTimer = null
    }
  }

  return {
    form,
    saveMessage,
    saveTone,
    saving,
    maxFramesSupported,
    intervalError,
    minIntervalError,
    maxFramesError,
    setEnabled,
    setCaptureMode,
    setOcrEngine,
    setSource,
    setIntervalSeconds,
    setMinIntervalSeconds,
    setMaxFrames,
    dispose,
  }
}
