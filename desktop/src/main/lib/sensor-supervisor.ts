import { spawn } from 'node:child_process'
import type { ChildProcess } from 'node:child_process'
import { existsSync, mkdirSync } from 'node:fs'
import type { Readable } from 'node:stream'
import { SENSOR_SHUTDOWN_TIMEOUT_MS, SENSOR_START_TIMEOUT_MS } from '../../shared/constants'
import type {
  PreviewActivity,
  PreviewApps,
  PreviewCaptureResult,
  PreviewClipboard,
  PreviewConfigPatch,
  PreviewFrameDetail,
  PreviewFrameImage,
  PreviewFrames,
  PreviewFrameSummary,
  PreviewHistory,
  PreviewStatus,
  PreviewUiaSnapshot,
  PreviewUiaTestOptions,
  PreviewWindows,
  SensorConfigPatch,
  SensorConfigView,
  SensorLoginTestResult,
  SensorState,
  SensorStatus,
  TransportConfig,
} from '../../shared/types'
import { isRecord, resolveTransportServerUrl } from '../../shared/validation'
import { FileMissingError, JsonParseError } from './atomic-json'
import { MAX_RESTART_ATTEMPTS, backoffDelayMs, shouldRestart } from './backoff'
import { buildSensorArgs, buildSensorSpawnOptions } from './sensor-command'
import {
  DEFAULT_AGENT_CONFIG,
  DEFAULT_COLLECTION_CONFIG,
  buildSensorCollectionConfig,
  buildSensorConfigView,
  buildSensorNetworkConfig,
  buildSensorStatus,
  ensureAgentConfig,
  readAgentConfig,
  readCollectionConfig,
  writeCollectionConfig,
} from './sensor-config'
import type {
  SensorAgentConfig,
  SensorCollectionConfig,
  SensorStatusLocalState,
  SensorTlsPolicy,
} from './sensor-config'
import { isRuntimePresent } from './sensor-paths'
import type { SensorPaths } from './sensor-paths'
import {
  mapPreviewActivity,
  mapPreviewApps,
  mapPreviewCaptureResult,
  mapPreviewClipboard,
  mapPreviewEventPayload,
  mapPreviewFrameDetail,
  mapPreviewFrameImage,
  mapPreviewFrames,
  mapPreviewHistory,
  mapPreviewStatus,
  mapPreviewUia,
  mapPreviewWindows,
  toPreviewConfigPatch,
} from './sensor-preview'
import { SensorRpcClient, SensorRpcError } from './sensor-rpc'
import type { SensorReadyEvent } from './sensor-rpc'

export type SensorLogFields = Readonly<Record<string, string | number | boolean>>

export interface SensorSupervisorLogger {
  info(message: string, fields?: SensorLogFields): void
  warn(message: string, fields?: SensorLogFields): void
  error(message: string, fields?: SensorLogFields): void
}

export interface SensorAuthToken {
  readonly token: string
  readonly expiresIn: number | null
}

export interface SensorSupervisorOptions {
  readonly paths: SensorPaths
  readonly parentPid: number
  readonly spawnFn?: typeof spawn
  readonly logger?: SensorSupervisorLogger
  readonly onStatus?: (status: SensorStatus) => void
  /** 引擎成功存入一帧后的实时摘要（用于设置页“数据预览”的实时更新）。 */
  readonly onPreviewFrame?: (payload: PreviewFrameSummary) => void
  readonly getServerUrl?: () => string
  readonly getTransport?: () => TransportConfig
  readonly getTlsPolicy?: () => SensorTlsPolicy
  // 测试可注入更短的超时；生产使用共享常量
  readonly startTimeoutMs?: number
  readonly shutdownTimeoutMs?: number
  readonly rpcTimeoutMs?: number
}

export class SensorRuntimeMissingError extends Error {
  readonly code = 'RUNTIME_MISSING' as const

  constructor(message: string) {
    super(message)
    this.name = 'SensorRuntimeMissingError'
  }
}

