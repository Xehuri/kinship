import { appendFileSync, mkdirSync, readFileSync } from 'node:fs'
import { join } from 'node:path'
import { expect, test } from '@playwright/test'
import { ARTIFACTS_DIR, launchDesktop } from './helpers/electron.ts'
import { getSettingsPage } from './helpers/settings.ts'
import type { SettingsPage } from './helpers/settings.ts'
import { desktopBackground, hexToRgb } from './helpers/tokens.ts'
import { startFakeSensor } from './fixtures/fake-sensor.mjs'
import { startFixtureServer } from './fixtures/server.mjs'

const DESKTOP_DARK_BG = hexToRgb(desktopBackground('dark'))

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => {
    setTimeout(resolve, ms)
  })
}

async function readActiveNav(settings: SettingsPage): Promise<string> {
  const active = await settings.evaluate(
    "document.querySelector('.rail__item.is-active')?.getAttribute('data-test') ?? ''",
  )
  return typeof active === 'string' ? active : ''
}

async function clickNavAndExpect(settings: SettingsPage, id: string): Promise<void> {
  await settings.click(`[data-test="nav-${id}"]`)
  await sleep(900)
  expect(await readActiveNav(settings)).toBe(`nav-${id}`)
}

interface SensorRpcRequest {
  readonly method: string
  readonly params?: unknown
}

function readConfigPatch(request: SensorRpcRequest): Record<string, unknown> | null {
  if (request.method !== 'config.set') return null
  const params = request.params
  if (typeof params !== 'object' || params === null) return null
  const patch = (params as Record<string, unknown>)['patch']
  if (typeof patch !== 'object' || patch === null || Array.isArray(patch)) return null
  return patch as Record<string, unknown>
}

function readConfigPatches(requests: readonly SensorRpcRequest[]): Record<string, unknown>[] {
  const patches: Record<string, unknown>[] = []
  for (const request of requests) {
    const patch = readConfigPatch(request)
    if (patch !== null) patches.push(patch)
  }
  return patches
}

function readPreviewPatches(
  requests: readonly SensorRpcRequest[],
): Record<string, unknown>[] {
  const patches: Record<string, unknown>[] = []
  for (const request of requests) {
    if (request.method !== 'preview.config.set') continue
    const params = request.params
    if (typeof params !== 'object' || params === null) continue
    const patch = (params as Record<string, unknown>)['patch']
    if (typeof patch !== 'object' || patch === null || Array.isArray(patch)) continue
    patches.push(patch as Record<string, unknown>)
  }
  return patches
}

async function waitForSensorStatus(settings: SettingsPage): Promise<void> {
  const deadline = Date.now() + 20_000
  while (Date.now() < deadline) {
    const healthy = await settings.evaluate(
      `document.querySelector('[data-test="health-strip"]')?.getAttribute('data-tone') === 'ok'`,
    )
    if (healthy) return
    await new Promise<void>((resolve) => {
      setTimeout(resolve, 100)
    })
  }
  throw new Error(`等待采集端状态超时；当前文本：${await settings.text()}`)
}

