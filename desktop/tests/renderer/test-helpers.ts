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
  PreviewCaptureResult,
  PreviewClipboard,
  PreviewFrame,
  PreviewFrameSummary,
  PreviewFrames,
  PreviewHistory,
  PreviewStatus,
  PreviewUiaSnapshot,
  PreviewWindowEntry,
  PreviewWindows,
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

/**
 * 上传状态（契约 §4.1）。用 `PreviewStatus['upload']` 推导，不在测试里重复声明形状；
 * 共享类型缺失时这里会直接报缺类型，避免测试与契约各写一份。
 */
type PreviewUploadStatusFixture = NonNullable<PreviewStatus['upload']>

/** 默认关闭态：未开启上传，所有计数与时间为空。 */
export function makePreviewUploadStatus(
  overrides: Partial<PreviewUploadStatusFixture> = {},
): PreviewUploadStatusFixture {
  return {
    enabled: false,
    enqueued: 0,
    pending: 0,
    lastEnqueueAt: '',
    lastUploadAt: '',
    lastError: '',
    imagesEnqueued: 0,
    lastImageAt: '',
    ...overrides,
  }
}

/** 开启且正常：已上传若干帧、队列有积压、有最近上传时间。 */
export function makePreviewUploadEnabledStatus(
  overrides: Partial<PreviewUploadStatusFixture> = {},
): PreviewUploadStatusFixture {
  return makePreviewUploadStatus({
    enabled: true,
    enqueued: 12,
    pending: 2,
    lastEnqueueAt: '2026-11-25T11:20:00+08:00',
    lastUploadAt: '2026-11-25T11:20:03+08:00',
    ...overrides,
  })
}

/**
 * 开启上传且已随帧上传若干截图（契约 §2.3/§5）：
 * 配置回显 `uploadImagesEnabled=true`、质量 full，状态行可显示「截图 N 张 · 最近截图 …」。
 */
export function makePreviewUploadImagesStatus(
  overrides: Partial<PreviewUploadStatusFixture> = {},
): PreviewUploadStatusFixture {
  return makePreviewUploadEnabledStatus({
    uploadImagesEnabled: true,
    uploadImageQuality: 'full',
    imagesEnqueued: 5,
    lastImageAt: '2026-11-25T11:20:05+08:00',
    ...overrides,
  })
}

/** 开启但最近一次投递/发送失败。 */
export function makePreviewUploadErrorStatus(
  overrides: Partial<PreviewUploadStatusFixture> = {},
): PreviewUploadStatusFixture {
  return makePreviewUploadEnabledStatus({ lastError: '连接服务器超时', ...overrides })
}