const STATUS_REQUEST_TIMEOUT_MS = 8000
const CONFIG_REQUEST_TIMEOUT_MS = 20000
const AUTH_TOKEN_TIMEOUT_MS = 5000
const TEST_LOGIN_TIMEOUT_MS = 25000
const PREVIEW_REQUEST_TIMEOUT_MS = 8000
const PREVIEW_IMAGE_TIMEOUT_MS = 16000
// 引擎单次读树硬超时 1.5 秒（超时丢本次、worker 标 stale 下次重建），首次还要初始化 COM；
// 这里给 20 秒预算，避免把引擎的正常超时结果误判成 IPC 超时。
export const PREVIEW_UIA_TIMEOUT_MS = 20000
// 单帧详情带缩略图 base64（可能几百 KB），按帧图通道的预算给足。
export const PREVIEW_FRAME_TIMEOUT_MS = 20000
// 窗口枚举要走一次 UIA/Win32 遍历，但比读树轻，10 秒足够。
export const PREVIEW_WINDOWS_TIMEOUT_MS = 10000
// 立即采集会串行做截屏 + 文本提取，最坏情况接近一次 UIA 读取。
export const PREVIEW_CAPTURE_TIMEOUT_MS = 20000
const DEFAULT_PREVIEW_FRAMES_LIMIT = 10
const DEFAULT_PREVIEW_HISTORY_LIMIT = 30
const DEFAULT_PREVIEW_WINDOWS_LIMIT = 20
const DEFAULT_PREVIEW_APPS_LIMIT = 10
const DEFAULT_PREVIEW_CLIPBOARD_LIMIT = 20
const DEFAULT_PREVIEW_ACTIVITY_MINUTES = 60

function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : '未知错误'
}

function isRunningState(state: SensorState): boolean {
  return state === 'running'
}

function normalizeOrigin(value: string): string {
  const trimmed = value.trim()
  if (trimmed.length === 0) return ''
  try {
    return new URL(trimmed).origin
  } catch (error) {
    if (error instanceof TypeError) return trimmed
    throw error
  }
}

function isMissingOrCorrupt(error: unknown): boolean {
  return error instanceof FileMissingError || error instanceof JsonParseError
}

function isTransportFailure(error: unknown): boolean {
  return error instanceof SensorRpcError && (error.code === 'timeout' || error.code === 'closed')
}

// stderr 只用于异常输出，转发到桌面日志；stdout 是 JSON-RPC 协议通道，绝不落日志。
function attachLineLogger(stream: Readable | null | undefined, sink: (line: string) => void): void {
  if (stream === null || stream === undefined) return
  let buffer = ''
  stream.setEncoding('utf8')
  stream.on('data', (chunk: string) => {
    buffer += chunk
    const lines = buffer.split(/\r?\n/)
    buffer = lines.pop() ?? ''
    for (const line of lines) {
      if (line.trim().length > 0) sink(line)
    }
  })
  stream.on('end', () => {
    if (buffer.trim().length > 0) sink(buffer)
  })
}

export class SensorSupervisor {
  private readonly options: SensorSupervisorOptions
  private readonly paths: SensorPaths
  private readonly spawnFn: typeof spawn
  private readonly log: SensorSupervisorLogger
  private readonly startTimeoutMs: number
  private readonly shutdownTimeoutMs: number
  private readonly rpcTimeoutMs: number

  private state: SensorState = 'stopped'
  private instanceId: string | undefined
  private enabled = false
  private child: ChildProcess | null = null
  private rpc: SensorRpcClient | null = null
  private lastReady: SensorReadyEvent | null = null
  private lastRemoteStatus: Record<string, unknown> | null = null
  private lastError: string | undefined
  private restartTimer: ReturnType<typeof setTimeout> | null = null
  private startPromise: Promise<void> | null = null
  private disposePromise: Promise<void> | null = null
  private restartAttempts = 0
  private childGeneration = 0
  private exitedGeneration = 0
  private stopping = false
  private disposed = false

  constructor(options: SensorSupervisorOptions) {
    this.options = options
    this.paths = options.paths
    this.spawnFn = options.spawnFn ?? spawn
    this.log = options.logger ?? {
      info: (): void => undefined,
      warn: (): void => undefined,
      error: (): void => undefined,
    }
    this.startTimeoutMs = options.startTimeoutMs ?? SENSOR_START_TIMEOUT_MS
    this.shutdownTimeoutMs = options.shutdownTimeoutMs ?? SENSOR_SHUTDOWN_TIMEOUT_MS
    this.rpcTimeoutMs = options.rpcTimeoutMs ?? 8000
  }

  async getAuthToken(): Promise<SensorAuthToken | null> {
    if (!isRunningState(this.state)) return null
    const rpc = this.rpc
    if (rpc === null) return null

    try {
      const body = await rpc.request<unknown>('auth.token', {}, AUTH_TOKEN_TIMEOUT_MS)
      if (!isRecord(body)) return null
      const token = body['token']
      if (typeof token !== 'string' || token.length === 0) return null
      const rawExpiresIn = body['expires_in']
      const expiresIn =
        typeof rawExpiresIn === 'number' && Number.isFinite(rawExpiresIn)
          ? rawExpiresIn
          : null
      return { token, expiresIn }
    } catch (error) {
      // 只记录错误原因，Token 永不进入日志
      this.log.warn('读取采集端后端 Token 失败', { error: errorMessage(error) })
      return null
    }
  }