test('settings save the sensor config through the fake sensor', async () => {
  const sensor = await startFakeSensor({
    token: 'e2e-sensor-token',
    instanceId: 'e2e-instance',
  })
  const desktop = await launchDesktop({
    env: {
      AXEUH_DISABLE_TRAY: '1',
      AXEUH_SERVER_URL: 'http://127.0.0.1:1',
      AXEUH_START_ROUTE: 'settings',
      ...sensor.env,
    },
  })

  try {
    const settings = await getSettingsPage(desktop)
    await settings.waitForText('桌面设置')
    await settings.click('[data-test="nav-sensor"]')
    await waitForSensorStatus(settings)

    await settings.fill('[data-test="idle-threshold"]', '120')
    await settings.click('[data-test="save-all"]')
    await settings.waitForText('更改已保存', 20_000)

    const requests = sensor.requests as readonly SensorRpcRequest[]
    const savedPatch = readConfigPatches(requests)
      .filter((patch) => patch['idle_threshold'] === 120)
      .at(-1)
    expect(savedPatch).toBeDefined()
    expect(savedPatch?.['idle_threshold']).toBe(120)
    expect(savedPatch?.['server_url']).toBe('http://127.0.0.1:1')

    await settings.waitForSelector('[data-test="health-strip"]')
    await settings.waitForSelector('[data-test="health-details"]')
    await settings.waitForSelector('[data-test="back-to-main-rail"]')

    await desktop.app.evaluate(({ BrowserWindow }) => {
      BrowserWindow.getAllWindows()[0]?.setSize(1200, 900)
    })
    await sleep(400)

    await clickNavAndExpect(settings, 'network')
    await settings.waitForSelector('[data-test="network-p2p-placeholder"]')
    await settings.evaluate(
      "document.getElementById('section-network')?.scrollIntoView({ block: 'start' })",
    )
    await sleep(250)
    mkdirSync(ARTIFACTS_DIR, { recursive: true })
    await settings.screenshot(join(ARTIFACTS_DIR, `network-settings-${Date.now()}.png`))
    await settings.screenshot(join(ARTIFACTS_DIR, `network-p2p-${Date.now()}.png`))

    await clickNavAndExpect(settings, 'startup')
    await sleep(250)
    await settings.screenshot(join(ARTIFACTS_DIR, `startup-settings-${Date.now()}.png`))

    await settings.evaluate("document.documentElement.setAttribute('data-theme', 'dark')")
    await sleep(300)
    const darkBackground = await settings.evaluate(
      'getComputedStyle(document.body).backgroundColor',
    )
    expect(darkBackground).toBe(DESKTOP_DARK_BG)
    await settings.screenshot(join(ARTIFACTS_DIR, `startup-settings-dark-${Date.now()}.png`))
    await settings.evaluate("document.documentElement.removeAttribute('data-theme')")
    await sleep(200)

    await desktop.app.evaluate(({ BrowserWindow }) => {
      BrowserWindow.getAllWindows()[0]?.setSize(760, 900)
    })
    await sleep(350)
    await settings.click('[data-test="nav-network"]')
    await sleep(200)
    await settings.evaluate(
      "document.getElementById('section-network')?.scrollIntoView({ block: 'start', behavior: 'instant' })",
    )
    await sleep(250)
    await settings.screenshot(join(ARTIFACTS_DIR, `network-settings-narrow-${Date.now()}.png`))
    await desktop.app.evaluate(({ BrowserWindow }) => {
      BrowserWindow.getAllWindows()[0]?.setSize(1200, 900)
    })
    await sleep(300)
    await settings.click('[data-test="nav-startup"]')
    await sleep(250)

    await settings.click('[data-test="startup-open-at-login"]')
    await sleep(500)
    const persistedWindow = JSON.parse(
      readFileSync(join(desktop.userDataDir, 'desktop-config.json'), 'utf8'),
    ) as { window?: { openAtLogin?: boolean } }
    expect(persistedWindow.window?.openAtLogin).toBe(true)
    await clickNavAndExpect(settings, 'about')
    await clickNavAndExpect(settings, 'sensor')
    await settings.click('[data-test="health-details"]')
    await settings.waitForSelector('[data-test="health-details-panel"]')
    await settings.screenshot(join(ARTIFACTS_DIR, `sensor-health-${Date.now()}.png`))

    await settings.click('[data-test="health-open-logs"]')
    await settings.waitForSelector('[data-test="log-viewer"]')
    await settings.waitForSelector('[data-test="log-path-desktop"]')
    mkdirSync(join(desktop.userDataDir, 'logs'), { recursive: true })
    appendFileSync(
      join(desktop.userDataDir, 'logs', 'desktop.log'),
      'E2E_LIVE_LOG_MARKER\n',
      'utf8',
    )
    await settings.waitForText('E2E_LIVE_LOG_MARKER', 15_000)
    await sleep(350)
    await settings.screenshot(
      join(ARTIFACTS_DIR, `sensor-log-desktop-${Date.now()}.png`),
    )

    await settings.evaluate("document.documentElement.setAttribute('data-theme', 'dark')")
    await sleep(300)
    expect(
      await settings.evaluate('getComputedStyle(document.body).backgroundColor'),
    ).toBe(DESKTOP_DARK_BG)
    await settings.screenshot(join(ARTIFACTS_DIR, `sensor-log-dark-${Date.now()}.png`))
    await settings.evaluate("document.documentElement.removeAttribute('data-theme')")
    await sleep(200)

    await settings.click('[data-test="log-tab-sensor"]')
    await settings.waitForSelector('[data-test="log-path-sensor"]')
    await sleep(250)
    await settings.screenshot(join(ARTIFACTS_DIR, `sensor-log-sensor-${Date.now()}.png`))
    await settings.click('[data-test="log-close"]')
    await sleep(150)
    const viewerClosed = await settings.evaluate(
      "document.querySelector('[data-test=\"log-viewer\"]') === null",
    )
    expect(viewerClosed).toBe(true)

    await desktop.close()
    expect(sensor.stopped).toBe(true)
  } finally {
    await desktop.close()
    await sensor.close()
  }
})