export function makePreviewStatus(overrides: Partial<PreviewStatus> = {}): PreviewStatus {
  return {
    enabled: true,
    intervalSeconds: 20,
    minIntervalSeconds: 3,
    captureMode: 'event',
    platform: 'win32',
    privacy: '所有预览数据仅保存在本机内存，不上传服务器',
    sources: {
      screen: { enabled: true, available: true, engine: 'mss', detail: '' },
      ocr: { enabled: true, available: true, engine: 'winsdk', detail: '' },
      uia: { enabled: true, available: true, engine: 'uiautomation', detail: '' },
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
      frameTotal: 9,
      uiaTexts: 2,
      dedupedFrames: 0,
      skippedPrivacy: 1,
    },
    ocr: {
      selected: 'auto',
      engine: 'winsdk',
      available: true,
      detail: '',
      trigger: { mode: 'auto', minChars: 0, minLines: 7, forceProcesses: [] },
      engines: [
        { id: 'auto', label: '自动（优先系统 OCR）', available: true, detail: '', lang: '' },
        { id: 'winsdk', label: 'Windows 系统 OCR', available: true, detail: '', lang: 'zh-Hans' },
        {
          id: 'tesseract',
          label: 'Tesseract',
          available: false,
          detail: '未检测到 tesseract 命令',
          lang: '',
        },
        { id: 'off', label: '关闭 OCR', available: true, detail: '', lang: '' },
      ],
    },
    uia: {
      selected: 'uiautomation',
      available: true,
      detail: '',
      last: {
        app: 'chrome.exe',
        title: '页面标题',
        url: 'https://example.test',
        elements: 128,
        chars: 900,
        elapsedMs: 45,
        error: '',
        detail: '',
      },
    },
    lastFrameAt: '2026-11-18T12:30:00+08:00',
    upload: makePreviewUploadStatus(),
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
    trigger: 'visual_change',
    triggerDetail: 'chrome.exe → Code.exe',
    textSource: 'uia',
    text: '可访问性树里的结构化文本：页面标题',
    textChars: 17,
    textHash: 'ab12cd34ef56',
    aligned: true,
    dedupedHits: 0,
    uia: {
      app: 'chrome.exe',
      title: '页面标题',
      url: 'https://example.test',
      elements: 128,
      chars: 900,
      truncated: false,
      elapsedMs: 45,
      detail: '',
    },
    elementsPreview: [
      { role: 'Document', name: '页面标题', value: '', rect: [0, 0, 1920, 1040], depth: 0 },
      { role: 'Button', name: '提交', value: '', rect: [10, 20, 110, 60], depth: 2 },
    ],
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

export function makePreviewFrameSummary(
  overrides: Partial<PreviewFrameSummary> = {},
): PreviewFrameSummary {
  return {
    id: 'f3',
    ts: '2026-11-18T12:30:00+08:00',
    trigger: 'visual_change',
    triggerDetail: 'chrome.exe → Code.exe',
    process: 'chrome.exe',
    title: '页面标题',
    textSource: 'uia',
    textChars: 17,
    ocrEngine: 'winsdk',
    ocrChars: 321,
    ocrMs: 120,
    elements: 128,
    aligned: true,
    dedupedHits: 0,
    textHead: '可访问性树里的结构化文本：页面标题',
    ocrSkipReason: '',
    ...overrides,
  }
}

export function makePreviewHistory(
  frames: readonly PreviewFrameSummary[] = [makePreviewFrameSummary()],
  overrides: Partial<PreviewHistory> = {},
): PreviewHistory {
  return { total: frames.length, capacity: 20, frames: [...frames], ...overrides }
}

export function makePreviewWindowEntry(
  overrides: Partial<PreviewWindowEntry> = {},
): PreviewWindowEntry {
  return { hwnd: 132456, title: '记事本', process: 'notepad.exe', pid: 4242, ...overrides }
}

export function makePreviewWindows(
  windows: readonly PreviewWindowEntry[] = [makePreviewWindowEntry()],
  overrides: Partial<PreviewWindows> = {},
): PreviewWindows {
  return { available: true, detail: '', windows: [...windows], ...overrides }
}

export function makePreviewCaptureResult(
  overrides: Partial<PreviewCaptureResult> = {},
): PreviewCaptureResult {
  return { ok: true, id: 'f9', reason: '', ...overrides }
}

export function makePreviewUiaSnapshot(
  overrides: Partial<PreviewUiaSnapshot> = {},
): PreviewUiaSnapshot {
  return {
    app: 'chrome.exe',
    title: '页面标题',
    url: 'https://example.test',
    hwnd: 132456,
    windowRect: [0, 0, 1920, 1040],
    elements: 128,
    chars: 1843,
    truncated: false,
    elapsedMs: 46,
    textHash: 'ab12cd34ef56',
    error: '',
    text: '结构化文本',
    nodes: [
      { role: 'Document', name: '页面标题', value: '', rect: [0, 0, 1920, 1040], depth: 0 },
      { role: 'Button', name: '提交', value: '', rect: [10, 20, 110, 60], depth: 2 },
    ],
    ...overrides,
  }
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
