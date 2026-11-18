// @vitest-environment happy-dom
import { afterEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import type { VueWrapper } from '@vue/test-utils'
import DataPreviewPanel from '../../src/renderer/src/components/DataPreviewPanel.vue'
import type { PreviewConfigPatch } from '../../src/shared/types'
import {
  installDesktopApi,
  makePreviewActivity,
  makePreviewApps,
  makePreviewClipboard,
  makePreviewFrame,
  makePreviewFrames,
  makePreviewStatus,
  makePreviewUiaSnapshot,
  removeDesktopApi,
} from './test-helpers'

interface PreviewApiMock {
  getPreviewStatus: ReturnType<typeof vi.fn>
  savePreviewConfig: ReturnType<typeof vi.fn>
  getPreviewFrames: ReturnType<typeof vi.fn>
  getPreviewFrameImage: ReturnType<typeof vi.fn>
  getPreviewApps: ReturnType<typeof vi.fn>
  getPreviewClipboard: ReturnType<typeof vi.fn>
  getPreviewActivity: ReturnType<typeof vi.fn>
  testPreviewUia: ReturnType<typeof vi.fn>
}

function makePreviewApi(overrides: Partial<PreviewApiMock> = {}): PreviewApiMock {
  return {
    getPreviewStatus: vi.fn().mockResolvedValue({ ok: true, data: makePreviewStatus() }),
    savePreviewConfig: vi.fn().mockResolvedValue({ ok: true, data: makePreviewStatus() }),
    getPreviewFrames: vi.fn().mockResolvedValue({
      ok: true,
      data: makePreviewFrames([makePreviewFrame()]),
    }),
    getPreviewFrameImage: vi.fn().mockResolvedValue({
      ok: true,
      data: { id: 'f3', mime: 'image/jpeg', base64: 'BBBB' },
    }),
    getPreviewApps: vi.fn().mockResolvedValue({ ok: true, data: makePreviewApps() }),
    getPreviewClipboard: vi
      .fn()
      .mockResolvedValue({ ok: true, data: makePreviewClipboard({ enabled: false, items: [] }) }),
    getPreviewActivity: vi.fn().mockResolvedValue({ ok: true, data: makePreviewActivity() }),
    testPreviewUia: vi
      .fn()
      .mockResolvedValue({ ok: true, data: makePreviewUiaSnapshot() }),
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

afterEach(() => {
  for (const wrapper of mounted.splice(0)) wrapper.unmount()
  removeDesktopApi()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
  sessionStorage.clear()
})

describe('DataPreviewPanel', () => {
  it('renders the privacy banner and every collected preview section', async () => {
    const clipboardText = '这是一条只在本机内存里的剪贴板文本。'
    const status = makePreviewStatus({
      sources: {
        screen: { enabled: true, available: true, engine: 'mss', detail: '' },
        ocr: { enabled: true, available: true, engine: 'winsdk', detail: '' },
        uia: { enabled: true, available: true, engine: 'uiautomation', detail: '' },
        apps: { enabled: true, available: true, detail: '' },
        clipboard: { enabled: true, available: true, detail: '' },
        activity: { enabled: true, available: true, detail: '' },
      },
      counters: {
        frames: 5,
        skippedFrames: 9,
        ocrTexts: 3,
        clipboardItems: 4,
        appEvents: 12,
        activityMinutes: 30,
      },
    })
    const api = makePreviewApi({
      getPreviewStatus: vi.fn().mockResolvedValue({ ok: true, data: status }),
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
    })
    const wrapper = await mountPanel(api)

    expect(wrapper.find('[data-test="preview-privacy"]').text()).toContain('仅本机')
    expect(wrapper.find('[data-test="preview-privacy"]').text()).toContain('不上传')

    const counters = wrapper.find('[data-test="preview-status"]').text()
    expect(counters).toContain('已采集帧')
    expect(counters).toContain('跳过帧')
    expect(counters).toContain('OCR 文本')
    expect(counters).toContain('应用切换')
    expect(counters).toContain('剪贴板')
    expect(counters).toContain('9')

    expect(wrapper.find('[data-test="preview-source-status-screen"]').text()).toContain('可用')
    expect(wrapper.find('[data-test="preview-source-status-ocr"]').text()).toContain('winsdk')
    expect(wrapper.find('[data-test="preview-source-status-uia"]').text()).toContain('uiautomation')
    expect(wrapper.find('[data-test="preview-uia-available"]').text()).toBe('可用')
    expect(wrapper.find('[data-test="preview-ocr"]').text()).toContain('winsdk')

    const thumb = wrapper.find('[data-test="preview-frame-open"] img')
    expect(thumb.exists()).toBe(true)
    expect(thumb.attributes('src')).toContain('data:image/jpeg;base64,')
    expect(wrapper.find('[data-test="preview-frame-app"]').text()).toBe('chrome.exe')
    expect(wrapper.find('[data-test="preview-frame-title"]').text()).toBe('页面标题')

    const ocrList = wrapper.find('[data-test="preview-ocr-list"]')
    expect(ocrList.exists()).toBe(true)
    expect(ocrList.text()).toContain('winsdk')
    expect(ocrList.text()).toContain('321 字')
    expect(ocrList.text()).toContain('120 ms')
    expect(ocrList.text()).toContain('这是一段识别出来的屏幕文字。')

    const apps = wrapper.find('[data-test="preview-apps"]')
    expect(apps.text()).toContain('chrome.exe')
    expect(apps.text()).toContain('1 小时 0 分')
    expect(apps.text()).toContain('最近切换')
    expect(apps.find('.preview-bar__fill').attributes('style')).toContain('62%')

    const clipboard = wrapper.find('[data-test="preview-clipboard-list"]')
    expect(clipboard.exists()).toBe(true)
    expect(clipboard.text()).toContain(clipboardText)

    const idle = wrapper.find('[data-test="preview-activity-idle"]')
    expect(idle.text()).toContain('12')
    expect(wrapper.findAll('.preview-activity__bucket')).toHaveLength(30)
  })

  it('shows empty states while the engine has not collected anything yet', async () => {
    const api = makePreviewApi({
      getPreviewFrames: vi.fn().mockResolvedValue({
        ok: true,
        data: makePreviewFrames([]),
      }),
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

    expect(wrapper.find('[data-test="preview-frame-empty"]').text()).toContain('等待采集')
    expect(wrapper.find('[data-test="preview-ocr-empty"]').text()).toContain('暂无 OCR 文本')
    expect(wrapper.find('[data-test="preview-clipboard-empty"]').text()).toContain(
      '暂无剪贴板记录',
    )
    expect(wrapper.find('[data-test="preview-apps"]').text()).toContain('今天还没有应用使用记录')
    expect(wrapper.find('[data-test="preview-activity"]').text()).toContain('暂无活跃度记录')
  })

  it('isolates a failing endpoint to its own card without alerting', async () => {
    const alertSpy = vi.fn()
    vi.stubGlobal('alert', alertSpy)
    const api = makePreviewApi({
      getPreviewFrames: vi.fn().mockResolvedValue({
        ok: false,
        error: '采集端未响应帧请求',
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
              text: '其他卡片仍然正常显示',
            },
          ],
        }),
      }),
    })
    const wrapper = await mountPanel(api)

    expect(wrapper.find('[data-test="preview-frames-error"]').text()).toContain(
      '采集端未响应帧请求',
    )
    expect(wrapper.find('[data-test="preview-ocr-error"]').text()).toContain(
      '采集端未响应帧请求',
    )
    expect(wrapper.find('[data-test="preview-apps-error"]').text()).toContain('RPC 调用超时')
    expect(wrapper.find('[data-test="preview-clipboard-list"]').text()).toContain(
      '其他卡片仍然正常显示',
    )
    expect(wrapper.find('[data-test="preview-activity-chart"]').exists()).toBe(true)
    expect(wrapper.find('[role="alert"]').exists()).toBe(false)
    expect(alertSpy).not.toHaveBeenCalled()
  })

  it('saves the enabled flag, capture mode, intervals and six source switches', async () => {
    const api = makePreviewApi()
    const wrapper = await mountPanel(api)

    await wrapper.find('[data-test="preview-source-screen"]').trigger('click')
    await wrapper.find('[data-test="preview-interval"]').setValue(30)
    await wrapper.find('[data-test="preview-min-interval"]').setValue(5)
    await wrapper.find('[data-test="preview-capture-mode"]').setValue('interval')
    await wrapper.find('[data-test="preview-enabled"]').trigger('click')
    await wrapper.find('[data-test="preview-save"]').trigger('click')
    await flushPromises()

    const patch = api.savePreviewConfig.mock.calls.at(-1)?.[0] as PreviewConfigPatch
    expect(patch).toEqual({
      enabled: false,
      intervalSeconds: 30,
      minIntervalSeconds: 5,
      captureMode: 'interval',
      ocrEngine: 'auto',
      sources: {
        screen: false,
        ocr: true,
        uia: true,
        apps: true,
        clipboard: false,
        activity: true,
      },
    })
    expect(api.getPreviewStatus.mock.calls.length).toBeGreaterThanOrEqual(2)
    expect(wrapper.find('[data-test="preview-save-message"]').text()).toContain('已保存')
  })

  it('shows the clipboard disabled state when collection is turned off', async () => {
    const api = makePreviewApi()
    const wrapper = await mountPanel(api)

    const disabled = wrapper.find('[data-test="preview-clipboard-disabled"]')
    expect(disabled.exists()).toBe(true)
    expect(disabled.text()).toContain('已关闭（仅本机）')
    expect(wrapper.find('[data-test="preview-clipboard-list"]').exists()).toBe(false)
  })

  it('reports the OCR unavailable reason from the engine status', async () => {
    const status = makePreviewStatus({
      sources: {
        screen: { enabled: true, available: true, engine: 'mss', detail: '' },
        ocr: { enabled: true, available: false, engine: '', detail: '缺少 Windows OCR 组件' },
        uia: { enabled: true, available: true, engine: 'uiautomation', detail: '' },
        apps: { enabled: true, available: true, detail: '' },
        clipboard: { enabled: false, available: true, detail: '' },
        activity: { enabled: true, available: true, detail: '' },
      },
    })
    const api = makePreviewApi({
      getPreviewStatus: vi.fn().mockResolvedValue({ ok: true, data: status }),
    })
    const wrapper = await mountPanel(api)

    const unavailable = wrapper.find('[data-test="preview-ocr-unavailable"]')
    expect(unavailable.exists()).toBe(true)
    expect(unavailable.text()).toContain('OCR 不可用')
    expect(unavailable.text()).toContain('缺少 Windows OCR 组件')
    expect(wrapper.find('[data-test="preview-ocr-list"]').exists()).toBe(false)
  })

  it('opens the frame lightbox in the same page, closes on Escape and never opens a window', async () => {
    const openSpy = vi.fn()
    vi.stubGlobal('open', openSpy)
    const api = makePreviewApi()
    const wrapper = await mountPanel(api)

    await wrapper.find('[data-test="preview-frame-open"]').trigger('click')
    await flushPromises()

    expect(api.getPreviewFrameImage).toHaveBeenCalledWith('f3')
    const image = wrapper.find('[data-test="preview-lightbox-image"]')
    expect(image.exists()).toBe(true)
    expect(image.attributes('src')).toBe('data:image/jpeg;base64,BBBB')
    expect(openSpy).not.toHaveBeenCalled()

    document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }))
    await flushPromises()
    expect(wrapper.find('[data-test="preview-lightbox"]').exists()).toBe(false)
  })

  it('reports a frame image error inside the lightbox', async () => {
    const api = makePreviewApi({
      getPreviewFrameImage: vi.fn().mockResolvedValue({
        ok: false,
        error: '帧已过期',
        code: 'INVALID_PARAMS',
      }),
    })
    const wrapper = await mountPanel(api)

    await wrapper.find('[data-test="preview-frame-open"]').trigger('click')
    await flushPromises()

    expect(wrapper.find('[data-test="preview-lightbox-error"]').text()).toContain('帧已过期')
  })

  it('renders untrusted titles, OCR, UIA and clipboard text as text nodes, not HTML', async () => {
    const injection = '<img src=x onerror="window.__previewPwned=1">'
    const api = makePreviewApi({
      getPreviewFrames: vi.fn().mockResolvedValue({
        ok: true,
        data: makePreviewFrames([
          makePreviewFrame({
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
        ]),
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
    const wrapper = await mountPanel(api)

    await wrapper.find('[data-test="preview-uia-test"]').trigger('click')
    await flushPromises()

    expect(wrapper.find('[data-test="preview-frame-title"]').text()).toBe(injection)
    expect(wrapper.find('[data-test="preview-frame-text"]').text()).toBe(injection)
    expect(wrapper.find('[data-test="preview-uia-test-result"]').text()).toContain(injection)
    expect(wrapper.findAll('[onerror]')).toHaveLength(0)
    expect(wrapper.findAll('script')).toHaveLength(0)
    expect(wrapper.text()).toContain(injection)
    expect(wrapper.text()).toContain('<script>window.__previewPwned=2</script>')
    expect(
      (window as unknown as { __previewPwned?: number }).__previewPwned,
    ).toBeUndefined()
  })

  it('lists OCR engines, marks unavailable ones and saves the selection immediately', async () => {
    const api = makePreviewApi()
    const wrapper = await mountPanel(api)

    const select = wrapper.find('[data-test="preview-ocr-engine"]')
    expect(select.exists()).toBe(true)
    const options = select.findAll('option')
    expect(options.map((option) => option.attributes('value'))).toEqual([
      'auto',
      'winsdk',
      'tesseract',
      'off',
    ])
    expect(options[2]?.text()).toBe('Tesseract（不可用：未检测到 tesseract 命令）')
    expect((select.element as HTMLSelectElement).value).toBe('auto')
    expect(wrapper.find('[data-test="preview-ocr"]').text()).toContain('实际生效引擎')

    await select.setValue('tesseract')
    await flushPromises()

    expect(api.savePreviewConfig).toHaveBeenCalledWith({ ocrEngine: 'tesseract' })
    expect(wrapper.find('[data-test="preview-ocr-engine-message"]').text()).toContain('已保存')
    expect(api.getPreviewStatus.mock.calls.length).toBeGreaterThanOrEqual(2)
  })

  it('keeps the previously applied engine visible when the status has no capability block', async () => {
    const status = makePreviewStatus({ ocr: undefined, uia: undefined })
    const api = makePreviewApi({
      getPreviewStatus: vi.fn().mockResolvedValue({ ok: true, data: status }),
    })
    const wrapper = await mountPanel(api)

    expect(wrapper.find('[data-test="preview-ocr"]').text()).toContain('winsdk')
    expect(wrapper.find('[data-test="preview-uia-available"]').text()).toBe('未知')
    expect(wrapper.find('[data-test="preview-uia-detail"]').text()).toContain('未提供 UIA 状态')
  })

  it('shows the UIA status row and reads one snapshot on demand', async () => {
    const snapshot = makePreviewUiaSnapshot({
      app: 'Code.exe',
      title: '示例标题',
      elements: 128,
      chars: 1843,
      elapsedMs: 46,
    })
    const api = makePreviewApi({
      testPreviewUia: vi.fn().mockResolvedValue({ ok: true, data: snapshot }),
    })
    const wrapper = await mountPanel(api)

    expect(wrapper.find('[data-test="preview-uia-available"]').text()).toBe('可用')
    expect(wrapper.find('[data-test="preview-uia-engine"]').text()).toContain('uiautomation')
    expect(wrapper.find('[data-test="preview-uia-test-idle"]').exists()).toBe(true)

    await wrapper.find('[data-test="preview-uia-test"]').trigger('click')
    await flushPromises()

    expect(api.testPreviewUia).toHaveBeenCalledTimes(1)
    const result = wrapper.find('[data-test="preview-uia-test-result"]')
    expect(result.exists()).toBe(true)
    expect(wrapper.find('[data-test="preview-uia-test-app"]').text()).toBe('Code.exe')
    expect(wrapper.find('[data-test="preview-uia-test-error-field"]').text()).toBe('无')
    expect(result.text()).toContain('示例标题')
    expect(result.text()).toContain('128')
    expect(result.text()).toContain('1843')
    expect(result.text()).toContain('46 ms')

    const nodes = wrapper.find('[data-test="preview-uia-test-nodes"]')
    expect(nodes.text()).toContain('角色 | 名称 | 矩形 | 深度')
    expect(nodes.text()).toContain('Document')
    expect(nodes.text()).toContain('Button')
    expect(nodes.text()).toContain('[0, 0, 1920, 1040]')
  })

  it('shows a UIA read failure inline without alerting', async () => {
    const alertSpy = vi.fn()
    vi.stubGlobal('alert', alertSpy)
    const api = makePreviewApi({
      testPreviewUia: vi
        .fn()
        .mockResolvedValue({ ok: false, error: '采集引擎请求超时：preview.uia.test' }),
    })
    const wrapper = await mountPanel(api)

    await wrapper.find('[data-test="preview-uia-test"]').trigger('click')
    await flushPromises()

    expect(wrapper.find('[data-test="preview-uia-test-error"]').text()).toContain(
      '采集引擎请求超时：preview.uia.test',
    )
    expect(wrapper.find('[data-test="preview-uia-test-result"]').exists()).toBe(false)
    expect(wrapper.find('[role="alert"]').exists()).toBe(false)
    expect(alertSpy).not.toHaveBeenCalled()
  })

  it('disables the UIA test button while a read is in flight', async () => {
    let resolveRead: ((value: unknown) => void) | undefined
    const pending = new Promise((resolve) => {
      resolveRead = resolve
    })
    const api = makePreviewApi({ testPreviewUia: vi.fn().mockReturnValue(pending) })
    const wrapper = await mountPanel(api)

    const button = wrapper.find('[data-test="preview-uia-test"]')
    await button.trigger('click')
    await flushPromises()

    expect(button.attributes('disabled')).toBeDefined()
    expect(wrapper.find('[data-test="preview-uia-test-loading"]').exists()).toBe(true)

    resolveRead?.({ ok: true, data: makePreviewUiaSnapshot() })
    await flushPromises()

    expect(button.attributes('disabled')).toBeUndefined()
    expect(api.testPreviewUia).toHaveBeenCalledTimes(1)
    expect(wrapper.find('[data-test="preview-uia-test-result"]').exists()).toBe(true)
  })

  it('labels triggers, text sources, alignment and dedupe hits on the latest frame', async () => {
    const api = makePreviewApi({
      getPreviewFrames: vi.fn().mockResolvedValue({
        ok: true,
        data: makePreviewFrames([
          makePreviewFrame({
            id: 'f9',
            trigger: 'app_switch',
            triggerDetail: 'chrome.exe → Code.exe',
            textSource: 'hybrid',
            aligned: false,
            dedupedHits: 3,
            textChars: 17,
          }),
        ]),
      }),
    })
    const wrapper = await mountPanel(api)

    expect(wrapper.find('[data-test="preview-frame-trigger"]').text()).toBe('应用切换')
    expect(wrapper.find('[data-test="preview-frame-trigger"]').element.parentElement?.textContent)
      .toContain('chrome.exe → Code.exe')
    expect(wrapper.find('[data-test="preview-frame-text-source"]').text()).toBe('混合')
    expect(wrapper.find('[data-test="preview-frame-aligned-warning"]').text()).toBe(
      '焦点已变，文本已丢弃',
    )
    expect(wrapper.find('[data-test="preview-frame-deduped"]').text()).toContain('合并 3 次')
    expect(wrapper.find('[data-test="preview-frame-elements"]').text()).toContain('128')
    expect(wrapper.find('[data-test="preview-frame-text-chars"]').text()).toContain('17')
  })

  it('renders the structured text and element table when the frame is expanded', async () => {
    const wrapper = await mountPanel(makePreviewApi())

    const details = wrapper.find('[data-test="preview-frame-details"]')
    expect(details.exists()).toBe(true)
    expect(details.find('[data-test="preview-frame-text"]').text()).toContain(
      '可访问性树里的结构化文本',
    )

    const rows = details.findAll('tbody tr')
    expect(rows).toHaveLength(2)
    expect(rows[0]?.text()).toContain('Document')
    expect(rows[0]?.text()).toContain('页面标题')
    expect(rows[1]?.text()).toContain('Button')
    expect(rows[1]?.text()).toContain('[10, 20, 110, 60]')
    expect(rows[1]?.text()).toContain('2')
  })

  it('caps the element table at 40 rows', async () => {
    const nodes = Array.from({ length: 50 }, (_, index) => ({
      role: 'Text',
      name: `节点 ${index}`,
      value: '',
      rect: null,
      depth: index,
    }))
    const api = makePreviewApi({
      getPreviewFrames: vi.fn().mockResolvedValue({
        ok: true,
        data: makePreviewFrames([makePreviewFrame({ elementsPreview: nodes })]),
      }),
    })
    const wrapper = await mountPanel(api)

    expect(wrapper.findAll('[data-test="preview-frame-elements-table"] tbody tr')).toHaveLength(40)
  })

  it('shows the empty text and element states for a frame without UIA data', async () => {
    const api = makePreviewApi({
      getPreviewFrames: vi.fn().mockResolvedValue({
        ok: true,
        data: makePreviewFrames([
          makePreviewFrame({ text: '', textChars: 0, uia: null, elementsPreview: [] }),
        ]),
      }),
    })
    const wrapper = await mountPanel(api)

    expect(wrapper.find('[data-test="preview-frame-text-empty"]').exists()).toBe(true)
    expect(wrapper.find('[data-test="preview-frame-elements-empty"]').exists()).toBe(true)
  })

  it('starts polling only when the preview section becomes active', async () => {
    const api = makePreviewApi()
    const wrapper = await mountPanel(api, { active: false })

    expect(api.getPreviewStatus).not.toHaveBeenCalled()

    await wrapper.setProps({ active: true })
    await flushPromises()

    expect(api.getPreviewStatus).toHaveBeenCalledTimes(1)
    expect(api.getPreviewFrames).toHaveBeenCalledTimes(1)
    expect(api.getPreviewApps).toHaveBeenCalledTimes(1)
    expect(api.getPreviewClipboard).toHaveBeenCalledTimes(1)
    expect(api.getPreviewActivity).toHaveBeenCalledTimes(1)
  })
})