  async testLogin(): Promise<SensorLoginTestResult> {
    if (!isRunningState(this.state)) {
      return {
        success: false,
        loggedIn: false,
        message:
          this.state === 'runtime-missing'
            ? (this.lastError ?? '缺少内置 PC 采集端运行时')
            : 'PC 采集端未运行，无法测试登录',
        status: await this.getStatus(),
      }
    }

    const rpc = this.rpc
    if (rpc === null) {
      return await this.testLoginFailure('PC 采集端未运行，无法测试登录')
    }

    try {
      const body = await rpc.request<unknown>('sensor.test_login', {}, TEST_LOGIN_TIMEOUT_MS)
      if (!isRecord(body)) {
        return await this.testLoginFailure('测试登录返回异常')
      }

      const success = body['success'] === true
      const loggedIn = body['logged_in'] === true
      const rawMessage = typeof body['message'] === 'string' ? body['message'] : ''
      const message =
        rawMessage.length > 0
          ? rawMessage
          : success
            ? '登录成功'
            : '测试登录失败'
      const rawAuthError = typeof body['auth_error'] === 'string' ? body['auth_error'] : ''
      const status = await this.getStatus()
      if (rawAuthError.length === 0) {
        return { success, loggedIn, message, status }
      }
      return {
        success,
        loggedIn,
        message,
        authError: rawAuthError,
        status,
      }
    } catch (error) {
      this.log.warn('测试采集端登录失败', { error: errorMessage(error) })
      return await this.testLoginFailure(`测试登录失败：${errorMessage(error)}`)
    }
  }

  private async testLoginFailure(message: string): Promise<SensorLoginTestResult> {
    return {
      success: false,
      loggedIn: false,
      message,
      status: await this.getStatus(),
    }
  }

  start(): Promise<void> {
    this.disposed = false
    return this.runStart(true)
  }

  private runStart(resetAttempts: boolean): Promise<void> {
    if (this.startPromise !== null) return this.startPromise
    if (this.child !== null) return Promise.resolve()
    if (isRunningState(this.state)) return Promise.resolve()
    if (resetAttempts) this.restartAttempts = 0

    this.startPromise = this.beginStart().finally(() => {
      this.startPromise = null
    })
    return this.startPromise
  }

  private async beginStart(): Promise<void> {
    this.stopping = false
    this.lastError = undefined
    this.lastReady = null
    this.lastRemoteStatus = null

    try {
      await this.startFlow()
    } catch (error) {
      this.lastError = `采集端启动失败：${errorMessage(error)}`
      this.state = 'crashed'
      this.log.error('采集端启动失败', { error: errorMessage(error) })
      this.emitStatus()
      this.scheduleRestart()
    }
  }

  private async startFlow(): Promise<void> {
    if (!isRuntimePresent(this.paths)) {
      this.state = 'runtime-missing'
      this.lastError = this.runtimeMissingMessage()
      this.log.error('缺少 PC 采集端运行时', {
        pythonExe: this.paths.pythonExe,
        appScript: this.paths.appScript,
        candidateRoots: this.paths.candidateRoots.join('；'),
      })
      this.emitStatus()
      return
    }

    mkdirSync(this.paths.dataDir, { recursive: true })

    const agent = ensureAgentConfig(this.paths.agentConfigPath)
    this.instanceId = agent.instance_id.length > 0 ? agent.instance_id : undefined
    this.enabled = this.readEnabledSafely()

    const child = this.startChild()
    if (child === null) return
    const rpc = this.rpc
    if (rpc === null) return

    const ready = await this.waitForReady(rpc)
    if (this.child !== child || this.state !== 'starting' || this.stopping || this.disposed) {
      return
    }

    if (!ready) {
      this.lastError = `采集端在 ${String(this.startTimeoutMs / 1000)} 秒内未就绪`
      this.state = 'crashed'
      this.log.error('PC 采集端启动超时')
      this.emitStatus()
      // 先让本次进程的退出事件失效，避免覆盖「未就绪」错误
      this.childGeneration += 1
      this.killChild()
      this.rpc?.dispose()
      this.rpc = null
      this.scheduleRestart()
      return
    }

    this.state = 'running'
    this.lastError = undefined
    this.restartAttempts = 0
    this.enabled = this.readEnabledSafely()
    this.log.info('PC 采集端已就绪', {
      pid: this.lastReady?.pid ?? 0,
      version: this.lastReady?.version ?? '',
    })
    this.emitStatus()
    await this.refreshStatus()
  }

  private runtimeMissingMessage(): string {
    const roots = this.paths.candidateRoots.join('；')
    return `缺少内置 PC 采集端运行时：${this.paths.pythonExe} 或 ${this.paths.appScript} 不存在。便携版自解压到 %TEMP% 时可能被杀毒软件拦截或解压不完整；建议改用安装版，或将 zip 解压到本地目录并把应用目录加入杀毒白名单。已检查：${roots}`
  }

