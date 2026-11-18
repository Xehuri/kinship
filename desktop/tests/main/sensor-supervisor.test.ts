// @vitest-environment node
import { EventEmitter } from 'node:events'
import { mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { PassThrough } from 'node:stream'
import { afterEach, beforeEach, describe, expect, it } from 'vitest'
import { readJsonFile } from '../../src/main/lib/atomic-json'
import type { SensorPaths } from '../../src/main/lib/sensor-paths'
import {
  PREVIEW_CAPTURE_TIMEOUT_MS,
  PREVIEW_FRAME_TIMEOUT_MS,
  PREVIEW_UIA_TIMEOUT_MS,
  PREVIEW_WINDOWS_TIMEOUT_MS,
  SensorRuntimeMissingError,
  SensorSupervisor,
} from '../../src/main/lib/sensor-supervisor'
import type {
  SensorSupervisorLogger,
  SensorSupervisorOptions,
} from '../../src/main/lib/sensor-supervisor'
import type { PreviewFrameSummary, SensorStatus } from '../../src/shared/types'

interface FakeEngineRequest {
  readonly id: number
  readonly method: string
  readonly params: Record<string, unknown>
}

interface FakeEngineOptions {
  /** 默认 true；false 用于验证 ready 超时 */
  readonly autoReady?: boolean
  readonly status?: () => Record<string, unknown>
  readonly config?: Record<string, unknown>
  readonly authToken?: string
  readonly authExpiresIn?: number | null
  readonly testLogin?: Record<string, unknown>
  /** 默认 true；false 模拟引擎忽略 shutdown */
  readonly respondShutdown?: boolean
  /** true 时 preview.uia.test 返回引擎级失败（ok:false + 中文原因） */
  readonly uiaTestError?: boolean
}

const ENGINE_PREVIEW_STATUS: Record<string, unknown> = {
  ok: true,
  enabled: true,
  capture_mode: 'event',
  interval_seconds: 20,
  min_interval_seconds: 3,
  platform: 'win32',
  privacy: '所有预览数据仅保存在本机内存，不上传服务器',
  sources: {
    screen: { enabled: true, available: true, engine: 'mss', detail: '' },
    ocr: { enabled: true, available: true, engine: 'winsdk', detail: '' },
    uia: { enabled: true, available: true, engine: 'uiautomation', detail: '' },
    apps: { enabled: true, available: true, detail: '' },
    clipboard: { enabled: false, available: true, detail: '未开启' },
    activity: { enabled: true, available: true, detail: '' },
  },
  ocr: {
    selected: 'auto',
    engine: 'winsdk',
    available: true,
    detail: '',
    engines: [
      { id: 'auto', label: '自动（优先系统 OCR）', available: true, detail: '', lang: '' },
      { id: 'winsdk', label: 'Windows 系统 OCR', available: true, detail: '', lang: 'zh-Hans-CN' },
      {
        id: 'tesseract',
        label: 'Tesseract',
        available: false,
        detail: '未检测到 tesseract 命令',
        lang: '',
      },
    ],
    trigger: { mode: 'auto', min_chars: 40, min_lines: 0, force_processes: ['chrome.exe'] },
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
      elapsed_ms: 45,
      error: '',
    },
  },
  counters: {
    frames: 3,
    skipped_frames: 7,
    ocr_texts: 2,
    clipboard_items: 0,
    app_events: 24,
    activity_minutes: 5,
  },
  last_frame_at: '2026-11-18T12:30:00+08:00',
}

const ENGINE_FRAME_SUMMARY = {
  id: 'f1',
  ts: '2026-11-18T12:30:00+08:00',
  trigger: 'visual_change',
  trigger_detail: 'chrome.exe → Code.exe',
  process: 'chrome.exe',
  title: '页面标题',
  text_source: 'uia',
  text_chars: 13,
  text_head: '可访问性树里的结构化文本',
  ocr_engine: 'winsdk',
  ocr_chars: 321,
  ocr_ms: 120,
  elements: 128,
  aligned: false,
  deduped_hits: 2,
  ocr_skip: '文本已够用：13 字（门槛 40 字）',
}

const ENGINE_FRAME = {
  id: 'f1',
  ts: '2026-11-18T12:30:00+08:00',
  thumb: 'data:image/jpeg;base64,AAAA',
  width: 1920,
  height: 1080,
  change_ratio: 0.32,
  process: 'chrome.exe',
  title: '页面标题',
  trigger: 'visual_change',
  trigger_detail: 'chrome.exe → Code.exe',
  text_source: 'uia',
  text: '可访问性树里的结构化文本',
  text_chars: 13,
  text_hash: 'ab12cd34ef56',
  aligned: false,
  deduped_hits: 2,
  uia: {
    app: 'chrome.exe',
    title: '页面标题',
    url: 'https://example.test',
    elements: 128,
    chars: 900,
    truncated: false,
    elapsed_ms: 45,
    detail: '',
  },
  elements_preview: [
    { role: 'Document', name: '页面标题', value: '', rect: [0, 0, 1920, 1040], depth: 0 },
    { role: 'Button', name: '提交', value: '', rect: null, depth: 3 },
  ],
  ocr: {
    engine: 'winsdk',
    ms: 120,
    lang: 'zh-Hans',
    chars: 321,
    truncated: false,
    text: '识别到的文字',
    detail: '这次识别失败了',
  },
  ocr_skip: 'OCR 限流：距上次识别不足 8 秒，本帧跳过',
}

class FakeChild extends EventEmitter {
  readonly stdin = new PassThrough()
  readonly stdout = new PassThrough()
  readonly stderr = new PassThrough()
  readonly requests: FakeEngineRequest[] = []
  pid = 9876
  killed = false
  exitCode: number | null = null
  shutdownRequested = false
  config: Record<string, unknown>
  previewEnabled = true
  previewIntervalSeconds = 20
  previewMinIntervalSeconds = 3
  previewCaptureMode = 'event'
  previewMaxFrames = 20
  previewOcrEngine = 'auto'
  previewSources: Record<string, boolean> = {
    screen: true,
    ocr: true,
    uia: true,
    apps: true,
    clipboard: false,
    activity: true,
  }

