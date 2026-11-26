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
// 实时帧事件间隔（毫秒）；设成 0 可关掉周期推送，给只关心静态帧的用例用。
const LIVE_FRAME_INTERVAL_MS = Number(process.env.AXEUH_FAKE_SENSOR_LIVE_FRAME_MS ?? 1500)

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
let previewMaxFrames = 20
// OCR 触发条件（契约 §2）：preview.status.ocr.trigger 回显当前值，preview.config.set 合并。
// 默认值 2026-11 起为 0 / 7（不按字符数判断 + 非空行数 < 7 就跑 OCR）。
let previewOcrTriggerMode = 'auto'
let previewOcrMinChars = 0
let previewOcrMinLines = 7
let previewOcrForceProcesses = []
// 可选上传（契约 §2.4）：默认关闭；开启后每存一帧模拟一次投递（enqueued 递增）。
let previewUploadEnabled = false
let previewUploadEnqueued = 0
let previewUploadPending = 0
let previewUploadLastEnqueueAt = ''
let previewUploadLastUploadAt = ''
let previewUploadLastError = ''
// 截图上传（契约 §2.1/§2.3）：默认关闭、质量默认 full；两开关都开才累计截图上传统计。
let previewUploadImagesEnabled = false
let previewUploadImageQuality = 'full'
let previewUploadImagesEnqueued = 0
let previewUploadLastImageAt = ''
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
          max_frames: previewMaxFrames,
          ocr_engine: previewOcrEngine,
          ocr_lang: previewOcrLang,
          ocr_scale: previewOcrScale,
          ocr_trigger_mode: previewOcrTriggerMode,
          ocr_min_chars: previewOcrMinChars,
          ocr_min_lines: previewOcrMinLines,
          ocr_force_processes: [...previewOcrForceProcesses],
          upload_enabled: previewUploadEnabled,
          upload_images_enabled: previewUploadImagesEnabled,
          upload_image_quality: previewUploadImageQuality,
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
    max_frames: previewMaxFrames,
    platform: process.platform,
    privacy:
      '所有预览数据默认只保存在本机内存；可在设置里开启上传，开启后只上传文本与元数据（时间、触发、应用/窗口/网址、结构化文本、OCR 文本、字数、来源），默认不上传截图或缩略图；如需随帧上传截图，必须再单独开启「上传截图」（默认关闭）。',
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
      // OCR 触发条件：与配置键同名（snake_case），patch 后立即回显新值。
      trigger: {
        mode: previewOcrTriggerMode,
        min_chars: previewOcrMinChars,
        min_lines: previewOcrMinLines,
        force_processes: [...previewOcrForceProcesses],
      },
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
      frame_total: SEED_FRAMES.length + appendedFrames,
      uia_texts: 2,
      deduped_frames: 1,
      skipped_privacy: 0,
    },
    // 可选上传（契约 §2.4）：关闭时统计保留，不清零。
    upload: {
      enabled: previewUploadEnabled,
      enqueued: previewUploadEnqueued,
      pending: previewUploadPending,
      last_enqueue_at: previewUploadLastEnqueueAt,
      last_upload_at: previewUploadLastUploadAt,
      last_error: previewUploadLastError,
      // 截图上传（契约 §2.3）：附带了图片且投递成功的事件数 / 最近一次带图投递时间。
      images_enqueued: previewUploadImagesEnqueued,
      last_image_at: previewUploadLastImageAt,
      // 配置回显（契约 §4）：渲染层据此回填「上传截图」开关与质量下拉。
      images_enabled: previewUploadImagesEnabled,
      image_quality: previewUploadImageQuality,
    },
    last_frame_at: '2026-11-18T12:30:00+08:00',
  }
}

const SEED_FRAMES = [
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
    text_head: '假引擎结构化文本：浏览器页面标题与按钮',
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
    ocr_skip: '',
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
    text_head: '',
    text_hash: '',
    aligned: true,
    deduped_hits: 0,
    uia: null,
    elements_preview: [],
    ocr: null,
    // 本帧因树文本/OCR 结果“够用”没跑 OCR：文案与引擎契约 §1.3 一致。
    ocr_skip: '文本已够用：0 字（门槛 40 字）',
  },
]