  private startChild(): ChildProcess | null {
    let child: ChildProcess
    try {
      child = this.spawnFn(
        this.paths.pythonExe,
        buildSensorArgs({
          appScript: this.paths.appScript,
          dataDir: this.paths.dataDir,
          parentPid: this.options.parentPid,
        }),
        buildSensorSpawnOptions(this.paths.appDir),
      )
    } catch (error) {
      this.lastError = `采集端启动失败：${errorMessage(error)}`
      this.state = 'crashed'
      this.log.error('采集端启动失败', { error: errorMessage(error) })
      this.emitStatus()
      this.scheduleRestart()
      return null
    }

    const stdout = child.stdout
    const stdin = child.stdin
    if (stdout === null || stdin === null) {
      this.lastError = '采集端 stdio 不可用，无法建立 JSON-RPC 通道'
      this.state = 'crashed'
      this.log.error(this.lastError)
      this.emitStatus()
      try {
        child.kill()
      } catch (error) {
        this.log.warn('结束 PC 采集端进程失败', { error: errorMessage(error) })
      }
      this.scheduleRestart()
      return null
    }

    this.child = child
    this.childGeneration += 1
    const generation = this.childGeneration
    this.state = 'starting'
    this.lastError = undefined

    attachLineLogger(child.stderr, (line) => this.log.warn(`[pc-sensor] ${line}`))

    const rpc = new SensorRpcClient({
      input: stdout,
      output: stdin,
      logger: this.log,
      defaultTimeoutMs: this.rpcTimeoutMs,
    })
    this.rpc = rpc

    const offExit = rpc.on('exit', (event) => {
      offExit()
      this.handleChildGone(event.reason, generation)
    })
    rpc.on('status', (data) => this.handleStatusEvent(data, generation))
    rpc.on('preview.frame', (data) => this.handlePreviewEvent(data, generation))

    child.once('error', (error) => {
      this.handleChildGone(`采集端进程错误：${error.message}`, generation)
    })
    child.once('exit', (code, signal) => {
      rpc.markClosed(
        `采集端进程退出（code=${code === null ? 'null' : String(code)}，signal=${signal ?? 'null'}）`,
      )
      this.handleChildGone(
        `采集端进程退出（code=${code === null ? 'null' : String(code)}，signal=${signal ?? 'null'}）`,
        generation,
      )
    })

    this.emitStatus()
    return child
  }

  private waitForReady(rpc: SensorRpcClient): Promise<boolean> {
    return new Promise<boolean>((resolve) => {
      let settled = false
      let timer: ReturnType<typeof setTimeout> | null = null
      const finish = (value: boolean): void => {
        if (settled) return
        settled = true
        if (timer !== null) clearTimeout(timer)
        offReady()
        offExit()
        resolve(value)
      }
      timer = setTimeout(() => finish(false), this.startTimeoutMs)
      timer.unref?.()
      const offReady = rpc.on('ready', (data) => {
        this.lastReady = data
        finish(true)
      })
      const offExit = rpc.on('exit', () => finish(false))
    })
  }

  private handleChildGone(reason: string, generation: number): void {
    if (generation !== this.childGeneration) return
    if (this.exitedGeneration === generation) return
    this.exitedGeneration = generation
    this.child = null
    if (this.rpc !== null) {
      this.rpc.dispose()
      this.rpc = null
    }

    if (this.stopping || this.disposed) return
    this.lastError = reason
    this.state = 'crashed'
    this.lastRemoteStatus = null
    this.lastReady = null
    this.log.error('PC 采集端异常', { error: reason })
    this.emitStatus()
    this.scheduleRestart()
  }

  private handleStatusEvent(data: Record<string, unknown>, generation: number): void {
    if (generation !== this.childGeneration) return
    if (!isRunningState(this.state)) return
    this.lastRemoteStatus = data
    if (typeof data['enabled'] === 'boolean') this.enabled = data['enabled']
    this.lastError = undefined
    this.emitStatus()
  }

  /** 引擎推送的 `preview.frame`：映射成共享摘要后转给桌面端广播回调。 */
  private handlePreviewEvent(data: Record<string, unknown>, generation: number): void {
    if (generation !== this.childGeneration) return
    if (!isRunningState(this.state)) return
    if (this.stopping || this.disposed) return
    const callback = this.options.onPreviewFrame
    if (callback === undefined) return
    try {
      callback(mapPreviewEventPayload(data))
    } catch (error) {
      this.log.warn('预览帧事件广播失败', { error: errorMessage(error) })
    }
  }

