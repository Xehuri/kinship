// @vitest-environment happy-dom
import { afterEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import type { VueWrapper } from '@vue/test-utils'
import DataPreviewPanel from '../../src/renderer/src/components/DataPreviewPanel.vue'
import PreviewDetailPane from '../../src/renderer/src/components/preview/PreviewDetailPane.vue'
import type {
  PreviewFrame,
  PreviewFrameSummary,
  PreviewOcrStatus,
  PreviewStatus,
} from '../../src/shared/types'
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
  makePreviewUploadEnabledStatus,
  makePreviewUploadErrorStatus,
  makePreviewUploadImagesStatus,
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

type PreviewTabKey =
  | 'history'
  | 'detail'
  | 'ocr'
  | 'apps'
  | 'clipboard'
  | 'activity'
  | 'settings'

const TAB_KEYS: readonly PreviewTabKey[] = [
  'history',
  'detail',
  'ocr',
  'apps',
  'clipboard',
  'activity',
  'settings',
]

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

function makeFramesByIdApi(
  frames: readonly PreviewFrameSummary[],
  frameOverrides: Partial<PreviewFrame> = {},
): PreviewApiMock {
  return makePreviewApi({
    getPreviewHistory: vi.fn().mockResolvedValue({ ok: true, data: makePreviewHistory(frames) }),
    getPreviewFrame: vi.fn((id: string) =>
      Promise.resolve({ ok: true, data: makePreviewFrame({ id, ...frameOverrides }) }),
    ),
  })
}

function statusWithOcr(patch: Partial<PreviewOcrStatus>): PreviewStatus {
  const base = makePreviewStatus()
  const ocr = base.ocr
  if (ocr === undefined) throw new Error('测试状态缺少 OCR 能力数据')
  return makePreviewStatus({ ocr: { ...ocr, ...patch } })
}

function statusWithOcrSource(patch: { enabled?: boolean; available?: boolean }): PreviewStatus {
  const base = makePreviewStatus()
  return makePreviewStatus({
    sources: { ...base.sources, ocr: { ...base.sources.ocr, ...patch } },
  })
}

/** `status.ocr.trigger` 的测试形状（共享类型落地前按本地视图构造）。 */
interface OcrTriggerFixture {
  readonly mode: 'auto' | 'always'
  readonly minChars: number
  readonly minLines: number
  readonly forceProcesses: readonly string[]
}

type OcrStatusWithTrigger = PreviewOcrStatus & { trigger?: OcrTriggerFixture }

function baseOcrStatus(): PreviewOcrStatus {
  const ocr = makePreviewStatus().ocr
  if (ocr === undefined) throw new Error('测试状态缺少 OCR 能力数据')
  return ocr
}

function statusWithOcrTrigger(trigger: OcrTriggerFixture): PreviewStatus {
  const next: OcrStatusWithTrigger = { ...baseOcrStatus(), trigger }
  return makePreviewStatus({ ocr: next })
}

/** 模拟旧引擎：`status.ocr.trigger` 缺失（能力探测应按不支持降级）。 */
function statusWithoutOcrTrigger(): PreviewStatus {
  const next: OcrStatusWithTrigger = { ...baseOcrStatus() }
  delete next.trigger
  return makePreviewStatus({ ocr: next })
}

/** `ocr.trigger` 的原始形状：门槛字段可缺失（旧引擎/异常数据）。 */
interface OcrTriggerRaw {
  readonly mode: 'auto' | 'always'
  readonly minChars?: number
  readonly minLines?: number
  readonly forceProcesses: readonly string[]
}

/** 模拟旧状态：`ocr.trigger` 存在但缺少 minChars/minLines（表单应按默认 0 / 7 兜底）。 */
function statusWithMissingOcrThresholds(): PreviewStatus {
  const next = {
    ...baseOcrStatus(),
    trigger: { mode: 'auto', forceProcesses: [] } as OcrTriggerRaw,
  } as OcrStatusWithTrigger
  return makePreviewStatus({ ocr: next })
}

/** 模拟旧引擎：`status.upload` 缺失（能力探测应按不支持隐藏整组）。 */
function statusWithoutUpload(): PreviewStatus {
  const next = { ...makePreviewStatus() }
  delete next.upload
  return next
}

/**
 * 模拟旧引擎/旧桥接：`status.upload` 在，但缺 `imagesEnqueued`/`lastImageAt`
 * （能力探测应按不支持隐藏整组截图控件）。
 */
function statusWithoutImageUpload(): PreviewStatus {
  const raw: Record<string, unknown> = { ...makePreviewUploadEnabledStatus() }
  delete raw.imagesEnqueued
  delete raw.lastImageAt
  const upload = raw as unknown as NonNullable<PreviewStatus['upload']>
  return makePreviewStatus({ upload })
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

async function switchTab(wrapper: VueWrapper, key: PreviewTabKey): Promise<void> {
  await wrapper.find(`[data-test="preview-tab-${key}"]`).trigger('click')
  await flushPromises()
}

function panelOf(wrapper: VueWrapper, key: PreviewTabKey) {
  return wrapper.find(`[data-test="preview-panel-${key}"]`)
}

function expectOnlyPanel(wrapper: VueWrapper, active: PreviewTabKey): void {
  for (const key of TAB_KEYS) {
    expect(panelOf(wrapper, key).exists()).toBe(key === active)
  }
  expect(wrapper.find(`[data-test="preview-tab-${active}"]`).attributes('aria-selected')).toBe(
    'true',
  )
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

describe('DataPreviewPanel 结构', () => {
  it('渲染工具条与七个标签，默认停在采集历史', async () => {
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
    expect(counts).toContain('3')
    expect(counts).toContain('结构化')
    expect(counts).toContain('7')
    expect(counts).toContain('合并')
    expect(counts).toContain('2')
    expect(counts).toContain('跳过')
    expect(counts).toContain('9')

    const tablist = wrapper.find('[data-test="preview-tabs"]')
    expect(tablist.exists()).toBe(true)
    expect(tablist.attributes('role')).toBe('tablist')
    for (const key of TAB_KEYS) {
      expect(wrapper.find(`[data-test="preview-tab-${key}"]`).exists()).toBe(true)
    }
    expectOnlyPanel(wrapper, 'history')
    expect(panelOf(wrapper, 'history').attributes('role')).toBe('tabpanel')
    expect(panelOf(wrapper, 'history').attributes('aria-labelledby')).toBe('preview-tab-history')

    const items = historyItems(wrapper)
    expect(items).toHaveLength(1)
    expect(items[0]?.attributes('data-frame-id')).toBe('f3')
    expect(items[0]?.text()).toContain('chrome.exe')
    expect(items[0]?.text()).toContain('页面标题')
    expect(items[0]?.text()).toContain('第一行文本摘要')
    expect(items[0]?.text()).toContain('字')

    // 「更多设置」内联展开区已删除，设置项全部移进「采集设置」面板。
    expect(wrapper.find('[data-test="preview-advanced-toggle"]').exists()).toBe(false)
    expect(wrapper.find('[data-test="preview-advanced"]').exists()).toBe(false)
    expect(wrapper.find('[data-test="preview-capture-mode"]').exists()).toBe(false)
  })

  it('在七个标签之间切换时只保留当前面板', async () => {
    const api = makePreviewApi()
    const wrapper = await mountPanel(api)

    await switchTab(wrapper, 'detail')
    expectOnlyPanel(wrapper, 'detail')
    expect(wrapper.find('[data-test="preview-detail"]').exists()).toBe(true)
    expect(wrapper.find('[data-test="preview-frame-app"]').text()).toBe('chrome.exe')
    expect(wrapper.find('[data-test="preview-frame-title"]').text()).toBe('页面标题')
    expect(wrapper.find('[data-test="preview-detail-tab-text"]').exists()).toBe(true)
    expect(wrapper.find('[data-test="preview-detail-tab-ocr"]').exists()).toBe(true)
    expect(wrapper.find('[data-test="preview-detail-tab-elements"]').exists()).toBe(true)
    expect(api.getPreviewFrame).toHaveBeenLastCalledWith('f3')

    await switchTab(wrapper, 'ocr')
    expectOnlyPanel(wrapper, 'ocr')
    expect(wrapper.find('[data-test="preview-ocr"]').exists()).toBe(true)
    expect(wrapper.find('[data-test="preview-ocr-status"]').text()).toContain('实际引擎：winsdk')

    await switchTab(wrapper, 'apps')
    expectOnlyPanel(wrapper, 'apps')
    expect(wrapper.find('[data-test="preview-apps"]').text()).toContain('chrome.exe')

    await switchTab(wrapper, 'clipboard')
    expectOnlyPanel(wrapper, 'clipboard')
    expect(wrapper.find('[data-test="preview-clipboard-disabled"]').exists()).toBe(true)

    await switchTab(wrapper, 'activity')
    expectOnlyPanel(wrapper, 'activity')
    expect(wrapper.find('[data-test="preview-activity-chart"]').exists()).toBe(true)

    await switchTab(wrapper, 'settings')
    expectOnlyPanel(wrapper, 'settings')
    // 上传默认关闭：隐私提示标题写「默认仅本机」，不写死「不上传」。
    expect(wrapper.find('[data-test="preview-privacy"]').text()).toContain('默认仅本机')
    expect(wrapper.find('[data-test="preview-capture-mode"]').exists()).toBe(true)
    expect(wrapper.find('[data-test="preview-interval"]').exists()).toBe(true)
    expect(wrapper.find('[data-test="preview-ocr-engine"]').exists()).toBe(true)

    await switchTab(wrapper, 'history')
    expectOnlyPanel(wrapper, 'history')
    expect(historyItems(wrapper)).toHaveLength(1)
  })
})

describe('数据预览工具条与历史', () => {
  it('显示设置面板里的数据源状态与 OCR 引擎原因', async () => {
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

    await switchTab(wrapper, 'settings')

    expect(wrapper.find('[data-test="preview-source-note-ocr"]').text()).toContain(
      '不可用：缺少 Windows OCR 组件',
    )
    expect(wrapper.find('[data-test="preview-source-note-screen"]').text()).toContain('可用')
    expect(wrapper.find('[data-test="preview-source-note-apps"]').text()).toContain('已关闭')
    expect(wrapper.find('[data-test="preview-ocr-engine-note"]').text()).toContain('不可用')
  })

  it('在第一次历史响应前显示加载占位', async () => {
    const api = makePreviewApi({
      getPreviewHistory: vi.fn().mockReturnValue(new Promise(() => undefined)),
    })
    const wrapper = await mountPanel(api)

    expect(wrapper.find('[data-test="preview-history-loading"]').exists()).toBe(true)
    expect(wrapper.find('[data-test="preview-history-list"]').exists()).toBe(false)
    expect(wrapper.find('[data-test="preview-history-empty"]').exists()).toBe(false)
  })

  it('默认选中最新帧，点历史行后自动切到记录详情，返回历史可继续回看', async () => {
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
    expect(historyItems(wrapper)[0]?.classes()).toContain('is-selected')

    await historyItems(wrapper)[1]?.trigger('click')
    await flushPromises()

    expectOnlyPanel(wrapper, 'detail')
    expect(api.getPreviewFrame).toHaveBeenLastCalledWith('f2')
    expect(wrapper.find('[data-test="preview-frame-title"]').text()).toBe('帧 f2')

    await wrapper.find('[data-test="preview-detail-back"]').trigger('click')
    await flushPromises()

    expectOnlyPanel(wrapper, 'history')
    expect(historyItems(wrapper)[1]?.classes()).toContain('is-selected')
    expect(wrapper.find('[data-test="preview-follow-latest"]').attributes('aria-checked')).toBe(
      'false',
    )

    await wrapper.find('[data-test="preview-follow-latest"]').trigger('click')
    await flushPromises()

    expect(wrapper.find('[data-test="preview-follow-latest"]').attributes('aria-checked')).toBe('true')
    expect(api.getPreviewFrame).toHaveBeenLastCalledWith('f1')
  })

  it('详情面板在结构化文本、OCR 文本和元素表之间切换', async () => {
    const wrapper = await mountPanel(makePreviewApi())
    await switchTab(wrapper, 'detail')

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

  it('元素表最多 40 行，并给出文本、OCR、元素空态', async () => {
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
    await switchTab(wrapper, 'detail')

    expect(wrapper.findAll('[data-test="preview-detail-elements"] tbody tr')).toHaveLength(40)
    expect(wrapper.find('[data-test="preview-frame-text-empty"]').exists()).toBe(true)
    expect(wrapper.find('[data-test="preview-detail-ocr-empty"]').exists()).toBe(true)
    expect(wrapper.find('[data-test="preview-detail-ocr"]').text()).toContain('没有 OCR 数据')
  })

  it('引擎还没有帧时各面板显示空态', async () => {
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

    await switchTab(wrapper, 'detail')
    const empty = wrapper.find('[data-test="preview-detail-empty"]')
    expect(empty.exists()).toBe(true)
    expect(empty.text()).toContain('等待采集')
    expect(wrapper.find('[data-test="preview-frame-empty"]').text()).toBe('等待采集…')

    await switchTab(wrapper, 'clipboard')
    expect(wrapper.find('[data-test="preview-clipboard-empty"]').exists()).toBe(true)

    await switchTab(wrapper, 'activity')
    expect(wrapper.find('[data-test="preview-activity"]').text()).toContain('暂无活跃度记录')

    await switchTab(wrapper, 'apps')
    expect(wrapper.find('[data-test="preview-apps"]').text()).toContain('今天还没有应用使用记录')

    expect(api.getPreviewFrame).not.toHaveBeenCalled()
  })

  it('立即采集一帧，并原样显示引擎拒绝与 IPC 失败原因', async () => {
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

  it('实时帧插到历史头部并跟随最新一帧', async () => {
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
    expect(wrapper.find('[data-test="preview-realtime-badge"]').attributes('data-state')).toBe('live')

    await switchTab(wrapper, 'detail')
    expect(wrapper.find('[data-test="preview-frame-title"]').text()).toBe('帧 f8')
    await switchTab(wrapper, 'history')

    // 用户手动点回旧帧后不再跟随最新。
    await historyItems(wrapper)[1]?.trigger('click')
    await flushPromises()
    await switchTab(wrapper, 'history')

    emit(makePreviewFrameSummary({ id: 'f9', title: '又一帧' }))
    await flushPromises()

    expect(historyItems(wrapper)[0]?.attributes('data-frame-id')).toBe('f9')
    expect(api.getPreviewFrame).not.toHaveBeenCalledWith('f9')
    expect(historyItems(wrapper)[1]?.attributes('data-frame-id')).toBe('f8')
    expect(historyItems(wrapper)[2]?.classes()).toContain('is-selected')
  })

  it('十秒没有实时事件后把徽标改回等待事件', async () => {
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

  it('「查看日志」按钮向父组件抛 open-logs 事件', async () => {
    const wrapper = await mountPanel(makePreviewApi())

    await wrapper.find('[data-test="preview-open-logs"]').trigger('click')

    expect(wrapper.emitted('open-logs')).toHaveLength(1)
  })
})

describe('数据预览设置面板', () => {
  it('保存开关与下拉选择，并在工具条显示保存状态', async () => {
    const api = makePreviewApi()
    const wrapper = await mountPanel(api)

    await wrapper.find('[data-test="preview-enabled"]').trigger('click')
    await flushPromises()
    expect(api.savePreviewConfig).toHaveBeenLastCalledWith({ enabled: false })

    await switchTab(wrapper, 'settings')
    await wrapper.find('[data-test="preview-source-screen"]').trigger('click')
    await flushPromises()
    expect(api.savePreviewConfig).toHaveBeenLastCalledWith({ sources: { screen: false } })
    expect(wrapper.find('[data-test="preview-save-message"]').text()).toContain('已保存')

    await wrapper.find('[data-test="preview-capture-mode"]').setValue('interval')
    await flushPromises()
    expect(api.savePreviewConfig).toHaveBeenLastCalledWith({ captureMode: 'interval' })

    await wrapper.find('[data-test="preview-ocr-engine"]').setValue('tesseract')
    await flushPromises()
    expect(api.savePreviewConfig).toHaveBeenLastCalledWith({ ocrEngine: 'tesseract' })

    expect(wrapper.find('[data-test="preview-dirty"]').exists()).toBe(false)
    expect(wrapper.find('[data-test="preview-save"]').exists()).toBe(false)
  })

  it('间隔输入防抖提交，并只在引擎支持时带上保留帧数', async () => {
    usePreviewFakeTimers()
    const status = makePreviewStatus({ maxFrames: 20 })
    const api = makePreviewApi({
      getPreviewStatus: vi.fn().mockResolvedValue({ ok: true, data: status }),
    })
    const wrapper = await mountPanel(api)
    await switchTab(wrapper, 'settings')

    expect(wrapper.find('[data-test="preview-max-frames"]').exists()).toBe(true)

    // 兜底间隔 hint 说明：事件模式下空闲兜底只在画面明显变化时才落帧。
    expect(panelOf(wrapper, 'settings').text()).toContain(
      '范围 5-600 秒；事件模式下是无触发时的兜底间隔，并且只在画面有明显变化时才落帧。',
    )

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

  it('非法间隔留在本地不提交，并在设置面板内提示', async () => {
    usePreviewFakeTimers()
    const api = makePreviewApi()
    const wrapper = await mountPanel(api)
    await switchTab(wrapper, 'settings')

    await wrapper.find('[data-test="preview-interval"]').setValue('3')

    await vi.advanceTimersByTimeAsync(600)
    await flushPromises()

    expect(api.savePreviewConfig).not.toHaveBeenCalled()
    expect(panelOf(wrapper, 'settings').text()).toContain('采集间隔需在 5-600 之间')
  })

  it('引擎不提供保留帧数时隐藏该字段', async () => {
    const wrapper = await mountPanel(makePreviewApi())
    await switchTab(wrapper, 'settings')

    expect(wrapper.find('[data-test="preview-max-frames"]').exists()).toBe(false)
    expect(wrapper.find('[data-test="preview-ocr-engine"]').exists()).toBe(true)
    expect(wrapper.find('[data-test="preview-interval"]').exists()).toBe(true)
  })

  it('保存失败时在工具条状态行报错', async () => {
    const api = makePreviewApi({
      savePreviewConfig: vi.fn().mockResolvedValue({ ok: false, error: '采集端未响应' }),
    })
    const wrapper = await mountPanel(api)
    await switchTab(wrapper, 'settings')

    await wrapper.find('[data-test="preview-source-screen"]').trigger('click')
    await flushPromises()

    const message = wrapper.find('[data-test="preview-save-message"]')
    expect(message.text()).toContain('保存失败：采集端未响应')
    expect(message.attributes('data-tone')).toBe('danger')
  })

  it('引擎状态到达前禁用全部控件', async () => {
    const api = makePreviewApi({
      getPreviewStatus: vi.fn().mockReturnValue(new Promise(() => undefined)),
    })
    const wrapper = await mountPanel(api)
    await switchTab(wrapper, 'settings')

    expect(wrapper.find('[data-test="preview-enabled"]').attributes('disabled')).toBeDefined()
    expect(wrapper.find('[data-test="preview-capture-now"]').attributes('disabled')).toBeDefined()
    expect(wrapper.find('[data-test="preview-capture-mode"]').attributes('disabled')).toBeDefined()
    expect(wrapper.find('[data-test="preview-source-screen"]').attributes('disabled')).toBeDefined()
    expect(wrapper.find('[data-test="preview-interval"]').attributes('disabled')).toBeDefined()
    expect(wrapper.find('[data-test="preview-ocr-engine"]').attributes('disabled')).toBeDefined()
  })
})

describe('数据预览 OCR 触发条件设置', () => {
  it('在采集设置里渲染四项触发条件控件并回填服务端配置', async () => {
    const api = makePreviewApi({
      getPreviewStatus: vi.fn().mockResolvedValue({
        ok: true,
        data: statusWithOcrTrigger({
          mode: 'always',
          minChars: 120,
          minLines: 5,
          forceProcesses: ['chrome.exe', 'code.exe'],
        }),
      }),
    })
    const wrapper = await mountPanel(api)
    await switchTab(wrapper, 'settings')

    const panelText = panelOf(wrapper, 'settings').text()
    expect(panelText).toContain('OCR 触发条件')
    expect(panelText).toContain('自动模式下满足任一条件就跑 OCR')

    const mode = wrapper.find('[data-test="preview-ocr-trigger-mode"]')
    expect(mode.exists()).toBe(true)
    expect((mode.element as HTMLSelectElement).value).toBe('always')
    const modeLabels = mode.findAll('option').map((option) => option.text())
    expect(modeLabels).toEqual(['自动（文本优先）', '总是 OCR（每帧都跑）'])

    const minChars = wrapper.find('[data-test="preview-ocr-min-chars"]')
    expect((minChars.element as HTMLInputElement).value).toBe('120')
    expect(minChars.attributes('min')).toBe('0')
    expect(minChars.attributes('max')).toBe('4000')

    const minLines = wrapper.find('[data-test="preview-ocr-min-lines"]')
    expect((minLines.element as HTMLInputElement).value).toBe('5')
    expect(minLines.attributes('min')).toBe('0')
    expect(minLines.attributes('max')).toBe('400')

    const force = wrapper.find('[data-test="preview-ocr-force-processes"]')
    expect(force.exists()).toBe(true)
    expect((force.element as HTMLInputElement).value).toBe('chrome.exe, code.exe')
  })

  it('策略下拉立即提交，数字 600ms 防抖，强制进程文本框 700ms 防抖', async () => {
    usePreviewFakeTimers()
    const api = makePreviewApi()
    const wrapper = await mountPanel(api)
    await switchTab(wrapper, 'settings')

    await wrapper.find('[data-test="preview-ocr-trigger-mode"]').setValue('always')
    await flushPromises()
    expect(api.savePreviewConfig).toHaveBeenLastCalledWith({ ocrTriggerMode: 'always' })

    await wrapper.find('[data-test="preview-ocr-min-chars"]').setValue('120')
    await wrapper.find('[data-test="preview-ocr-min-lines"]').setValue('5')
    expect(api.savePreviewConfig).toHaveBeenCalledTimes(1)

    await vi.advanceTimersByTimeAsync(600)
    await flushPromises()
    expect(api.savePreviewConfig).toHaveBeenCalledTimes(2)
    expect(api.savePreviewConfig).toHaveBeenLastCalledWith({ ocrMinChars: 120, ocrMinLines: 5 })

    await wrapper
      .find('[data-test="preview-ocr-force-processes"]')
      .setValue('chrome.exe, Code.exe  notepad.exe')
    await vi.advanceTimersByTimeAsync(600)
    await flushPromises()
    expect(api.savePreviewConfig).toHaveBeenCalledTimes(2)

    await vi.advanceTimersByTimeAsync(100)
    await flushPromises()
    expect(api.savePreviewConfig).toHaveBeenCalledTimes(3)
    expect(api.savePreviewConfig).toHaveBeenLastCalledWith({
      ocrForceProcesses: ['chrome.exe', 'Code.exe', 'notepad.exe'],
    })
  })

  it('强制进程按逗号/空白切分后最多提交 20 项', async () => {
    usePreviewFakeTimers()
    const api = makePreviewApi()
    const wrapper = await mountPanel(api)
    await switchTab(wrapper, 'settings')

    const names = Array.from({ length: 25 }, (_, index) => `app-${index}.exe`)
    await wrapper.find('[data-test="preview-ocr-force-processes"]').setValue(names.join(','))
    await vi.advanceTimersByTimeAsync(700)
    await flushPromises()

    const patch = api.savePreviewConfig.mock.calls.at(-1)?.[0] as {
      ocrForceProcesses?: readonly string[]
    }
    expect(patch.ocrForceProcesses).toHaveLength(20)
    expect(patch.ocrForceProcesses?.[0]).toBe('app-0.exe')
    expect(patch.ocrForceProcesses?.[19]).toBe('app-19.exe')
  })

  it('非法的最少字符数/行数不提交，并在设置面板就地提示', async () => {
    usePreviewFakeTimers()
    const api = makePreviewApi()
    const wrapper = await mountPanel(api)
    await switchTab(wrapper, 'settings')

    await wrapper.find('[data-test="preview-ocr-min-chars"]').setValue('5000')
    await vi.advanceTimersByTimeAsync(600)
    await flushPromises()

    expect(api.savePreviewConfig).not.toHaveBeenCalled()
    expect(panelOf(wrapper, 'settings').text()).toContain('最少字符数需在 0-4000 之间')

    await wrapper.find('[data-test="preview-ocr-min-chars"]').setValue('100')
    await wrapper.find('[data-test="preview-ocr-min-lines"]').setValue('500')
    await vi.advanceTimersByTimeAsync(600)
    await flushPromises()

    expect(api.savePreviewConfig).not.toHaveBeenCalled()
    expect(panelOf(wrapper, 'settings').text()).toContain('最少行数需在 0-400 之间')
  })

  it('旧引擎缺少 status.ocr.trigger 时整组隐藏', async () => {
    const wrapper = await mountPanel(
      makePreviewApi({
        getPreviewStatus: vi.fn().mockResolvedValue({ ok: true, data: statusWithoutOcrTrigger() }),
      }),
    )
    await switchTab(wrapper, 'settings')

    for (const testId of [
      'preview-ocr-trigger-mode',
      'preview-ocr-min-chars',
      'preview-ocr-min-lines',
      'preview-ocr-force-processes',
    ]) {
      expect(wrapper.find(`[data-test="${testId}"]`).exists()).toBe(false)
    }
    expect(panelOf(wrapper, 'settings').text()).not.toContain('OCR 触发条件')
    expect(wrapper.find('[data-test="preview-ocr-engine"]').exists()).toBe(true)
  })

  it('OCR 触发门槛默认值改为 0 字 / 7 行，服务端缺字段时同样兜底', async () => {
    const defaults = await mountPanel(makePreviewApi())
    await switchTab(defaults, 'settings')

    const defaultChars = defaults.find('[data-test="preview-ocr-min-chars"]')
    const defaultLines = defaults.find('[data-test="preview-ocr-min-lines"]')
    expect((defaultChars.element as HTMLInputElement).value).toBe('0')
    expect((defaultLines.element as HTMLInputElement).value).toBe('7')

    const legacy = await mountPanel(
      makePreviewApi({
        getPreviewStatus: vi.fn().mockResolvedValue({
          ok: true,
          data: statusWithMissingOcrThresholds(),
        }),
      }),
    )
    await switchTab(legacy, 'settings')

    const legacyChars = legacy.find('[data-test="preview-ocr-min-chars"]')
    const legacyLines = legacy.find('[data-test="preview-ocr-min-lines"]')
    expect((legacyChars.element as HTMLInputElement).value).toBe('0')
    expect((legacyLines.element as HTMLInputElement).value).toBe('7')
  })
})

describe('数据预览上传到服务器设置', () => {
  it('渲染上传开关与关闭态状态行，点击立即下发 uploadEnabled', async () => {
    const api = makePreviewApi({
      savePreviewConfig: vi.fn().mockResolvedValue({
        ok: true,
        data: makePreviewStatus({ upload: makePreviewUploadEnabledStatus() }),
      }),
    })
    const wrapper = await mountPanel(api)
    await switchTab(wrapper, 'settings')

    const toggle = wrapper.find('[data-test="preview-upload-enabled"]')
    expect(toggle.exists()).toBe(true)
    expect(toggle.attributes('aria-checked')).toBe('false')
    expect(toggle.attributes('aria-label')).toBe('上传到服务器')

    const panelText = panelOf(wrapper, 'settings').text()
    expect(panelText).toContain('上传到服务器')
    expect(panelText).toContain('默认关闭。开启后把每次采集的文本与元数据上传到服务器。')
    expect(panelText).toContain('只上传文本与元数据')
    expect(panelText).toContain('截图默认不上传')

    // 上传总开关关闭：截图开关可见但禁用，质量下拉禁用，下方给开启提示。
    expect(wrapper.find('[data-test="preview-upload-images"]').attributes('aria-checked')).toBe(
      'false',
    )
    expect(wrapper.find('[data-test="preview-upload-images"]').attributes('disabled')).toBe('')
    expect(wrapper.find('[data-test="preview-upload-image-quality"]').attributes('disabled')).toBe(
      '',
    )
    expect(wrapper.find('[data-test="preview-upload-images-gate"]').text()).toBe(
      '先开启上传到服务器',
    )

    const statusLine = wrapper.find('[data-test="preview-upload-status"]')
    expect(statusLine.text()).toBe('未开启上传；数据只在本机内存。')
    expect(statusLine.attributes('data-tone')).toBe('neutral')

    await toggle.trigger('click')
    await flushPromises()

    expect(api.savePreviewConfig).toHaveBeenLastCalledWith({ uploadEnabled: true })
    // 保存成功后按引擎返回状态回填：开关切到开启、状态行显示计数。
    expect(wrapper.find('[data-test="preview-upload-enabled"]').attributes('aria-checked')).toBe(
      'true',
    )
    // 总开关开启后截图开关解禁（截图本身仍默认关闭）。
    expect(wrapper.find('[data-test="preview-upload-images"]').attributes('disabled')).toBeUndefined()
    expect(wrapper.find('[data-test="preview-upload-images-gate"]').exists()).toBe(false)
    // 截图开关仍关闭，质量下拉继续禁用。
    expect(wrapper.find('[data-test="preview-upload-image-quality"]').attributes('disabled')).toBe(
      '',
    )
    expect(wrapper.find('[data-test="preview-upload-status"]').attributes('data-tone')).toBe('ok')
  })

  it('状态行三态：关闭 / 正常 / 最近错误', async () => {
    const closed = await mountPanel(makePreviewApi())
    await switchTab(closed, 'settings')
    expect(closed.find('[data-test="preview-upload-status"]').text()).toBe(
      '未开启上传；数据只在本机内存。',
    )

    const running = await mountPanel(
      makePreviewApi({
        getPreviewStatus: vi.fn().mockResolvedValue({
          ok: true,
          data: makePreviewStatus({ upload: makePreviewUploadEnabledStatus() }),
        }),
      }),
    )
    await switchTab(running, 'settings')
    const normal = running.find('[data-test="preview-upload-status"]')
    expect(normal.text()).toBe(
      '已上传 12 帧 · 队列 2 条 · 最近 2026-11-25T11:20:03+08:00 · 截图 0 张',
    )
    expect(normal.attributes('data-tone')).toBe('ok')

    const failing = await mountPanel(
      makePreviewApi({
        getPreviewStatus: vi.fn().mockResolvedValue({
          ok: true,
          data: makePreviewStatus({ upload: makePreviewUploadErrorStatus() }),
        }),
      }),
    )
    await switchTab(failing, 'settings')
    const broken = failing.find('[data-test="preview-upload-status"]')
    expect(broken.text()).toBe(
      '已上传 12 帧 · 队列 2 条 · 最近 2026-11-25T11:20:03+08:00 · 截图 0 张 · 最近错误：连接服务器超时',
    )
    expect(broken.attributes('data-tone')).toBe('danger')
  })

  it('开启但还没上传成功时最近时间显示破折号', async () => {
    const wrapper = await mountPanel(
      makePreviewApi({
        getPreviewStatus: vi.fn().mockResolvedValue({
          ok: true,
          data: makePreviewStatus({
            upload: makePreviewUploadEnabledStatus({ pending: 3, lastUploadAt: '' }),
          }),
        }),
      }),
    )
    await switchTab(wrapper, 'settings')

    expect(wrapper.find('[data-test="preview-upload-status"]').text()).toBe(
      '已上传 12 帧 · 队列 3 条 · 最近 — · 截图 0 张',
    )
  })

  it('旧引擎没有 status.upload 时整组隐藏', async () => {
    const wrapper = await mountPanel(
      makePreviewApi({
        getPreviewStatus: vi.fn().mockResolvedValue({ ok: true, data: statusWithoutUpload() }),
      }),
    )
    await switchTab(wrapper, 'settings')

    expect(wrapper.find('[data-test="preview-upload-enabled"]').exists()).toBe(false)
    expect(wrapper.find('[data-test="preview-upload-status"]').exists()).toBe(false)
    expect(panelOf(wrapper, 'settings').text()).not.toContain('上传到服务器')
  })

  it('截图开关与质量下拉：默认关闭/full，改动立即下发对应 patch', async () => {
    const api = makePreviewApi({
      getPreviewStatus: vi.fn().mockResolvedValue({
        ok: true,
        data: makePreviewStatus({ upload: makePreviewUploadEnabledStatus() }),
      }),
      savePreviewConfig: vi.fn().mockResolvedValue({
        ok: true,
        data: makePreviewStatus({ upload: makePreviewUploadEnabledStatus() }),
      }),
    })
    const wrapper = await mountPanel(api)
    await switchTab(wrapper, 'settings')

    const imagesToggle = wrapper.find('[data-test="preview-upload-images"]')
    expect(imagesToggle.attributes('aria-label')).toBe('上传截图')
    expect(imagesToggle.attributes('aria-checked')).toBe('false')
    expect(imagesToggle.attributes('disabled')).toBeUndefined()

    const panelText = panelOf(wrapper, 'settings').text()
    expect(panelText).toContain('上传截图')
    expect(panelText).toContain(
      '保存到服务端 daily/<日期>/screenshots/（与 audio、pc_preview.jsonl 同级）',
    )
    // 截图跟事件帧走；只有事件模式下的空闲兜底帧不附截图（固定间隔照常附图）。
    expect(panelText).toContain(
      '截图跟随窗口切换、焦点变化、画面变化等事件帧；事件模式下空闲兜底帧不附截图',
    )

    const quality = wrapper.find('[data-test="preview-upload-image-quality"]')
    expect((quality.element as HTMLSelectElement).value).toBe('full')
    expect(quality.findAll('option').map((option) => option.text())).toEqual([
      '原图（1280 宽，约 80–150 KB/帧）',
      '缩略图（800 宽，约 40–70 KB/帧）',
    ])
    // 截图开关关闭时质量下拉不可用。
    expect(quality.attributes('disabled')).toBe('')

    await imagesToggle.trigger('click')
    await flushPromises()

    expect(api.savePreviewConfig).toHaveBeenLastCalledWith({ uploadImagesEnabled: true })
    expect(wrapper.find('[data-test="preview-upload-images"]').attributes('aria-checked')).toBe(
      'true',
    )
    expect(
      wrapper.find('[data-test="preview-upload-image-quality"]').attributes('disabled'),
    ).toBeUndefined()

    await wrapper.find('[data-test="preview-upload-image-quality"]').setValue('thumb')
    await flushPromises()

    expect(api.savePreviewConfig).toHaveBeenLastCalledWith({ uploadImageQuality: 'thumb' })
  })

  it('截图开关与质量从 status.upload 回显回填；缺字段时默认 false/full', async () => {
    const echoed = await mountPanel(
      makePreviewApi({
        getPreviewStatus: vi.fn().mockResolvedValue({
          ok: true,
          data: makePreviewStatus({
            upload: makePreviewUploadImagesStatus({ uploadImageQuality: 'thumb' }),
          }),
        }),
      }),
    )
    await switchTab(echoed, 'settings')

    expect(echoed.find('[data-test="preview-upload-images"]').attributes('aria-checked')).toBe(
      'true',
    )
    expect(
      (echoed.find('[data-test="preview-upload-image-quality"]').element as HTMLSelectElement).value,
    ).toBe('thumb')

    const fallback = await mountPanel(
      makePreviewApi({
        getPreviewStatus: vi.fn().mockResolvedValue({
          ok: true,
          data: makePreviewStatus({ upload: makePreviewUploadEnabledStatus() }),
        }),
      }),
    )
    await switchTab(fallback, 'settings')

    expect(fallback.find('[data-test="preview-upload-images"]').attributes('aria-checked')).toBe(
      'false',
    )
    expect(
      (fallback.find('[data-test="preview-upload-image-quality"]').element as HTMLSelectElement)
        .value,
    ).toBe('full')
  })

  it('旧引擎没有 imagesEnqueued 时整组截图控件隐藏、状态行不含截图', async () => {
    const wrapper = await mountPanel(
      makePreviewApi({
        getPreviewStatus: vi.fn().mockResolvedValue({ ok: true, data: statusWithoutImageUpload() }),
      }),
    )
    await switchTab(wrapper, 'settings')

    expect(wrapper.find('[data-test="preview-upload-enabled"]').exists()).toBe(true)
    expect(wrapper.find('[data-test="preview-upload-images"]').exists()).toBe(false)
    expect(wrapper.find('[data-test="preview-upload-image-quality"]').exists()).toBe(false)
    expect(wrapper.find('[data-test="preview-upload-images-gate"]').exists()).toBe(false)
    // 旧引擎连截图目录与开启提示都不该出现。
    expect(panelOf(wrapper, 'settings').text()).not.toContain('保存到服务端 daily/')
    expect(panelOf(wrapper, 'settings').text()).not.toContain('先开启上传到服务器')
    expect(wrapper.find('[data-test="preview-upload-status"]').text()).toBe(
      '已上传 12 帧 · 队列 2 条 · 最近 2026-11-25T11:20:03+08:00',
    )
  })

  it('状态行显示截图数与最近截图时间，无最近截图时省略', async () => {
    const withRecent = await mountPanel(
      makePreviewApi({
        getPreviewStatus: vi.fn().mockResolvedValue({
          ok: true,
          data: makePreviewStatus({ upload: makePreviewUploadImagesStatus() }),
        }),
      }),
    )
    await switchTab(withRecent, 'settings')

    expect(withRecent.find('[data-test="preview-upload-status"]').text()).toBe(
      '已上传 12 帧 · 队列 2 条 · 最近 2026-11-25T11:20:03+08:00 · 截图 5 张 · 最近截图 2026-11-25T11:20:05+08:00',
    )

    const noRecent = await mountPanel(
      makePreviewApi({
        getPreviewStatus: vi.fn().mockResolvedValue({
          ok: true,
          data: makePreviewStatus({
            upload: makePreviewUploadImagesStatus({ lastImageAt: '' }),
          }),
        }),
      }),
    )
    await switchTab(noRecent, 'settings')

    expect(noRecent.find('[data-test="preview-upload-status"]').text()).toBe(
      '已上传 12 帧 · 队列 2 条 · 最近 2026-11-25T11:20:03+08:00 · 截图 5 张',
    )
  })

  it('隐私提示标题随上传开关切换，兜底文案不再承诺不上传', async () => {
    const off = await mountPanel(
      makePreviewApi({
        getPreviewStatus: vi.fn().mockResolvedValue({
          ok: true,
          data: makePreviewStatus({ privacy: '' }),
        }),
      }),
    )
    await switchTab(off, 'settings')

    const offNotice = off.find('[data-test="preview-privacy"]')
    expect(offNotice.text()).toContain('默认仅本机')
    expect(offNotice.text()).not.toContain('上传已开启')
    expect(offNotice.text()).toContain(
      '屏幕帧、结构化文本、OCR、应用时长、剪贴板与活跃度默认只保存在本机内存；开启上传后只上传文本与元数据，截图默认不上传（需在上方「上传截图」里单独开启）；所有数据都不写入磁盘。',
    )

    const on = await mountPanel(
      makePreviewApi({
        getPreviewStatus: vi.fn().mockResolvedValue({
          ok: true,
          data: makePreviewStatus({ privacy: '', upload: makePreviewUploadEnabledStatus() }),
        }),
      }),
    )
    await switchTab(on, 'settings')

    const onNotice = on.find('[data-test="preview-privacy"]')
    expect(onNotice.text()).toContain('上传已开启（仅文本）')
    expect(onNotice.text()).not.toContain('默认仅本机')

    // 截图上传也开启时，隐私标题不能再写「仅文本」。
    const withImages = await mountPanel(
      makePreviewApi({
        getPreviewStatus: vi.fn().mockResolvedValue({
          ok: true,
          data: makePreviewStatus({ privacy: '', upload: makePreviewUploadImagesStatus() }),
        }),
      }),
    )
    await switchTab(withImages, 'settings')

    expect(withImages.find('[data-test="preview-privacy"]').text()).toContain(
      '上传已开启（文本与截图）',
    )
  })
})

describe('数据预览 OCR 文本面板', () => {
  const longOcrText = '很长的屏幕文字。'.repeat(600)

  function ocrFrame(id: string, overrides: Partial<PreviewFrame> = {}): PreviewApiMock {
    return makePreviewApi({
      getPreviewHistory: vi.fn().mockResolvedValue({
        ok: true,
        data: makePreviewHistory([
          makePreviewFrameSummary({
            id,
            ts: '2026-11-18T12:31:00',
            ocrEngine: 'winsdk',
            ocrChars: longOcrText.length,
            ocrMs: 188,
          }),
          makePreviewFrameSummary({ id: 'no-ocr', ts: '2026-11-18T12:30:00', ocrChars: 0 }),
        ]),
      }),
      getPreviewFrame: vi.fn((requested: string) =>
        Promise.resolve({
          ok: true,
          data: makePreviewFrame({
            id: requested,
            ocr: {
              engine: 'winsdk',
              ms: 188,
              lang: 'zh-Hans',
              chars: longOcrText.length,
              truncated: true,
              text: longOcrText,
            },
            ...overrides,
          }),
        }),
      ),
    })
  }

  it('状态行显示触发摘要：自动模式给字符与行数门槛', async () => {
    const wrapper = await mountPanel(
      makePreviewApi({
        getPreviewStatus: vi.fn().mockResolvedValue({
          ok: true,
          data: statusWithOcrTrigger({
            mode: 'auto',
            minChars: 80,
            minLines: 3,
            forceProcesses: [],
          }),
        }),
      }),
    )
    await switchTab(wrapper, 'ocr')

    expect(wrapper.find('[data-test="preview-ocr-trigger-summary"]').text()).toBe(
      '触发：自动（少于 80 字或少于 3 行时跑 OCR）',
    )
  })

  it('状态行触发摘要：行数门槛为 0 时省略行数部分', async () => {
    const wrapper = await mountPanel(
      makePreviewApi({
        getPreviewStatus: vi.fn().mockResolvedValue({
          ok: true,
          data: statusWithOcrTrigger({
            mode: 'auto',
            minChars: 40,
            minLines: 0,
            forceProcesses: [],
          }),
        }),
      }),
    )
    await switchTab(wrapper, 'ocr')

    expect(wrapper.find('[data-test="preview-ocr-trigger-summary"]').text()).toBe(
      '触发：自动（少于 40 字时跑 OCR）',
    )
  })

  it('状态行触发摘要：总是 OCR 并追加强制进程计数', async () => {
    const wrapper = await mountPanel(
      makePreviewApi({
        getPreviewStatus: vi.fn().mockResolvedValue({
          ok: true,
          data: statusWithOcrTrigger({
            mode: 'always',
            minChars: 40,
            minLines: 0,
            forceProcesses: ['chrome.exe', 'code.exe'],
          }),
        }),
      }),
    )
    await switchTab(wrapper, 'ocr')

    expect(wrapper.find('[data-test="preview-ocr-trigger-summary"]').text()).toBe(
      '触发：总是 OCR · 强制进程 2 个',
    )
  })

  it('旧引擎没有触发配置时不显示触发摘要', async () => {
    const wrapper = await mountPanel(
      makePreviewApi({
        getPreviewStatus: vi.fn().mockResolvedValue({ ok: true, data: statusWithoutOcrTrigger() }),
      }),
    )
    await switchTab(wrapper, 'ocr')

    expect(wrapper.find('[data-test="preview-ocr-trigger-summary"]').exists()).toBe(false)
  })

  it('显示引擎状态、摘要与条目，展开时按 id 取全文且不改当前选中', async () => {
    const api = ocrFrame('f3')
    const wrapper = await mountPanel(api)
    await switchTab(wrapper, 'ocr')

    const status = wrapper.find('[data-test="preview-ocr-status"]').text()
    expect(status).toContain('实际引擎：winsdk')
    expect(status).toContain('选择：auto')
    expect(status).toContain('可用')
    expect(wrapper.find('[data-test="preview-ocr-summary"]').text()).toContain(
      '最近 2 帧中 1 条有 OCR 文本',
    )

    const items = wrapper.findAll('[data-test="preview-ocr-item"]')
    expect(items).toHaveLength(1)
    expect(items[0]?.attributes('data-frame-id')).toBe('f3')
    expect(items[0]?.text()).toContain('winsdk')
    expect(items[0]?.text()).toContain('4800 字')
    expect(items[0]?.text()).toContain('188 ms')
    expect(items[0]?.text()).toContain('已截断')
    expect(wrapper.find('[data-test="preview-ocr-text"]').exists()).toBe(false)

    await wrapper.find('[data-test="preview-ocr-toggle"]').trigger('click')
    await flushPromises()

    expect(api.getPreviewFrame).toHaveBeenCalledWith('f3')
    expect(wrapper.find('[data-test="preview-ocr-loading"]').exists()).toBe(false)
    expect(wrapper.find('[data-test="preview-ocr-error"]').exists()).toBe(false)
    const text = wrapper.find('[data-test="preview-ocr-text"]').text()
    expect(text.length).toBe(4001)
    expect(text.endsWith('…')).toBe(true)
    expect(wrapper.find('[data-test="preview-ocr-truncated-hint"]').exists()).toBe(true)
    expect(items[0]?.text()).toContain('已截断')

    // 再点一次收起全文。
    await wrapper.find('[data-test="preview-ocr-toggle"]').trigger('click')
    expect(wrapper.find('[data-test="preview-ocr-text"]').exists()).toBe(false)

    // 展开只取全文，不改变选中帧与「跟随最新」状态。
    await switchTab(wrapper, 'history')
    expect(wrapper.find('[data-test="preview-follow-latest"]').attributes('aria-checked')).toBe('true')
    expect(historyItems(wrapper)[0]?.classes()).toContain('is-selected')
  })

  it('全文读取失败时显示错误原因', async () => {
    const api = makePreviewApi({
      getPreviewHistory: vi.fn().mockResolvedValue({
        ok: true,
        data: makePreviewHistory([makePreviewFrameSummary({ id: 'f3', ocrChars: 12 })]),
      }),
      getPreviewFrame: vi.fn().mockResolvedValue({
        ok: false,
        error: '预览帧不存在或已被淘汰',
        code: 'INVALID_PARAMS',
      }),
    })
    const wrapper = await mountPanel(api)
    await switchTab(wrapper, 'ocr')

    await wrapper.find('[data-test="preview-ocr-toggle"]').trigger('click')
    await flushPromises()

    expect(wrapper.find('[data-test="preview-ocr-error"]').text()).toContain(
      '预览帧不存在或已被淘汰',
    )
  })

  it('OCR 数据源关闭时给出第一条原因', async () => {
    const wrapper = await mountPanel(
      makePreviewApi({
        getPreviewStatus: vi
          .fn()
          .mockResolvedValue({ ok: true, data: statusWithOcrSource({ enabled: false }) }),
        getPreviewHistory: vi.fn().mockResolvedValue({
          ok: true,
          data: makePreviewHistory([makePreviewFrameSummary({ id: 'f3', ocrChars: 0 })]),
        }),
      }),
    )
    await switchTab(wrapper, 'ocr')

    expect(wrapper.find('[data-test="preview-ocr-empty-reason"]').text()).toBe(
      'OCR 文本数据源已关闭，去「采集设置」打开它。',
    )
  })

  it('OCR 引擎设为关闭时给出第二条原因', async () => {
    const wrapper = await mountPanel(
      makePreviewApi({
        getPreviewStatus: vi
          .fn()
          .mockResolvedValue({ ok: true, data: statusWithOcr({ selected: 'off' }) }),
        getPreviewHistory: vi.fn().mockResolvedValue({
          ok: true,
          data: makePreviewHistory([makePreviewFrameSummary({ id: 'f3', ocrChars: 0 })]),
        }),
      }),
    )
    await switchTab(wrapper, 'ocr')

    expect(wrapper.find('[data-test="preview-ocr-empty-reason"]').text()).toBe(
      'OCR 引擎被设为「关闭」，现在只用可访问性树文本。',
    )
  })

  it('OCR 引擎不可用时给出第三条原因（引擎详情）', async () => {
    const wrapper = await mountPanel(
      makePreviewApi({
        getPreviewStatus: vi.fn().mockResolvedValue({
          ok: true,
          data: statusWithOcr({ available: false, detail: '缺少 Windows OCR 组件' }),
        }),
        getPreviewHistory: vi.fn().mockResolvedValue({
          ok: true,
          data: makePreviewHistory([makePreviewFrameSummary({ id: 'f3', ocrChars: 0 })]),
        }),
      }),
    )
    await switchTab(wrapper, 'ocr')

    expect(wrapper.find('[data-test="preview-ocr-empty-reason"]').text()).toBe(
      '缺少 Windows OCR 组件',
    )
    expect(wrapper.find('[data-test="preview-ocr-engine-reason"]').text()).toContain(
      '缺少 Windows OCR 组件',
    )
  })

  it('有帧但都没识别到文字时给出第四条原因', async () => {
    const wrapper = await mountPanel(
      makePreviewApi({
        getPreviewHistory: vi.fn().mockResolvedValue({
          ok: true,
          data: makePreviewHistory([
            makePreviewFrameSummary({ id: 'f1', ocrChars: 0 }),
            makePreviewFrameSummary({ id: 'f2', ocrChars: 0 }),
          ]),
        }),
      }),
    )
    await switchTab(wrapper, 'ocr')

    const reason = wrapper.find('[data-test="preview-ocr-empty-reason"]').text()
    expect(reason).toContain('最近 2 帧都没有识别到文字')
    expect(reason).toContain('RapidOCR')
  })

  it('采集历史为空时给出第五条原因', async () => {
    const wrapper = await mountPanel(
      makePreviewApi({
        getPreviewHistory: vi.fn().mockResolvedValue({ ok: true, data: makePreviewHistory([]) }),
      }),
    )
    await switchTab(wrapper, 'ocr')

    expect(wrapper.find('[data-test="preview-ocr-empty-reason"]').text()).toBe('还没有采集记录。')
  })

  it('点「在详情中查看」选中该帧并切到记录详情的 OCR 子标签', async () => {
    const api = ocrFrame('f3')
    const wrapper = await mountPanel(api)
    await switchTab(wrapper, 'ocr')

    const openDetail = wrapper.find('[data-test="preview-ocr-open-detail"]')
    expect(openDetail.exists()).toBe(true)
    expect(openDetail.attributes('data-frame-id')).toBe('f3')
    expect(openDetail.text()).toContain('在详情中查看')

    await openDetail.trigger('click')
    await flushPromises()

    // 直达记录详情，选中该帧且子标签停在 OCR
    expectOnlyPanel(wrapper, 'detail')
    expect(api.getPreviewFrame).toHaveBeenLastCalledWith('f3')
    expect(
      wrapper.find('[data-test="preview-detail-tab-ocr"]').attributes('aria-selected'),
    ).toBe('true')
    expect(wrapper.find('[data-test="preview-frame-ocr-text"]').exists()).toBe(true)

    // 点击会关闭「跟随最新」，便于回看该帧
    await switchTab(wrapper, 'history')
    expect(wrapper.find('[data-test="preview-follow-latest"]').attributes('aria-checked')).toBe(
      'false',
    )
  })

  it('从 OCR 列表连续跳转两次，第二次仍停在 OCR 子标签', async () => {
    const api = ocrFrame('f3')
    const wrapper = await mountPanel(api)
    await switchTab(wrapper, 'ocr')

    await wrapper.find('[data-test="preview-ocr-open-detail"]').trigger('click')
    await flushPromises()
    expect(
      wrapper.find('[data-test="preview-detail-tab-ocr"]').attributes('aria-selected'),
    ).toBe('true')

    // 先在详情里手动切回结构化文本，再回 OCR 列表跳转一次
    await wrapper.find('[data-test="preview-detail-tab-text"]').trigger('click')
    await switchTab(wrapper, 'ocr')
    await wrapper.find('[data-test="preview-ocr-open-detail"]').trigger('click')
    await flushPromises()

    expectOnlyPanel(wrapper, 'detail')
    expect(
      wrapper.find('[data-test="preview-detail-tab-ocr"]').attributes('aria-selected'),
    ).toBe('true')
  })

  it('详情 OCR 子标签在该帧没有 OCR 数据时给出原因并可回到 OCR 列表', async () => {
    const api = makePreviewApi({
      getPreviewHistory: vi.fn().mockResolvedValue({
        ok: true,
        data: makePreviewHistory([makePreviewFrameSummary({ id: 'f3', ocrChars: 0 })]),
      }),
      getPreviewFrame: vi.fn((id: string) =>
        Promise.resolve({ ok: true, data: makePreviewFrame({ id, ocr: null }) }),
      ),
    })
    const wrapper = await mountPanel(api)
    await switchTab(wrapper, 'detail')
    await wrapper.find('[data-test="preview-detail-tab-ocr"]').trigger('click')

    const empty = wrapper.find('[data-test="preview-detail-ocr-empty"]')
    expect(empty.exists()).toBe(true)
    expect(empty.text()).toContain('该帧没有 OCR 数据')
    expect(empty.text()).toContain('可访问性树文本已经够用时引擎会跳过 OCR')
    expect(empty.text()).toContain('「OCR 文本」')

    await wrapper.find('[data-test="preview-detail-open-ocr-list"]').trigger('click')
    await flushPromises()
    expectOnlyPanel(wrapper, 'ocr')
    expect(wrapper.find('[data-test="preview-ocr"]').exists()).toBe(true)
  })

  it('详情 OCR 子标签在该帧跳过 OCR 时显示引擎原因并可回到 OCR 列表', async () => {
    const api = makePreviewApi({
      getPreviewHistory: vi.fn().mockResolvedValue({
        ok: true,
        data: makePreviewHistory([makePreviewFrameSummary({ id: 'f3', ocrChars: 0 })]),
      }),
      getPreviewFrame: vi.fn((id: string) =>
        Promise.resolve({
          ok: true,
          data: {
            ...makePreviewFrame({ id, ocr: null }),
            ocrSkipReason: '文本已够用：120 字（门槛 40 字）',
          },
        }),
      ),
    })
    const wrapper = await mountPanel(api)
    await switchTab(wrapper, 'detail')
    await wrapper.find('[data-test="preview-detail-tab-ocr"]').trigger('click')

    const skip = wrapper.find('[data-test="preview-detail-ocr-skip"]')
    expect(skip.exists()).toBe(true)
    expect(skip.text()).toBe('本帧未跑 OCR：文本已够用：120 字（门槛 40 字）')
    expect(wrapper.find('[data-test="preview-detail-ocr-empty-reason"]').exists()).toBe(false)

    await wrapper.find('[data-test="preview-detail-open-ocr-list"]').trigger('click')
    await flushPromises()
    expectOnlyPanel(wrapper, 'ocr')
  })

  it('详情 OCR 有数据但没有文字时说明引擎与耗时', async () => {
    const api = makePreviewApi({
      getPreviewFrame: vi.fn((id: string) =>
        Promise.resolve({
          ok: true,
          data: makePreviewFrame({
            id,
            ocr: {
              engine: 'winsdk',
              ms: 120,
              lang: 'zh-Hans',
              chars: 0,
              truncated: false,
              text: '',
            },
          }),
        }),
      ),
    })
    const wrapper = await mountPanel(api)
    await switchTab(wrapper, 'detail')
    await wrapper.find('[data-test="preview-detail-tab-ocr"]').trigger('click')

    const empty = wrapper.find('[data-test="preview-detail-ocr-empty"]')
    expect(empty.exists()).toBe(true)
    expect(empty.text()).toContain('该帧 OCR 没有识别到文字')
    expect(empty.text()).toContain('引擎 winsdk')
    expect(empty.text()).toContain('耗时 120 ms')

    await wrapper.find('[data-test="preview-detail-open-ocr-list"]').trigger('click')
    await flushPromises()
    expectOnlyPanel(wrapper, 'ocr')
  })
})

describe('数据预览其余面板', () => {
  it('应用时长、剪贴板、活跃度各自读取对应接口', async () => {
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

    await switchTab(wrapper, 'apps')
    const apps = wrapper.find('[data-test="preview-apps"]')
    expect(apps.text()).toContain('chrome.exe')
    expect(apps.text()).toContain('1 小时 0 分')
    expect(apps.text()).toContain('最近切换')
    expect(apps.find('.preview-bar__fill').attributes('style')).toContain('62%')

    await switchTab(wrapper, 'clipboard')
    expect(wrapper.find('[data-test="preview-clipboard-list"]').text()).toContain(clipboardText)

    await switchTab(wrapper, 'activity')
    expect(wrapper.find('[data-test="preview-activity-idle"]').text()).toContain('12')
    expect(wrapper.findAll('.preview-activity__bucket')).toHaveLength(30)
  })

  it('剪贴板采集关闭时显示关闭说明', async () => {
    const wrapper = await mountPanel(makePreviewApi())
    await switchTab(wrapper, 'clipboard')

    const disabled = wrapper.find('[data-test="preview-clipboard-disabled"]')
    expect(disabled.exists()).toBe(true)
    expect(disabled.text()).toContain('已关闭（仅本机）')
    expect(wrapper.find('[data-test="preview-clipboard-list"]').exists()).toBe(false)
  })

  it('单个接口失败只影响自己的面板，不弹 alert', async () => {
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

    await switchTab(wrapper, 'apps')
    expect(wrapper.find('[data-test="preview-apps-error"]').text()).toContain('RPC 调用超时')

    await switchTab(wrapper, 'clipboard')
    expect(wrapper.find('[data-test="preview-clipboard-list"]').text()).toContain(
      '其他区域仍然正常显示',
    )

    await switchTab(wrapper, 'activity')
    expect(wrapper.find('[data-test="preview-activity-chart"]').exists()).toBe(true)
    expect(wrapper.find('[role="alert"]').exists()).toBe(false)
    expect(alertSpy).not.toHaveBeenCalled()
  })

  it('选中帧被淘汰时详情面板显示错误', async () => {
    const api = makePreviewApi({
      getPreviewFrame: vi.fn().mockResolvedValue({
        ok: false,
        error: '预览帧不存在或已被淘汰',
        code: 'INVALID_PARAMS',
      }),
    })
    const wrapper = await mountPanel(api)
    await switchTab(wrapper, 'detail')

    expect(wrapper.find('[data-test="preview-detail-error"]').text()).toContain(
      '预览帧不存在或已被淘汰',
    )
    expect(wrapper.find('[data-test="preview-detail-empty"]').exists()).toBe(false)
  })

  it('详情面板可以在同一页打开原图灯箱，Esc 关闭且不新开窗口', async () => {
    const openSpy = vi.fn()
    vi.stubGlobal('open', openSpy)
    const wrapper = await mountPanel(makePreviewApi())
    await switchTab(wrapper, 'detail')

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

  it('原图读取失败时在灯箱里显示原因', async () => {
    const wrapper = await mountPanel(
      makePreviewApi({
        getPreviewFrameImage: vi.fn().mockResolvedValue({
          ok: false,
          error: '帧已过期',
          code: 'INVALID_PARAMS',
        }),
      }),
    )
    await switchTab(wrapper, 'detail')

    await wrapper.find('[data-test="preview-frame-open"]').trigger('click')
    await flushPromises()

    expect(wrapper.find('[data-test="preview-lightbox-error"]').text()).toContain('帧已过期')
  })
})

describe('数据预览 UIA 读取', () => {
  it('倒计时三秒后读取前台窗口', async () => {
    usePreviewFakeTimers()
    const api = makePreviewApi()
    const wrapper = await mountPanel(api)
    await switchTab(wrapper, 'detail')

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

  it('可以从窗口列表按 hwnd 读取，并标注本应用窗口', async () => {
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
    await switchTab(wrapper, 'detail')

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

  it('窗口列表不可用时显示原因', async () => {
    const api = makePreviewApi({
      listPreviewWindows: vi.fn().mockResolvedValue({
        ok: true,
        data: makePreviewWindows([], { available: false, detail: '当前系统不是 Windows' }),
      }),
    })
    const wrapper = await mountPanel(api)
    await switchTab(wrapper, 'detail')

    await wrapper.find('[data-test="preview-uia-window-select"]').trigger('click')
    await flushPromises()

    expect(wrapper.find('[data-test="preview-uia-windows-empty"]').text()).toContain(
      '当前系统不是 Windows',
    )
  })
})

describe('数据预览安全与生命周期', () => {
  it('不可信标题、OCR、UIA 与剪贴板文本全部按文本节点渲染，不执行 HTML', async () => {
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

    expect(historyItems(wrapper)[0]?.text()).toContain(injection)

    await switchTab(wrapper, 'detail')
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

  it('只在分区可见时启动轮询与事件订阅', async () => {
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

  it('按兜底节拍刷新历史、状态与辅助数据', async () => {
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

  it('卸载时清理事件订阅与定时器', async () => {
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

  it('未选中时引导用户去采集历史挑一行，UIA 读取仍可用', () => {
    const wrapper = mountPane()

    const empty = wrapper.find('[data-test="preview-detail-empty"]')
    expect(empty.exists()).toBe(true)
    expect(empty.text()).toContain('在「采集历史」里选择一条采集记录')
    expect(empty.text()).toContain('切到「采集历史」标签')
    // 没有选中帧时 UIA 读取区仍然可用，方便先诊断再采集。
    expect(wrapper.find('[data-test="preview-uia-test"]').exists()).toBe(true)
    expect(wrapper.find('[data-test="preview-frame-open"]').exists()).toBe(false)
  })

  it('等待第一帧并解释屏幕帧采集已关闭', () => {
    const wrapper = mountPane({ emptyReason: 'no-frames', screenDisabled: true })

    const empty = wrapper.find('[data-test="preview-detail-empty"]')
    expect(empty.text()).toContain('等待采集')
    expect(empty.text()).toContain('屏幕帧采集已关闭')
    expect(empty.text()).toContain('「采集设置」')
  })

  it('顶部显示返回历史按钮与当前帧 id/时间，点击抛 back 事件', async () => {
    const wrapper = mountPane({
      detail: makePreviewFrame({ id: 'f3', ts: '2026-11-18T12:30:00+08:00' }),
    })

    expect(wrapper.find('[data-test="preview-detail-current"]').text()).toContain('f3')

    await wrapper.find('[data-test="preview-detail-back"]').trigger('click')

    expect(wrapper.emitted('back')).toHaveLength(1)
  })

  it('initialTab 直接把内部子标签设为 OCR', () => {
    const wrapper = mountPane({ detail: makePreviewFrame(), initialTab: 'ocr' })

    expect(wrapper.find('[data-test="preview-detail-tab-ocr"]').attributes('aria-selected')).toBe(
      'true',
    )
    expect(wrapper.find('[data-test="preview-detail-tab-text"]').attributes('aria-selected')).toBe(
      'false',
    )
  })

  it('用户手动点子标签后不被 initialTab 同值覆盖', async () => {
    const wrapper = mountPane({ detail: makePreviewFrame(), initialTab: 'ocr' })

    await wrapper.find('[data-test="preview-detail-tab-text"]').trigger('click')
    expect(wrapper.find('[data-test="preview-detail-tab-text"]').attributes('aria-selected')).toBe(
      'true',
    )

    // 父组件仍是 'ocr'（同值不触发 watch），手动选择保持不变
    expect(wrapper.find('[data-test="preview-detail-tab-ocr"]').attributes('aria-selected')).toBe(
      'false',
    )
  })

  it('OCR 空态容器在两种情况下都保留 preview-detail-ocr-empty 标识', async () => {
    const emptyText = mountPane({
      detail: makePreviewFrame({
        ocr: { engine: 'winsdk', ms: 9, lang: 'zh-Hans', chars: 0, truncated: false, text: '' },
      }),
      initialTab: 'ocr',
    })
    expect(emptyText.find('[data-test="preview-detail-ocr-empty"]').exists()).toBe(true)

    const noOcr = mountPane({ detail: makePreviewFrame({ ocr: null }), initialTab: 'ocr' })
    expect(noOcr.find('[data-test="preview-detail-ocr-empty"]').exists()).toBe(true)
  })

  it('OCR 空态优先显示帧上的跳过原因，并保留去列表入口', () => {
    const wrapper = mountPane({
      detail: {
        ...makePreviewFrame({ ocr: null }),
        ocrSkipReason: '文本已够用：120 字 / 4 行（门槛 40 字 / 3 行）',
      } as PreviewFrame,
      initialTab: 'ocr',
    })

    const skip = wrapper.find('[data-test="preview-detail-ocr-skip"]')
    expect(skip.exists()).toBe(true)
    expect(skip.text()).toBe('本帧未跑 OCR：文本已够用：120 字 / 4 行（门槛 40 字 / 3 行）')
    expect(wrapper.find('[data-test="preview-detail-ocr-empty"]').exists()).toBe(true)
    expect(wrapper.find('[data-test="preview-detail-ocr-empty-reason"]').exists()).toBe(false)
    expect(wrapper.find('[data-test="preview-detail-open-ocr-list"]').exists()).toBe(true)
  })

  it('OCR 空态没有跳过原因时沿用上一轮文案', () => {
    const wrapper = mountPane({ detail: makePreviewFrame({ ocr: null }), initialTab: 'ocr' })

    expect(wrapper.find('[data-test="preview-detail-ocr-skip"]').exists()).toBe(false)
    expect(wrapper.find('[data-test="preview-detail-ocr-empty-reason"]').text()).toContain(
      '该帧没有 OCR 数据',
    )
  })
})
