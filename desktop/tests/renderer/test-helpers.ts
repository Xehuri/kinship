import { createMemoryHistory, createRouter } from 'vue-router'
import type { Router } from 'vue-router'
import { routes } from '../../src/renderer/src/router'
import type {
  Bootstrap,
  NetworkApplyResult,
  NetworkLayer,
  NetworkStateView,
  PreviewActivity,
  PreviewApps,
  PreviewClipboard,
  PreviewFrame,
  PreviewFrames,
  PreviewStatus,
  SensorConfigView,
  SensorStatus,
  ServerTestResult,
} from '../../src/shared/types'

export const TEST_SERVER_URL = 'https://server.example:8768'
export const TEST_LAYER_ID = 'layer-home'

export function makeNetworkLayer(overrides: Partial<NetworkLayer> = {}): NetworkLayer {
  return {
    id: TEST_LAYER_ID,
    type: 'direct',
    name: '家庭直连',
    address: TEST_SERVER_URL,
    enabled: true,
    tlsMode: 'system',
    ...overrides,
  }
}

export function makeNetworkState(
  layers: readonly NetworkLayer[] = [makeNetworkLayer()],
  overrides: Partial<NetworkStateView> = {},
): NetworkStateView {
  const active = layers.find((layer) => layer.enabled)
  return {
    config: {
      layers: [...layers],
      ...(active !== undefined ? { activeLayerId: active.id } : {}),
    },
    statuses: layers.map((layer) => ({
      id: layer.id,
      type: layer.type,
      name: layer.name,
      address: layer.address,
      enabled: layer.enabled,
      tlsMode: layer.tlsMode,
      state: 'healthy',
      latencyMs: 42,
    })),
    ...(active !== undefined
      ? {
          activeLayerId: active.id,
          activeAddress: active.address,
          activeTlsMode: active.tlsMode,
        }
      : {}),
    ...overrides,
  }
}

export function makeNetworkApplyResult(
  state: NetworkStateView = makeNetworkState(),
  overrides: Partial<NetworkApplyResult> = {},
): NetworkApplyResult {
  return { ...state, sensorSynced: true, ...overrides }
}

export function makeSensorConfig(overrides: Partial<SensorConfigView> = {}): SensorConfigView {
  return {
    enabled: true,
    serverUrl: TEST_SERVER_URL,
    agentId: 'pc-test01',
    agentName: '我的电脑',
    username: 'axeuh',
    hasStoredPassword: false,
    rememberPassword: true,
    hasBackendToken: false,
    idleThreshold: 300,
    windowEnabled: true,
    idleEnabled: true,
    screenEnabled: true,
    sslVerify: true,
    sslCaFile: '',
    ...overrides,
  }
}

export function makeSensorStatus(overrides: Partial<SensorStatus> = {}): SensorStatus {
  return {
    state: 'stopped',
    enabled: true,
    running: false,
    ...overrides,
  }
}

export function makePreviewStatus(overrides: Partial<PreviewStatus> = {}): PreviewStatus {
  return {
    enabled: true,
    intervalSeconds: 20,
    platform: 'win32',
    privacy: '所有预览数据仅保存在本机内存，不上传服务器',
    sources: {
      screen: { enabled: true, available: true, engine: 'mss', detail: '' },
      ocr: { enabled: true, available: true, engine: 'winsdk', detail: '' },
      apps: { enabled: true, available: true, detail: '' },
      clipboard: { enabled: false, available: true, detail: '' },
      activity: { enabled: true, available: true, detail: '' },
    },
    counters: {
      frames: 3,
      skippedFrames: 7,
      ocrTexts: 2,
      clipboardItems: 0,
      appEvents: 24,
      activityMinutes: 5,
    },
    lastFrameAt: '2026-11-18T12:30:00+08:00',
    ...overrides,
  }
}

export function makePreviewFrame(overrides: Partial<PreviewFrame> = {}): PreviewFrame {
  return {
    id: 'f3',
    ts: '2026-11-18T12:30:00+08:00',
    thumb: 'data:image/jpeg;base64,AAAA',
    width: 1920,
    height: 1080,
    changeRatio: 0.32,
    process: 'chrome.exe',
    title: '页面标题',
    ocr: {
      engine: 'winsdk',
      ms: 120,
      lang: 'zh-Hans',
      chars: 321,
      truncated: false,
      text: '这是一段识别出来的屏幕文字。',
    },
    ...overrides,
  }
}

export function makePreviewFrames(
  frames: readonly PreviewFrame[] = [makePreviewFrame()],
  overrides: Partial<PreviewFrames> = {},
): PreviewFrames {
  return { frames: [...frames], total: frames.length, ...overrides }
}

export function makePreviewApps(overrides: Partial<PreviewApps> = {}): PreviewApps {
  return {
    available: true,
    current: { process: 'chrome.exe', title: '当前页面', seconds: 12 },
    events: [
      {
        ts: '2026-11-18T12:29:00+08:00',
        process: 'chrome.exe',
        title: '页面标题',
        seconds: 120,
      },
    ],
    today: [{ process: 'chrome.exe', title: '页面标题', seconds: 3600, share: 0.62 }],
    totalSeconds: 5800,
    ...overrides,
  }
}

export function makePreviewClipboard(overrides: Partial<PreviewClipboard> = {}): PreviewClipboard {
  return { available: true, enabled: false, items: [], ...overrides }
}

export function makePreviewActivity(
  overrides: Partial<PreviewActivity> = {},
): PreviewActivity {
  const minutes = Array.from({ length: 30 }, (_, index) => ({
    minute: `12:${String(index).padStart(2, '0')}`,
    activeSeconds: index % 3 === 0 ? 0 : 30,
  }))
  return { available: true, idleSeconds: 12, minutes, ...overrides }
}

export function makeBootstrap(overrides: Partial<Bootstrap> = {}): Bootstrap {
  return {
    appVersion: '1.0.0',
    electronVersion: '45.0.0',
    platform: 'win32',
    firstRun: true,
    config: {
      schemaVersion: 3,
      server: {
        url: '',
        allowUntrustedCa: false,
      },
      transport: {
        mode: 'auto',
        endpointCandidates: [],
      },
      network: {
        layers: [],
      },
      window: {
        minimizeToTray: true,
        openAtLogin: false,
      },
    },
    sensorConfig: makeSensorConfig(),
    sensorStatus: makeSensorStatus(),
    ...overrides,
  }
}

export function makeTestResult(overrides: Partial<ServerTestResult> = {}): ServerTestResult {
  return {
    ok: true,
    latencyMs: 42,
    health: true,
    mobile: true,
    ...overrides,
  }
}

export function createTestRouter(): Router {
  return createRouter({
    history: createMemoryHistory(),
    routes,
  })
}

export function installDesktopApi(api: Record<string, unknown>): void {
  Object.defineProperty(window, 'axeuh', {
    configurable: true,
    writable: true,
    value: api,
  })
}

export function removeDesktopApi(): void {
  Reflect.deleteProperty(window, 'axeuh')
}
