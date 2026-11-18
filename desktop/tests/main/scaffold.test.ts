// @vitest-environment node
import { describe, expect, it } from 'vitest'
import { IPC } from '../../src/shared/ipc'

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

  it('registers the seven preview channels and retires the panel channel', () => {
    expect(IPC.PREVIEW_STATUS_GET).toBe('axeuh:preview:status:get')
    expect(IPC.PREVIEW_CONFIG_SAVE).toBe('axeuh:preview:config:save')
    expect(IPC.PREVIEW_FRAMES_GET).toBe('axeuh:preview:frames:get')
    expect(IPC.PREVIEW_FRAME_IMAGE_GET).toBe('axeuh:preview:frame:image:get')
    expect(IPC.PREVIEW_APPS_GET).toBe('axeuh:preview:apps:get')
    expect(IPC.PREVIEW_CLIPBOARD_GET).toBe('axeuh:preview:clipboard:get')
    expect(IPC.PREVIEW_ACTIVITY_GET).toBe('axeuh:preview:activity:get')
    expect(Object.values(IPC)).not.toContain('axeuh:sensor:panel:open')
  })
})