// ---- 内存中的预览帧存储（模拟引擎的 RingBuffer）----------------------------
// 历史 / 帧详情 / 帧图 / 帧列表共用同一份数组；立即采集与周期事件都会真的追加一帧，
// 这样 e2e 才能验证“立即采集后立刻多一帧”和“实时追加”。
let frames = SEED_FRAMES.map((frame) => ({ ...frame }))
let appendedFrames = 0

const WINDOWS = [
  { hwnd: 132456, title: 'Fixture 浏览器窗口', process: 'chrome.exe', pid: 4242 },
  { hwnd: 234567, title: 'Kinship desktop', process: 'Kinship.exe', pid: 5110 },
  { hwnd: 345678, title: '记事本', process: 'notepad.exe', pid: 6220 },
]

function clampCapacity(value) {
  if (typeof value !== 'number' || !Number.isFinite(value)) return previewMaxFrames
  return Math.min(60, Math.max(1, Math.round(value)))
}

/** 历史条目 / 事件载荷：与引擎契约 §1.1 的 FrameSummary 字段同构（snake_case）。 */
function frameSummary(frame) {
  return {
    id: frame.id,
    ts: frame.ts,
    trigger: frame.trigger ?? '',
    trigger_detail: frame.trigger_detail ?? '',
    process: frame.process ?? '',
    title: frame.title ?? '',
    text_source: frame.text_source ?? '',
    text_chars: frame.text_chars ?? 0,
    text_head: frame.text_head ?? String(frame.text ?? '').slice(0, 80),
    ocr_engine: frame.ocr?.engine ?? '',
    ocr_chars: frame.ocr?.chars ?? 0,
    ocr_ms: frame.ocr?.ms ?? 0,
    elements: frame.uia?.elements ?? (frame.elements_preview?.length ?? 0),
    aligned: frame.aligned !== false,
    deduped_hits: frame.deduped_hits ?? 0,
    ocr_skip: frame.ocr_skip ?? '',
  }
}

function timestampNow() {
  return new Date().toISOString()
}

/**
 * 可选上传模拟（契约 §2.4）：开启后每成功存一帧投递一次。
 * pending 在 0-2 之间循环（每 3 帧凑满一批即视为发送成功并清空最近错误）；
 * 关闭后不再投递，也不清空既有统计（用户仍能看到关闭前的数字）。
 * 截图上传（契约 §2.1/§2.3）只在 upload_enabled 与 upload_images_enabled 都开启时计数；
 * 关掉截图开关后不再增加，但保留既有统计。
 */
function recordUploadEnqueue(frame) {
  if (!previewUploadEnabled) return
  previewUploadEnqueued += 1
  previewUploadPending = previewUploadEnqueued % 3
  const at = typeof frame?.ts === 'string' && frame.ts.length > 0 ? frame.ts : timestampNow()
  previewUploadLastEnqueueAt = at
  if (previewUploadPending === 0) {
    previewUploadLastUploadAt = at
    previewUploadLastError = ''
  }
  if (previewUploadImagesEnabled) {
    previewUploadImagesEnqueued += 1
    previewUploadLastImageAt = at
  }
}

/** 存入一帧并向桌面端推送 preview.frame（去重命中不推送，这里不做去重）。 */
function storeFrame(frame) {
  frames.unshift(frame)
  const capacity = clampCapacity(previewMaxFrames)
  if (frames.length > capacity) frames.length = capacity
  appendedFrames += 1
  emit('preview.frame', frameSummary(frame))
  recordUploadEnqueue(frame)
}

/** `preview.capture`：立即采集一帧（trigger 固定 manual）。 */
let manualSeq = 0
function captureFrame() {
  manualSeq += 1
  const id = `manual-${manualSeq}`
  const frame = {
    id,
    ts: timestampNow(),
    thumb: `data:image/jpeg;base64,${JPEG_BASE64}`,
    width: 1920,
    height: 1080,
    change_ratio: 0.12,
    process: 'chrome.exe',
    title: 'Fixture 立即采集窗口',
    trigger: 'manual',
    trigger_detail: '',
    text_source: 'uia',
    text: `假引擎立即采集文本 ${id}`,
    text_chars: 20,
    text_head: `假引擎立即采集文本 ${id}`,
    text_hash: 'manualhash',
    aligned: true,
    deduped_hits: 0,
    uia: {
      app: 'chrome.exe',
      title: 'Fixture 立即采集窗口',
      url: 'https://example.test',
      elements: 128,
      chars: 20,
      truncated: false,
      elapsed_ms: 30,
      detail: '',
    },
    elements_preview: [
      { role: 'Document', name: 'Fixture 立即采集窗口', value: '', rect: [0, 0, 1920, 1040], depth: 0 },
    ],
    ocr: null,
    ocr_skip: '',
  }
  storeFrame(frame)
  return frame
}

