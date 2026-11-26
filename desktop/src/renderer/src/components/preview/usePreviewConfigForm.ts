import { computed, reactive, ref, watch } from 'vue'
import type { Ref } from 'vue'
import type {
  PreviewCaptureMode,
  PreviewOcrEngineId,
  PreviewOcrTriggerConfig,
  PreviewOcrTriggerMode,
  PreviewSourceKey,
  PreviewStatus,
  PreviewUploadImageQuality,
} from '../../../../shared/types'
import type {
  PreviewPatch,
  PreviewSaveResult,
  PreviewTone,
} from '../../composables/useDataPreview'
import { PREVIEW_SOURCE_ITEMS, statusViewOf } from './preview-shared'

/** 数字输入校验通过后延迟多久提交（避免每敲一个键就发一次 patch）。 */
export const PREVIEW_NUMBER_DEBOUNCE_MS = 600
/** 文本框输入延迟多久提交（进程名可能一次输入多个，比数字多留一点时间）。 */
export const PREVIEW_TEXT_DEBOUNCE_MS = 700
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

/** 截图上传质量默认值（引擎 `upload_image_quality` 缺省 full）。 */
export const PREVIEW_UPLOAD_IMAGE_QUALITY_DEFAULT: PreviewUploadImageQuality = 'full'

/**
 * OCR 触发条件的范围与默认值（与引擎侧默认配置一致）。
 * 默认最少 0 字、最少 7 行：0 字表示不按字符数判断，7 行表示非空行少于 7 行就跑 OCR。
 */
export const PREVIEW_OCR_MIN_CHARS_DEFAULT = 0
export const PREVIEW_OCR_MIN_LINES_DEFAULT = 7
export const PREVIEW_OCR_MIN_CHARS_MIN = 0
export const PREVIEW_OCR_MIN_CHARS_MAX = 4000
export const PREVIEW_OCR_MIN_LINES_MIN = 0
export const PREVIEW_OCR_MIN_LINES_MAX = 400
/** 强制 OCR 进程名单最多条数（引擎侧同样限制 20 项）。 */
export const PREVIEW_OCR_FORCE_PROCESSES_MAX = 20

/** 读取 OCR 触发配置；旧引擎缺少 `status.ocr.trigger` 时返回 null（能力探测入口）。 */
export function ocrTriggerOf(status: PreviewStatus | null): PreviewOcrTriggerConfig | null {
  const trigger = status?.ocr?.trigger
  return trigger === undefined ? null : trigger
}

/**
 * `status.upload` 里可选的截图配置回显：新桥接/新引擎回带当前开关与质量，
 * 旧桥接只有统计字段。缺失时由表单按「首次加载用默认、保存后保留本机输入」降级。
 */
interface PreviewUploadImageConfigEcho {
  readonly uploadImagesEnabled?: boolean
  readonly uploadImageQuality?: PreviewUploadImageQuality
}

function uploadImageConfigOf(status: PreviewStatus | null): PreviewUploadImageConfigEcho {
  const upload = status?.upload
  if (upload === undefined) return {}
  return {
    ...(typeof upload.uploadImagesEnabled === 'boolean'
      ? { uploadImagesEnabled: upload.uploadImagesEnabled }
      : {}),
    ...(upload.uploadImageQuality === 'full' || upload.uploadImageQuality === 'thumb'
      ? { uploadImageQuality: upload.uploadImageQuality }
      : {}),
  }
}