test('saves ordered network layers and synchronizes the layer TLS to the sensor', async () => {
  const fixture = await startFixtureServer()
  const sensor = await startFakeSensor({
    token: 'e2e-sensor-token',
    instanceId: 'e2e-instance',
  })
  const desktop = await launchDesktop({
    env: {
      AXEUH_DISABLE_TRAY: '1',
      AXEUH_SERVER_URL: 'http://127.0.0.1:1',
      AXEUH_START_ROUTE: 'settings',
      ...sensor.env,
    },
  })

  try {
    const settings = await getSettingsPage(desktop)
    await settings.waitForText('桌面设置')
    await settings.click('[data-test="nav-network"]')
    await settings.waitForSelector('[data-test="network-layer-expand-0"]')
    await settings.click('[data-test="network-layer-expand-0"]')
    await settings.waitForSelector('[data-test="network-layer-address-0"]')
    await sleep(300)

    await settings.fill('[data-test="network-layer-address-0"]', fixture.url)
    await settings.select('[data-test="network-layer-tls-0"]', 'insecure')
    await settings.check('[data-test="network-layer-insecure-ack-0"]')
    await settings.click('[data-test="network-save"]')
    await settings.waitForText('网络配置已保存并完成探测', 30_000)
    await settings.waitForText('可用')
    await settings.waitForSelector('[data-test="network-layer-current"]')

    const requests = sensor.requests as readonly SensorRpcRequest[]
    const savedPatch = readConfigPatches(requests)
      .filter((patch) => patch['server_url'] === fixture.url)
      .at(-1)
    expect(savedPatch).toBeDefined()
    expect(savedPatch?.['ssl_verify']).toBe(false)
    expect(savedPatch?.['ssl_ca_file']).toBe('')

    await desktop.app.evaluate(({ BrowserWindow }) => {
      BrowserWindow.getAllWindows()[0]?.setSize(1200, 900)
    })
    await sleep(400)
    await settings.evaluate(
      "document.getElementById('section-network')?.scrollIntoView({ block: 'start' })",
    )
    await sleep(350)
    await settings.screenshot(join(ARTIFACTS_DIR, `network-settings-${Date.now()}.png`))
  } finally {
    await desktop.close()
    await sensor.close()
    await fixture.close()
  }
})

