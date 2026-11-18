// @vitest-environment node
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { describe, expect, it } from 'vitest'
import { IPC } from '../../src/shared/ipc'

const PRELOAD_SOURCE = readFileSync(
  fileURLToPath(new URL('../../src/preload/preload.ts', import.meta.url)),
  'utf8',
)
const HANDLERS_SOURCE = readFileSync(
  fileURLToPath(new URL('../../src/main/ipc/handlers.ts', import.meta.url)),
  'utf8',
)
const DESKTOP_APP_SOURCE = readFileSync(
  fileURLToPath(new URL('../../src/main/desktop-app.ts', import.meta.url)),
  'utf8',
)

// main -> renderer 的单向通道：preload 订阅即可，不需要 ipcMain handler。
const EVENTS_ONLY_CHANNELS: ReadonlySet<string> = new Set(['PREVIEW_EVENT'])

function previewChannelNames(): string[] {
  return Object.keys(IPC).filter((name) => name.startsWith('PREVIEW_'))
}

describe('IPC contract', () => {
  it('uses unique channel names', () => {
    const channels = Object.values(IPC)
    expect(new Set(channels).size).toBe(channels.length)
  })

  it('namespaces every channel under axeuh:', () => {
    for (const channel of Object.values(IPC)) {
      expect(channel).toMatch(/^axeuh:[a-z0-9:-]+$/)
    }
  })

  it('exposes BOOTSTRAP_GET as a string', () => {
    expect(typeof IPC.BOOTSTRAP_GET).toBe('string')
  })

  it('registers the thirteen preview channels and retires the panel channel', () => {
    expect(IPC.PREVIEW_STATUS_GET).toBe('axeuh:preview:status:get')
    expect(IPC.PREVIEW_CONFIG_SAVE).toBe('axeuh:preview:config:save')
    expect(IPC.PREVIEW_FRAMES_GET).toBe('axeuh:preview:frames:get')
    expect(IPC.PREVIEW_FRAME_IMAGE_GET).toBe('axeuh:preview:frame:image:get')
    expect(IPC.PREVIEW_HISTORY_GET).toBe('axeuh:preview:history:get')
    expect(IPC.PREVIEW_FRAME_GET).toBe('axeuh:preview:frame:get')
    expect(IPC.PREVIEW_CAPTURE_NOW).toBe('axeuh:preview:capture:now')
    expect(IPC.PREVIEW_WINDOWS_GET).toBe('axeuh:preview:windows:get')
    expect(IPC.PREVIEW_APPS_GET).toBe('axeuh:preview:apps:get')
    expect(IPC.PREVIEW_CLIPBOARD_GET).toBe('axeuh:preview:clipboard:get')
    expect(IPC.PREVIEW_ACTIVITY_GET).toBe('axeuh:preview:activity:get')
    expect(IPC.PREVIEW_UIA_TEST).toBe('axeuh:preview:uia-test')
    expect(IPC.PREVIEW_EVENT).toBe('axeuh:preview:event')
    expect(Object.values(IPC)).not.toContain('axeuh:sensor:panel:open')
  })

  it('wires every preview channel into preload and the guarded handlers', () => {
    const channels = previewChannelNames()
    expect(channels).toHaveLength(13)
    for (const name of channels) {
      // 通道常量必须同时出现在 preload（渲染层可达）与 handlers（register 注册）里，
      // 任一处漏改都会在运行时变成“API 不可用”或“通道未注册”。
      expect(PRELOAD_SOURCE).toContain(`IPC.${name}`)
      if (EVENTS_ONLY_CHANNELS.has(name)) {
        // 事件通道是 main -> renderer 单向推送，绝不能注册成 handler（否则变成 invoke 语义）。
        expect(HANDLERS_SOURCE).not.toContain(`IPC.${name}`)
      } else {
        expect(HANDLERS_SOURCE).toContain(`IPC.${name}`)
      }
    }
  })

  it('forwards the engine preview frame events from the main process', () => {
    // 事件链路：sensor-supervisor 的 onPreviewFrame -> desktop-app 转发给设置视图。
    expect(DESKTOP_APP_SOURCE).toContain('IPC.PREVIEW_EVENT')
    expect(DESKTOP_APP_SOURCE).toContain('onPreviewFrame')
  })
})