export interface PreviewFormState {
  enabled: boolean
  /** 上传到服务器（引擎 `upload_enabled`）；默认关闭。 */
  uploadEnabled: boolean
  /** 上传截图（引擎 `upload_images_enabled`）；仅上传总开关开启时生效，默认关闭。 */
  uploadImagesEnabled: boolean
  /** 截图质量（引擎 `upload_image_quality`）；默认 full。 */
  uploadImageQuality: PreviewUploadImageQuality
  captureMode: PreviewCaptureMode
  ocrEngine: string
  intervalSeconds: string
  minIntervalSeconds: string
  maxFrames: string
  ocrTriggerMode: PreviewOcrTriggerMode
  ocrMinChars: string
  ocrMinLines: string
  ocrForceProcesses: string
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

function normalizeInt(value: unknown, fallback: number): number {
  return typeof value === 'number' && Number.isFinite(value) ? Math.trunc(value) : fallback
}

/** 数字输入的范围校验（提交前与设置面板提示共用同一套文案）。 */
export function previewRangeError(raw: string, min: number, max: number, label: string): string {
  const value = parseNumber(raw)
  if (!Number.isFinite(value)) return `${label}需为数字`
  if (value < min || value > max) {
    return `${label}需在 ${min}-${max} 之间`
  }
  return ''
}

function rangeError(raw: string, range: Range, label: string): string {
  return previewRangeError(raw, range.min, range.max, label)
}

/**
 * 强制 OCR 进程文本框：按逗号 / 空白切分，逐项 trim、去空，最多保留
 * `PREVIEW_OCR_FORCE_PROCESSES_MAX` 项（引擎侧同样按 20 项截断）。
 */
export function parseForceProcesses(raw: string): readonly string[] {
  const parts = raw.split(/[\s,]+/)
  const items: string[] = []
  for (const part of parts) {
    const item = part.trim()
    if (item.length === 0) continue
    items.push(item)
    if (items.length >= PREVIEW_OCR_FORCE_PROCESSES_MAX) break
  }
  return items
}

/**
 * 预览配置的即时保存表单。
 *
 * - 开关 / 下拉：改动立即提交 patch；
 * - 数字输入：校验通过后 600ms 防抖提交；
 * - 文本框（强制 OCR 进程）：700ms 防抖提交；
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
    uploadEnabled: false,
    uploadImagesEnabled: false,
    uploadImageQuality: PREVIEW_UPLOAD_IMAGE_QUALITY_DEFAULT,
    captureMode: 'event',
    ocrEngine: 'auto',
    intervalSeconds: String(PREVIEW_INTERVAL_DEFAULT),
    minIntervalSeconds: String(PREVIEW_MIN_INTERVAL_DEFAULT),
    maxFrames: String(PREVIEW_MAX_FRAMES_DEFAULT),
    ocrTriggerMode: 'auto',
    ocrMinChars: String(PREVIEW_OCR_MIN_CHARS_DEFAULT),
    ocrMinLines: String(PREVIEW_OCR_MIN_LINES_DEFAULT),
    ocrForceProcesses: '',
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
  let ocrNumberTimer: ReturnType<typeof setTimeout> | null = null
  let textTimer: ReturnType<typeof setTimeout> | null = null
  let messageTimer: ReturnType<typeof setTimeout> | null = null
  let queue: Promise<void> = Promise.resolve()
  let localRevision = 0

  const maxFramesSupported = computed(() => {
    const view = statusViewOf(options.status.value)
    return view !== null && typeof view.maxFrames === 'number'
  })

  /** 能力探测：旧引擎的 `status.ocr.trigger` 缺失时整组隐藏。 */
  const ocrTriggerSupported = computed(() => ocrTriggerOf(options.status.value) !== null)

  /** 能力探测：旧引擎的 `status.upload` 缺失时「上传到服务器」整组隐藏。 */
  const uploadSupported = computed(() => typeof options.status.value?.upload !== 'undefined')

  /**
   * 能力探测（契约 §5）：旧引擎没有 `status.upload.imagesEnqueued` 时，
   * 整个截图上传组（开关 + 质量下拉）隐藏。
   */
  const uploadImagesSupported = computed(
    () => typeof options.status.value?.upload?.imagesEnqueued === 'number',
  )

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
  const ocrMinCharsError = computed(() => {
    if (!ocrTriggerSupported.value) return ''
    return previewRangeError(
      form.ocrMinChars,
      PREVIEW_OCR_MIN_CHARS_MIN,
      PREVIEW_OCR_MIN_CHARS_MAX,
      '最少字符数',
    )
  })
  const ocrMinLinesError = computed(() => {
    if (!ocrTriggerSupported.value) return ''
    return previewRangeError(
      form.ocrMinLines,
      PREVIEW_OCR_MIN_LINES_MIN,
      PREVIEW_OCR_MIN_LINES_MAX,
      '最少行数',
    )
  })