  private async refreshStatus(): Promise<void> {
    if (!isRunningState(this.state)) return
    try {
      const status = await this.requestStatus()
      this.lastRemoteStatus = status
      if (typeof status['enabled'] === 'boolean') {
        this.enabled = status['enabled']
      } else {
        this.enabled = this.readEnabledSafely()
      }
      this.lastError = undefined
      this.emitStatus()
    } catch (error) {
      this.log.warn('刷新 PC 采集端状态失败', { error: errorMessage(error) })
      this.handleProbeFailure(errorMessage(error))
    }
  }

  private async requestStatus(): Promise<Record<string, unknown>> {
    if (this.rpc === null) throw new Error('采集引擎连接不可用')
    const result = await this.rpc.request<unknown>('status.get', {}, STATUS_REQUEST_TIMEOUT_MS)
    if (!isRecord(result)) throw new Error('status.get 返回格式不正确')
    return result
  }

  private handleProbeFailure(reason: string): void {
    if (this.stopping || this.disposed) return
    if (!isRunningState(this.state)) return

    this.state = 'crashed'
    this.lastError = `采集端已失联：${reason}`
    this.lastRemoteStatus = null
    this.lastReady = null
    this.childGeneration += 1
    this.killChild()
    if (this.rpc !== null) {
      this.rpc.dispose()
      this.rpc = null
    }
    this.log.error('PC 采集端失联', { error: reason })
    this.emitStatus()
    this.scheduleRestart()
  }

  private scheduleRestart(): void {
    if (this.restartTimer !== null || this.stopping || this.disposed) return
    const attempt = this.restartAttempts + 1
    if (!shouldRestart(attempt, this.stopping || this.disposed)) {
      this.lastError = `采集端连续退出 ${String(MAX_RESTART_ATTEMPTS)} 次，已停止自动重启`
      this.state = 'crashed'
      this.emitStatus()
      return
    }

    this.restartAttempts = attempt
    const delayMs = backoffDelayMs(attempt)
    this.log.warn('计划重启 PC 采集端', { attempt, delayMs })
    this.restartTimer = setTimeout(() => {
      this.restartTimer = null
      void this.runStart(false)
    }, delayMs)
    this.restartTimer.unref?.()
  }

  private killChild(): void {
    const child = this.child
    this.child = null
    if (child === null || child.killed) return
    try {
      child.kill()
    } catch (error) {
      if (!(error instanceof Error)) throw error
      this.log.warn('结束 PC 采集端进程失败', { error: error.message })
    }
  }

  private waitForExit(child: ChildProcess | null, timeoutMs: number): Promise<boolean> {
    if (child === null) return Promise.resolve(true)
    if (child.exitCode !== null) return Promise.resolve(true)

    return new Promise<boolean>((resolve) => {
      let settled = false
      let timer: ReturnType<typeof setTimeout> | null = null
      const finish = (value: boolean): void => {
        if (settled) return
        settled = true
        if (timer !== null) clearTimeout(timer)
        child.removeListener('exit', onExit)
        resolve(value)
      }
      const onExit = (): void => finish(true)
      timer = setTimeout(() => finish(false), timeoutMs)
      timer.unref?.()
      child.once('exit', onExit)
    })
  }

  private async ensureRunning(kind: 'config' | 'network'): Promise<void> {
    if (!isRunningState(this.state)) {
      await this.start()
    }
    if (isRunningState(this.state)) return
    if (this.state === 'runtime-missing') {
      throw new SensorRuntimeMissingError(this.lastError ?? '缺少内置 PC 采集端运行时')
    }
    throw new Error(
      this.lastError ??
        (kind === 'network' ? '采集端未运行，无法保存网络配置' : '采集端未运行，无法保存配置'),
    )
  }

  private async requestConfigSet(patch: Record<string, unknown>): Promise<void> {
    await this.ensureRunning('config')
    if (this.rpc === null) throw new Error('采集引擎连接不可用')
    await this.rpc.request<unknown>('config.set', { patch }, CONFIG_REQUEST_TIMEOUT_MS)
  }

  private async pushConfig(
    patch: Record<string, unknown>,
    failurePrefix: string,
  ): Promise<void> {
    try {
      await this.requestConfigSet(patch)
    } catch (error) {
      // 缺运行时是业务错误，保持 SensorRuntimeMissingError 语义，不能包成普通失败
      if (error instanceof SensorRuntimeMissingError) throw error
      if (!isTransportFailure(error)) {
        throw new Error(`${failurePrefix}：${errorMessage(error)}`)
      }
      // 通道超时/断开说明引擎可能卡死：重启一次再下发，语义与旧 HTTP 版一致
      this.log.warn('采集引擎配置下发失败，重启后重试', { error: errorMessage(error) })
      await this.restart()
      try {
        await this.requestConfigSet(patch)
      } catch (retryError) {
        throw new Error(`${failurePrefix}：${errorMessage(retryError)}`)
      }
    }
  }