  private readonly options: FakeEngineOptions
  private buffer = ''

  constructor(options: FakeEngineOptions = {}) {
    super()
    this.options = options
    this.config = {
      enabled: true,
      server_url: '',
      username: '',
      agent_id: 'fixture-agent',
      agent_name: 'Fixture PC',
      idle_threshold: 300,
      window_enabled: true,
      idle_enabled: true,
      screen_enabled: true,
      ssl_verify: true,
      ssl_ca_file: '',
      backend_token: 'fixture-backend-token',
      ...(options.config ?? {}),
    }
    this.stdin.setEncoding('utf8')
    this.stdin.on('data', (chunk: string) => {
      this.buffer += chunk
      const lines = this.buffer.split('\n')
      this.buffer = lines.pop() ?? ''
      for (const line of lines) {
        const trimmed = line.trim()
        if (trimmed.length === 0) continue
        this.handleRequest(JSON.parse(trimmed) as FakeEngineRequest)
      }
    })
    if (options.autoReady !== false) {
      setTimeout(() => {
        this.sendEvent('ready', { version: '2.1.0', pid: this.pid, platform: 'win32' })
      }, 0)
    }
  }

  kill(): boolean {
    this.killed = true
    this.exit(null)
    return true
  }

  exit(code: number | null): void {
    if (this.exitCode !== null) return
    this.exitCode = code
    this.stdout.end()
    this.emit('exit', code, null)
  }

  sendEvent(event: string, data: Record<string, unknown>): void {
    this.stdout.write(`${JSON.stringify({ event, data })}\n`)
  }

  respond(id: number, result: unknown): void {
    this.stdout.write(`${JSON.stringify({ id, ok: true, result })}\n`)
  }

  error(id: number, code: string, message: string): void {
    this.stdout.write(`${JSON.stringify({ id, ok: false, error: { code, message } })}\n`)
  }

  countRequests(method: string): number {
    return this.requests.filter((request) => request.method === method).length
  }

  private previewStatus(): Record<string, unknown> {
    const baseSources = ENGINE_PREVIEW_STATUS['sources'] as Record<string, unknown>
    const sources: Record<string, unknown> = {}
    for (const [key, state] of Object.entries(baseSources)) {
      const record = typeof state === 'object' && state !== null ? state : {}
      sources[key] = {
        ...record,
        enabled: this.previewSources[key] ?? (record as Record<string, unknown>)['enabled'],
      }
    }
    return {
      ...ENGINE_PREVIEW_STATUS,
      enabled: this.previewEnabled,
      capture_mode: this.previewCaptureMode,
      interval_seconds: this.previewIntervalSeconds,
      min_interval_seconds: this.previewMinIntervalSeconds,
      sources,
      ocr: {
        ...(ENGINE_PREVIEW_STATUS['ocr'] as Record<string, unknown>),
        selected: this.previewOcrEngine,
      },
    }
  }