test('preview IPC returns camelCase engine data over stdio', async () => {
  const sensor = await startFakeSensor({ instanceId: 'e2e-preview-instance', liveFrameMs: 0 })
  const desktop = await launchDesktop({
    waitForSpa: false,
    env: {
      AXEUH_DISABLE_TRAY: '1',
      AXEUH_SERVER_URL: 'http://127.0.0.1:1',
      AXEUH_START_ROUTE: 'settings',
      ...sensor.env,
    },
  })

  try {
    const settings = await getSettingsPage(desktop)
    await settings.waitForText('桌面设置')

    // 引擎 ready 握手有几百毫秒窗口，先等 IPC 真正可用再断言字段
    await expect
      .poll(
        async () =>
          settings.evaluate(`window.axeuh.getPreviewStatus().then((result) => result.ok)`),
        { timeout: 20_000 },
      )
      .toBe(true)

    const status = await settings.evaluate(`window.axeuh.getPreviewStatus()`)
    expect(status).toMatchObject({
      ok: true,
      data: {
        enabled: true,
        intervalSeconds: 20,
        privacy: expect.stringContaining('默认只保存在本机内存'),
        counters: { frames: 2, skippedFrames: 1 },
      },
    })
    expect(status.data.sources.clipboard.enabled).toBe(false)
    expect(status.data.sources.screen.engine).toBe('mss')
    expect(status.data.sources.uia).toMatchObject({
      enabled: true,
      available: true,
      engine: 'uiautomation',
    })
    expect(status.data.captureMode).toBe('event')
    expect(status.data.minIntervalSeconds).toBe(3)
    expect(status.data.ocr.selected).toBe('auto')
    expect(status.data.ocr.engine).toBe('winsdk')
    expect(status.data.ocr.engines).toHaveLength(5)
    expect(status.data.uia).toMatchObject({
      selected: 'uiautomation',
      available: true,
      last: { app: 'chrome.exe', elements: 128 },
    })

    const frames = await settings.evaluate(`window.axeuh.getPreviewFrames(5)`)
    expect(frames.ok).toBe(true)
    expect(frames.data.total).toBe(2)
    expect(frames.data.frames[0]).toMatchObject({
      id: 'f1',
      process: 'chrome.exe',
      changeRatio: 0.32,
      trigger: 'visual_change',
      triggerDetail: 'chrome.exe → Code.exe',
      textSource: 'uia',
      aligned: true,
      dedupedHits: 1,
      textChars: 19,
    })
    expect(frames.data.frames[0].thumb.startsWith('data:image/jpeg;base64,')).toBe(true)
    expect(frames.data.frames[0].ocr.text).toContain('假引擎预览 OCR 文本')
    expect(frames.data.frames[0].text).toContain('假引擎结构化文本')
    expect(frames.data.frames[0].uia.elements).toBe(128)
    expect(frames.data.frames[0].elementsPreview).toHaveLength(2)
    expect(frames.data.frames[0].elementsPreview[1]).toMatchObject({
      role: 'Button',
      name: '提交',
      rect: [10, 20, 110, 60],
      depth: 2,
    })

    const uia = await settings.evaluate(`window.axeuh.testPreviewUia()`)
    expect(uia).toMatchObject({
      ok: true,
      data: { app: 'chrome.exe', hwnd: 132456, elements: 128, chars: 1843, elapsedMs: 46 },
    })
    expect(uia.data.windowRect).toEqual([0, 0, 1920, 1040])
    expect(uia.data.nodes).toHaveLength(2)
    expect(uia.data.nodes[1]).toMatchObject({ role: 'Button', name: '提交', depth: 2 })

    // 采集历史：轻量摘要（无缩略图/全文），按 id 取完整详情
    const history = await settings.evaluate(`window.axeuh.getPreviewHistory(10)`)
    expect(history.ok).toBe(true)
    expect(history.data.total).toBe(2)
    expect(history.data.frames).toHaveLength(2)
    expect(typeof history.data.capacity).toBe('number')
    expect(history.data.frames[0]).toMatchObject({
      id: 'f1',
      process: 'chrome.exe',
      trigger: 'visual_change',
      textSource: 'uia',
      textChars: 19,
    })
    expect(history.data.frames[0].textHead).toContain('假引擎结构化文本')
    expect(history.data.frames[0].thumb).toBeUndefined()
    expect(history.data.frames[0].text).toBeUndefined()

    const detail = await settings.evaluate(`window.axeuh.getPreviewFrame('f1')`)
    expect(detail.ok).toBe(true)
    expect(detail.data.id).toBe('f1')
    expect(detail.data.text).toContain('假引擎结构化文本')
    expect(detail.data.elementsPreview).toHaveLength(2)
    const missingFrame = await settings.evaluate(`window.axeuh.getPreviewFrame('f404')`)
    expect(missingFrame.ok).toBe(false)

    // 立即采集：真的追加一帧，并进入历史
    const captured = await settings.evaluate(`window.axeuh.capturePreviewNow()`)
    expect(captured.ok).toBe(true)
    expect(captured.data).toMatchObject({ ok: true })
    expect(captured.data.id.length).toBeGreaterThan(0)
    const historyAfterCapture = await settings.evaluate(`window.axeuh.getPreviewHistory(10)`)
    expect(historyAfterCapture.data.total).toBe(3)
    expect(
      historyAfterCapture.data.frames.some(
        (frame: { id: string }) => frame.id === captured.data.id,
      ),
    ).toBe(true)

    // 窗口枚举 + 按 hwnd 读取 UIA（点选目标窗口的那条链路）
    const windows = await settings.evaluate(`window.axeuh.listPreviewWindows(10)`)
    expect(windows.ok).toBe(true)
    expect(windows.data.available).toBe(true)
    expect(windows.data.windows.length).toBeGreaterThanOrEqual(1)
    const targetWindow = windows.data.windows[0]
    expect(typeof targetWindow.hwnd).toBe('number')
    const targetedUia = await settings.evaluate(
      `window.axeuh.testPreviewUia({ hwnd: ${String(targetWindow.hwnd)}, maxElements: 5 })`,
    )
    expect(targetedUia.ok).toBe(true)
    expect(targetedUia.data.hwnd).toBe(targetWindow.hwnd)

    const image = await settings.evaluate(`window.axeuh.getPreviewFrameImage('f1')`)
    expect(image).toMatchObject({ ok: true, data: { id: 'f1', mime: 'image/jpeg' } })
    expect(image.data.base64.length).toBeGreaterThan(10)

    const apps = await settings.evaluate(`window.axeuh.getPreviewApps(5)`)
    expect(apps.ok).toBe(true)
    expect(apps.data.current.process).toBe('chrome.exe')
    expect(apps.data.today[0].share).toBeCloseTo(0.62)
    expect(apps.data.totalSeconds).toBe(5800)

    const clipboard = await settings.evaluate(`window.axeuh.getPreviewClipboard(5)`)
    expect(clipboard).toMatchObject({ ok: true, data: { available: true, enabled: false } })

    const activity = await settings.evaluate(`window.axeuh.getPreviewActivity(30)`)
    expect(activity.ok).toBe(true)
    expect(activity.data.idleSeconds).toBe(12)
    expect(activity.data.minutes.length).toBe(2)

    const saved = await settings.evaluate(
      `window.axeuh.savePreviewConfig({ enabled: false, captureMode: 'interval', intervalSeconds: 30, minIntervalSeconds: 5, ocrEngine: 'tesseract', sources: { screen: false, uia: false } })`,
    )
    expect(saved.ok).toBe(true)
    expect(saved.data.enabled).toBe(false)
    expect(saved.data.intervalSeconds).toBe(30)
    expect(saved.data.minIntervalSeconds).toBe(5)
    expect(saved.data.captureMode).toBe('interval')
    expect(saved.data.sources.screen.enabled).toBe(false)
    expect(saved.data.sources.uia.enabled).toBe(false)
    expect(saved.data.ocr.selected).toBe('tesseract')

    const patched = sensor.requests.find((request: SensorRpcRequest) => {
      if (request.method !== 'preview.config.set') return false
      const params = request.params as Record<string, unknown> | undefined
      const patch = params?.['patch'] as Record<string, unknown> | undefined
      return patch?.['interval_seconds'] === 30
    })
    expect(patched).toBeDefined()

    const v2Patch = readPreviewPatches(sensor.requests as readonly SensorRpcRequest[]).find(
      (patch) =>
        patch['ocr_engine'] === 'tesseract' &&
        patch['min_interval_seconds'] === 5 &&
        patch['capture_mode'] === 'interval',
    )
    expect(v2Patch).toBeDefined()
    expect((v2Patch?.['sources'] as Record<string, unknown>)['uia']).toBe(false)
  } finally {
    await desktop.close()
    await sensor.close()
  }
})

