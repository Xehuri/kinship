import { mkdirSync } from 'node:fs'
import { join } from 'node:path'
import { expect, test } from '@playwright/test'
import { ARTIFACTS_DIR, launchDesktop } from './helpers/electron.ts'
import { getSettingsPage } from './helpers/settings.ts'
import { startFakeSensor } from './fixtures/fake-sensor.mjs'

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => {
    setTimeout(resolve, ms)
  })
}

const READ_HEADER_LAYOUT = `(() => {
  const rect = (selector) => {
    const element = document.querySelector(selector)
    if (element === null) return null
    const box = element.getBoundingClientRect()
    return { left: box.left, right: box.right, top: box.top, bottom: box.bottom, width: box.width }
  }
  const rail = rect('.rail')
  const title = rect('.settings-head__title')
  const actions = rect('.settings-head__actions')
  const chip = rect('[data-test="active-connection"]')
  const back = rect('[data-test="back-to-main"]')
  const header = rect('.settings-head')
  const scroll = rect('.settings-scroll')
  if (rail === null || title === null || actions === null || chip === null || back === null || header === null || scroll === null) {
    return { ok: false }
  }
  return {
    ok: true,
    railWidth: Math.round(rail.width),
    actionsInside:
      actions.left >= rail.right - 1 &&
      actions.right <= window.innerWidth + 1 &&
      actions.top >= 0,
    chipInside: chip.left >= 0 && chip.right <= window.innerWidth + 1,
    backInside: back.left >= 0 && back.right <= window.innerWidth + 1,
    actionsClearOfTitle:
      actions.top >= title.bottom - 1 || actions.left >= title.right - 1,
    headerAboveScroll: header.bottom <= scroll.top + 1,
    horizontalOverflow: document.documentElement.scrollWidth > document.documentElement.clientWidth,
  }
})()`

/** 左侧栏是标签栏：D0M 里同时只能存在一个 settings-section。 */
const READ_SECTIONS = `(() => {
  const ids = Array.from(document.querySelectorAll('.settings-section')).map((node) => node.id)
  return {
    ok: true,
    ids,
    count: ids.length,
    activeNav: document.querySelector('.rail__item.is-active')?.getAttribute('data-test') ?? '',
    wideContent: document.querySelector('.settings-content--wide') !== null,
    footerSave: document.querySelector('[data-test="save-all"]') !== null,
  }
})()`

const READ_HEALTH_LAYOUT = `(() => {
  const strip = document.querySelector('[data-test="health-strip"]')
  const section = document.getElementById('section-sensor')
  if (strip === null || section === null) return { ok: false }
  const style = getComputedStyle(strip)
  return {
    ok: true,
    insideSensorSection: section.contains(strip),
    position: style.position,
    stripHeight: Math.round(strip.getBoundingClientRect().height),
  }
})()`

test('settings layout pages between rail tabs and keeps the header actions visible', async () => {
  const sensor = await startFakeSensor({
    token: 'e2e-layout-sensor-token',
    instanceId: 'e2e-layout-instance',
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
    mkdirSync(ARTIFACTS_DIR, { recursive: true })
    const stamp = Date.now()

    // 默认只渲染「网络」这一页，其它分区不在 DOM 里
    await expect(await settings.evaluate(READ_SECTIONS)).toMatchObject({
      ok: true,
      ids: ['section-network'],
      activeNav: 'nav-network',
      wideContent: false,
      footerSave: false,
    })

    await desktop.app.evaluate(({ BrowserWindow }) => {
      BrowserWindow.getAllWindows()[0]?.setSize(960, 900)
    })
    await sleep(400)
    await settings.evaluate("document.querySelector('.settings-scroll')?.scrollTo({ top: 0, behavior: 'instant' })")
    await sleep(200)
    await expect(await settings.evaluate(READ_HEADER_LAYOUT)).toMatchObject({
      ok: true,
      railWidth: 64,
      actionsInside: true,
      chipInside: true,
      backInside: true,
      actionsClearOfTitle: true,
      headerAboveScroll: true,
      horizontalOverflow: false,
    })
    await settings.screenshot(join(ARTIFACTS_DIR, `settings-960-network-${stamp}.png`))

    // 切到「数据预览」：只有这一页，并且内容区加宽
    await settings.click('[data-test="nav-preview"]')
    await settings.waitForSelector('#section-preview')
    await expect(await settings.evaluate(READ_SECTIONS)).toMatchObject({
      ok: true,
      ids: ['section-preview'],
      activeNav: 'nav-preview',
      wideContent: true,
      footerSave: false,
    })
    await settings.screenshot(join(ARTIFACTS_DIR, `settings-960-preview-${stamp}.png`))

    // 切到「PC 采集端」：健康条在这一页里且不吸顶；底栏保存按钮只在这一页
    await settings.click('[data-test="nav-sensor"]')
    await settings.waitForSelector('#section-sensor')
    await expect(await settings.evaluate(READ_SECTIONS)).toMatchObject({
      ok: true,
      ids: ['section-sensor'],
      activeNav: 'nav-sensor',
      wideContent: false,
      footerSave: true,
    })
    await settings.waitForSelector('[data-test="health-strip"]')
    await expect(await settings.evaluate(READ_HEALTH_LAYOUT)).toMatchObject({
      ok: true,
      insideSensorSection: true,
      position: 'static',
    })
    const healthStripHeight = await settings.evaluate(
      `Math.round(document.querySelector('[data-test="health-strip"]')?.getBoundingClientRect().height ?? 0)`,
    )
    expect(healthStripHeight).toBeLessThanOrEqual(72)
    await settings.screenshot(join(ARTIFACTS_DIR, `settings-960-sensor-${stamp}.png`))

    // 回「网络」：底栏隐藏，分页不残留上一页
    await settings.click('[data-test="nav-network"]')
    await settings.waitForSelector('#section-network')
    await expect(await settings.evaluate(READ_SECTIONS)).toMatchObject({
      ok: true,
      ids: ['section-network'],
      activeNav: 'nav-network',
      footerSave: false,
    })

    // 1200 宽下重新确认 header 与分页
    await desktop.app.evaluate(({ BrowserWindow }) => {
      BrowserWindow.getAllWindows()[0]?.setSize(1200, 900)
    })
    await sleep(400)
    await settings.evaluate("document.querySelector('.settings-scroll')?.scrollTo({ top: 0, behavior: 'instant' })")
    await sleep(200)
    await expect(await settings.evaluate(READ_HEADER_LAYOUT)).toMatchObject({
      ok: true,
      railWidth: 216,
      actionsInside: true,
      chipInside: true,
      backInside: true,
      actionsClearOfTitle: true,
      headerAboveScroll: true,
      horizontalOverflow: false,
    })
    await settings.screenshot(join(ARTIFACTS_DIR, `settings-1200-network-${stamp}.png`))

    await settings.click('[data-test="nav-reset"]')
    await settings.waitForSelector('#section-reset')
    await expect(await settings.evaluate(READ_SECTIONS)).toMatchObject({
      ok: true,
      ids: ['section-reset'],
      activeNav: 'nav-reset',
      footerSave: false,
    })
    await settings.screenshot(join(ARTIFACTS_DIR, `settings-1200-reset-${stamp}.png`))
  } finally {
    await desktop.close()
    await sensor.close()
  }
})