  function seed(next: PreviewStatus): void {
    const view = statusViewOf(next)
    const imageConfig = uploadImageConfigOf(next)
    form.enabled = next.enabled
    form.uploadEnabled = next.upload?.enabled === true
    // 截图配置：新桥接有回显就采用；旧桥接缺字段时首次按默认、保存后用本机输入。
    form.uploadImagesEnabled =
      imageConfig.uploadImagesEnabled ??
      (seeded.value ? form.uploadImagesEnabled : false)
    form.uploadImageQuality =
      imageConfig.uploadImageQuality ??
      (seeded.value ? form.uploadImageQuality : PREVIEW_UPLOAD_IMAGE_QUALITY_DEFAULT)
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
    const trigger = ocrTriggerOf(next)
    form.ocrTriggerMode = trigger?.mode === 'always' ? 'always' : 'auto'
    form.ocrMinChars = String(normalizeInt(trigger?.minChars, PREVIEW_OCR_MIN_CHARS_DEFAULT))
    form.ocrMinLines = String(normalizeInt(trigger?.minLines, PREVIEW_OCR_MIN_LINES_DEFAULT))
    // 引擎侧已归一化；这里再兜一层，防止旧引擎/异常数据把文本框渲染成 undefined。
    form.ocrForceProcesses = Array.isArray(trigger?.forceProcesses)
      ? trigger.forceProcesses.join(', ')
      : ''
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

  /** 是否还有未提交的输入（防抖窗口内）。回填服务端值时用来避免打断用户输入。 */
  function hasPendingInput(): boolean {
    return debounceTimer !== null || ocrNumberTimer !== null || textTimer !== null
  }

  async function runSave(patch: PreviewPatch, revision: number): Promise<void> {
    saving.value = true
    const result = await options.save(patch)
    saving.value = false
    if (result.ok) {
      saveTone.value = 'success'
      saveMessage.value = '已保存'
      if (result.status !== undefined && revision === localRevision && !hasPendingInput()) {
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

  /** 「上传到服务器」开关：立即 patch `uploadEnabled`，失败回滚沿用统一机制。 */
  function setUploadEnabled(value: boolean): void {
    form.uploadEnabled = value
    localRevision += 1
    submit({ uploadEnabled: value })
  }

  /** 「上传截图」开关：立即 patch `uploadImagesEnabled`（默认关闭，仅总开关开启时可用）。 */
  function setUploadImagesEnabled(value: boolean): void {
    form.uploadImagesEnabled = value
    localRevision += 1
    submit({ uploadImagesEnabled: value })
  }

  /** 截图质量下拉：full / thumb 立即 patch `uploadImageQuality`。 */
  function setUploadImageQuality(value: PreviewUploadImageQuality): void {
    form.uploadImageQuality = value === 'thumb' ? 'thumb' : 'full'
    localRevision += 1
    submit({ uploadImageQuality: form.uploadImageQuality })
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

  /** 下拉：策略改动立即提交（与采集模式、OCR 引擎的即时保存一致）。 */
  function setOcrTriggerMode(value: string): void {
    const mode: PreviewOcrTriggerMode = value === 'always' ? 'always' : 'auto'
    form.ocrTriggerMode = mode
    localRevision += 1
    submit({ ocrTriggerMode: mode })
  }

  function setOcrMinChars(value: string): void {
    form.ocrMinChars = value
    scheduleOcrNumberSave()
  }

  function setOcrMinLines(value: string): void {
    form.ocrMinLines = value
    scheduleOcrNumberSave()
  }

  function commitOcrNumbers(): void {
    ocrNumberTimer = null
    if (!ocrTriggerSupported.value) return
    if (ocrMinCharsError.value.length > 0) return
    if (ocrMinLinesError.value.length > 0) return
    const patch: PreviewPatch = {
      ocrMinChars: parseNumber(form.ocrMinChars),
      ocrMinLines: parseNumber(form.ocrMinLines),
    }
    localRevision += 1
    submit(patch)
  }

  function scheduleOcrNumberSave(): void {
    if (ocrNumberTimer !== null) clearTimeout(ocrNumberTimer)
    ocrNumberTimer = setTimeout(() => {
      commitOcrNumbers()
    }, PREVIEW_NUMBER_DEBOUNCE_MS)
  }

  function commitForceProcesses(): void {
    textTimer = null
    if (!ocrTriggerSupported.value) return
    const patch: PreviewPatch = {
      ocrForceProcesses: parseForceProcesses(form.ocrForceProcesses),
    }
    localRevision += 1
    submit(patch)
  }

  function scheduleForceProcessesSave(): void {
    if (textTimer !== null) clearTimeout(textTimer)
    textTimer = setTimeout(() => {
      commitForceProcesses()
    }, PREVIEW_TEXT_DEBOUNCE_MS)
  }

  function setOcrForceProcesses(value: string): void {
    form.ocrForceProcesses = value
    scheduleForceProcessesSave()
  }

  function dispose(): void {
    if (debounceTimer !== null) {
      clearTimeout(debounceTimer)
      debounceTimer = null
    }
    if (ocrNumberTimer !== null) {
      clearTimeout(ocrNumberTimer)
      ocrNumberTimer = null
    }
    if (textTimer !== null) {
      clearTimeout(textTimer)
      textTimer = null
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
    ocrTriggerSupported,
    uploadSupported,
    uploadImagesSupported,
    intervalError,
    minIntervalError,
    maxFramesError,
    ocrMinCharsError,
    ocrMinLinesError,
    setEnabled,
    setUploadEnabled,
    setUploadImagesEnabled,
    setUploadImageQuality,
    setCaptureMode,
    setOcrEngine,
    setSource,
    setIntervalSeconds,
    setMinIntervalSeconds,
    setMaxFrames,
    setOcrTriggerMode,
    setOcrMinChars,
    setOcrMinLines,
    setOcrForceProcesses,
    dispose,
  }
}
