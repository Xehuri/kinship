import { onBeforeUnmount, readonly, ref } from 'vue'
import type {
  PreviewActivity,
  PreviewApps,
  PreviewCaptureResult,
  PreviewClipboard,
  PreviewConfigPatch,
  PreviewFrame,
  PreviewFrameDetail,
  PreviewFrameImage,
  PreviewFrameSummary,
  PreviewHistory,
  PreviewStatus,
  PreviewUiaSnapshot,
  PreviewWindows,
} from '../../../shared/types'
import { useDesktopApi } from './useDesktopApi'

/**
 * 数据预览的读取节奏。所有预览数据只存在采集端本机内存里，这里只负责读取
 * 与展示，不缓存、不落盘、不上传。
 *
 * 主链路是事件驱动：引擎每次成功存入一帧都会推一条 `preview.frame` 摘要，
 * 渲染层把摘要插到历史头部；3 秒一次的 `preview.history` 只是断线兜底。
 */
export const PREVIEW_HISTORY_LIMIT = 50
export const PREVIEW_POLL_INTERVAL_MS = 3000
/** 兜底轮询同时刷新状态；辅助数据（应用时长/剪贴板/活跃度）降频到每两个节拍。 */
export const PREVIEW_AUX_EVERY_TICKS = 2
export const PREVIEW_APP_EVENT_LIMIT = 12
export const PREVIEW_CLIPBOARD_LIMIT = 10
export const PREVIEW_ACTIVITY_MINUTES = 30
export const PREVIEW_EVENT_TIMEOUT_MS = 10000
/** 立即采集失败/成功的提示保留时长。 */
export const PREVIEW_CAPTURE_MESSAGE_MS = 6000

export type PreviewTone = 'success' | 'danger'

export type PreviewImageResult =
  | { readonly ok: true; readonly dataUrl: string }
  | { readonly ok: false; readonly error: string }

/** 按 id 取完整帧的结果；失败时给出中文原因。 */
export type PreviewFrameFetch =
  | { readonly ok: true; readonly data: PreviewFrameDetail }
  | { readonly ok: false; readonly error: string }

export interface PreviewSaveResult {
  readonly ok: boolean
  readonly error: string
  /** 保存成功后引擎返回的最新状态；用于表单回填服务端归一化后的值。 */
  readonly status?: PreviewStatus
}

export interface PreviewUiaReadOptions {
  readonly hwnd?: number
  readonly maxElements?: number
}

/**
 * 预览配置 patch：契约字段 + 能力探测字段。`maxFrames` 只在引擎/桌面桥提供
 * `status.maxFrames` 时才下发，旧引擎不认这个键，不会覆盖未知配置。
 */
export type PreviewPatch = PreviewConfigPatch & { readonly maxFrames?: number }

const SAFE_IMAGE_MIME = new Set(['image/jpeg', 'image/png', 'image/webp'])

function messageOf(error: string | undefined, fallback: string): string {
  const text = typeof error === 'string' ? error.trim() : ''
  return text.length > 0 ? text : fallback
}

function imageDataUrl(image: PreviewFrameImage): string {
  const mime = SAFE_IMAGE_MIME.has(image.mime) ? image.mime : 'image/jpeg'
  return `data:${mime};base64,${image.base64}`
}

/**
 * IPC 的 `preview.frame` 在渲染层类型里按 `PreviewFrame` 声明（旧引擎可能缺字段），
 * 这里补成 `PreviewFrameDetail` 的必填形状，供 OCR 面板等处安全读取。
 */
