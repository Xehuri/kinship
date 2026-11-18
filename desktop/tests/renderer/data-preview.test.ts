// @vitest-environment happy-dom
import { afterEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import type { VueWrapper } from '@vue/test-utils'
import DataPreviewPanel from '../../src/renderer/src/components/DataPreviewPanel.vue'
import PreviewDetailPane from '../../src/renderer/src/components/preview/PreviewDetailPane.vue'
import type { PreviewConfigPatch, PreviewFrameSummary } from '../../src/shared/types'
import {
  installDesktopApi,
  makePreviewActivity,
  makePreviewApps,
  makePreviewCaptureResult,
  makePreviewClipboard,
  makePreviewFrame,
  makePreviewFrameSummary,
  makePreviewHistory,
  makePreviewStatus,
  makePreviewUiaSnapshot,
  makePreviewWindowEntry,
  makePreviewWindows,
  removeDesktopApi,
} from './test-helpers'

interface PreviewApiMock {
  getPreviewStatus: ReturnType<typeof vi.fn>
  savePreviewConfig: ReturnType<typeof vi.fn>
  getPreviewHistory: ReturnType<typeof vi.fn>
  getPreviewFrame: ReturnType<typeof vi.fn>
  getPreviewFrameImage: ReturnType<typeof vi.fn>
  capturePreviewNow: ReturnType<typeof vi.fn>
  listPreviewWindows: ReturnType<typeof vi.fn>
  getPreviewApps: ReturnType<typeof vi.fn>
  getPreviewClipboard: ReturnType<typeof vi.fn>
  getPreviewActivity: ReturnType<typeof vi.fn>
  testPreviewUia: ReturnType<typeof vi.fn>
  onPreviewEvent: ReturnType<typeof vi.fn>
}

function makePreviewApi(overrides: Partial<PreviewApiMock> = {}): PreviewApiMock {
  return {
    getPreviewStatus: vi.fn().mockResolvedValue({ ok: true, data: makePreviewStatus() }),
    savePreviewConfig: vi.fn().mockResolvedValue({ ok: true, data: makePreviewStatus() }),
    getPreviewHistory: vi.fn().mockResolvedValue({ ok: true, data: makePreviewHistory() }),
    getPreviewFrame: vi.fn().mockResolvedValue({ ok: true, data: makePreviewFrame() }),
    getPreviewFrameImage: vi.fn().mockResolvedValue({
      ok: true,
      data: { id: 'f3', mime: 'image/jpeg', base64: 'BBBB' },
    }),
    capturePreviewNow: vi
      .fn()
      .mockResolvedValue({ ok: true, data: makePreviewCaptureResult() }),
    listPreviewWindows: vi.fn().mockResolvedValue({ ok: true, data: makePreviewWindows() }),
    getPreviewApps: vi.fn().mockResolvedValue({ ok: true, data: makePreviewApps() }),
    getPreviewClipboard: vi
      .fn()
      .mockResolvedValue({ ok: true, data: makePreviewClipboard({ enabled: false, items: [] }) }),
    getPreviewActivity: vi.fn().mockResolvedValue({ ok: true, data: makePreviewActivity() }),
    testPreviewUia: vi.fn().mockResolvedValue({ ok: true, data: makePreviewUiaSnapshot() }),
    onPreviewEvent: vi.fn().mockReturnValue(() => undefined),
    ...overrides,
  }
}

const mounted: VueWrapper[] = []

async function mountPanel(
  api: PreviewApiMock,
  props: { active?: boolean } = {},
): Promise<VueWrapper> {
  installDesktopApi(api)
  const wrapper = mount(DataPreviewPanel, {
    props: { active: props.active ?? true },
  })
  mounted.push(wrapper)
  await flushPromises()
  return wrapper
}

function untrack(wrapper: VueWrapper): void {
  const index = mounted.indexOf(wrapper)
  if (index >= 0) mounted.splice(index, 1)
}

/**
 * 假定时器只接管 setTimeout/setInterval/Date：setImmediate 留给
 * @vue/test-utils 的 flushPromises，否则等待 Promise 会卡死。
 */
function usePreviewFakeTimers(): void {
  vi.useFakeTimers({
    toFake: ['setTimeout', 'clearTimeout', 'setInterval', 'clearInterval', 'Date'],
  })
}

function previewEventCallback(api: PreviewApiMock): (payload: PreviewFrameSummary) => void {
  const callback: unknown = api.onPreviewEvent.mock.calls[0]?.[0]
  if (typeof callback !== 'function') throw new Error('面板未订阅 preview.frame 事件')
  return callback as (payload: PreviewFrameSummary) => void
}

function historyItems(wrapper: VueWrapper): VueWrapper[] {
  return wrapper.findAll('[data-test="preview-history-item"]')
}

afterEach(() => {
  for (const wrapper of mounted.splice(0)) wrapper.unmount()
  removeDesktopApi()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
  vi.useRealTimers()
  sessionStorage.clear()
})

describe('DataPreviewPanel', () => {
  it('renders the toolbar, history list, detail pane and aux tabs from the engine', async () => {
    const status = makePreviewStatus({
      counters: {
        frames: 5,
        skippedFrames: 9,
        ocrTexts: 3,
        clipboardItems: 4,
        appEvents: 12,
        activityMinutes: 30,
        frameTotal: 42,
        uiaTexts: 7,
        dedupedFrames: 2,
        skippedPrivacy: 1,
      },
    })
    const api = makePreviewApi({
      getPreviewStatus: vi.fn().mockResolvedValue({ ok: true, data: status }),
      getPreviewHistory: vi.fn().mockResolvedValue({
        ok: true,
        data: makePreviewHistory([
          makePreviewFrameSummary({ id: 'f3', textHead: '第一行文本摘要' }),
        ]),
      }),
    })
    const wrapper = await mountPanel(api)

    expect(wrapper.find('[data-test="data-preview-panel"]').exists()).toBe(true)
    expect(wrapper.find('[data-test="preview-toolbar"]').exists()).toBe(true)
    expect(wrapper.find('[data-test="preview-enabled"]').attributes('aria-checked')).toBe('true')

    const counts = wrapper.find('[data-test="preview-counts"]').text()
    expect(counts).toContain('帧')
    expect(counts).toContain('42')
    expect(counts).toContain('OCR')
    expect(counts).toContain('结构化')
    expect(counts).toContain('7')
    expect(counts).toContain('合并')
    expect(counts).toContain('跳过')
    expect(counts).toContain('9')

    const items = historyItems(wrapper)
    expect(items).toHaveLength(1)
    expect(items[0]?.attributes('data-frame-id')).toBe('f3')
    expect(items[0]?.text()).toContain('chrome.exe')
    expect(items[0]?.text()).toContain('页面标题')
    expect(items[0]?.text()).toContain('第一行文本摘要')
    expect(items[0]?.text()).toContain('字')

    expect(wrapper.find('[data-test="preview-detail"]').exists()).toBe(true)
    expect(wrapper.find('[data-test="preview-frame-app"]').text()).toBe('chrome.exe')
    expect(wrapper.find('[data-test="preview-frame-title"]').text()).toBe('页面标题')
    expect(wrapper.find('[data-test="preview-detail-tab-text"]').exists()).toBe(true)
    expect(wrapper.find('[data-test="preview-detail-tab-ocr"]').exists()).toBe(true)
    expect(wrapper.find('[data-test="preview-detail-tab-elements"]').exists()).toBe(true)
    expect(api.getPreviewFrame).toHaveBeenCalledWith('f3')

    expect(wrapper.find('[data-test="preview-aux-tabs"]').exists()).toBe(true)

    await wrapper.find('[data-test="preview-advanced-toggle"]').trigger('click')
    const privacy = wrapper.find('[data-test="preview-privacy"]')
    expect(privacy.text()).toContain('仅本机')
    expect(privacy.text()).toContain('不上传')
  })

  it('shows the inline source notes and OCR reason inside the advanced settings', async () => {
    const status = makePreviewStatus({
      sources: {
        screen: { enabled: true, available: true, engine: 'mss', detail: '' },
        ocr: { enabled: true, available: false, engine: '', detail: '缺少 Windows OCR 组件' },
        uia: { enabled: true, available: true, engine: 'uiautomation', detail: '' },
        apps: { enabled: false, available: true, detail: '' },
        clipboard: { enabled: false, available: true, detail: '' },
        activity: { enabled: true, available: true, detail: '' },
      },
      ocr: {
        selected: 'auto',
        engine: '',
        available: false,
        detail: '缺少 Windows OCR 组件',
        engines: [],
      },
    })
    const wrapper = await mountPanel(
      makePreviewApi({ getPreviewStatus: vi.fn().mockResolvedValue({ ok: true, data: status }) }),
    )

    await wrapper.find('[data-test="preview-advanced-toggle"]').trigger('click')

    expect(wrapper.find('[data-test="preview-source-note-ocr"]').text()).toContain(
      '不可用：缺少 Windows OCR 组件',
    )
    expect(wrapper.find('[data-test="preview-source-note-screen"]').text()).toContain('可用')
    expect(wrapper.find('[data-test="preview-source-note-apps"]').text()).toContain('已关闭')
    expect(wrapper.find('[data-test="preview-ocr-engine-note"]').text()).toContain('不可用')
  })

  it('shows a history loading placeholder until the first history response arrives', async () => {
    const api = makePreviewApi({
      getPreviewHistory: vi.fn().mockReturnValue(new Promise(() => undefined)),
    })
    const wrapper = await mountPanel(api)

    expect(wrapper.find('[data-test="preview-history-loading"]').exists()).toBe(true)
    expect(wrapper.find('[data-test="preview-history-list"]').exists()).toBe(false)
    expect(wrapper.find('[data-test="preview-history-empty"]').exists()).toBe(false)
  })

  it('selects the newest frame by default and switches selection on history click', async () => {
    const api = makePreviewApi({
      getPreviewHistory: vi.fn().mockResolvedValue({
        ok: true,
        data: makePreviewHistory([
          makePreviewFrameSummary({ id: 'f1', title: '第一帧', ts: '2026-11-18T12:31:00' }),
          makePreviewFrameSummary({ id: 'f2', title: '第二帧', ts: '2026-11-18T12:30:00' }),
        ]),
      }),
      getPreviewFrame: vi.fn((id: string) =>
        Promise.resolve({ ok: true, data: makePreviewFrame({ id, title: `帧 ${id}` }) }),
      ),
    })
    const wrapper = await mountPanel(api)

    expect(api.getPreviewFrame).toHaveBeenLastCalledWith('f1')
    expect(wrapper.find('[data-test="preview-frame-title"]').text()).toBe('帧 f1')
    expect(historyItems(wrapper)[0]?.classes()).toContain('is-selected')

    await historyItems(wrapper)[1]?.trigger('click')
    await flushPromises()

    expect(api.getPreviewFrame).toHaveBeenLastCalledWith('f2')
    expect(wrapper.find('[data-test="preview-frame-title"]').text()).toBe('帧 f2')
    expect(historyItems(wrapper)[1]?.classes()).toContain('is-selected')
    expect(wrapper.find('[data-test="preview-follow-latest"]').attributes('aria-checked')).toBe(
      'false',
    )

    await wrapper.find('[data-test="preview-follow-latest"]').trigger('click')
    await flushPromises()

    expect(wrapper.find('[data-test="preview-follow-latest"]').attributes('aria-checked')).toBe('true')
    expect(api.getPreviewFrame).toHaveBeenLastCalledWith('f1')
  })

  it('switches between structured text, OCR text and the element table', async () => {
    const wrapper = await mountPanel(makePreviewApi())

    expect(wrapper.find('[data-test="preview-detail-tab-text"]').attributes('aria-selected')).toBe(
      'true',
    )
    expect(wrapper.find('[data-test="preview-frame-text"]').text()).toContain(
      '可访问性树里的结构化文本',
    )
    expect(wrapper.findAll('[data-test="preview-frame-elements-table"] tbody tr')).toHaveLength(2)

    await wrapper.find('[data-test="preview-detail-tab-ocr"]').trigger('click')
    expect(wrapper.find('[data-test="preview-detail-tab-ocr"]').attributes('aria-selected')).toBe(
      'true',
    )
    expect(wrapper.find('[data-test="preview-detail-ocr"]').text()).toContain(
      '这是一段识别出来的屏幕文字。',
    )
    expect(wrapper.find('[data-test="preview-detail-ocr"]').text()).toContain('winsdk')

    await wrapper.find('[data-test="preview-detail-tab-elements"]').trigger('click')
    const elements = wrapper.find('[data-test="preview-detail-elements"]')
    expect(elements.text()).toContain('Document')
    expect(elements.text()).toContain('Button')
    expect(elements.text()).toContain('[10, 20, 110, 60]')
    expect(elements.text()).toContain('页面标题')
  })

  it('caps the element table at 40 rows and shows empty text/OCR/element states', async () => {
    const nodes = Array.from({ length: 50 }, (_, index) => ({
      role: 'Text',
      name: `节点 ${index}`,
      value: '',
      rect: null,
      depth: index,
    }))
    const wrapper = await mountPanel(
      makePreviewApi({
        getPreviewFrame: vi.fn().mockResolvedValue({
          ok: true,
          data: makePreviewFrame({ text: '', textChars: 0, uia: null, elementsPreview: nodes, ocr: null }),
        }),
      }),
    )

    expect(wrapper.findAll('[data-test="preview-detail-elements"] tbody tr')).toHaveLength(40)
    expect(wrapper.find('[data-test="preview-frame-text-empty"]').exists()).toBe(true)
    expect(wrapper.find('[data-test="preview-detail-ocr-empty"]').exists()).toBe(true)
    expect(wrapper.find('[data-test="preview-detail-ocr"]').text()).toContain('没有 OCR 数据')
  })

  it('shows empty states when the engine has no frames yet', async () => {
    const api = makePreviewApi({
        getPreviewHistory: vi.fn().mockResolvedValue({ ok: true, data: makePreviewHistory([]) }),
        getPreviewApps: vi.fn().mockResolvedValue({
          ok: true,
          data: makePreviewApps({ current: null, events: [], today: [], totalSeconds: 0 }),
        }),
        getPreviewClipboard: vi.fn().mockResolvedValue({
          ok: true,
          data: makePreviewClipboard({ enabled: true, items: [] }),
        }),
        getPreviewActivity: vi.fn().mockResolvedValue({
          ok: true,
          data: makePreviewActivity({ available: true, minutes: [] }),
        }),
    })
    const wrapper = await mountPanel(api)

    expect(wrapper.find('[data-test="preview-history-empty"]').text()).toContain('暂无采集记录')
    const empty = wrapper.find('[data-test="preview-detail-empty"]')
    expect(empty.exists()).toBe(true)
    expect(empty.text()).toContain('等待采集')
    expect(wrapper.find('[data-test="preview-frame-empty"]').text()).toBe('等待采集…')
    expect(wrapper.find('[data-test="preview-clipboard-empty"]').exists()).toBe(true)
    expect(wrapper.find('[data-test="preview-activity"]').text()).toContain('暂无活跃度记录')
    expect(wrapper.find('[data-test="preview-apps"]').text()).toContain('今天还没有应用使用记录')
    expect(api.getPreviewFrame).not.toHaveBeenCalled()
  })

  it('captures a frame now and reports both engine rejections and IPC failures', async () => {
    const api = makePreviewApi()
    const wrapper = await mountPanel(api)

    await wrapper.find('[data-test="preview-capture-now"]').trigger('click')
    await flushPromises()

    expect(api.capturePreviewNow).toHaveBeenCalledTimes(1)
    expect(wrapper.find('[data-test="preview-capture-message"]').text()).toContain('已采集一帧')
    expect(api.getPreviewHistory.mock.calls.length).toBeGreaterThanOrEqual(2)

    api.capturePreviewNow.mockResolvedValueOnce({
      ok: true,
      data: makePreviewCaptureResult({ ok: false, id: '', reason: '屏幕帧采集已关闭' }),
    })
    await wrapper.find('[data-test="preview-capture-now"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-test="preview-capture-message"]').text()).toContain(
      '屏幕帧采集已关闭',
    )

    api.capturePreviewNow.mockResolvedValueOnce({ ok: false, error: '采集引擎请求超时' })
    await wrapper.find('[data-test="preview-capture-now"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-test="preview-capture-message"]').text()).toContain(
      '立即采集失败：采集引擎请求超时',
    )
  })

  it('inserts realtime frames at the top of the history and follows the latest one', async () => {
    const api = makePreviewApi({
      getPreviewFrame: vi.fn((id: string) =>
        Promise.resolve({ ok: true, data: makePreviewFrame({ id, title: `帧 ${id}` }) }),
      ),
    })
    const wrapper = await mountPanel(api)
    const emit = previewEventCallback(api)

    emit(makePreviewFrameSummary({ id: 'f8', title: '实时帧', textHead: '实时摘要文本' }))
    await flushPromises()

    expect(historyItems(wrapper)[0]?.attributes('data-frame-id')).toBe('f8')
    expect(historyItems(wrapper)[0]?.text()).toContain('实时摘要文本')
    expect(historyItems(wrapper)[0]?.classes()).toContain('is-fresh')
    expect(api.getPreviewFrame).toHaveBeenLastCalledWith('f8')
    expect(wrapper.find('[data-test="preview-frame-title"]').text()).toBe('帧 f8')
    expect(wrapper.find('[data-test="preview-realtime-badge"]').attributes('data-state')).toBe('live')

    // 用户手动点回旧帧后不再跟随最新。
    await historyItems(wrapper)[1]?.trigger('click')
    await flushPromises()
    emit(makePreviewFrameSummary({ id: 'f9', title: '又一帧' }))
    await flushPromises()

    expect(historyItems(wrapper)[0]?.attributes('data-frame-id')).toBe('f9')
    expect(api.getPreviewFrame).not.toHaveBeenCalledWith('f9')
    expect(historyItems(wrapper)[2]?.classes()).toContain('is-selected')
  })

  it('marks the realtime badge as waiting after ten seconds without events', async () => {
    usePreviewFakeTimers()
    const api = makePreviewApi()
    const wrapper = await mountPanel(api)

    expect(wrapper.find('[data-test="preview-realtime-badge"]').attributes('data-state')).toBe(
      'waiting',
    )

    previewEventCallback(api)(makePreviewFrameSummary({ id: 'f7' }))
    await flushPromises()
    expect(wrapper.find('[data-test="preview-realtime-badge"]').attributes('data-state')).toBe('live')

    await vi.advanceTimersByTimeAsync(10000)
    await flushPromises()
    expect(wrapper.find('[data-test="preview-realtime-badge"]').attributes('data-state')).toBe(
      'waiting',
    )
  })

  it('counts down three seconds before reading the foreground window', async () => {
    usePreviewFakeTimers()
    const api = makePreviewApi()
    const wrapper = await mountPanel(api)

    const button = wrapper.find('[data-test="preview-uia-test"]')
    await button.trigger('click')

    expect(button.text()).toContain('3')
    expect(wrapper.find('[data-test="preview-uia-countdown"]').text()).toContain(
      '请立刻切到要读取的窗口',
    )
    expect(api.testPreviewUia).not.toHaveBeenCalled()

    await vi.advanceTimersByTimeAsync(1000)
    expect(button.text()).toContain('2')

    await vi.advanceTimersByTimeAsync(1000)
    expect(button.text()).toContain('1')

    await vi.advanceTimersByTimeAsync(1000)
    await flushPromises()

    expect(api.testPreviewUia).toHaveBeenCalledWith({ hwnd: 0 })
    expect(wrapper.find('[data-test="preview-uia-countdown"]').exists()).toBe(false)
    expect(wrapper.find('[data-test="preview-uia-test-result"]').exists()).toBe(true)
    expect(wrapper.find('[data-test="preview-uia-test-app"]').text()).toBe('chrome.exe')
  })

  it('reads UIA for a window picked from the window list and marks Kinship itself', async () => {
    const longTitle = '很长的窗口标题'.repeat(20)
    const api = makePreviewApi({
      listPreviewWindows: vi.fn().mockResolvedValue({
        ok: true,
        data: makePreviewWindows([
          makePreviewWindowEntry({ hwnd: 111, title: longTitle, process: 'Code.exe' }),
          makePreviewWindowEntry({ hwnd: 222, title: 'Kinship 设置', process: 'Kinship.exe' }),
        ]),
      }),
    })
    const wrapper = await mountPanel(api)

    await wrapper.find('[data-test="preview-uia-window-select"]').trigger('click')
    await flushPromises()

    expect(api.listPreviewWindows).toHaveBeenCalledWith(20)
    const options = wrapper.findAll('[data-test="preview-uia-window-option"]')
    expect(options).toHaveLength(2)
    expect(options[0]?.text()).toContain('Code.exe ·')
    expect(options[0]?.text()).toContain('…')
    expect(options[1]?.text()).toContain('本应用')

    await options[1]?.trigger('click')
    await flushPromises()

    expect(api.testPreviewUia).toHaveBeenCalledWith({ hwnd: 222 })
    expect(wrapper.find('[data-test="preview-uia-windows"]').exists()).toBe(false)
  })

  it('explains why the window list is unavailable', async () => {
    const api = makePreviewApi({
      listPreviewWindows: vi.fn().mockResolvedValue({
        ok: true,
        data: makePreviewWindows([], { available: false, detail: '当前系统不是 Windows' }),
      }),
    })
    const wrapper = await mountPanel(api)

    await wrapper.find('[data-test="preview-uia-window-select"]').trigger('click')
    await flushPromises()

    expect(wrapper.find('[data-test="preview-uia-windows-empty"]').text()).toContain(
      '当前系统不是 Windows',
    )
  })

  it('saves toggles and selects immediately with a light status line', async () => {
    const api = makePreviewApi()
    const wrapper = await mountPanel(api)

    await wrapper.find('[data-test="preview-advanced-toggle"]').trigger('click')
    await wrapper.find('[data-test="preview-source-screen"]').trigger('click')
    await flushPromises()
    expect(api.savePreviewConfig).toHaveBeenLastCalledWith({ sources: { screen: false } })
    expect(wrapper.find('[data-test="preview-save-message"]').text()).toContain('已保存')

    await wrapper.find('[data-test="preview-enabled"]').trigger('click')
    await flushPromises()
    expect(api.savePreviewConfig).toHaveBeenLastCalledWith({ enabled: false })

    await wrapper.find('[data-test="preview-capture-mode"]').setValue('interval')
    await flushPromises()
    expect(api.savePreviewConfig).toHaveBeenLastCalledWith({ captureMode: 'interval' })

    await wrapper.find('[data-test="preview-ocr-engine"]').setValue('tesseract')
    await flushPromises()
    expect(api.savePreviewConfig).toHaveBeenLastCalledWith({ ocrEngine: 'tesseract' })

    expect(wrapper.find('[data-test="preview-dirty"]').exists()).toBe(false)
    expect(wrapper.find('[data-test="preview-save"]').exists()).toBe(false)
  })

  it('debounces interval fields and includes max frames only when supported', async () => {
    usePreviewFakeTimers()
    const status = makePreviewStatus({ maxFrames: 20 })
    const api = makePreviewApi({
      getPreviewStatus: vi.fn().mockResolvedValue({ ok: true, data: status }),
    })
    const wrapper = await mountPanel(api)

    await wrapper.find('[data-test="preview-advanced-toggle"]').trigger('click')
    expect(wrapper.find('[data-test="preview-max-frames"]').exists()).toBe(true)

    await wrapper.find('[data-test="preview-interval"]').setValue('30')
    await wrapper.find('[data-test="preview-min-interval"]').setValue('5')
    await wrapper.find('[data-test="preview-max-frames"]').setValue('30')

    expect(api.savePreviewConfig).not.toHaveBeenCalled()

    await vi.advanceTimersByTimeAsync(600)
    await flushPromises()

    expect(api.savePreviewConfig).toHaveBeenCalledTimes(1)
    expect(api.savePreviewConfig).toHaveBeenLastCalledWith({
      intervalSeconds: 30,
      minIntervalSeconds: 5,
      maxFrames: 30,
    })
  })

  it('keeps invalid interval input local and never submits it', async () => {
    usePreviewFakeTimers()
    const api = makePreviewApi()
    const wrapper = await mountPanel(api)

    await wrapper.find('[data-test="preview-advanced-toggle"]').trigger('click')
    await wrapper.find('[data-test="preview-interval"]').setValue('3')

    await vi.advanceTimersByTimeAsync(600)
    await flushPromises()

    expect(api.savePreviewConfig).not.toHaveBeenCalled()
    expect(wrapper.find('[data-test="preview-advanced"]').text()).toContain(
      '采集间隔需在 5-600 之间',
    )
  })

  it('skips the max frames field on engines that do not expose it', async () => {
    const wrapper = await mountPanel(makePreviewApi())

    await wrapper.find('[data-test="preview-advanced-toggle"]').trigger('click')

    expect(wrapper.find('[data-test="preview-max-frames"]').exists()).toBe(false)
    expect(wrapper.find('[data-test="preview-ocr-engine"]').exists()).toBe(true)
    expect(wrapper.find('[data-test="preview-interval"]').exists()).toBe(true)
  })

  it('reports a failed immediate save in the toolbar status line', async () => {
    const api = makePreviewApi({
      savePreviewConfig: vi.fn().mockResolvedValue({ ok: false, error: '采集端未响应' }),
    })
    const wrapper = await mountPanel(api)

    await wrapper.find('[data-test="preview-advanced-toggle"]').trigger('click')
    await wrapper.find('[data-test="preview-source-screen"]').trigger('click')
    await flushPromises()

    const message = wrapper.find('[data-test="preview-save-message"]')
    expect(message.text()).toContain('保存失败：采集端未响应')
    expect(message.attributes('data-tone')).toBe('danger')
  })

  it('disables every control until the engine status arrives', async () => {
    const api = makePreviewApi({
      getPreviewStatus: vi.fn().mockReturnValue(new Promise(() => undefined)),
    })
    const wrapper = await mountPanel(api)

    await wrapper.find('[data-test="preview-advanced-toggle"]').trigger('click')

    expect(wrapper.find('[data-test="preview-enabled"]').attributes('disabled')).toBeDefined()
    expect(wrapper.find('[data-test="preview-capture-mode"]').attributes('disabled')).toBeDefined()
    expect(wrapper.find('[data-test="preview-capture-now"]').attributes('disabled')).toBeDefined()
    expect(wrapper.find('[data-test="preview-source-screen"]').attributes('disabled')).toBeDefined()
    expect(wrapper.find('[data-test="preview-interval"]').attributes('disabled')).toBeDefined()
    expect(wrapper.find('[data-test="preview-ocr-engine"]').attributes('disabled')).toBeDefined()
  })

  it('isolates a failing endpoint to its own area without alerting', async () => {
    const alertSpy = vi.fn()
    vi.stubGlobal('alert', alertSpy)
    const api = makePreviewApi({
      getPreviewStatus: vi
        .fn()
        .mockResolvedValue({ ok: false, error: '采集端未响应状态请求', code: 'INTERNAL' }),
      getPreviewHistory: vi.fn().mockResolvedValue({
        ok: false,
        error: '采集端未响应历史请求',
        code: 'INTERNAL',
      }),
      getPreviewApps: vi.fn().mockRejectedValue(new Error('RPC 调用超时')),
      getPreviewClipboard: vi.fn().mockResolvedValue({
        ok: true,
        data: makePreviewClipboard({
          enabled: true,
          items: [
            {
              id: 'c1',
              ts: '2026-11-18T12:30:00+08:00',
              chars: 12,
              truncated: false,
              text: '其他区域仍然正常显示',
            },
          ],
        }),
      }),
    })
    const wrapper = await mountPanel(api)

    expect(wrapper.find('[data-test="preview-status-error"]').text()).toContain(
      '采集端未响应状态请求',
    )
    expect(wrapper.find('[data-test="preview-history-error"]').text()).toContain(
      '采集端未响应历史请求',
    )
    expect(wrapper.find('[data-test="preview-apps-error"]').text()).toContain('RPC 调用超时')
    expect(wrapper.find('[data-test="preview-clipboard-list"]').text()).toContain(
      '其他区域仍然正常显示',
    )
    expect(wrapper.find('[data-test="preview-activity-chart"]').exists()).toBe(true)
    expect(wrapper.find('[role="alert"]').exists()).toBe(false)
    expect(alertSpy).not.toHaveBeenCalled()
  })

  it('shows the frame detail error when the selected frame was evicted', async () => {
    const api = makePreviewApi({
      getPreviewFrame: vi.fn().mockResolvedValue({
        ok: false,
        error: '预览帧不存在或已被淘汰',
        code: 'INVALID_PARAMS',
      }),
    })
    const wrapper = await mountPanel(api)

    expect(wrapper.find('[data-test="preview-detail-error"]').text()).toContain(
      '预览帧不存在或已被淘汰',
    )
    expect(wrapper.find('[data-test="preview-detail-empty"]').exists()).toBe(false)
  })

  it('opens the frame lightbox in the same page, closes on Escape and never opens a window', async () => {
    const openSpy = vi.fn()
    vi.stubGlobal('open', openSpy)
    const wrapper = await mountPanel(makePreviewApi())

    await wrapper.find('[data-test="preview-frame-open"]').trigger('click')
    await flushPromises()

    expect(wrapper.find('[data-test="preview-lightbox-image"]').attributes('src')).toBe(
      'data:image/jpeg;base64,BBBB',
    )
    expect(openSpy).not.toHaveBeenCalled()

    document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }))
    await flushPromises()
    expect(wrapper.find('[data-test="preview-lightbox"]').exists()).toBe(false)
  })

  it('reports a frame image error inside the lightbox', async () => {
    const wrapper = await mountPanel(
      makePreviewApi({
        getPreviewFrameImage: vi.fn().mockResolvedValue({
          ok: false,
          error: '帧已过期',
          code: 'INVALID_PARAMS',
        }),
      }),
    )

    await wrapper.find('[data-test="preview-frame-open"]').trigger('click')
    await flushPromises()

    expect(wrapper.find('[data-test="preview-lightbox-error"]').text()).toContain('帧已过期')
  })

  it('renders the app duration, clipboard and activity tabs from their endpoints', async () => {
    const clipboardText = '这是一条只在本机内存里的剪贴板文本。'
    const wrapper = await mountPanel(
      makePreviewApi({
        getPreviewClipboard: vi.fn().mockResolvedValue({
          ok: true,
          data: makePreviewClipboard({
            enabled: true,
            items: [
              {
                id: 'c1',
                ts: '2026-11-18T12:30:00+08:00',
                chars: 120,
                truncated: false,
                text: clipboardText,
              },
            ],
          }),
        }),
      }),
    )

    const apps = wrapper.find('[data-test="preview-apps"]')
    expect(apps.text()).toContain('chrome.exe')
    expect(apps.text()).toContain('1 小时 0 分')
    expect(apps.text()).toContain('最近切换')
    expect(apps.find('.preview-bar__fill').attributes('style')).toContain('62%')

    await wrapper.find('[data-test="preview-aux-tab-clipboard"]').trigger('click')
    expect(wrapper.find('[data-test="preview-clipboard-list"]').text()).toContain(clipboardText)

    await wrapper.find('[data-test="preview-aux-tab-activity"]').trigger('click')
    expect(wrapper.find('[data-test="preview-activity-idle"]').text()).toContain('12')
    expect(wrapper.findAll('.preview-activity__bucket')).toHaveLength(30)
  })

  it('shows the clipboard disabled notice when collection is turned off', async () => {
    const wrapper = await mountPanel(makePreviewApi())

    await wrapper.find('[data-test="preview-aux-tab-clipboard"]').trigger('click')

    const disabled = wrapper.find('[data-test="preview-clipboard-disabled"]')
    expect(disabled.exists()).toBe(true)
    expect(disabled.text()).toContain('已关闭（仅本机）')
    expect(wrapper.find('[data-test="preview-clipboard-list"]').exists()).toBe(false)
  })

  it('renders untrusted titles, OCR, UIA and clipboard text as text nodes, not HTML', async () => {
    const injection = '<img src=x onerror="window.__previewPwned=1">'
    const api = makePreviewApi({
      getPreviewHistory: vi.fn().mockResolvedValue({
        ok: true,
        data: makePreviewHistory([
          makePreviewFrameSummary({ id: 'f3', title: injection, textHead: injection }),
        ]),
      }),
      getPreviewFrame: vi.fn().mockResolvedValue({
        ok: true,
        data: makePreviewFrame({
          title: injection,
          text: injection,
          uia: {
            app: 'chrome.exe',
            title: injection,
            url: injection,
            elements: 3,
            chars: 10,
            truncated: false,
            elapsedMs: 1,
            detail: injection,
          },
          elementsPreview: [
            { role: 'Document', name: injection, value: injection, rect: [0, 0, 1, 1], depth: 0 },
          ],
          ocr: {
            engine: 'winsdk',
            ms: 90,
            lang: 'zh-Hans',
            chars: 40,
            truncated: false,
            text: '<script>window.__previewPwned=2</script>',
          },
        }),
      }),
      getPreviewClipboard: vi.fn().mockResolvedValue({
        ok: true,
        data: makePreviewClipboard({
          enabled: true,
          items: [
            {
              id: 'c1',
              ts: '2026-11-18T12:30:00+08:00',
              chars: 46,
              truncated: false,
              text: '<img src=x onerror="window.__previewPwned=3">',
            },
          ],
        }),
      }),
      testPreviewUia: vi.fn().mockResolvedValue({
        ok: true,
        data: makePreviewUiaSnapshot({
          app: injection,
          title: injection,
          url: injection,
          error: injection,
          nodes: [
            { role: injection, name: injection, value: injection, rect: [0, 0, 1, 1], depth: 0 },
          ],
        }),
      }),
    })
    usePreviewFakeTimers()
    const wrapper = await mountPanel(api)

    await wrapper.find('[data-test="preview-uia-test"]').trigger('click')
    await vi.advanceTimersByTimeAsync(3000)
    await flushPromises()

    expect(wrapper.find('[data-test="preview-frame-title"]').text()).toBe(injection)
    expect(wrapper.find('[data-test="preview-frame-text"]').text()).toBe(injection)
    expect(wrapper.find('[data-test="preview-uia-test-result"]').text()).toContain(injection)
    expect(wrapper.findAll('[onerror]')).toHaveLength(0)
    expect(wrapper.findAll('script')).toHaveLength(0)
    expect(wrapper.text()).toContain(injection)
    expect(wrapper.text()).toContain('<script>window.__previewPwned=2</script>')
    expect((window as unknown as { __previewPwned?: number }).__previewPwned).toBeUndefined()
  })

  it('starts polling and event subscription only while the preview section is active', async () => {
    const api = makePreviewApi()
    const unsubscribe = vi.fn()
    api.onPreviewEvent.mockReturnValue(unsubscribe)
    const wrapper = await mountPanel(api, { active: false })

    expect(api.getPreviewStatus).not.toHaveBeenCalled()
    expect(api.getPreviewHistory).not.toHaveBeenCalled()
    expect(api.onPreviewEvent).not.toHaveBeenCalled()

    await wrapper.setProps({ active: true })
    await flushPromises()

    expect(api.getPreviewStatus).toHaveBeenCalledTimes(1)
    expect(api.getPreviewHistory).toHaveBeenCalledTimes(1)
    expect(api.onPreviewEvent).toHaveBeenCalledTimes(1)

    await wrapper.setProps({ active: false })
    expect(unsubscribe).toHaveBeenCalledTimes(1)
  })

  it('refreshes history, status and the aux endpoints on the fallback cadence', async () => {
    usePreviewFakeTimers()
    const api = makePreviewApi()
    await mountPanel(api)

    expect(api.getPreviewHistory).toHaveBeenCalledTimes(1)
    expect(api.getPreviewStatus).toHaveBeenCalledTimes(1)
    expect(api.getPreviewApps).toHaveBeenCalledTimes(1)

    await vi.advanceTimersByTimeAsync(3000)
    await flushPromises()

    expect(api.getPreviewHistory).toHaveBeenCalledTimes(2)
    expect(api.getPreviewStatus).toHaveBeenCalledTimes(2)
    expect(api.getPreviewApps).toHaveBeenCalledTimes(1)

    await vi.advanceTimersByTimeAsync(3000)
    await flushPromises()

    expect(api.getPreviewHistory).toHaveBeenCalledTimes(3)
    expect(api.getPreviewApps).toHaveBeenCalledTimes(2)
  })

  it('cleans up the event subscription and timers when the panel unmounts', async () => {
    usePreviewFakeTimers()
    const api = makePreviewApi()
    const unsubscribe = vi.fn()
    api.onPreviewEvent.mockReturnValue(unsubscribe)
    const wrapper = await mountPanel(api)

    wrapper.unmount()
    untrack(wrapper)

    expect(unsubscribe).toHaveBeenCalledTimes(1)
    await vi.advanceTimersByTimeAsync(10000)
    await flushPromises()
    expect(api.getPreviewHistory).toHaveBeenCalledTimes(1)
  })
})