  async applyConfig(
    patch: SensorConfigPatch,
    getServerUrl?: () => string,
  ): Promise<SensorConfigView> {
    const serverUrlProvider = getServerUrl ?? this.options.getServerUrl
    const fallbackServerUrl = serverUrlProvider?.() ?? ''
    const transport = this.options.getTransport?.()
    const serverUrl = normalizeOrigin(
      transport === undefined
        ? fallbackServerUrl
        : resolveTransportServerUrl(transport, fallbackServerUrl),
    )
    const tls = this.resolveSensorTls()
    const caFile =
      tls.sslCaFile !== undefined
        ? tls.sslCaFile
        : existsSync(this.paths.caBundlePath)
          ? this.paths.caBundlePath
          : ''
    const existing = this.tryReadCollection()
    const built = buildSensorCollectionConfig(existing, patch, {
      serverUrl,
      sslCaFile: caFile,
      ...(tls.sslVerify !== undefined ? { sslVerify: tls.sslVerify } : {}),
    })

    writeCollectionConfig(this.paths.collectionConfigPath, built.collectionConfig)
    this.enabled = built.collectionConfig.enabled === true

    await this.pushConfig(built.apiPatch, '保存采集端配置失败')

    const agent = this.tryReadAgent() ?? { ...DEFAULT_AGENT_CONFIG }
    const updated = this.tryReadCollection() ?? built.collectionConfig
    if (this.lastRemoteStatus !== null) {
      this.lastRemoteStatus = { ...this.lastRemoteStatus, enabled: this.enabled }
    }
    this.emitStatus()
    return buildSensorConfigView(agent, updated)
  }

  async applyNetworkConfig(transport: TransportConfig): Promise<SensorConfigView> {
    const fallbackServerUrl = normalizeOrigin(this.options.getServerUrl?.() ?? '')
    const tls = this.resolveSensorTls()
    const existing = this.tryReadCollection()
    const built = buildSensorNetworkConfig(existing, {
      transport,
      fallbackServerUrl,
      ...(tls.sslCaFile !== undefined ? { sslCaFile: tls.sslCaFile } : {}),
      ...(tls.sslVerify !== undefined ? { sslVerify: tls.sslVerify } : {}),
    })
    writeCollectionConfig(this.paths.collectionConfigPath, built)

    await this.ensureRunning('network')

    const patch: Record<string, unknown> = {
      endpoint_candidates: built.endpoint_candidates ?? [],
      server_url: built.server_url ?? '',
    }
    if (tls.sslCaFile !== undefined) patch['ssl_ca_file'] = built.ssl_ca_file ?? ''
    if (tls.sslVerify !== undefined) patch['ssl_verify'] = built.ssl_verify !== false
    await this.pushConfig(patch, '保存采集端网络配置失败')

    const agent = this.tryReadAgent() ?? { ...DEFAULT_AGENT_CONFIG }
    const updated = this.tryReadCollection() ?? built
    this.emitStatus()
    return buildSensorConfigView(agent, updated)
  }

  private resolveSensorTls(): { sslCaFile?: string; sslVerify?: boolean } {
    const policy = this.options.getTlsPolicy?.()
    if (policy === undefined) return {}
    if (policy.mode === 'insecure') return { sslCaFile: '', sslVerify: false }

    if (policy.mode === 'pinned' && policy.caPemPath !== undefined) {
      if (existsSync(policy.caPemPath)) {
        return { sslCaFile: policy.caPemPath, sslVerify: true }
      }
    }
    if (policy.mode === 'pinned' && existsSync(this.paths.caBundlePath)) {
      return { sslCaFile: this.paths.caBundlePath, sslVerify: true }
    }
    return { sslCaFile: '', sslVerify: true }
  }

  async getConfigView(): Promise<SensorConfigView> {
    const agent = this.tryReadAgent() ?? { ...DEFAULT_AGENT_CONFIG }

    if (isRunningState(this.state) && this.rpc !== null) {
      try {
        const raw = await this.rpc.request<unknown>('config.get', {}, STATUS_REQUEST_TIMEOUT_MS)
        if (isRecord(raw)) {
          return buildSensorConfigView(agent, this.mergeCollection(raw))
        }
      } catch (error) {
        this.log.warn('读取采集端远端配置失败', { error: errorMessage(error) })
      }
    }

    const localCollection = this.tryReadCollection()
    if (localCollection !== undefined) {
      return buildSensorConfigView(agent, localCollection)
    }

    return buildSensorConfigView(agent, { ...DEFAULT_COLLECTION_CONFIG })
  }