test('settings render the data preview section with history, detail and UIA target picking', async () => {
  const sensor = await startFakeSensor({ instanceId: 'e2e-preview-ui-instance' })
  const desktop = await launchDesktop({
    waitForSpa: false,
    env: {
      AXEUH_DISABLE_TRAY: '1',
      AXEUH_SERVER_URL: 'http://127.0.0.1:1',
      AXEUH_START_ROUTE: 'settings',
      ...sensor.env,
    },
  })

  try {
    const settings = await getSettingsPage(desktop)
    await settings.waitForText('桌面设置')

    await settings.waitForSelector('[data-test="nav-preview"]')
    await settings.click('[data-test="nav-preview"]')
    await settings.waitForSelector('#section-preview')
    await settings.waitForSelector('[data-test="data-preview-panel"]')

    const sectionText = await settings.evaluate(
      "document.getElementById('section-preview')?.textContent ?? ''",
    )
    expect(sectionText).toContain('数据预览')
    expect(sectionText).toContain('默认只保存在本机内存')

    // 采集历史列表：假引擎种子 2 帧（等就绪后再数，避免历史首帧先到的竞态）
    await settings.waitForSelector('[data-test="preview-history-list"]', 20_000)
    await expect
      .poll(
        async () =>
          settings.evaluate(`document.querySelectorAll('[data-test="preview-history-item"]').length`),
        { timeout: 20_000 },
      )
      .toBeGreaterThanOrEqual(2)
    const initialCount = await settings.evaluate(
      `document.querySelectorAll('[data-test="preview-history-item"]').length`,
    )
    expect(initialCount).toBeGreaterThanOrEqual(2)

    // 标签页结构：一行工具条 + 七个标签 + 只渲染当前面板
    await settings.waitForSelector('[data-test="preview-tabs"]')
    const tabKeys = await settings.evaluate(
      `Array.from(document.querySelectorAll('[data-test="preview-tabs"] [role="tab"]')).map((tab) => tab.getAttribute('data-test') ?? '')`,
    )
    expect(tabKeys).toEqual([
      'preview-tab-history',
      'preview-tab-detail',
      'preview-tab-ocr',
      'preview-tab-apps',
      'preview-tab-clipboard',
      'preview-tab-activity',
      'preview-tab-settings',
    ])
    expect(
      await settings.evaluate(
        `document.querySelector('[data-test="preview-panel-history"]') !== null`,
      ),
    ).toBe(true)
    expect(
      await settings.evaluate(`document.querySelector('[data-test="preview-panel-ocr"]') !== null`),
    ).toBe(false)

    // 实时：假引擎每 1.5s 推一帧，列表在 15s 内增长，徽标进入 live 态
    await expect
      .poll(
        async () =>
          settings.evaluate(`document.querySelectorAll('[data-test="preview-history-item"]').length`),
        { timeout: 20_000 },
      )
      .toBeGreaterThan(initialCount)
    await expect
      .poll(
        async () =>
          settings.evaluate(
            `document.querySelector('[data-test="preview-realtime-badge"]')?.getAttribute('data-state') ?? ''`,
          ),
        { timeout: 15_000 },
      )
      .toBe('live')

    // 选中历史里的 f1，详情展示该帧的结构化文本与触发原因
    await settings.waitForSelector('[data-test="preview-history-item"][data-frame-id="f1"]')
    await settings.click('[data-test="preview-history-item"][data-frame-id="f1"]')
    // 点历史行会自动切到「记录详情」标签
    await settings.waitForSelector('[data-test="preview-panel-detail"]', 15_000)
    expect(
      await settings.evaluate(
        `document.querySelector('[data-test="preview-panel-history"]') !== null`,
      ),
    ).toBe(false)
    await settings.waitForSelector('[data-test="preview-detail-text"]', 15_000)
    const detailText = await settings.evaluate(
      `document.querySelector('[data-test="preview-detail-text"]')?.textContent ?? ''`,
    )
    expect(detailText).toContain('假引擎结构化文本')
    const frameTrigger = await settings.evaluate(
      `document.querySelector('[data-test="preview-frame-trigger"]')?.textContent ?? ''`,
    )
    expect(frameTrigger).toContain('画面变化')
    const frameTextSource = await settings.evaluate(
      `document.querySelector('[data-test="preview-frame-text-source"]')?.textContent ?? ''`,
    )
    expect(frameTextSource).toContain('可访问性树')

    // OCR 标签页：切换后展示该帧 OCR 文本
    await settings.click('[data-test="preview-detail-tab-ocr"]')
    await settings.waitForSelector('[data-test="preview-detail-ocr"]', 10_000)
    const detailOcr = await settings.evaluate(
      `document.querySelector('[data-test="preview-detail-ocr"]')?.textContent ?? ''`,
    )
    expect(detailOcr).toContain('假引擎预览 OCR 文本')

    // 立即采集：提示已采集，历史里出现 manual 帧
    await settings.click('[data-test="preview-capture-now"]')
    await settings.waitForSelector('[data-test="preview-capture-message"]', 10_000)
    const captureMessage = await settings.evaluate(
      `document.querySelector('[data-test="preview-capture-message"]')?.textContent ?? ''`,
    )
    expect(captureMessage).toContain('已采集一帧')
    // 回历史标签确认 manual 帧进入列表
    await settings.click('[data-test="preview-tab-history"]')
    await settings.waitForSelector('[data-test="preview-panel-history"]')
    await expect
      .poll(
        async () =>
          settings.evaluate(
            `Array.from(document.querySelectorAll('[data-test="preview-history-item"]')).some((item) => (item.getAttribute('data-frame-id') ?? '').startsWith('manual-'))`,
          ),
        { timeout: 15_000 },
      )
      .toBe(true)

    // 采集设置标签：OCR 引擎不可用带原因，切换后即时保存
    await settings.click('[data-test="preview-tab-settings"]')
    await settings.waitForSelector('[data-test="preview-panel-settings"]', 10_000)
    await settings.waitForSelector('[data-test="preview-ocr-engine"]', 10_000)
    const engineOptions = await settings.evaluate(
      `Array.from(document.querySelectorAll('[data-test="preview-ocr-engine"] option')).map((option) => option.textContent ?? '')`,
    )
    expect(engineOptions).toContain('Tesseract（不可用：假引擎未安装 tesseract 命令）')
    await settings.select('[data-test="preview-ocr-engine"]', 'tesseract')
    await expect
      .poll(
        async () =>
          readPreviewPatches(sensor.requests as readonly SensorRpcRequest[]).some(
            (patch) => patch['ocr_engine'] === 'tesseract',
          ),
        { timeout: 15_000 },
      )
      .toBe(true)

    // OCR 触发条件：四项即时保存（策略立即提交，数字 600ms 防抖，进程名单 700ms 防抖）
    await settings.waitForSelector('[data-test="preview-ocr-trigger-mode"]', 10_000)
    // 默认值：最少字符数 0、最少行数 7
    const triggerDefaults = await settings.evaluate(`(() => {
      const read = (selector) => {
        const element = document.querySelector(selector)
        return element instanceof HTMLInputElement ? element.value : ''
      }
      return {
        chars: read('[data-test="preview-ocr-min-chars"]'),
        lines: read('[data-test="preview-ocr-min-lines"]'),
      }
    })()`)
    expect(triggerDefaults).toEqual({ chars: '0', lines: '7' })
    await settings.select('[data-test="preview-ocr-trigger-mode"]', 'always')
    await settings.fill('[data-test="preview-ocr-min-chars"]', '0')
    await settings.fill('[data-test="preview-ocr-min-lines"]', '5')
    await settings.fill('[data-test="preview-ocr-force-processes"]', 'chrome.exe, notepad.exe')
    await expect
      .poll(
        async () => {
          const patches = readPreviewPatches(sensor.requests as readonly SensorRpcRequest[])
          const forced = patches
            .filter((patch) => Array.isArray(patch['ocr_force_processes']))
            .at(-1)?.['ocr_force_processes'] as string[] | undefined
          return (
            patches.some((patch) => patch['ocr_trigger_mode'] === 'always') &&
            patches.some((patch) => patch['ocr_min_chars'] === 0) &&
            patches.some((patch) => patch['ocr_min_lines'] === 5) &&
            Array.isArray(forced) &&
            forced.includes('chrome.exe') &&
            forced.includes('notepad.exe')
          )
        },
        { timeout: 20_000 },
      )
      .toBe(true)

    // 上传开关：默认关闭 → 打开后即时保存，并显示已上传/队列状态
    await settings.waitForSelector('[data-test="preview-upload-enabled"]', 10_000)
    const uploadStatusOff = await settings.evaluate(
      `document.querySelector('[data-test="preview-upload-status"]')?.textContent ?? ''`,
    )
    expect(uploadStatusOff).toContain('未开启上传')
    await settings.click('[data-test="preview-upload-enabled"]')
    await expect
      .poll(
        async () =>
          readPreviewPatches(sensor.requests as readonly SensorRpcRequest[]).some(
            (patch) => patch['upload_enabled'] === true,
          ),
        { timeout: 15_000 },
      )
      .toBe(true)
    await expect
      .poll(
        async () =>
          settings.evaluate(
            `document.querySelector('[data-test="preview-upload-status"]')?.textContent ?? ''`,
          ),
        { timeout: 25_000 },
      )
      .toContain('已上传')
    const uploadStatusOn = await settings.evaluate(
      `document.querySelector('[data-test="preview-upload-status"]')?.textContent ?? ''`,
    )
    expect(uploadStatusOn).toContain('队列')

    // 上传截图：默认关闭（质量下拉禁用）→ 打开并选缩略图 → 状态行出现截图计数
    await settings.waitForSelector('[data-test="preview-upload-images"]', 10_000)
    const qualityDisabledWhenOff = await settings.evaluate(
      `(() => {
        const element = document.querySelector('[data-test="preview-upload-image-quality"]')
        return element instanceof HTMLSelectElement ? element.disabled : null
      })()`,
    )
    expect(qualityDisabledWhenOff).toBe(true)
    await settings.click('[data-test="preview-upload-images"]')
    await expect
      .poll(
        async () =>
          readPreviewPatches(sensor.requests as readonly SensorRpcRequest[]).some(
            (patch) => patch['upload_images_enabled'] === true,
          ),
        { timeout: 15_000 },
      )
      .toBe(true)
    await expect
      .poll(
        async () =>
          settings.evaluate(
            `(() => {
              const element = document.querySelector('[data-test="preview-upload-image-quality"]')
              return element instanceof HTMLSelectElement && !element.disabled
            })()`,
          ),
        { timeout: 15_000 },
      )
      .toBe(true)
    await settings.select('[data-test="preview-upload-image-quality"]', 'thumb')
    await expect
      .poll(
        async () =>
          readPreviewPatches(sensor.requests as readonly SensorRpcRequest[]).some(
            (patch) => patch['upload_image_quality'] === 'thumb',
          ),
        { timeout: 15_000 },
      )
      .toBe(true)
    await expect
      .poll(
        async () =>
          settings.evaluate(
            `document.querySelector('[data-test="preview-upload-status"]')?.textContent ?? ''`,
          ),
        { timeout: 25_000 },
      )
      .toMatch(/截图 [1-9]\d* 张/)

    await settings.evaluate(
      `document.querySelector('[data-test="preview-upload-enabled"]')?.scrollIntoView({ block: 'center', behavior: 'instant' })`,
    )
    await sleep(300)
    mkdirSync(ARTIFACTS_DIR, { recursive: true })
    await settings.screenshot(
      join(ARTIFACTS_DIR, `settings-preview-upload-${Date.now()}.png`),
    )

    // 回到「记录详情」标签再做 UIA 读取（面板按标签渲染，切走会重置局部状态）
    await settings.click('[data-test="preview-tab-detail"]')
    await settings.waitForSelector('[data-test="preview-panel-detail"]', 10_000)
    // 读取 UIA：3 秒倒计时后读前台窗口，结果显示应用与节点
    await settings.click('[data-test="preview-uia-test"]')
    await settings.waitForSelector('[data-test="preview-uia-countdown"]', 5_000)
    await settings.waitForSelector('[data-test="preview-uia-test-result"]', 25_000)
    const uiaResult = await settings.evaluate(
      `document.querySelector('[data-test="preview-uia-test-result"]')?.textContent ?? ''`,
    )
    expect(uiaResult).toContain('chrome.exe')

    // 选择窗口：按 hwnd 定点读取，避免只读到自己
    await settings.click('[data-test="preview-uia-window-select"]')
    await settings.waitForSelector('[data-test="preview-uia-window-option"]', 15_000)
    const windowHwnd = await settings.evaluate(
      `Number(document.querySelector('[data-test="preview-uia-window-option"]')?.getAttribute('data-hwnd') ?? '0')`,
    )
    expect(windowHwnd).toBeGreaterThan(0)
    await settings.click('[data-test="preview-uia-window-option"]')
    await expect
      .poll(
        async () =>
          (sensor.requests as readonly SensorRpcRequest[])
            .filter((request) => request.method === 'preview.uia.test')
            .some(
              (request) =>
                (request.params as Record<string, unknown> | undefined)?.['hwnd'] === windowHwnd,
            ),
        { timeout: 20_000 },
      )
      .toBe(true)

    // OCR 文本标签：列表来自最近命中 OCR 的帧，展开看全文
    await settings.click('[data-test="preview-tab-ocr"]')
    await settings.waitForSelector('[data-test="preview-panel-ocr"]', 10_000)
    await settings.waitForSelector('[data-test="preview-ocr-list"]', 20_000)
    const ocrStatus = await settings.evaluate(
      `document.querySelector('[data-test="preview-ocr-status"]')?.textContent ?? ''`,
    )
    expect(ocrStatus).toContain('实际引擎')
    expect(ocrStatus).toContain('有 OCR 文本')
    // 触发摘要跟随刚保存的策略：always
    await expect
      .poll(
        async () =>
          settings.evaluate(
            `document.querySelector('[data-test="preview-ocr-trigger-summary"]')?.textContent ?? ''`,
          ),
        { timeout: 15_000 },
      )
      .toContain('总是 OCR')
    await settings.click('[data-test="preview-ocr-toggle"]')
    await settings.waitForSelector('[data-test="preview-ocr-text"]', 15_000)
    const ocrText = await settings.evaluate(
      `document.querySelector('[data-test="preview-ocr-text"]')?.textContent ?? ''`,
    )
    expect(ocrText).toContain('假引擎预览 OCR 文本')

    // OCR 条目「在详情中查看」：落到记录详情并自动定位 OCR 子标签
    await settings.click('[data-test="preview-ocr-open-detail"][data-frame-id="f1"]')
    await settings.waitForSelector('[data-test="preview-panel-detail"]', 10_000)
    await settings.waitForSelector('[data-test="preview-frame-ocr-text"]', 15_000)
    const detailOcrFromList = await settings.evaluate(
      `document.querySelector('[data-test="preview-frame-ocr-text"]')?.textContent ?? ''`,
    )
    expect(detailOcrFromList).toContain('假引擎预览 OCR 文本')

    // 没有 OCR 的帧（f2 空闲兜底帧）：详情 OCR 子标签展示「本帧未跑 OCR」的原因
    await settings.click('[data-test="preview-tab-history"]')
    await settings.waitForSelector('[data-test="preview-history-item"][data-frame-id="f2"]', 10_000)
    await settings.click('[data-test="preview-history-item"][data-frame-id="f2"]')
    await settings.waitForSelector('[data-test="preview-panel-detail"]', 10_000)
    await settings.click('[data-test="preview-detail-tab-ocr"]')
    await settings.waitForSelector('[data-test="preview-detail-ocr-empty"]', 10_000)
    const skipReason = await settings.evaluate(
      `document.querySelector('[data-test="preview-detail-ocr-skip"]')?.textContent ?? ''`,
    )
    expect(skipReason).toContain('本帧未跑 OCR')
    expect(skipReason).toContain('文本已够用')
    mkdirSync(ARTIFACTS_DIR, { recursive: true })
    await settings.screenshot(
      join(ARTIFACTS_DIR, `settings-preview-ocr-skip-${Date.now()}.png`),
    )
    await settings.click('[data-test="preview-detail-open-ocr-list"]')
    await settings.waitForSelector('[data-test="preview-panel-ocr"]', 10_000)

    // 查看日志：工具条入口直接打开日志面板（以前藏在健康条详情里）
    await settings.click('[data-test="preview-open-logs"]')
    await settings.waitForSelector('[data-test="log-viewer"]', 15_000)
    await settings.click('[data-test="log-close"]')
    await expect
      .poll(
        async () =>
          settings.evaluate(`document.querySelector('[data-test="log-viewer"]') === null`),
        { timeout: 10_000 },
      )
      .toBe(true)

    mkdirSync(ARTIFACTS_DIR, { recursive: true })
    const stamp = Date.now()
    await sleep(250)
    await settings.screenshot(join(ARTIFACTS_DIR, `settings-preview-ocr-${stamp}.png`))
    await settings.click('[data-test="preview-tab-history"]')
    await settings.waitForSelector('[data-test="preview-panel-history"]')
    await sleep(300)
    await settings.screenshot(join(ARTIFACTS_DIR, `settings-preview-${stamp}.png`))
    await settings.click('[data-test="preview-tab-detail"]')
    await settings.waitForSelector('[data-test="preview-detail-text"]', 15_000)
    await sleep(300)
    await settings.screenshot(join(ARTIFACTS_DIR, `settings-preview-detail-${stamp}.png`))
    await settings.click('[data-test="preview-tab-settings"]')
    await settings.waitForSelector('[data-test="preview-panel-settings"]')
    await sleep(250)
    // 把「OCR 触发条件」分组滚进视口再截图（证据：四项控件 + 提示文案）
    await settings.evaluate(
      `document.querySelector('[data-test="preview-ocr-trigger-mode"]')?.scrollIntoView({ block: 'center', behavior: 'instant' })`,
    )
    await sleep(300)
    await settings.screenshot(join(ARTIFACTS_DIR, `settings-preview-settings-${stamp}.png`))
  } finally {
    await desktop.close()
    await sensor.close()
  }
})