function frameDetailOf(frame: PreviewFrame): PreviewFrameDetail {
  const text = typeof frame.text === 'string' ? frame.text : ''
  const textChars =
    typeof frame.textChars === 'number' && Number.isFinite(frame.textChars)
      ? frame.textChars
      : text.length
  // `ocr_skip` 映射成 `ocrSkipReason`：旧引擎/旧帧缺失时按空串处理。
  const skipReason = (frame as PreviewFrame & { readonly ocrSkipReason?: string }).ocrSkipReason
  return {
    id: frame.id,
    ts: frame.ts,
    thumb: frame.thumb,
    width: frame.width,
    height: frame.height,
    changeRatio: frame.changeRatio,
    process: frame.process,
    title: frame.title,
    trigger: typeof frame.trigger === 'string' ? frame.trigger : '',
    triggerDetail: typeof frame.triggerDetail === 'string' ? frame.triggerDetail : '',
    textSource: typeof frame.textSource === 'string' ? frame.textSource : '',
    text,
    textChars,
    textHash: typeof frame.textHash === 'string' ? frame.textHash : '',
    aligned: typeof frame.aligned === 'boolean' ? frame.aligned : true,
    dedupedHits: typeof frame.dedupedHits === 'number' ? frame.dedupedHits : 0,
    uia: frame.uia ?? null,
    elementsPreview: frame.elementsPreview ?? [],
    ocr: frame.ocr ?? null,
    ocrSkipReason: typeof skipReason === 'string' ? skipReason : '',
  }
}

function isFrameSummary(value: unknown): value is PreviewFrameSummary {
  if (typeof value !== 'object' || value === null) return false
  const id = (value as { readonly id?: unknown }).id
  return typeof id === 'string' && id.length > 0
}

/**
 * 预览面板的唯一数据源：状态、采集历史、选中帧详情、窗口枚举、即时采集与实时
 * 事件订阅。
 *
 * - 事件驱动：`onPreviewEvent` 收到摘要后插入历史头部（按 id 去重），「跟随
 *   最新」开启时自动选中并刷新详情。
 * - 兜底：3 秒一次 `getPreviewHistory(50)`，只在分区可见（start）时运行。
 * - 每类数据独立落到自己的 ref/error，单个接口失败只影响对应区域。
 */