  private mergeCollection(raw: Record<string, unknown>): SensorCollectionConfig {
    const collection: SensorCollectionConfig = { ...DEFAULT_COLLECTION_CONFIG }
    for (const [key, value] of Object.entries(raw)) {
      collection[key] = value
    }
    return collection
  }

  async getStatus(): Promise<SensorStatus> {
    const enabled = this.readEnabledSafely()
    this.enabled = enabled

    if (!isRunningState(this.state)) {
      return buildSensorStatus(this.localStatus(enabled), this.lastRemoteStatus)
    }

    try {
      const status = await this.requestStatus()
      this.lastRemoteStatus = status
      this.enabled =
        typeof status['enabled'] === 'boolean' ? status['enabled'] : this.readEnabledSafely()
      this.lastError = undefined
      return buildSensorStatus(this.localStatus(this.enabled), status)
    } catch (error) {
      this.log.warn('读取 PC 采集端状态失败', { error: errorMessage(error) })
      this.handleProbeFailure(errorMessage(error))
      return buildSensorStatus(this.localStatus(this.readEnabledSafely()), null)
    }
  }

  private localStatus(enabled: boolean): SensorStatusLocalState {
    const pid = this.lastReady?.pid ?? this.child?.pid
    return {
      state: this.state,
      enabled,
      logPath: this.paths.logPath,
      instanceId: this.instanceId,
      ...(pid !== undefined && pid > 0 ? { pid } : {}),
      lastError: this.lastError,
    }
  }

  private emitStatus(): void {
    const callback = this.options.onStatus
    if (callback === undefined) return
    const useRemote = isRunningState(this.state)
    const status = buildSensorStatus(
      this.localStatus(this.enabled),
      useRemote ? this.lastRemoteStatus : null,
    )
    try {
      callback(status)
    } catch (error) {
      this.log.warn('状态广播失败', { error: errorMessage(error) })
    }
  }

  async getPreviewStatus(): Promise<PreviewStatus> {
    return mapPreviewStatus(await this.requestPreview('preview.status'))
  }

  async savePreviewConfig(patch: PreviewConfigPatch): Promise<PreviewStatus> {
    const body = await this.requestPreview('preview.config.set', {
      patch: toPreviewConfigPatch(patch),
    })
    if (!isRecord(body) || !isRecord(body['status'])) {
      throw new Error('保存预览配置返回格式不正确')
    }
    return mapPreviewStatus(body['status'])
  }

  async getPreviewFrames(limit = DEFAULT_PREVIEW_FRAMES_LIMIT): Promise<PreviewFrames> {
    return mapPreviewFrames(await this.requestPreview('preview.frames', { limit }))
  }

  /** 采集历史（只有摘要，轻量；用于列表与兜底轮询）。 */
  async requestPreviewHistory(
    limit = DEFAULT_PREVIEW_HISTORY_LIMIT,
  ): Promise<PreviewHistory> {
    return mapPreviewHistory(await this.requestPreview('preview.history', { limit }))
  }

  /** 单帧完整记录（含缩略图/正文/OCR/元素表）。 */
  async requestPreviewFrame(id: string): Promise<PreviewFrameDetail> {
    return mapPreviewFrameDetail(
      await this.requestPreview('preview.frame', { id }, PREVIEW_FRAME_TIMEOUT_MS),
    )
  }

  /** 立即采集一帧（trigger 固定 manual）；ok=false 是业务原因，不当异常抛。 */
  async requestPreviewCapture(): Promise<PreviewCaptureResult> {
    return mapPreviewCaptureResult(
      await this.requestPreview('preview.capture', {}, PREVIEW_CAPTURE_TIMEOUT_MS),
    )
  }

  /** 枚举可读取的顶层窗口（供“选择窗口…”。非 Windows 返回 available=false）。 */
  async requestPreviewWindows(
    limit = DEFAULT_PREVIEW_WINDOWS_LIMIT,
  ): Promise<PreviewWindows> {
    return mapPreviewWindows(
      await this.requestPreview('preview.windows', { limit }, PREVIEW_WINDOWS_TIMEOUT_MS),
    )
  }

  async getPreviewFrameImage(id: string): Promise<PreviewFrameImage> {
    return mapPreviewFrameImage(
      await this.requestPreview('preview.frame_image', { id }, PREVIEW_IMAGE_TIMEOUT_MS),
    )
  }

  async getPreviewApps(limit = DEFAULT_PREVIEW_APPS_LIMIT): Promise<PreviewApps> {
    return mapPreviewApps(await this.requestPreview('preview.apps', { limit }))
  }

  async getPreviewClipboard(limit = DEFAULT_PREVIEW_CLIPBOARD_LIMIT): Promise<PreviewClipboard> {
    return mapPreviewClipboard(await this.requestPreview('preview.clipboard', { limit }))
  }