describe('PreviewDetailPane', () => {
  function mountPane(overrides: Record<string, unknown> = {}): VueWrapper {
    const wrapper = mount(PreviewDetailPane, {
      props: {
        detail: null,
        loading: false,
        error: null,
        emptyReason: 'no-selection',
        screenDisabled: false,
        uiaTest: null,
        uiaTestError: null,
        testingUia: false,
        windows: null,
        windowsError: null,
        ...overrides,
      },
    })
    mounted.push(wrapper)
    return wrapper
  }

  it('guides the user to pick a history row when nothing is selected', () => {
    const wrapper = mountPane()

    const empty = wrapper.find('[data-test="preview-detail-empty"]')
    expect(empty.exists()).toBe(true)
    expect(empty.text()).toContain('左侧选择一条采集记录')
    expect(empty.text()).toContain('历史列表里点任意一行')
    // 没有选中帧时 UIA 读取区仍然可用，方便先诊断再采集。
    expect(wrapper.find('[data-test="preview-uia-test"]').exists()).toBe(true)
    expect(wrapper.find('[data-test="preview-frame-open"]').exists()).toBe(false)
  })

  it('waits for the first frame and explains a disabled screen source', () => {
    const wrapper = mountPane({ emptyReason: 'no-frames', screenDisabled: true })

    const empty = wrapper.find('[data-test="preview-detail-empty"]')
    expect(empty.text()).toContain('等待采集')
    expect(empty.text()).toContain('屏幕帧采集已关闭')
  })
})