export function useDataPreview() {
  const api = useDesktopApi()

  const status = ref<PreviewStatus | null>(null)
  const history = ref<PreviewHistory | null>(null)
  // 首次历史响应是否已经回来：用来避免事件先到时历史列表先闪一行再补全。
  const historyReady = ref(false)
  const detail = ref<PreviewFrame | null>(null)
  const selectedId = ref('')
  const windows = ref<PreviewWindows | null>(null)
  const apps = ref<PreviewApps | null>(null)
  const clipboard = ref<PreviewClipboard | null>(null)
  const activity = ref<PreviewActivity | null>(null)

  const statusError = ref<string | null>(null)
  const historyError = ref<string | null>(null)
  const detailError = ref<string | null>(null)
  const windowsError = ref<string | null>(null)
  const appsError = ref<string | null>(null)
  const clipboardError = ref<string | null>(null)
  const activityError = ref<string | null>(null)

  // 实时状态：最近一次事件时间、事件是否仍在新鲜窗口内、刚插入的帧 id（脉冲）。
  const lastEventAt = ref(0)
  const eventFresh = ref(false)
  const pulseId = ref('')
  // 「跟随最新」默认开启；用户手动点历史行会自动关闭。
  const followLatest = ref(true)

  const capturing = ref(false)
  const captureMessage = ref('')
  const captureTone = ref<PreviewTone>('success')
  const detailLoading = ref(false)
  const windowsLoading = ref(false)

  // UIA 一键测试：只保存最近一次结果，不参与轮询。
  const uiaTest = ref<PreviewUiaSnapshot | null>(null)
  const uiaTestError = ref<string | null>(null)
  const testingUia = ref(false)

  const loading = ref(false)
  const saving = ref(false)

  let timer: ReturnType<typeof setInterval> | null = null
  let staleTimer: ReturnType<typeof setTimeout> | null = null
  let pulseTimer: ReturnType<typeof setTimeout> | null = null
  let captureMessageTimer: ReturnType<typeof setTimeout> | null = null
  let unsubscribe: (() => void) | null = null
  let refreshing = false
  let disposed = false
  let polling = false
  let tick = 0

  async function refreshStatus(): Promise<void> {
    const result = await api.getPreviewStatus()
    if (disposed) return
    if (result.ok) {
      status.value = result.data
      statusError.value = null
      return
    }
    statusError.value = messageOf(result.error, '无法读取预览状态')
  }

  async function refreshHistory(): Promise<void> {
    const result = await api.getPreviewHistory(PREVIEW_HISTORY_LIMIT)
    if (disposed) return
    historyReady.value = true
    if (!result.ok) {
      historyError.value = messageOf(result.error, '无法读取采集历史')
      return
    }
    history.value = result.data
    historyError.value = null
    const frames = result.data.frames
    if (frames.length === 0) return
    const latest = frames[0]
    if (latest === undefined) return
    if (followLatest.value && latest.id !== selectedId.value) {
      await selectFrameInternal(latest.id)
    }
  }

  async function refreshApps(): Promise<void> {
    const result = await api.getPreviewApps(PREVIEW_APP_EVENT_LIMIT)
    if (disposed) return
    if (result.ok) {
      apps.value = result.data
      appsError.value = null
      return
    }
    appsError.value = messageOf(result.error, '无法读取应用时长')
  }

  async function refreshClipboard(): Promise<void> {
    const result = await api.getPreviewClipboard(PREVIEW_CLIPBOARD_LIMIT)
    if (disposed) return
    if (result.ok) {
      clipboard.value = result.data
      clipboardError.value = null
      return
    }
    clipboardError.value = messageOf(result.error, '无法读取剪贴板预览')
  }

  async function refreshActivity(): Promise<void> {
    const result = await api.getPreviewActivity(PREVIEW_ACTIVITY_MINUTES)
    if (disposed) return
    if (result.ok) {
      activity.value = result.data
      activityError.value = null
      return
    }
    activityError.value = messageOf(result.error, '无法读取活跃度')
  }

  async function refreshAux(): Promise<void> {
    await Promise.all([refreshApps(), refreshClipboard(), refreshActivity()])
  }

  async function refresh(): Promise<void> {
    if (refreshing || disposed) return
    refreshing = true
    loading.value = true
    await Promise.all([refreshStatus(), refreshHistory(), refreshAux()])
    refreshing = false
    if (!disposed) loading.value = false
  }

  /** 按 id 拉取完整帧；选中态已变化时丢弃过期响应。 */
  async function refreshDetail(id: string): Promise<void> {
    if (id.length === 0) return
    detailLoading.value = true
    const result = await api.getPreviewFrame(id)
    if (disposed || selectedId.value !== id) return
    detailLoading.value = false
    if (!result.ok) {
      detail.value = null
      detailError.value = messageOf(result.error, '无法读取该帧详情')
      return
    }
    detail.value = result.data
    detailError.value = null
  }

  /** 选中一条历史记录并拉取详情；事件驱动与初始选中都走这里。 */
  async function selectFrameInternal(id: string): Promise<void> {
    if (disposed) return
    selectedId.value = id
    detailError.value = null
    if (detail.value !== null && detail.value.id !== id) detail.value = null
    await refreshDetail(id)
  }

  /** 用户手动点选历史行：取消「跟随最新」，避免被实时帧打断回看。 */
  async function selectFrame(id: string): Promise<void> {
    followLatest.value = false
    await selectFrameInternal(id)
  }

  /**
   * 按 id 取完整帧用于局部查看（如 OCR 面板展开全文），**不**改变
   * selectedId / detail / followLatest，避免打断正在回看的记录。
   */
  async function fetchFrameDetail(id: string): Promise<PreviewFrameFetch> {
    if (id.length === 0) return { ok: false, error: '缺少帧 id' }
    const result = await api.getPreviewFrame(id)
    if (!result.ok) {
      return { ok: false, error: messageOf(result.error, '无法读取该帧详情') }
    }
    return { ok: true, data: frameDetailOf(result.data) }
  }

  function setFollowLatest(value: boolean): void {
    followLatest.value = value
    if (!value) return
    const latest = history.value?.frames[0]
    if (latest !== undefined && latest.id !== selectedId.value) {
      void selectFrameInternal(latest.id)
    }
  }

  function insertSummary(summary: PreviewFrameSummary): void {
    const current = history.value
    const frames = current?.frames ?? []
    const existed = frames.some((frame) => frame.id === summary.id)
    const next = [summary, ...frames.filter((frame) => frame.id !== summary.id)]
    const limited = next.slice(0, PREVIEW_HISTORY_LIMIT)
    const knownTotal = current?.total ?? frames.length
    const capacity = current?.capacity ?? 0
    const grown = Math.max(knownTotal + (existed ? 0 : 1), limited.length)
    const total = capacity > 0 ? Math.min(grown, capacity) : grown
    history.value = { total, capacity, frames: limited }
    historyError.value = null
  }

  function clearStaleTimer(): void {
    if (staleTimer !== null) {
      clearTimeout(staleTimer)
      staleTimer = null
    }
  }

  function clearPulseTimer(): void {
    if (pulseTimer !== null) {
      clearTimeout(pulseTimer)
      pulseTimer = null
    }
  }

  function clearCaptureMessageTimer(): void {
    if (captureMessageTimer !== null) {
      clearTimeout(captureMessageTimer)
      captureMessageTimer = null
    }
  }

  function markEvent(id: string): void {
    lastEventAt.value = Date.now()
    eventFresh.value = true
    clearStaleTimer()
    staleTimer = setTimeout(() => {
      staleTimer = null
      eventFresh.value = false
    }, PREVIEW_EVENT_TIMEOUT_MS)
    pulseId.value = id
    clearPulseTimer()
    pulseTimer = setTimeout(() => {
      pulseTimer = null
      pulseId.value = ''
    }, 1500)
  }

  function handlePreviewEvent(payload: PreviewFrameSummary): void {
    if (disposed || !polling) return
    if (!isFrameSummary(payload)) return
    markEvent(payload.id)
    insertSummary(payload)
    if (followLatest.value) {
      void selectFrameInternal(payload.id)
    } else if (payload.id === selectedId.value) {
      void refreshDetail(payload.id)
    }
  }

  function subscribeEvents(): void {
    if (disposed || unsubscribe !== null) return
    if (typeof api.onPreviewEvent !== 'function') return
    unsubscribe = api.onPreviewEvent((payload) => {
      handlePreviewEvent(payload)
    })
  }

  function releaseEvents(): void {
    if (unsubscribe === null) return
    try {
      unsubscribe()
    } catch {
      // 取消订阅失败不影响分区切换；继续走清理流程。
    }
    unsubscribe = null
  }

  function start(): void {
    if (disposed || polling) return
    polling = true
    tick = 0
    subscribeEvents()
    void refresh()
    timer = setInterval(() => {
      tick += 1
      void refreshHistory()
      void refreshStatus()
      if (tick % PREVIEW_AUX_EVERY_TICKS === 0) void refreshAux()
    }, PREVIEW_POLL_INTERVAL_MS)
  }

  function stop(): void {
    polling = false
    if (timer !== null) {
      clearInterval(timer)
      timer = null
    }
    releaseEvents()
    clearStaleTimer()
    clearPulseTimer()
    eventFresh.value = false
    pulseId.value = ''
  }

  function dispose(): void {
    disposed = true
    stop()
    clearCaptureMessageTimer()
  }

  async function saveConfig(patch: PreviewPatch): Promise<PreviewSaveResult> {
    if (disposed) return { ok: false, error: '预览面板已关闭' }
    saving.value = true
    const result = await api.savePreviewConfig(patch)
    if (disposed) return { ok: false, error: '预览面板已关闭' }
    saving.value = false
    if (!result.ok) {
      return { ok: false, error: messageOf(result.error, '预览设置保存失败') }
    }
    if (result.data !== undefined) {
      status.value = result.data
      statusError.value = null
    }
    void refreshHistory()
    const saved = result.data
    return saved === undefined ? { ok: true, error: '' } : { ok: true, error: '', status: saved }
  }

  async function loadFrameImage(id: string): Promise<PreviewImageResult> {
    const result = await api.getPreviewFrameImage(id)
    if (!result.ok) {
      return { ok: false, error: messageOf(result.error, '无法读取帧原图') }
    }
    return { ok: true, dataUrl: imageDataUrl(result.data) }
  }

  /** 立即采集一帧；成功后刷新历史，必要时选中新帧。 */
  async function captureNow(): Promise<void> {
    if (disposed || capturing.value) return
    capturing.value = true
    captureMessage.value = ''
    clearCaptureMessageTimer()
    const result = await api.capturePreviewNow()
    if (disposed) return
    capturing.value = false
    if (!result.ok) {
      captureTone.value = 'danger'
      captureMessage.value = `立即采集失败：${messageOf(result.error, '采集端未响应')}`
      scheduleCaptureMessageClear()
      return
    }
    const data: PreviewCaptureResult = result.data
    if (!data.ok) {
      captureTone.value = 'danger'
      captureMessage.value = data.reason.length > 0 ? data.reason : '采集端拒绝了本次采集'
      scheduleCaptureMessageClear()
      return
    }
    captureTone.value = 'success'
    captureMessage.value = '已采集一帧'
    scheduleCaptureMessageClear()
    await refreshHistory()
    if (data.id.length > 0 && followLatest.value && selectedId.value !== data.id) {
      await selectFrameInternal(data.id)
    }
  }

  function scheduleCaptureMessageClear(): void {
    clearCaptureMessageTimer()
    captureMessageTimer = setTimeout(() => {
      captureMessageTimer = null
      captureMessage.value = ''
    }, PREVIEW_CAPTURE_MESSAGE_MS)
  }

  /** 枚举可见顶层窗口，供「选择窗口…」按 hwnd 读取 UIA。 */
  async function loadWindows(): Promise<void> {
    if (disposed) return
    windowsLoading.value = true
    const result = await api.listPreviewWindows(20)
    if (disposed) return
    windowsLoading.value = false
    if (!result.ok) {
      windows.value = null
      windowsError.value = messageOf(result.error, '无法枚举窗口')
      return
    }
    windows.value = result.data
    windowsError.value = null
  }

  /** 读取一次 UIA；hwnd=0 表示读取当前前台窗口。按钮侧负责防重复点击。 */
  async function testUia(options: PreviewUiaReadOptions = {}): Promise<void> {
    if (disposed || testingUia.value) return
    testingUia.value = true
    uiaTest.value = null
    uiaTestError.value = null
    const result = await api.testPreviewUia(options)
    if (disposed) return
    testingUia.value = false
    if (!result.ok) {
      uiaTestError.value = messageOf(result.error, 'UIA 读取失败')
      return
    }
    uiaTest.value = result.data
  }

  onBeforeUnmount(dispose)

  return {
    status: readonly(status),
    history: readonly(history),
    historyReady: readonly(historyReady),
    detail: readonly(detail),
    selectedId: readonly(selectedId),
    windows: readonly(windows),
    // 这三个聚合结果在共享类型里是可变数组（events/items/minutes）；readonly()
    // 会把它们深只读化，导致传给子组件时类型不兼容。面板只读，不在此处包装。
    apps,
    clipboard,
    activity,
    statusError: readonly(statusError),
    historyError: readonly(historyError),
    detailError: readonly(detailError),
    windowsError: readonly(windowsError),
    appsError: readonly(appsError),
    clipboardError: readonly(clipboardError),
    activityError: readonly(activityError),
    lastEventAt: readonly(lastEventAt),
    eventFresh: readonly(eventFresh),
    pulseId: readonly(pulseId),
    followLatest: readonly(followLatest),
    capturing: readonly(capturing),
    captureMessage: readonly(captureMessage),
    captureTone: readonly(captureTone),
    detailLoading: readonly(detailLoading),
    windowsLoading: readonly(windowsLoading),
    uiaTest: readonly(uiaTest),
    uiaTestError: readonly(uiaTestError),
    testingUia: readonly(testingUia),
    loading: readonly(loading),
    saving: readonly(saving),
    refresh,
    refreshHistory,
    start,
    stop,
    saveConfig,
    loadFrameImage,
    selectFrame,
    setFollowLatest,
    fetchFrameDetail,
    captureNow,
    loadWindows,
    testUia,
  }
}
