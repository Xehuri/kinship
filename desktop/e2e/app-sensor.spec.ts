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

async function waitForSensorStatus(settings: SettingsPage): Promise<void> {
  const deadline = Date.now() + 20_000
  while (Date.now() < deadline) {
    const body = await settings.text()
    if (body.includes('运行中')) return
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
    await settings.waitForSelector('[data-test="sensor-status-card"]')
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
    await settings.screenshot(join(ARTIFACTS_DIR, `sensor-health-${Date.now()}.png`))

    await settings.click('[data-test="open-logs-settings"]')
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
  const sensor = await startFakeSensor({ instanceId: 'e2e-preview-instance' })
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

    const status = await settings.evaluate(`window.axeuh.getPreviewStatus()`)
    expect(status).toMatchObject({
      ok: true,
      data: {
        enabled: true,
        intervalSeconds: 20,
        privacy: expect.stringContaining('不上传服务器'),
        counters: { frames: 2, skippedFrames: 1 },
      },
    })
    expect(status.data.sources.clipboard.enabled).toBe(false)
    expect(status.data.sources.screen.engine).toBe('mss')

    const frames = await settings.evaluate(`window.axeuh.getPreviewFrames(5)`)
    expect(frames.ok).toBe(true)
    expect(frames.data.total).toBe(2)
    expect(frames.data.frames[0]).toMatchObject({
      id: 'f1',
      process: 'chrome.exe',
      changeRatio: 0.32,
    })
    expect(frames.data.frames[0].thumb.startsWith('data:image/jpeg;base64,')).toBe(true)
    expect(frames.data.frames[0].ocr.text).toContain('假引擎预览 OCR 文本')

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
      `window.axeuh.savePreviewConfig({ enabled: false, intervalSeconds: 30, sources: { screen: false } })`,
    )
    expect(saved.ok).toBe(true)
    expect(saved.data.enabled).toBe(false)
    expect(saved.data.intervalSeconds).toBe(30)
    expect(saved.data.sources.screen.enabled).toBe(false)

    const patched = sensor.requests.find((request: SensorRpcRequest) => {
      if (request.method !== 'preview.config.set') return false
      const params = request.params as Record<string, unknown> | undefined
      const patch = params?.['patch'] as Record<string, unknown> | undefined
      return patch?.['interval_seconds'] === 30
    })
    expect(patched).toBeDefined()
  } finally {
    await desktop.close()
    await sensor.close()
  }
})

test('settings render the data preview section', async () => {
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
    expect(sectionText).toContain('不上传服务器')

    // OCR 文本在折叠的 <details> 里，innerText 不包含折叠内容，改用 textContent 校验
    await settings.waitForSelector('[data-test="preview-ocr-list"]', 15_000)
    const ocrText = await settings.evaluate(
      "document.querySelector('[data-test=\"preview-ocr-list\"]')?.textContent ?? ''",
    )
    expect(ocrText).toContain('假引擎预览 OCR 文本')

    mkdirSync(ARTIFACTS_DIR, { recursive: true })
    await settings.screenshot(join(ARTIFACTS_DIR, `settings-preview-${Date.now()}.png`))
  } finally {
    await desktop.close()
    await sensor.close()
  }
})