  private handleRequest(request: FakeEngineRequest): void {
    this.requests.push(request)
    const params = request.params ?? {}

    switch (request.method) {
      case 'ping':
        this.respond(request.id, {
          version: '2.1.0',
          pid: this.pid,
          platform: 'win32',
          dataDir: '/tmp/engine-data',
          instanceId: 'fixture-instance',
        })
        return
      case 'status.get':
        this.respond(request.id, this.options.status?.() ?? this.defaultStatus())
        return
      case 'config.get':
        this.respond(request.id, { ...this.config, backend_token: '******' })
        return
      case 'config.set': {
        const patch = params['patch']
        if (typeof patch !== 'object' || patch === null || Array.isArray(patch)) {
          this.error(request.id, 'invalid_params', '配置补丁格式不正确')
          return
        }
        this.config = { ...this.config, ...(patch as Record<string, unknown>) }
        this.respond(request.id, { success: true, config: { ...this.config, backend_token: '******' } })
        return
      }
      case 'sensor.start':
      case 'sensor.stop':
      case 'sensor.restart':
        this.respond(request.id, { running: true })
        return
      case 'sensor.test_login':
        this.respond(
          request.id,
          this.options.testLogin ?? {
            success: true,
            logged_in: true,
            auth_error: '',
            message: '登录成功',
          },
        )
        return
      case 'auth.token':
        this.respond(request.id, {
          token: this.options.authToken ?? 'fixture-backend-token',
          expires_in: this.options.authExpiresIn ?? 3600,
        })
        return
      case 'logs.tail':
        this.respond(request.id, { ok: true, path: '/tmp/pc-sensor.log', lines: [] })
        return
      case 'preview.status':
        this.respond(request.id, this.previewStatus())
        return
      case 'preview.config.set': {
        const patch = params['patch']
        if (typeof patch === 'object' && patch !== null && !Array.isArray(patch)) {
          const record = patch as Record<string, unknown>
          if (typeof record['enabled'] === 'boolean') this.previewEnabled = record['enabled']
          if (typeof record['interval_seconds'] === 'number') {
            this.previewIntervalSeconds = record['interval_seconds']
          }
          if (typeof record['min_interval_seconds'] === 'number') {
            this.previewMinIntervalSeconds = record['min_interval_seconds']
          }
          if (typeof record['capture_mode'] === 'string') {
            this.previewCaptureMode = record['capture_mode']
          }
          if (typeof record['ocr_engine'] === 'string') {
            this.previewOcrEngine = record['ocr_engine']
          }
          const sources = record['sources']
          if (typeof sources === 'object' && sources !== null && !Array.isArray(sources)) {
            for (const [key, enabled] of Object.entries(sources as Record<string, unknown>)) {
              if (typeof enabled === 'boolean') this.previewSources[key] = enabled
            }
          }
        }
        this.respond(request.id, { success: true, status: this.previewStatus() })
        return
      }
      case 'preview.frames':
        this.respond(request.id, { ok: true, total: 1, frames: [ENGINE_FRAME] })
        return
      case 'preview.history':
        this.respond(request.id, {
          ok: true,
          total: 1,
          capacity: this.previewMaxFrames,
          frames: [ENGINE_FRAME_SUMMARY],
        })
        return
      case 'preview.frame':
        if (params['id'] === 'f1') {
          this.respond(request.id, ENGINE_FRAME)
        } else {
          this.error(request.id, 'invalid_params', '预览帧不存在或已被淘汰')
        }
        return
      case 'preview.capture':
        this.respond(request.id, { ok: true, id: 'manual-1', reason: '' })
        return
      case 'preview.windows':
        this.respond(request.id, {
          available: true,
          detail: '',
          windows: [
            { hwnd: 132456, title: 'Fixture 浏览器窗口', process: 'chrome.exe', pid: 4242 },
            { hwnd: 234567, title: '记事本', process: 'notepad.exe', pid: 6220 },
          ],
        })
        return
      case 'preview.frame_image':
        if (params['id'] === 'f1') {
          this.respond(request.id, {
            id: 'f1',
            mime: 'image/jpeg',
            base64: 'AAAA',
          })
        } else {
          this.error(request.id, 'invalid_params', '帧不存在')
        }
        return
      case 'preview.apps':
        this.respond(request.id, {
          ok: true,
          available: true,
          current: { process: 'chrome.exe', title: '页面', seconds: 12 },
          events: [{ ts: '2026-11-18T12:00:00+08:00', process: 'chrome.exe', title: '页面', seconds: 120 }],
          today: [{ process: 'chrome.exe', title: '页面', seconds: 3600, share: 0.62 }],
          total_seconds: 5800,
        })
        return
      case 'preview.clipboard':
        this.respond(request.id, {
          ok: true,
          available: true,
          enabled: false,
          items: [{ id: 'c1', ts: '2026-11-18T12:00:00+08:00', chars: 120, truncated: false, text: '剪贴板内容' }],
        })
        return
      case 'preview.activity':
        this.respond(request.id, {
          ok: true,
          available: true,
          idle_seconds: 12,
          minutes: [{ minute: '12:28', active_seconds: 42 }],
        })
        return
      case 'preview.uia.test':
        if (this.options.uiaTestError === true) {
          this.respond(request.id, {
            ok: false,
            error: 'UIA 不可用',
            detail: '未检测到 uiautomation 模块',
          })
          return
        }
        this.respond(request.id, {
          ok: true,
          snapshot: {
            app: 'chrome.exe',
            title: '页面标题',
            url: 'https://example.test',
            // 引擎按入参 hwnd 读指定窗口；缺省 0 时读前台窗口（这里固定 132456）。
            hwnd: typeof params['hwnd'] === 'number' ? params['hwnd'] : 132456,
            window_rect: [0, 0, 1920, 1040],
            elements:
              typeof params['max_elements'] === 'number'
                ? Math.min(128, params['max_elements'])
                : 128,
            chars: 1843,
            truncated: false,
            elapsed_ms: 46,
            text_hash: 'ab12cd34ef56',
            error: '',
            text: '结构化文本',
            nodes: [
              { role: 'Document', name: '页面标题', value: '', rect: [0, 0, 1920, 1040], depth: 0 },
              { role: 'Button', name: '提交', value: '', rect: null, depth: 3 },
            ],
          },
        })
        return
      case 'shutdown':
        this.shutdownRequested = true
        this.respond(request.id, { success: true })
        if (this.options.respondShutdown !== false) {
          setTimeout(() => {
            this.exit(0)
          }, 10)
        }
        return
      default:
        this.error(request.id, 'unknown_method', `未知方法：${request.method}`)
    }
  }

  private defaultStatus(): Record<string, unknown> {
    return {
      running: true,
      enabled: this.config['enabled'] === true,
      logged_in: true,
      auth_error: '',
      window: true,
      idle: false,
      last_events: [{ t_iso: '2026-11-18T12:00:00+08:00' }],
      queue_size: 2,
      current_endpoint: 'https://server.test:8768',
      pid: this.pid,
      data_dir: '/tmp/engine-data',
      instance_id: 'fixture-instance',
      version: '2.1.0',
    }
  }
}

interface SpawnCall {
  readonly command: string
  readonly args: readonly string[]
  readonly options: unknown
}

interface Harness {
  readonly children: FakeChild[]
  readonly spawnCalls: SpawnCall[]
  readonly spawnFn: typeof import('node:child_process').spawn
}

function createHarness(engine: FakeEngineOptions = {}): Harness {
  const children: FakeChild[] = []
  const spawnCalls: SpawnCall[] = []
  const spawnFn = ((
    command: string,
    args: readonly string[],
    options: unknown,
  ): FakeChild => {
    const child = new FakeChild(engine)
    children.push(child)
    spawnCalls.push({ command, args, options })
    return child
  }) as unknown as typeof import('node:child_process').spawn

  return { children, spawnCalls, spawnFn }
}

