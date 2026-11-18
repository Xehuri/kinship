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

  it('saves the enabled flag, interval and five source switches', async () => {
    const api = makePreviewApi()
    const wrapper = await mountPanel(api)

    await wrapper.find('[data-test="preview-source-screen"]').trigger('click')
    await wrapper.find('[data-test="preview-interval"]').setValue(30)
    await wrapper.find('[data-test="preview-enabled"]').trigger('click')
    await wrapper.find('[data-test="preview-save"]').trigger('click')
    await flushPromises()

    const patch = api.savePreviewConfig.mock.calls.at(-1)?.[0] as PreviewConfigPatch
    expect(patch).toEqual({
      enabled: false,
      intervalSeconds: 30,
      sources: {
        screen: false,
        ocr: true,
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

  it('renders untrusted titles, OCR and clipboard text as text nodes, not HTML', async () => {
    const injection = '<img src=x onerror="window.__previewPwned=1">'
    const api = makePreviewApi({
      getPreviewFrames: vi.fn().mockResolvedValue({
        ok: true,
        data: makePreviewFrames([
          makePreviewFrame({
            title: injection,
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
    })
    const wrapper = await mountPanel(api)

    expect(wrapper.find('[data-test="preview-frame-title"]').text()).toBe(injection)
    expect(wrapper.findAll('[onerror]')).toHaveLength(0)
    expect(wrapper.findAll('script')).toHaveLength(0)
    expect(wrapper.text()).toContain(injection)
    expect(wrapper.text()).toContain('<script>window.__previewPwned=2</script>')
    expect(
      (window as unknown as { __previewPwned?: number }).__previewPwned,
    ).toBeUndefined()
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
