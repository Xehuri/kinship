// @vitest-environment node
import { mkdtempSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { IPC } from '../../src/shared/ipc'
import type { AppController } from '../../src/main/app-controller'
import type { SensorPaths } from '../../src/main/lib/sensor-paths'
import type { SensorSupervisor } from '../../src/main/lib/sensor-supervisor'
import type { PreviewStatus, SensorStatus } from '../../src/shared/types'

const electronHarness = vi.hoisted(() => {
  type Handler = (
    event: { readonly sender: { readonly id: number } },
    ...args: unknown[]
  ) => Promise<unknown>

  const handlers = new Map<string, Handler>()
  return {
    handlers,
    ipcMain: {
      removeHandler(channel: string): void {
        handlers.delete(channel)
      },
      handle(channel: string, handler: Handler): void {
        handlers.set(channel, handler)
      },
    },
    shell: { openPath: vi.fn(async () => '') },
    app: { getPath: () => '/tmp/axeuh-ipc-preview-test' },
    BrowserWindow: class {},
  }
})

vi.mock('electron', () => electronHarness)

const { registerIpcHandlers } = await import('../../src/main/ipc/handlers')

const STATUS: SensorStatus = {
  state: 'running',
  enabled: true,
  running: true,
}

const PREVIEW_STATUS: PreviewStatus = {
  enabled: true,
  intervalSeconds: 20,
  platform: 'win32',
  privacy: '仅本机',
  sources: {
    screen: { enabled: true, available: true },
    ocr: { enabled: true, available: true },
    apps: { enabled: true, available: true },
    clipboard: { enabled: false, available: true },
    activity: { enabled: true, available: true },
  },
  counters: {
    frames: 0,
    skippedFrames: 0,
    ocrTexts: 0,
    clipboardItems: 0,
    appEvents: 0,
    activityMinutes: 0,
  },
}

function createPaths(root: string): SensorPaths {
  const runtimeDir = join(root, 'runtime')
  const appDir = join(root, 'app')
  const dataDir = join(root, 'data')
  return {
    rootDir: root,
    candidateRoots: [root],
    runtimeDir,
    appDir,
    pythonExe: join(runtimeDir, 'python.exe'),
    appScript: join(appDir, 'pc_sensor_app.py'),
    dataDir,
    agentConfigPath: join(dataDir, 'config.json'),
    collectionConfigPath: join(dataDir, 'pc_sensor_config.json'),
    logPath: join(dataDir, 'pc-sensor.log'),
    caBundlePath: join(root, 'ca-bundle.pem'),
  }
}

describe('preview IPC', () => {
  let directory = ''
  let paths: SensorPaths

  beforeEach(() => {
    directory = mkdtempSync(join(tmpdir(), 'axeuh-ipc-preview-'))
    paths = createPaths(directory)
    electronHarness.handlers.clear()
  })

  afterEach(() => {
    rmSync(directory, { recursive: true, force: true })
  })

  function setup() {
    const supervisor = {
      getPreviewStatus: vi.fn(async () => PREVIEW_STATUS),
      savePreviewConfig: vi.fn(async () => PREVIEW_STATUS),
      getPreviewFrames: vi.fn(async () => ({ frames: [], total: 0 })),
      getPreviewFrameImage: vi.fn(async () => ({ id: 'f1', mime: 'image/jpeg', base64: 'AA' })),
      getPreviewApps: vi.fn(async () => ({
        available: true,
        current: null,
        events: [],
        today: [],
        totalSeconds: 0,
      })),
      getPreviewClipboard: vi.fn(async () => ({ available: true, enabled: false, items: [] })),
      getPreviewActivity: vi.fn(async () => ({ available: true, idleSeconds: 0, minutes: [] })),
      getStatus: vi.fn(async () => STATUS),
    }
    const controller = {
      getSettingsWebContents: () => ({ id: 7 }),
    } as unknown as AppController

    registerIpcHandlers({
      controller,
      supervisor: supervisor as unknown as SensorSupervisor,
      paths,
      getLastStatus: () => STATUS,
      setLastStatus: () => undefined,
    })

    return { supervisor }
  }

  it('registers all preview channels', () => {
    setup()
    for (const channel of [
      IPC.PREVIEW_STATUS_GET,
      IPC.PREVIEW_CONFIG_SAVE,
      IPC.PREVIEW_FRAMES_GET,
      IPC.PREVIEW_FRAME_IMAGE_GET,
      IPC.PREVIEW_APPS_GET,
      IPC.PREVIEW_CLIPBOARD_GET,
      IPC.PREVIEW_ACTIVITY_GET,
    ]) {
      expect(electronHarness.handlers.has(channel)).toBe(true)
    }
    expect(electronHarness.handlers.has('axeuh:sensor:panel:open')).toBe(false)
  })

  it('rejects senders other than the settings view', async () => {
    const { supervisor } = setup()
    const handler = electronHarness.handlers.get(IPC.PREVIEW_STATUS_GET)

    const result = await handler?.({ sender: { id: 99 } })

    expect(result).toMatchObject({ ok: false, code: 'FORBIDDEN' })
    expect(supervisor.getPreviewStatus).not.toHaveBeenCalled()
  })

  it('forwards only contract fields when saving the preview patch', async () => {
    const { supervisor } = setup()
    const handler = electronHarness.handlers.get(IPC.PREVIEW_CONFIG_SAVE)

    const result = await handler?.(
      { sender: { id: 7 } },
      {
        enabled: false,
        intervalSeconds: 30,
        sources: { screen: false, clipboard: true, bogus: true },
        unknown: 'drop-me',
      },
    )

    expect(result).toEqual({ ok: true, data: PREVIEW_STATUS })
    expect(supervisor.savePreviewConfig).toHaveBeenCalledWith({
      enabled: false,
      intervalSeconds: 30,
      sources: { screen: false, clipboard: true },
    })
  })

  it('rejects a non-object preview patch', async () => {
    const { supervisor } = setup()
    const handler = electronHarness.handlers.get(IPC.PREVIEW_CONFIG_SAVE)

    const result = await handler?.({ sender: { id: 7 } }, 'nope')

    expect(result).toMatchObject({ ok: false, code: 'INVALID_INPUT' })
    expect(supervisor.savePreviewConfig).not.toHaveBeenCalled()
  })

  it('clamps the preview list limits before calling the supervisor', async () => {
    const { supervisor } = setup()

    await electronHarness.handlers.get(IPC.PREVIEW_FRAMES_GET)?.({ sender: { id: 7 } }, 999)
    await electronHarness.handlers.get(IPC.PREVIEW_APPS_GET)?.({ sender: { id: 7 } }, 0)
    await electronHarness.handlers.get(IPC.PREVIEW_CLIPBOARD_GET)?.({ sender: { id: 7 } }, -5)
    await electronHarness.handlers.get(IPC.PREVIEW_ACTIVITY_GET)?.({ sender: { id: 7 } }, 100000)

    expect(supervisor.getPreviewFrames).toHaveBeenCalledWith(50)
    expect(supervisor.getPreviewApps).toHaveBeenCalledWith(1)
    expect(supervisor.getPreviewClipboard).toHaveBeenCalledWith(1)
    expect(supervisor.getPreviewActivity).toHaveBeenCalledWith(1440)
  })

  it('uses the documented defaults when limits are missing', async () => {
    const { supervisor } = setup()

    await electronHarness.handlers.get(IPC.PREVIEW_FRAMES_GET)?.({ sender: { id: 7 } })
    await electronHarness.handlers.get(IPC.PREVIEW_APPS_GET)?.({ sender: { id: 7 } })
    await electronHarness.handlers.get(IPC.PREVIEW_CLIPBOARD_GET)?.({ sender: { id: 7 } })
    await electronHarness.handlers.get(IPC.PREVIEW_ACTIVITY_GET)?.({ sender: { id: 7 } })

    expect(supervisor.getPreviewFrames).toHaveBeenCalledWith(10)
    expect(supervisor.getPreviewApps).toHaveBeenCalledWith(10)
    expect(supervisor.getPreviewClipboard).toHaveBeenCalledWith(20)
    expect(supervisor.getPreviewActivity).toHaveBeenCalledWith(60)
  })

  it('rejects an empty frame id and forwards a valid one', async () => {
    const { supervisor } = setup()
    const handler = electronHarness.handlers.get(IPC.PREVIEW_FRAME_IMAGE_GET)

    expect(await handler?.({ sender: { id: 7 } }, '  ')).toMatchObject({
      ok: false,
      code: 'INVALID_INPUT',
    })
    expect(supervisor.getPreviewFrameImage).not.toHaveBeenCalled()

    const result = await handler?.({ sender: { id: 7 } }, ' f1 ')
    expect(result).toMatchObject({ ok: true })
    expect(supervisor.getPreviewFrameImage).toHaveBeenCalledWith('f1')
  })

  it('reports supervisor errors as HANDLER_ERROR', async () => {
    const { supervisor } = setup()
    supervisor.getPreviewStatus.mockRejectedValueOnce(new Error('PC 采集端未运行'))
    const handler = electronHarness.handlers.get(IPC.PREVIEW_STATUS_GET)

    const result = await handler?.({ sender: { id: 7 } })

    expect(result).toMatchObject({
      ok: false,
      error: 'PC 采集端未运行',
      code: 'HANDLER_ERROR',
    })
  })
})