function createPaths(root: string, options: { runtime?: boolean } = {}): SensorPaths {
  const runtimeDir = join(root, 'runtime')
  const appDir = join(root, 'app')
  const dataDir = join(root, 'data')
  mkdirSync(dataDir, { recursive: true })
  if (options.runtime !== false) {
    mkdirSync(runtimeDir, { recursive: true })
    mkdirSync(appDir, { recursive: true })
    writeFileSync(join(runtimeDir, 'python.exe'), '#!/bin/sh\n', 'utf8')
    writeFileSync(join(appDir, 'pc_sensor_app.py'), '# fixture\n', 'utf8')
  }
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

const silentLogger: SensorSupervisorLogger = {
  info: (): void => undefined,
  warn: (): void => undefined,
  error: (): void => undefined,
}

function createSupervisor(
  paths: SensorPaths,
  harness: Harness,
  overrides: Partial<SensorSupervisorOptions> = {},
): SensorSupervisor {
  return new SensorSupervisor({
    paths,
    parentPid: 4321,
    spawnFn: harness.spawnFn,
    getServerUrl: () => 'https://server.test:8768',
    logger: silentLogger,
    ...overrides,
  })
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function flush(ms = 5): Promise<void> {
  return new Promise<void>((resolve) => {
    setTimeout(resolve, ms)
  })
}

describe('SensorSupervisor (stdio JSON-RPC)', () => {
  let directory = ''
  let paths: SensorPaths

  beforeEach(() => {
    directory = mkdtempSync(join(tmpdir(), 'axeuh-sensor-supervisor-'))
    paths = createPaths(directory)
  })

  afterEach(() => {
    rmSync(directory, { recursive: true, force: true })
  })

  it('spawns the engine with --stdio and reports the ready state', async () => {
    const harness = createHarness()
    const statuses: SensorStatus[] = []
    const supervisor = createSupervisor(paths, harness, {
      onStatus: (status) => statuses.push(status),
    })

    await supervisor.start()

    expect(harness.spawnCalls).toHaveLength(1)
    const spawnCall = harness.spawnCalls[0]
    expect(spawnCall?.command).toBe(paths.pythonExe)
    expect(spawnCall?.args).toEqual([
      paths.appScript,
      '--stdio',
      '--data-dir',
      paths.dataDir,
      '--parent-pid',
      '4321',
    ])
    expect(spawnCall?.options).toEqual({
      cwd: paths.appDir,
      windowsHide: true,
      stdio: ['pipe', 'pipe', 'pipe'],
    })

    const status = await supervisor.getStatus()
    expect(status.state).toBe('running')
    expect(status.running).toBe(true)
    expect(status.enabled).toBe(true)
    expect(status.loggedIn).toBe(true)
    expect(status.instanceId).toBe('fixture-instance')
    expect(status.pid).toBe(9876)
    expect(status.queueSize).toBe(2)
    expect(status.lastEventAt).toBe('2026-11-18T12:00:00+08:00')
    expect(status.logPath).toBe(paths.logPath)
    expect(statuses.some((item) => item.state === 'running')).toBe(true)

    await supervisor.stop()
  })

  it('writes an agent config that only keeps instance_id', async () => {
    writeFileSync(
      paths.agentConfigPath,
      JSON.stringify({
        instance_id: 'legacy-instance',
        server_host: '127.0.0.1',
        server_port: 18888,
        agent_token: 'legacy-token',
      }),
      'utf8',
    )
    const harness = createHarness()
    const supervisor = createSupervisor(paths, harness)

    await supervisor.start()
    const stored = readJsonFile<unknown>(paths.agentConfigPath)
    expect(isRecord(stored)).toBe(true)
    if (isRecord(stored)) {
      expect(stored['instance_id']).toBe('legacy-instance')
      expect('server_host' in stored).toBe(false)
      expect('server_port' in stored).toBe(false)
      expect('agent_token' in stored).toBe(false)
    }

    await supervisor.stop()
  })

  it('broadcasts status events pushed by the engine', async () => {
    const harness = createHarness()
    const statuses: SensorStatus[] = []
    const supervisor = createSupervisor(paths, harness, {
      onStatus: (status) => statuses.push(status),
    })
    await supervisor.start()
    harness.children[0]?.sendEvent('status', {
      running: true,
      enabled: false,
      logged_in: false,
      queue_size: 9,
      auth_error: '用户名或密码错误',
    })
    await flush()

    const last = statuses.at(-1)
    expect(last?.state).toBe('running')
    expect(last?.enabled).toBe(false)
    expect(last?.loggedIn).toBe(false)
    expect(last?.queueSize).toBe(9)
    expect(last?.authError).toBe('用户名或密码错误')

    await supervisor.stop()
  })

  it('returns the backend token from auth.token and never logs it', async () => {
    const harness = createHarness({ authToken: 'fixture-backend-token' })
    const logLines: string[] = []
    const supervisor = createSupervisor(paths, harness, {
      logger: {
        info: (message) => logLines.push(message),
        warn: (message) => logLines.push(message),
        error: (message) => logLines.push(message),
      },
    })
    await supervisor.start()

    const auth = await supervisor.getAuthToken()
    expect(auth).toEqual({ token: 'fixture-backend-token', expiresIn: 3600 })
    expect(logLines.join('\n')).not.toContain('fixture-backend-token')

    await supervisor.stop()
    expect(await supervisor.getAuthToken()).toBeNull()
  })

  it('returns null from getAuthToken when the engine reports an empty token', async () => {
    const harness = createHarness({ authToken: '', authExpiresIn: null })
    const supervisor = createSupervisor(paths, harness)
    await supervisor.start()

    expect(await supervisor.getAuthToken()).toBeNull()
    await supervisor.stop()
  })

  it('reads the config view from config.get with a masked backend token', async () => {
    const harness = createHarness({ config: { idle_threshold: 600, backend_token: 'secret' } })
    const supervisor = createSupervisor(paths, harness)
    await supervisor.start()

    const view = await supervisor.getConfigView()
    expect(view.idleThreshold).toBe(600)
    expect(view.hasBackendToken).toBe(true)
    expect(view.serverUrl).toBe('')

    await supervisor.stop()
  })

  it('writes the collection config and sends config.set without persisting the password', async () => {
    const harness = createHarness()
    const supervisor = createSupervisor(paths, harness)
    await supervisor.start()

    const view = await supervisor.applyConfig({
      enabled: true,
      agentName: '测试电脑',
      username: 'axeuh',
      rememberPassword: true,
      password: 'plain-password',
      backendToken: 'backend-token',
      idleThreshold: 120,
    })

    const configSets = harness.children[0]?.requests.filter(
      (request) => request.method === 'config.set',
    )
    expect(configSets).toHaveLength(1)
    const patch = configSets?.[0]?.params['patch']
    expect(patch).toMatchObject({
      enabled: true,
      server_url: 'https://server.test:8768',
      agent_name: '测试电脑',
      username: 'axeuh',
      remember_password: true,
      password: 'plain-password',
      backend_token: 'backend-token',
      idle_threshold: 120,
    })

    expect(JSON.stringify(view)).not.toContain('plain-password')
    expect(view.hasBackendToken).toBe(true)

    const fileText = readFileSync(paths.collectionConfigPath, 'utf8')
    expect(fileText).not.toContain('plain-password')
    const stored = readJsonFile<unknown>(paths.collectionConfigPath)
    expect(isRecord(stored)).toBe(true)
    if (isRecord(stored)) {
      expect('password' in stored).toBe(false)
      expect('password_enc' in stored).toBe(false)
      expect(stored['backend_token']).toBe('backend-token')
      expect(stored['idle_threshold']).toBe(120)
    }

    await supervisor.stop()
  })

  it('keeps ssl_verify true when a CA bundle exists', async () => {
    writeFileSync(
      paths.caBundlePath,
      ['-----BEGIN CERTIFICATE-----', 'fixture', ''].join('\n'),
      'utf8',
    )
    const harness = createHarness()
    const supervisor = createSupervisor(paths, harness)
    await supervisor.start()

    const view = await supervisor.applyConfig({ enabled: true, sslVerify: false })
    expect(view.sslVerify).toBe(true)
    expect(view.sslCaFile).toBe(paths.caBundlePath)

    const patch = harness.children[0]?.requests
      .filter((request) => request.method === 'config.set')
      .at(-1)?.params['patch']
    expect(patch).toMatchObject({ ssl_verify: true, ssl_ca_file: paths.caBundlePath })

    await supervisor.stop()
  })

  it('sends the network candidates and the layer TLS policy through config.set', async () => {
    const harness = createHarness()
    const supervisor = createSupervisor(paths, harness, {
      getTlsPolicy: () => ({ mode: 'insecure' }),
    })
    await supervisor.start()

    const view = await supervisor.applyNetworkConfig({
      mode: 'auto',
      endpointCandidates: [
        { name: 'home', url: 'https://home.example:8768', priority: 1 },
      ],
      currentEndpoint: 'home',
    })

    expect(view.serverUrl).toBe('https://home.example:8768')
    const patch = harness.children[0]?.requests
      .filter((request) => request.method === 'config.set')
      .at(-1)?.params['patch']
    expect(patch).toMatchObject({
      endpoint_candidates: [
        { name: 'home', url: 'https://home.example:8768', priority: 1 },
      ],
      server_url: 'https://home.example:8768',
      ssl_verify: false,
      ssl_ca_file: '',
    })

    const stored = readJsonFile<unknown>(paths.collectionConfigPath)
    expect(isRecord(stored)).toBe(true)
    if (isRecord(stored)) {
      expect(stored['server_url']).toBe('https://home.example:8768')
      expect(stored['ssl_verify']).toBe(false)
    }

    await supervisor.stop()
  })

  it('reports a missing runtime without spawning and keeps the runtime error', async () => {
    const missingPaths = createPaths(join(directory, 'missing'), { runtime: false })
    let spawnCalled = false
    const supervisor = new SensorSupervisor({
      paths: missingPaths,
      parentPid: 4321,
      spawnFn: () => {
        spawnCalled = true
        throw new Error('spawn must not be called without a runtime')
      },
      getServerUrl: () => 'https://server.test:8768',
      logger: silentLogger,
    })

    await supervisor.start()
    const status = await supervisor.getStatus()

    expect(spawnCalled).toBe(false)
    expect(status.state).toBe('runtime-missing')
    expect(status.running).toBe(false)
    expect(status.lastError).toContain(missingPaths.pythonExe)
    expect(status.lastError).toContain('杀毒软件')

    let caught: unknown
    try {
      await supervisor.applyConfig({ idleThreshold: 120 })
    } catch (error) {
      caught = error
    }
    expect(caught).toBeInstanceOf(SensorRuntimeMissingError)
    if (!(caught instanceof SensorRuntimeMissingError)) {
      throw new Error('expected SensorRuntimeMissingError')
    }
    expect(caught.code).toBe('RUNTIME_MISSING')

    // 配置先落盘再报缺运行时
    const stored = readJsonFile<unknown>(missingPaths.collectionConfigPath)
    expect(isRecord(stored)).toBe(true)
    if (isRecord(stored)) {
      expect(stored['idle_threshold']).toBe(120)
      expect(stored['server_url']).toBe('https://server.test:8768')
    }

    await supervisor.dispose()
  })

  it('marks crashed when the engine never sends ready', async () => {
    const harness = createHarness({ autoReady: false })
    const statuses: SensorStatus[] = []
    const supervisor = createSupervisor(paths, harness, {
      startTimeoutMs: 30,
      onStatus: (status) => statuses.push(status),
    })

    await supervisor.start()

    const status = await supervisor.getStatus()
    expect(status.state).toBe('crashed')
    expect(status.lastError).toContain('未就绪')
    expect(statuses.some((item) => item.state === 'crashed')).toBe(true)
    expect(harness.children[0]?.killed).toBe(true)

    await supervisor.dispose()
  })

  it('marks crashed when the child exits and stops the automatic restart on dispose', async () => {
    const harness = createHarness()
    const statuses: SensorStatus[] = []
    const supervisor = createSupervisor(paths, harness, {
      onStatus: (status) => statuses.push(status),
    })
    await supervisor.start()

    harness.children[0]?.exit(1)
    await flush()

    const status = await supervisor.getStatus()
    expect(status.state).toBe('crashed')
    expect(status.running).toBe(false)
    expect(status.lastError).toContain('退出')
    expect(statuses.some((item) => item.state === 'crashed')).toBe(true)

    await supervisor.dispose()
  })

  it('sends shutdown and stops cleanly', async () => {
    const harness = createHarness()
    const supervisor = createSupervisor(paths, harness)
    await supervisor.start()

    await supervisor.stop()

    expect(harness.children[0]?.shutdownRequested).toBe(true)
    expect((await supervisor.getStatus()).state).toBe('stopped')
  })

  it('restarts the engine with a fresh child process', async () => {
    const harness = createHarness()
    const supervisor = createSupervisor(paths, harness)
    await supervisor.start()

    await supervisor.restart()

    expect(harness.spawnCalls).toHaveLength(2)
    expect(harness.children[0]?.shutdownRequested).toBe(true)
    expect((await supervisor.getStatus()).state).toBe('running')

    await supervisor.stop()
  })

  it('kills the child when the engine ignores shutdown during dispose', async () => {
    const harness = createHarness({ respondShutdown: false })
    const supervisor = createSupervisor(paths, harness, { shutdownTimeoutMs: 30 })
    await supervisor.start()

    await supervisor.dispose()

    expect(harness.children[0]?.killed).toBe(true)
    expect((await supervisor.getStatus()).state).toBe('stopped')
  })

  it('maps a failed test login and returns the refreshed status', async () => {
    const harness = createHarness({
      status: () => ({
        running: true,
        enabled: true,
        logged_in: false,
        auth_error: '用户名或密码错误',
        queue_size: 0,
        instance_id: 'fixture-instance',
      }),
      testLogin: {
        success: false,
        logged_in: false,
        auth_error: '用户名或密码错误',
        message: '用户名或密码错误',
      },
    })
    const supervisor = createSupervisor(paths, harness)
    await supervisor.start()

    const result = await supervisor.testLogin()

    expect(result.success).toBe(false)
    expect(result.loggedIn).toBe(false)
    expect(result.message).toBe('用户名或密码错误')
    expect(result.authError).toBe('用户名或密码错误')
    expect(result.status.authError).toBe('用户名或密码错误')
    expect(result.status.loggedIn).toBe(false)
    expect(harness.children[0]?.countRequests('sensor.test_login')).toBe(1)

    await supervisor.stop()
  })

  it('maps a successful test login', async () => {
    const harness = createHarness()
    const supervisor = createSupervisor(paths, harness)
    await supervisor.start()

    const result = await supervisor.testLogin()

    expect(result.success).toBe(true)
    expect(result.loggedIn).toBe(true)
    expect(result.message).toBe('登录成功')
    expect(result.authError).toBeUndefined()

    await supervisor.stop()
  })

  it('returns a failure instead of throwing when the sensor is not running', async () => {
    const missingPaths = createPaths(join(directory, 'missing'), { runtime: false })
    const supervisor = new SensorSupervisor({
      paths: missingPaths,
      parentPid: 4321,
      spawnFn: () => {
        throw new Error('spawn must not be called')
      },
      getServerUrl: () => 'https://server.test:8768',
      logger: silentLogger,
    })

    await supervisor.start()
    const result = await supervisor.testLogin()

    expect(result.success).toBe(false)
    expect(result.loggedIn).toBe(false)
    expect(result.message.length).toBeGreaterThan(0)
    expect(result.status.state).toBe('runtime-missing')
    await supervisor.dispose()
  })

  it('resets local state and can start again', async () => {
    const harness = createHarness()
    const statuses: SensorStatus[] = []
    const supervisor = createSupervisor(paths, harness, {
      onStatus: (status) => statuses.push(status),
    })
    await supervisor.start()

    supervisor.resetLocalState()

    const status = await supervisor.getStatus()
    expect(status.state).toBe('stopped')
    expect(status.running).toBe(false)
    expect(status.enabled).toBe(false)
    expect(status.instanceId).toBeUndefined()
    expect(status.lastError).toBeUndefined()
    expect(statuses.some((item) => item.state === 'stopped')).toBe(true)

    await supervisor.start()
    expect((await supervisor.getStatus()).state).toBe('running')
    expect(harness.spawnCalls).toHaveLength(2)

    await supervisor.stop()
  })

  it('maps the preview methods to camelCase shared types', async () => {
    const harness = createHarness()
    const supervisor = createSupervisor(paths, harness)
    await supervisor.start()

    const status = await supervisor.getPreviewStatus()
    expect(status.enabled).toBe(true)
    expect(status.intervalSeconds).toBe(20)
    expect(status.minIntervalSeconds).toBe(3)
    expect(status.captureMode).toBe('event')
    expect(status.platform).toBe('win32')
    expect(status.privacy).toContain('不上传服务器')
    expect(status.sources.screen).toEqual({
      enabled: true,
      available: true,
      engine: 'mss',
    })
    expect(status.sources.clipboard.enabled).toBe(false)
    expect(status.sources.uia).toEqual({
      enabled: true,
      available: true,
      engine: 'uiautomation',
    })
    expect(status.counters.skippedFrames).toBe(7)
    expect(status.lastFrameAt).toBe('2026-11-18T12:30:00+08:00')
    expect(status.ocr?.selected).toBe('auto')
    expect(status.ocr?.engine).toBe('winsdk')
    expect(status.ocr?.engines).toHaveLength(3)
    expect(status.ocr?.engines[2]).toEqual({
      id: 'tesseract',
      label: 'Tesseract',
      available: false,
      detail: '未检测到 tesseract 命令',
      lang: '',
    })
    expect(status.ocr?.trigger).toEqual({
      mode: 'auto',
      minChars: 40,
      minLines: 0,
      forceProcesses: ['chrome.exe'],
    })
    expect(status.uia).toEqual({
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
    })

    const frames = await supervisor.getPreviewFrames(5)
    expect(frames.total).toBe(1)
    expect(frames.frames[0]?.changeRatio).toBe(0.32)
    expect(frames.frames[0]?.ocr?.chars).toBe(321)
    expect(frames.frames[0]?.ocr?.text).toBe('识别到的文字')
    expect(frames.frames[0]?.ocr?.detail).toBe('这次识别失败了')
    expect(frames.frames[0]?.trigger).toBe('visual_change')
    expect(frames.frames[0]?.triggerDetail).toBe('chrome.exe → Code.exe')
    expect(frames.frames[0]?.textSource).toBe('uia')
    expect(frames.frames[0]?.text).toBe('可访问性树里的结构化文本')
    expect(frames.frames[0]?.textChars).toBe(13)
    expect(frames.frames[0]?.textHash).toBe('ab12cd34ef56')
    expect(frames.frames[0]?.aligned).toBe(false)
    expect(frames.frames[0]?.dedupedHits).toBe(2)
    expect(frames.frames[0]?.uia?.elements).toBe(128)
    expect(frames.frames[0]?.uia?.elapsedMs).toBe(45)
    expect(frames.frames[0]?.elementsPreview).toEqual([
      { role: 'Document', name: '页面标题', value: '', rect: [0, 0, 1920, 1040], depth: 0 },
      { role: 'Button', name: '提交', value: '', rect: null, depth: 3 },
    ])
    expect(harness.children[0]?.requests.at(-1)?.params).toEqual({ limit: 5 })

    const image = await supervisor.getPreviewFrameImage('f1')
    expect(image).toEqual({ id: 'f1', mime: 'image/jpeg', base64: 'AAAA' })

    const apps = await supervisor.getPreviewApps(10)
    expect(apps.available).toBe(true)
    expect(apps.current?.process).toBe('chrome.exe')
    expect(apps.events[0]?.seconds).toBe(120)
    expect(apps.today[0]?.share).toBe(0.62)
    expect(apps.totalSeconds).toBe(5800)

    const clipboard = await supervisor.getPreviewClipboard(20)
    expect(clipboard.available).toBe(true)
    expect(clipboard.enabled).toBe(false)
    expect(clipboard.items[0]?.text).toBe('剪贴板内容')

    const activity = await supervisor.getPreviewActivity(30)
    expect(activity.idleSeconds).toBe(12)
    expect(activity.minutes[0]).toEqual({ minute: '12:28', activeSeconds: 42 })
    expect(harness.children[0]?.requests.at(-1)?.params).toEqual({ minutes: 30 })

    await supervisor.stop()
  })

  it('maps the preview history, frame detail, capture and window methods', async () => {
    const harness = createHarness()
    const supervisor = createSupervisor(paths, harness)
    await supervisor.start()

    const history = await supervisor.requestPreviewHistory(5)
    expect(history.total).toBe(1)
    expect(history.capacity).toBe(20)
    expect(history.frames).toEqual([
      {
        id: 'f1',
        ts: '2026-11-18T12:30:00+08:00',
        trigger: 'visual_change',
        triggerDetail: 'chrome.exe → Code.exe',
        process: 'chrome.exe',
        title: '页面标题',
        textSource: 'uia',
        textChars: 13,
        textHead: '可访问性树里的结构化文本',
        ocrEngine: 'winsdk',
        ocrChars: 321,
        ocrMs: 120,
        elements: 128,
        aligned: false,
        dedupedHits: 2,
        ocrSkipReason: '文本已够用：13 字（门槛 40 字）',
      },
    ])
    expect(harness.children[0]?.requests.at(-1)?.params).toEqual({ limit: 5 })

    const detail = await supervisor.requestPreviewFrame('f1')
    expect(detail.id).toBe('f1')
    expect(detail.thumb).toBe('data:image/jpeg;base64,AAAA')
    expect(detail.text).toBe('可访问性树里的结构化文本')
    expect(detail.ocr?.text).toBe('识别到的文字')
    expect(detail.ocrSkipReason).toBe('OCR 限流：距上次识别不足 8 秒，本帧跳过')
    expect(detail.elementsPreview).toHaveLength(2)
    expect(harness.children[0]?.requests.at(-1)?.params).toEqual({ id: 'f1' })

    const capture = await supervisor.requestPreviewCapture()
    expect(capture).toEqual({ ok: true, id: 'manual-1', reason: '' })
    expect(harness.children[0]?.requests.at(-1)?.params).toEqual({})

    const windows = await supervisor.requestPreviewWindows(10)
    expect(windows.available).toBe(true)
    expect(windows.detail).toBe('')
    expect(windows.windows).toHaveLength(2)
    expect(windows.windows[1]).toEqual({
      hwnd: 234567,
      title: '记事本',
      process: 'notepad.exe',
      pid: 6220,
    })
    expect(harness.children[0]?.requests.at(-1)?.params).toEqual({ limit: 10 })

    await supervisor.stop()
  })

  it('uses the documented defaults for the history and window limits', async () => {
    const harness = createHarness()
    const supervisor = createSupervisor(paths, harness)
    await supervisor.start()

    await supervisor.requestPreviewHistory()
    expect(harness.children[0]?.requests.at(-1)?.params).toEqual({ limit: 30 })

    await supervisor.requestPreviewWindows()
    expect(harness.children[0]?.requests.at(-1)?.params).toEqual({ limit: 20 })

    await supervisor.stop()
  })

  it('surfaces an evicted frame as a readable engine error', async () => {
    const harness = createHarness()
    const supervisor = createSupervisor(paths, harness)
    await supervisor.start()

    await expect(supervisor.requestPreviewFrame('gone')).rejects.toThrow(
      '预览帧不存在或已被淘汰',
    )

    await supervisor.stop()
  })

  it('gives frame detail, capture and window enumeration their own timeout budgets', () => {
    // 帧详情带缩略图、采集要串行做截屏+文本提取，都不能按普通预览请求的 8 秒判失败。
    expect(PREVIEW_FRAME_TIMEOUT_MS).toBeGreaterThanOrEqual(10_000)
    expect(PREVIEW_CAPTURE_TIMEOUT_MS).toBeGreaterThanOrEqual(10_000)
    expect(PREVIEW_WINDOWS_TIMEOUT_MS).toBeGreaterThanOrEqual(5_000)
  })

  it('broadcasts preview.frame events through onPreviewFrame', async () => {
    const harness = createHarness()
    const frames: PreviewFrameSummary[] = []
    const supervisor = createSupervisor(paths, harness, {
      onPreviewFrame: (payload) => frames.push(payload),
    })
    await supervisor.start()

    harness.children[0]?.sendEvent('preview.frame', { ...ENGINE_FRAME_SUMMARY, id: 'live-1' })
    await flush()

    // 事件载荷统一映射成共享 camelCase 类型（只带摘要字段，不含 thumb/text）。
    expect(frames).toEqual([
      {
        id: 'live-1',
        ts: '2026-11-18T12:30:00+08:00',
        trigger: 'visual_change',
        triggerDetail: 'chrome.exe → Code.exe',
        process: 'chrome.exe',
        title: '页面标题',
        textSource: 'uia',
        textChars: 13,
        textHead: '可访问性树里的结构化文本',
        ocrEngine: 'winsdk',
        ocrChars: 321,
        ocrMs: 120,
        elements: 128,
        aligned: false,
        dedupedHits: 2,
        ocrSkipReason: '文本已够用：13 字（门槛 40 字）',
      },
    ])

    await supervisor.stop()
  })

  it('does not let a throwing preview frame listener break the supervisor', async () => {
    const harness = createHarness()
    let calls = 0
    const supervisor = createSupervisor(paths, harness, {
      onPreviewFrame: () => {
        calls += 1
        throw new Error('boom')
      },
    })
    await supervisor.start()

    harness.children[0]?.sendEvent('preview.frame', ENGINE_FRAME_SUMMARY)
    await flush()
    harness.children[0]?.sendEvent('preview.frame', ENGINE_FRAME_SUMMARY)
    await flush()

    expect(calls).toBe(2)
    expect((await supervisor.getStatus()).state).toBe('running')

    await supervisor.stop()
  })

  it('passes an explicit hwnd and element limit to preview.uia.test', async () => {
    const harness = createHarness()
    const supervisor = createSupervisor(paths, harness)
    await supervisor.start()

    const snapshot = await supervisor.testPreviewUia({ hwnd: 234567, maxElements: 5 })

    expect(snapshot.hwnd).toBe(234567)
    expect(snapshot.elements).toBe(5)
    const request = harness.children[0]?.requests
      .filter((item) => item.method === 'preview.uia.test')
      .at(-1)
    expect(request?.params).toEqual({ hwnd: 234567, max_elements: 5 })

    await supervisor.stop()
  })

  it('saves the preview config with snake_case keys and returns the new status', async () => {
    const harness = createHarness()
    const supervisor = createSupervisor(paths, harness)
    await supervisor.start()

    const status = await supervisor.savePreviewConfig({
      enabled: false,
      intervalSeconds: 30,
      sources: { screen: false, clipboard: true },
    })

    const request = harness.children[0]?.requests
      .filter((item) => item.method === 'preview.config.set')
      .at(-1)
    expect(request?.params).toEqual({
      patch: {
        enabled: false,
        interval_seconds: 30,
        sources: { screen: false, clipboard: true },
      },
    })
    expect(status.enabled).toBe(false)
    expect(status.intervalSeconds).toBe(30)
    expect(status.sources.clipboard.enabled).toBe(true)
    expect(status.sources.screen.enabled).toBe(false)

    await supervisor.stop()
  })

  it('rejects preview calls when the engine is not running', async () => {
    const harness = createHarness()
    const supervisor = createSupervisor(paths, harness)

    await expect(supervisor.getPreviewStatus()).rejects.toThrow('未运行')
    await expect(supervisor.getPreviewFrames()).rejects.toThrow('未运行')
    await expect(supervisor.testPreviewUia()).rejects.toThrow('未运行')
    await expect(supervisor.requestPreviewHistory()).rejects.toThrow('未运行')
    await expect(supervisor.requestPreviewFrame('f1')).rejects.toThrow('未运行')
    await expect(supervisor.requestPreviewCapture()).rejects.toThrow('未运行')
    await expect(supervisor.requestPreviewWindows()).rejects.toThrow('未运行')
    await supervisor.dispose()
  })

  it('saves the v2 preview config fields with snake_case keys', async () => {
    const harness = createHarness()
    const supervisor = createSupervisor(paths, harness)
    await supervisor.start()

    const status = await supervisor.savePreviewConfig({
      captureMode: 'interval',
      minIntervalSeconds: 5,
      ocrEngine: 'tesseract',
      ocrLang: 'chi_sim+eng',
      ocrScale: 1.5,
      ocrTriggerMode: 'always',
      ocrMinChars: 120,
      ocrMinLines: 4,
      ocrForceProcesses: [' chrome.exe ', 'Code.exe'],
      privacySkipProcesses: ['KeePass.exe', '1Password.exe'],
      sources: { uia: false },
    })

    const request = harness.children[0]?.requests
      .filter((item) => item.method === 'preview.config.set')
      .at(-1)
    expect(request?.params).toEqual({
      patch: {
        capture_mode: 'interval',
        min_interval_seconds: 5,
        ocr_engine: 'tesseract',
        ocr_lang: 'chi_sim+eng',
        ocr_scale: 1.5,
        ocr_trigger_mode: 'always',
        ocr_min_chars: 120,
        ocr_min_lines: 4,
        ocr_force_processes: ['chrome.exe', 'Code.exe'],
        privacy: { skip_processes: ['KeePass.exe', '1Password.exe'] },
        sources: { uia: false },
      },
    })
    expect(status.captureMode).toBe('interval')
    expect(status.minIntervalSeconds).toBe(5)
    expect(status.ocr?.selected).toBe('tesseract')
    expect(status.sources.uia.enabled).toBe(false)

    await supervisor.stop()
  })

  it('reads one UIA snapshot with a dedicated timeout budget', async () => {
    expect(PREVIEW_UIA_TIMEOUT_MS).toBeGreaterThanOrEqual(10_000)
    const harness = createHarness()
    const supervisor = createSupervisor(paths, harness)
    await supervisor.start()

    const snapshot = await supervisor.testPreviewUia()

    expect(snapshot.app).toBe('chrome.exe')
    expect(snapshot.title).toBe('页面标题')
    expect(snapshot.url).toBe('https://example.test')
    expect(snapshot.hwnd).toBe(132456)
    expect(snapshot.windowRect).toEqual([0, 0, 1920, 1040])
    expect(snapshot.elements).toBe(128)
    expect(snapshot.chars).toBe(1843)
    expect(snapshot.truncated).toBe(false)
    expect(snapshot.elapsedMs).toBe(46)
    expect(snapshot.textHash).toBe('ab12cd34ef56')
    expect(snapshot.error).toBe('')
    expect(snapshot.text).toBe('结构化文本')
    expect(snapshot.nodes).toHaveLength(2)
    expect(snapshot.nodes[1]).toEqual({
      role: 'Button',
      name: '提交',
      value: '',
      rect: null,
      depth: 3,
    })
    const request = harness.children[0]?.requests.find(
      (item) => item.method === 'preview.uia.test',
    )
    expect(request?.params).toEqual({})

    await supervisor.stop()
  })

  it('surfaces an engine UIA failure as a readable snapshot error', async () => {
    const harness = createHarness({ uiaTestError: true })
    const supervisor = createSupervisor(paths, harness)
    await supervisor.start()

    const snapshot = await supervisor.testPreviewUia()

    expect(snapshot.error).toBe('UIA 不可用')
    expect(snapshot.app).toBe('')
    expect(snapshot.elements).toBe(0)
    expect(snapshot.nodes).toEqual([])

    await supervisor.stop()
  })
})
