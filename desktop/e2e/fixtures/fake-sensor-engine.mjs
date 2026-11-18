// 假 PC 采集引擎：按 stdio JSON-RPC 契约实现（kinship-stdio-contract.md）。
// 由桌面端以 `python.exe <app>/pc_sensor_app.py --stdio ...` 拉起；
// runtime/python.exe 是指向本文件的启动脚本。状态与请求记录写入 AXEUH_FAKE_SENSOR_STATE_DIR。
import { appendFileSync, existsSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs'
import { join } from 'node:path'

const VERSION = '2.1.0'
const STATE_DIR = process.env.AXEUH_FAKE_SENSOR_STATE_DIR ?? ''
const INSTANCE_ID = process.env.AXEUH_FAKE_SENSOR_INSTANCE_ID ?? 'fixture-instance'
const AGENT_ID = process.env.AXEUH_FAKE_SENSOR_AGENT_ID ?? 'fixture-agent'
const AGENT_NAME = process.env.AXEUH_FAKE_SENSOR_AGENT_NAME ?? 'Fixture PC'
const DEFAULT_BACKEND_TOKEN = process.env.AXEUH_FAKE_SENSOR_BACKEND_TOKEN ?? 'fixture-backend-token'
const LOGGED_IN = process.env.AXEUH_FAKE_SENSOR_LOGGED_IN !== '0'

// 1x1 的合法 JPEG，供预览帧缩略图与原图使用
const JPEG_BASE64 =
  '/9j/4AAQSkZJRgABAQEAYABgAAD/2wBDAAgGBgcGBQgHBwcJCQgKDBQNDAsLDBkSEw8UHRofHh0aHBwgJC4nICIsIxwcKDcpLDAxNDQ0Hyc5PTgyPC4zNDL/wAALCAABAAEBAREA/8QAFAABAAAAAAAAAAAAAAAAAAAACf/EABQQAQAAAAAAAAAAAAAAAAAAAAD/2gAIAQEAAD8AVN//2Q=='

const DEFAULT_CONFIG = {
  enabled: true,
  server_url: '',
  username: '',
  agent_id: AGENT_ID,
  agent_name: AGENT_NAME,
  idle_threshold: 300,
  window_enabled: true,
  idle_enabled: true,
  screen_enabled: true,
  ssl_verify: true,
  ssl_ca_file: '',
  backend_token: DEFAULT_BACKEND_TOKEN,
}

let config = { ...DEFAULT_CONFIG }
let stopped = false
let previewEnabled = true
let previewCaptureMode = 'event'
let previewIntervalSeconds = 20
let previewMinIntervalSeconds = 3
let previewOcrEngine = 'auto'
let previewOcrLang = ''
let previewOcrScale = 0
let previewSources = {
  screen: true,
  ocr: true,
  uia: true,
  apps: true,
  clipboard: false,
  activity: true,
}
let buffer = ''

function ensureStateDir() {
  if (STATE_DIR.length === 0) return
  mkdirSync(STATE_DIR, { recursive: true })
}

function writeState() {
  if (STATE_DIR.length === 0) return
  try {
    writeFileSync(
      join(STATE_DIR, 'engine-state.json'),
      JSON.stringify({
        stopped,
        config: { ...config, backend_token: '******' },
        preview: {
          enabled: previewEnabled,
          capture_mode: previewCaptureMode,
          interval_seconds: previewIntervalSeconds,
          min_interval_seconds: previewMinIntervalSeconds,
          ocr_engine: previewOcrEngine,
          ocr_lang: previewOcrLang,
          ocr_scale: previewOcrScale,
          sources: previewSources,
        },
      }),
      'utf8',
    )
  } catch {
    // 状态文件仅用于测试观察，写失败不影响引擎
  }
}

function recordRequest(message) {
  if (STATE_DIR.length === 0) return
  try {
    appendFileSync(
      join(STATE_DIR, 'requests.jsonl'),
      `${JSON.stringify({ method: message.method, params: message.params ?? {} })}\n`,
      'utf8',
    )
  } catch {
    // 同上
  }
}

function send(payload) {
  process.stdout.write(`${JSON.stringify(payload)}\n`)
}

function respond(id, result) {
  send({ id, ok: true, result })
}

function respondError(id, code, message) {
  send({ id, ok: false, error: { code, message } })
}

function emit(event, data) {
  send({ event, data })
}

function resolveBackendToken() {
  const override = join(STATE_DIR, 'backend-token.txt')
  if (STATE_DIR.length > 0 && existsSync(override)) {
    try {
      return readFileSync(override, 'utf8').trim()
    } catch {
      return DEFAULT_BACKEND_TOKEN
    }
  }
  return config.backend_token
}

function statusBody() {
  return {
    running: !stopped,
    enabled: config.enabled === true,
    logged_in: LOGGED_IN,
    auth_error: LOGGED_IN ? '' : '用户名或密码错误',
    window: true,
    idle: false,
    last_events: [{ t_iso: '2026-11-18T12:00:00+08:00', type: 'window' }],
    queue_size: 0,
    current_endpoint: config.server_url,
    pid: process.pid,
    data_dir: process.argv.includes('--data-dir')
      ? process.argv[process.argv.indexOf('--data-dir') + 1]
      : '',
    instance_id: INSTANCE_ID,
    version: VERSION,
  }
}

function previewStatus() {
  return {
    ok: true,
    enabled: previewEnabled,
    capture_mode: previewCaptureMode,
    interval_seconds: previewIntervalSeconds,
    min_interval_seconds: previewMinIntervalSeconds,
    platform: process.platform,
    privacy: '所有预览数据仅保存在本机内存，不上传服务器',
    sources: {
      screen: { enabled: previewSources.screen, available: true, engine: 'mss', detail: '' },
      ocr: {
        enabled: previewSources.ocr,
        available: previewOcrEngine !== 'off',
        engine: previewOcrEngine === 'auto' ? 'winsdk' : previewOcrEngine,
        detail: previewOcrEngine === 'off' ? 'OCR 已关闭' : '',
      },
      uia: {
        enabled: previewSources.uia,
        available: true,
        engine: 'uiautomation',
        detail: previewSources.uia ? '' : '已关闭',
      },
      apps: { enabled: previewSources.apps, available: true, detail: '' },
      clipboard: {
        enabled: previewSources.clipboard,
        available: true,
        detail: previewSources.clipboard ? '' : '未开启',
      },
      activity: { enabled: previewSources.activity, available: true, detail: '' },
    },
    ocr: {
      selected: previewOcrEngine,
      engine: previewOcrEngine === 'auto' ? 'winsdk' : previewOcrEngine,
      available: previewOcrEngine !== 'off',
      detail: previewOcrEngine === 'off' ? 'OCR 已关闭' : '',
      engines: [
        { id: 'auto', label: '自动（优先系统 OCR）', available: true, detail: '', lang: '' },
        {
          id: 'winsdk',
          label: 'Windows 系统 OCR',
          available: true,
          detail: '',
          lang: 'zh-Hans-CN',
        },
        {
          id: 'tesseract',
          label: 'Tesseract',
          available: false,
          detail: '假引擎未安装 tesseract 命令',
          lang: '',
        },
        {
          id: 'rapidocr',
          label: 'RapidOCR（离线 PP-OCR，更准但更慢）',
          available: false,
          detail: '假引擎未安装 rapidocr_onnxruntime',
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
        title: 'Fixture 浏览器窗口',
        url: 'https://example.test',
        elements: 128,
        chars: 900,
        elapsed_ms: 45,
        error: '',
        detail: '',
      },
    },
    counters: {
      frames: 2,
      skipped_frames: 1,
      ocr_texts: 2,
      clipboard_items: previewSources.clipboard ? 1 : 0,
      app_events: 3,
      activity_minutes: 2,
    },
    last_frame_at: '2026-11-18T12:30:00+08:00',
  }
}

const FRAMES = [
  {
    id: 'f1',
    ts: '2026-11-18T12:30:00+08:00',
    thumb: `data:image/jpeg;base64,${JPEG_BASE64}`,
    width: 1920,
    height: 1080,
    change_ratio: 0.32,
    process: 'chrome.exe',
    title: 'Fixture 浏览器窗口',
    trigger: 'visual_change',
    trigger_detail: 'chrome.exe → Code.exe',
    text_source: 'uia',
    text: '假引擎结构化文本：浏览器页面标题与按钮',
    text_chars: 19,
    text_hash: 'ab12cd34ef56',
    aligned: true,
    deduped_hits: 1,
    uia: {
      app: 'chrome.exe',
      title: 'Fixture 浏览器窗口',
      url: 'https://example.test',
      elements: 128,
      chars: 900,
      truncated: false,
      elapsed_ms: 45,
      detail: '',
    },
    elements_preview: [
      {
        role: 'Document',
        name: 'Fixture 浏览器窗口',
        value: '',
        rect: [0, 0, 1920, 1040],
        depth: 0,
      },
      { role: 'Button', name: '提交', value: '', rect: [10, 20, 110, 60], depth: 2 },
    ],
    ocr: {
      engine: 'winsdk',
      ms: 120,
      lang: 'zh-Hans',
      chars: 321,
      truncated: false,
      text: '假引擎预览 OCR 文本：测试用识别结果。',
    },
  },
  {
    id: 'f2',
    ts: '2026-11-18T12:29:40+08:00',
    thumb: `data:image/jpeg;base64,${JPEG_BASE64}`,
    width: 1920,
    height: 1080,
    change_ratio: 0.08,
    process: 'Code.exe',
    title: 'Kinship desktop',
    trigger: 'idle',
    trigger_detail: '',
    text_source: 'none',
    text: '',
    text_chars: 0,
    text_hash: '',
    aligned: true,
    deduped_hits: 0,
    uia: null,
    elements_preview: [],
    ocr: null,
  },
]

function appsBody() {
  return {
    ok: true,
    available: true,
    current: { process: 'chrome.exe', title: 'Fixture 浏览器窗口', seconds: 12 },
    events: [
      { ts: '2026-11-18T12:00:00+08:00', process: 'chrome.exe', title: 'Fixture 浏览器窗口', seconds: 120 },
      { ts: '2026-11-18T12:20:00+08:00', process: 'Code.exe', title: 'Kinship desktop', seconds: 360 },
    ],
    today: [
      { process: 'chrome.exe', title: 'Fixture 浏览器窗口', seconds: 3600, share: 0.62 },
      { process: 'Code.exe', title: 'Kinship desktop', seconds: 2200, share: 0.38 },
    ],
    total_seconds: 5800,
  }
}

function clipboardBody() {
  return {
    ok: true,
    available: true,
    enabled: previewSources.clipboard,
    items: previewSources.clipboard
      ? [{ id: 'c1', ts: '2026-11-18T12:00:00+08:00', chars: 120, truncated: false, text: '剪贴板内容' }]
      : [],
  }
}

function activityBody() {
  return {
    ok: true,
    available: true,
    idle_seconds: 12,
    minutes: [
      { minute: '12:28', active_seconds: 42 },
      { minute: '12:29', active_seconds: 58 },
    ],
  }
}

function handleConfigSet(id, params) {
  const patch = params?.patch
  if (typeof patch !== 'object' || patch === null || Array.isArray(patch)) {
    respondError(id, 'invalid_params', '配置补丁格式不正确')
    return
  }
  config = { ...config, ...patch }
  writeState()
  respond(id, { success: true, config: { ...config, backend_token: '******' } })
}

function handlePreviewConfigSet(id, params) {
  const patch = params?.patch
  if (typeof patch === 'object' && patch !== null && !Array.isArray(patch)) {
    if (typeof patch.enabled === 'boolean') previewEnabled = patch.enabled
    if (typeof patch.capture_mode === 'string') previewCaptureMode = patch.capture_mode
    if (typeof patch.interval_seconds === 'number') previewIntervalSeconds = patch.interval_seconds
    if (typeof patch.min_interval_seconds === 'number') {
      previewMinIntervalSeconds = patch.min_interval_seconds
    }
    if (typeof patch.ocr_engine === 'string') previewOcrEngine = patch.ocr_engine
    if (typeof patch.ocr_lang === 'string') previewOcrLang = patch.ocr_lang
    if (typeof patch.ocr_scale === 'number') previewOcrScale = patch.ocr_scale
    if (typeof patch.sources === 'object' && patch.sources !== null && !Array.isArray(patch.sources)) {
      for (const [key, enabled] of Object.entries(patch.sources)) {
        if (typeof enabled === 'boolean' && key in previewSources) previewSources[key] = enabled
      }
    }
  }
  writeState()
  respond(id, { success: true, status: previewStatus() })
}

function handle(message) {
  recordRequest(message)
  const params = message.params ?? {}
  switch (message.method) {
    case 'ping':
      respond(message.id, {
        version: VERSION,
        pid: process.pid,
        platform: process.platform,
        dataDir: '',
        instanceId: INSTANCE_ID,
      })
      return
    case 'status.get':
      respond(message.id, statusBody())
      return
    case 'config.get':
      respond(message.id, { ...config, backend_token: '******' })
      return
    case 'config.set':
      handleConfigSet(message.id, params)
      return
    case 'sensor.start':
    case 'sensor.stop':
    case 'sensor.restart':
      respond(message.id, { running: !stopped })
      return
    case 'sensor.test_login':
      respond(message.id, {
        success: LOGGED_IN,
        logged_in: LOGGED_IN,
        auth_error: LOGGED_IN ? '' : '用户名或密码错误',
        message: LOGGED_IN ? '登录成功' : '用户名或密码错误',
      })
      return
    case 'auth.token':
      respond(message.id, { token: resolveBackendToken(), expires_in: 3600 })
      return
    case 'logs.tail':
      respond(message.id, {
        ok: true,
        path: join(STATE_DIR, 'pc-sensor.log'),
        lines: ['fake engine log line'],
      })
      return
    case 'pair.enroll':
      config = { ...config, server_url: String(params.server_url ?? '') }
      writeState()
      respond(message.id, { success: true, config: { ...config, backend_token: '******' } })
      return
    case 'preview.status':
      respond(message.id, previewStatus())
      return
    case 'preview.config.set':
      handlePreviewConfigSet(message.id, params)
      return
    case 'preview.frames': {
      const limit = typeof params.limit === 'number' ? Math.max(1, Math.floor(params.limit)) : 10
      respond(message.id, { ok: true, total: FRAMES.length, frames: FRAMES.slice(0, limit) })
      return
    }
    case 'preview.frame_image': {
      const frame = FRAMES.find((item) => item.id === params.id)
      if (frame === undefined) {
        respondError(message.id, 'invalid_params', '帧不存在')
        return
      }
      respond(message.id, { id: frame.id, mime: 'image/jpeg', base64: JPEG_BASE64 })
      return
    }
    case 'preview.apps':
      respond(message.id, appsBody())
      return
    case 'preview.clipboard':
      respond(message.id, clipboardBody())
      return
    case 'preview.activity':
      respond(message.id, activityBody())
      return
    case 'preview.uia.test':
      if (process.env.AXEUH_FAKE_SENSOR_UIA_FAIL === '1') {
        respond(message.id, { ok: false, error: 'UIA 不可用', detail: '假引擎模拟读取失败' })
        return
      }
      respond(message.id, {
        ok: true,
        snapshot: {
          app: 'chrome.exe',
          title: 'Fixture 浏览器窗口',
          url: 'https://example.test',
          hwnd: 132456,
          window_rect: [0, 0, 1920, 1040],
          elements: 128,
          chars: 1843,
          truncated: false,
          elapsed_ms: 46,
          text_hash: 'ab12cd34ef56',
          error: '',
          text: '假引擎结构化文本：浏览器页面标题与按钮',
          nodes: [
            {
              role: 'Document',
              name: 'Fixture 浏览器窗口',
              value: '',
              rect: [0, 0, 1920, 1040],
              depth: 0,
            },
            { role: 'Button', name: '提交', value: '', rect: [10, 20, 110, 60], depth: 2 },
          ],
        },
      })
      return
    case 'shutdown':
      stopped = true
      writeState()
      respond(message.id, { success: true })
      setTimeout(() => {
        process.exit(0)
      }, 100)
      return
    default:
      respondError(message.id, 'unknown_method', `未知方法：${String(message.method)}`)
  }
}

function handleLine(line) {
  const trimmed = line.trim()
  if (trimmed.length === 0) return
  let message
  try {
    message = JSON.parse(trimmed)
  } catch {
    process.stderr.write('假引擎收到无法解析的请求行\n')
    return
  }
  if (typeof message !== 'object' || message === null || typeof message.id !== 'number') {
    process.stderr.write('假引擎收到格式不正确的请求\n')
    return
  }
  handle(message)
}

function main() {
  ensureStateDir()
  writeState()
  let shutdownTimer = null
  process.stdin.setEncoding('utf8')
  process.stdin.on('data', (chunk) => {
    buffer += chunk
    const lines = buffer.split('\n')
    buffer = lines.pop() ?? ''
    for (const line of lines) handleLine(line)
  })
  process.stdin.on('end', () => {
    stopped = true
    writeState()
    process.exit(0)
  })
  const onSignal = () => {
    stopped = true
    writeState()
    process.exit(0)
  }
  process.on('SIGTERM', onSignal)
  process.on('SIGINT', onSignal)

  setTimeout(() => {
    emit('ready', { version: VERSION, pid: process.pid, platform: process.platform })
  }, 0)

  shutdownTimer = setInterval(() => {
    if (stopped) return
    emit('status', statusBody())
  }, 2000)
  shutdownTimer.unref?.()
}

main()