/** 周期事件帧：约每 1.5 秒“成功采集”一帧，并真的进历史，UI 可跟随最新。 */
let liveSeq = 0
function captureLiveFrame() {
  liveSeq += 1
  const id = `live-${liveSeq}`
  // 文本保留种子帧的关键字，老用例里按内容断言的地方仍能命中。
  const text = `假引擎结构化文本：实时帧 ${liveSeq} 的浏览器页面标题与按钮`
  const frame = {
    id,
    ts: timestampNow(),
    thumb: `data:image/jpeg;base64,${JPEG_BASE64}`,
    width: 1920,
    height: 1080,
    change_ratio: 0.05,
    process: 'chrome.exe',
    title: 'Fixture 浏览器窗口',
    trigger: 'visual_change',
    trigger_detail: 'chrome.exe → chrome.exe',
    text_source: 'uia',
    text,
    text_chars: text.length,
    text_head: text,
    text_hash: `livehash${liveSeq}`,
    aligned: true,
    deduped_hits: 0,
    uia: {
      app: 'chrome.exe',
      title: 'Fixture 浏览器窗口',
      url: 'https://example.test',
      elements: 128,
      chars: text.length,
      truncated: false,
      elapsed_ms: 20,
      detail: '',
    },
    elements_preview: [
      { role: 'Document', name: 'Fixture 浏览器窗口', value: '', rect: [0, 0, 1920, 1040], depth: 0 },
      { role: 'Button', name: '刷新', value: '', rect: [10, 20, 110, 60], depth: 1 },
    ],
    ocr: {
      engine: 'winsdk',
      ms: 25,
      lang: 'zh-Hans',
      chars: 20,
      truncated: false,
      text: `假引擎预览 OCR 文本：实时帧 ${liveSeq}`,
    },
    ocr_skip: '',
  }
  storeFrame(frame)
  return frame
}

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
    if (typeof patch.max_frames === 'number' && Number.isFinite(patch.max_frames)) {
      previewMaxFrames = clampCapacity(patch.max_frames)
      if (frames.length > previewMaxFrames) frames.length = previewMaxFrames
    }
    if (typeof patch.ocr_engine === 'string') previewOcrEngine = patch.ocr_engine
    if (typeof patch.ocr_lang === 'string') previewOcrLang = patch.ocr_lang
    if (typeof patch.ocr_scale === 'number') previewOcrScale = patch.ocr_scale
    if (patch.ocr_trigger_mode === 'auto' || patch.ocr_trigger_mode === 'always') {
      previewOcrTriggerMode = patch.ocr_trigger_mode
    }
    if (typeof patch.ocr_min_chars === 'number' && Number.isFinite(patch.ocr_min_chars)) {
      previewOcrMinChars = Math.min(4000, Math.max(0, Math.round(patch.ocr_min_chars)))
    }
    if (typeof patch.ocr_min_lines === 'number' && Number.isFinite(patch.ocr_min_lines)) {
      previewOcrMinLines = Math.min(400, Math.max(0, Math.round(patch.ocr_min_lines)))
    }
    if (typeof patch.upload_enabled === 'boolean') {
      previewUploadEnabled = patch.upload_enabled
    }
    // 截图上传配置（契约 §2.1）：布尔原样合并；质量只接受 full / thumb（非法值回退默认）。
    if (typeof patch.upload_images_enabled === 'boolean') {
      previewUploadImagesEnabled = patch.upload_images_enabled
    }
    if (patch.upload_image_quality === 'full' || patch.upload_image_quality === 'thumb') {
      previewUploadImageQuality = patch.upload_image_quality
    }
    if (Array.isArray(patch.ocr_force_processes)) {
      // 与引擎归一化一致：trim、去空、小写去重、最多 20 项。
      const processes = []
      for (const item of patch.ocr_force_processes) {
        if (typeof item !== 'string') continue
        const name = item.trim()
        if (name.length === 0) continue
        if (processes.some((existing) => existing.toLowerCase() === name.toLowerCase())) continue
        processes.push(name)
        if (processes.length >= 20) break
      }
      previewOcrForceProcesses = processes
    }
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
      respond(message.id, { ok: true, total: frames.length, frames: frames.slice(0, limit) })
      return
    }
    case 'preview.history': {
      const limit = typeof params.limit === 'number' ? Math.max(1, Math.floor(params.limit)) : 30
      respond(message.id, {
        ok: true,
        total: frames.length,
        capacity: clampCapacity(previewMaxFrames),
        frames: frames.slice(0, limit).map(frameSummary),
      })
      return
    }
    case 'preview.frame': {
      const id = typeof params.id === 'string' ? params.id.trim() : ''
      const frame = frames.find((item) => item.id === id)
      if (frame === undefined) {
        respondError(message.id, 'invalid_params', '预览帧不存在或已被淘汰')
        return
      }
      respond(message.id, frame)
      return
    }
    case 'preview.capture': {
      const frame = captureFrame()
      respond(message.id, { ok: true, id: frame.id, reason: '' })
      return
    }
    case 'preview.windows': {
      const limit = typeof params.limit === 'number' ? Math.max(1, Math.floor(params.limit)) : 20
      respond(message.id, { available: true, detail: '', windows: WINDOWS.slice(0, limit) })
      return
    }
    case 'preview.frame_image': {
      const frame = frames.find((item) => item.id === params.id)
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
    case 'preview.uia.test': {
      if (process.env.AXEUH_FAKE_SENSOR_UIA_FAIL === '1') {
        respond(message.id, { ok: false, error: 'UIA 不可用', detail: '假引擎模拟读取失败' })
        return
      }
      const hwnd = typeof params.hwnd === 'number' && params.hwnd >= 0 ? Math.floor(params.hwnd) : 0
      const maxElements =
        typeof params.max_elements === 'number' && params.max_elements > 0
          ? Math.floor(params.max_elements)
          : 0
      const target = hwnd > 0 ? WINDOWS.find((item) => item.hwnd === hwnd) : undefined
      if (hwnd > 0 && target === undefined) {
        respond(message.id, {
          ok: false,
          error: '未找到指定的窗口',
          detail: `hwnd=${String(hwnd)} 的窗口不存在或已关闭`,
        })
        return
      }
      const nodes = [
        {
          role: 'Document',
          name: target?.title ?? 'Fixture 浏览器窗口',
          value: '',
          rect: [0, 0, 1920, 1040],
          depth: 0,
        },
        { role: 'Button', name: '提交', value: '', rect: [10, 20, 110, 60], depth: 2 },
      ]
      const elements = maxElements > 0 ? Math.min(128, maxElements) : 128
      respond(message.id, {
        ok: true,
        snapshot: {
          app: target?.process ?? 'chrome.exe',
          title: target?.title ?? 'Fixture 浏览器窗口',
          url: target === undefined ? 'https://example.test' : '',
          hwnd: hwnd > 0 ? hwnd : 132456,
          window_rect: [0, 0, 1920, 1040],
          elements,
          chars: 1843,
          truncated: false,
          elapsed_ms: 46,
          text_hash: 'ab12cd34ef56',
          error: '',
          text: '假引擎结构化文本：浏览器页面标题与按钮',
          nodes: maxElements > 0 ? nodes.slice(0, Math.max(1, maxElements)) : nodes,
        },
      })
      return
    }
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

  // 实时帧：约每 1.5 秒“采集成功”一帧，真的写入内存历史并主动推 preview.frame。
  // 关闭预览开关后停止推送（与真实引擎一致），避免 e2e 关闭开关后仍在刷历史。
  const liveIntervalMs = Number.isFinite(LIVE_FRAME_INTERVAL_MS) ? LIVE_FRAME_INTERVAL_MS : 1500
  if (liveIntervalMs > 0) {
    const liveTimer = setInterval(() => {
      if (stopped || !previewEnabled) return
      captureLiveFrame()
    }, liveIntervalMs)
    liveTimer.unref?.()
  }
}

main()