  async getPreviewActivity(
    minutes = DEFAULT_PREVIEW_ACTIVITY_MINUTES,
  ): Promise<PreviewActivity> {
    return mapPreviewActivity(await this.requestPreview('preview.activity', { minutes }))
  }

  /**
   * 读一次目标窗口的可访问性树（人工诊断，不改动引擎存储）。
   * hwnd 为 0 / 缺省时读当前前台窗口；maxElements 可选限制元素数。
   */
  async testPreviewUia(options: PreviewUiaTestOptions = {}): Promise<PreviewUiaSnapshot> {
    const params: Record<string, unknown> = {}
    if (options.hwnd !== undefined) params['hwnd'] = options.hwnd
    if (options.maxElements !== undefined) params['max_elements'] = options.maxElements
    const body = await this.requestPreview('preview.uia.test', params, PREVIEW_UIA_TIMEOUT_MS)
    return mapPreviewUia(body)
  }

  private async requestPreview(
    method: string,
    params?: unknown,
    timeoutMs = PREVIEW_REQUEST_TIMEOUT_MS,
  ): Promise<unknown> {
    if (!isRunningState(this.state)) {
      throw new Error(
        this.state === 'runtime-missing'
          ? (this.lastError ?? '缺少内置 PC 采集端运行时')
          : 'PC 采集端未运行，无法读取预览数据',
      )
    }
    if (this.rpc === null) throw new Error('采集引擎连接不可用')
    return this.rpc.request<unknown>(method, params ?? {}, timeoutMs)
  }

  async stop(): Promise<void> {
    const wasRunning = isRunningState(this.state)
    this.stopping = true
    this.childGeneration += 1
    this.clearTimers()
    const child = this.child
    const rpc = this.rpc
    if (this.state !== 'stopped') {
      this.state = 'stopping'
      this.emitStatus()
    }

    let exited = true
    if (wasRunning && rpc !== null && !rpc.isClosed()) {
      try {
        await rpc.request('shutdown', {}, this.shutdownTimeoutMs)
      } catch (error) {
        this.log.warn('请求关闭 PC 采集端失败', { error: errorMessage(error) })
      }
      exited = await this.waitForExit(child, this.shutdownTimeoutMs)
    } else if (child !== null) {
      // 尚未就绪或通道已断：不等待引擎响应，直接进入强制结束分支
      exited = await this.waitForExit(child, 0)
    }

    if (!exited) this.killChild()
    this.rpc?.dispose()
    this.rpc = null
    this.child = null
    this.lastReady = null
    this.lastRemoteStatus = null
    this.lastError = undefined
    this.state = 'stopped'
    this.stopping = false
    this.log.info('PC 采集端已停止')
    this.emitStatus()
  }

  resetLocalState(): void {
    this.clearTimers()
    this.childGeneration += 1
    if (this.child !== null) this.killChild()
    this.rpc?.dispose()
    this.rpc = null
    this.instanceId = undefined
    this.enabled = false
    this.lastReady = null
    this.lastRemoteStatus = null
    this.lastError = undefined
    this.restartAttempts = 0
    this.stopping = false
    this.state = 'stopped'
    this.log.info('PC 采集端本地状态已重置')
    this.emitStatus()
  }

  async restart(): Promise<void> {
    await this.stop()
    await this.start()
  }

  dispose(): Promise<void> {
    if (this.disposePromise !== null) return this.disposePromise
    this.disposed = true
    this.clearTimers()
    this.disposePromise = this.stop().finally(() => {
      this.rpc?.dispose()
      this.rpc = null
    })
    return this.disposePromise
  }

  private clearTimers(): void {
    if (this.restartTimer !== null) {
      clearTimeout(this.restartTimer)
      this.restartTimer = null
    }
  }

  private tryReadAgent(): SensorAgentConfig | undefined {
    try {
      return readAgentConfig(this.paths.agentConfigPath)
    } catch (error) {
      if (isMissingOrCorrupt(error)) return undefined
      throw error
    }
  }

  private tryReadCollection(): SensorCollectionConfig | undefined {
    try {
      return readCollectionConfig(this.paths.collectionConfigPath)
    } catch (error) {
      if (isMissingOrCorrupt(error)) return undefined
      throw error
    }
  }

  private readEnabledSafely(): boolean {
    try {
      return readCollectionConfig(this.paths.collectionConfigPath).enabled === true
    } catch (error) {
      if (!isMissingOrCorrupt(error)) {
        if (error instanceof Error) {
          this.log.warn('读取 PC 采集端配置失败', { error: error.message })
        } else {
          throw error
        }
      }
      return this.enabled
    }
  }
}
