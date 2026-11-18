import { onBeforeUnmount, readonly, ref } from 'vue'
import type {
  PreviewActivity,
  PreviewApps,
  PreviewClipboard,
  PreviewConfigPatch,
  PreviewFrameImage,
  PreviewFrames,
  PreviewStatus,
  PreviewUiaSnapshot,
} from '../../../shared/types'
import { useDesktopApi } from './useDesktopApi'

/**
 * 数据预览的轮询节奏。所有预览数据只存在采集端本机内存里，这里只负责读取
 * 与展示，不缓存、不落盘、不上传。
 */
export const PREVIEW_POLL_INTERVAL_MS = 2000
export const PREVIEW_FRAME_LIMIT = 6
export const PREVIEW_APP_EVENT_LIMIT = 12
export const PREVIEW_CLIPBOARD_LIMIT = 10
export const PREVIEW_ACTIVITY_MINUTES = 30

export type PreviewImageResult =
  | { readonly ok: true; readonly dataUrl: string }
  | { readonly ok: false; readonly error: string }

export interface PreviewSaveResult {
  readonly ok: boolean
  readonly error: string
}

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
 * 封装 8 个 window.axeuh 预览接口，并提供轮询生命周期与逐卡片错误状态。
 *
 * 每个接口独立落到自己的 ref/error 上：单个接口失败只影响对应卡片，不会阻断
 * 其他卡片，也不会触发全局错误。轮询只在 start() 后运行，stop() 用于分区不可
 * 见时暂停；组件卸载时自动停止。
 */
export function useDataPreview() {
  const api = useDesktopApi()
  const status = ref<PreviewStatus | null>(null)
  const frames = ref<PreviewFrames | null>(null)
  const apps = ref<PreviewApps | null>(null)
  const clipboard = ref<PreviewClipboard | null>(null)
  const activity = ref<PreviewActivity | null>(null)

  const statusError = ref<string | null>(null)
  const framesError = ref<string | null>(null)
  const appsError = ref<string | null>(null)
  const clipboardError = ref<string | null>(null)
  const activityError = ref<string | null>(null)

  // UIA 一键测试：只保存最近一次结果，不参与轮询。
  const uiaTest = ref<PreviewUiaSnapshot | null>(null)
  const uiaTestError = ref<string | null>(null)
  const testingUia = ref(false)

  const loading = ref(false)
  const saving = ref(false)

  let timer: ReturnType<typeof setInterval> | null = null
  let refreshing = false
  let disposed = false
  let polling = false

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

  async function refreshFrames(): Promise<void> {
    const result = await api.getPreviewFrames(PREVIEW_FRAME_LIMIT)
    if (disposed) return
    if (result.ok) {
      frames.value = result.data
      framesError.value = null
      return
    }
    framesError.value = messageOf(result.error, '无法读取屏幕帧')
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

  async function refresh(): Promise<void> {
    if (refreshing || disposed) return
    refreshing = true
    loading.value = true
    await Promise.all([
      refreshStatus(),
      refreshFrames(),
      refreshApps(),
      refreshClipboard(),
      refreshActivity(),
    ])
    refreshing = false
    if (!disposed) loading.value = false
  }

  function start(): void {
    if (disposed || polling) return
    polling = true
    void refresh()
    timer = setInterval(() => {
      void refresh()
    }, PREVIEW_POLL_INTERVAL_MS)
  }

  function stop(): void {
    polling = false
    if (timer !== null) {
      clearInterval(timer)
      timer = null
    }
  }

  function dispose(): void {
    disposed = true
    stop()
  }

  async function saveConfig(patch: PreviewConfigPatch): Promise<PreviewSaveResult> {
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
    await refresh()
    return { ok: true, error: '' }
  }

  async function loadFrameImage(id: string): Promise<PreviewImageResult> {
    const result = await api.getPreviewFrameImage(id)
    if (!result.ok) {
      return { ok: false, error: messageOf(result.error, '无法读取帧原图') }
    }
    return { ok: true, dataUrl: imageDataUrl(result.data) }
  }

  /** 一键读取当前前台窗口的 UIA 树；按钮侧负责防重复点击，这里再加一道互斥。 */
  async function testUia(): Promise<void> {
    if (disposed || testingUia.value) return
    testingUia.value = true
    uiaTest.value = null
    uiaTestError.value = null
    const result = await api.testPreviewUia()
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
    frames: readonly(frames),
    apps: readonly(apps),
    clipboard: readonly(clipboard),
    activity: readonly(activity),
    statusError: readonly(statusError),
    framesError: readonly(framesError),
    appsError: readonly(appsError),
    clipboardError: readonly(clipboardError),
    activityError: readonly(activityError),
    uiaTest: readonly(uiaTest),
    uiaTestError: readonly(uiaTestError),
    testingUia: readonly(testingUia),
    loading: readonly(loading),
    saving: readonly(saving),
    refresh,
    start,
    stop,
    saveConfig,
    loadFrameImage,
    testUia,
  }
}
