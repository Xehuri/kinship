import type { Readable, Writable } from 'node:stream'

// 采集引擎 JSON-RPC 客户端：stdin/stdout 按行收发，每行一条 JSON。
// 契约见 docs（kinship-stdio-contract.md §1/§2）：请求带 id，响应回同 id，事件无 id。

export const SENSOR_RPC_DEFAULT_TIMEOUT_MS = 8000
// 单行上限 16 MiB（预览帧图 base64 也走同一通道）
const DEFAULT_MAX_LINE_CHARS = 16 * 1024 * 1024
const LOG_LINE_PREVIEW_CHARS = 200

export type SensorRpcLogFields = Readonly<Record<string, string | number | boolean>>

export interface SensorRpcLogger {
  info(message: string, fields?: SensorRpcLogFields): void
  warn(message: string, fields?: SensorRpcLogFields): void
  debug?(message: string, fields?: SensorRpcLogFields): void
}

export interface SensorReadyEvent {
  readonly version: string
  readonly pid: number
  readonly platform: string
}

export interface SensorExitEvent {
  readonly reason: string
}

export interface SensorRpcOptions {
  readonly input: Readable
  readonly output: Writable
  readonly logger?: SensorRpcLogger
  readonly defaultTimeoutMs?: number
  readonly maxLineChars?: number
}

export class SensorRpcError extends Error {
  readonly code: string

  constructor(code: string, message: string) {
    super(message)
    this.name = 'SensorRpcError'
    this.code = code
  }
}

type SensorRpcEventName = 'ready' | 'status' | 'exit' | 'preview.frame'
type SensorRpcEventListener = (data: unknown) => void

export interface SensorRpcEventPayloadMap {
  ready: SensorReadyEvent
  status: Record<string, unknown>
  exit: SensorExitEvent
  /** 引擎每次成功存入一帧后推送的摘要（snake_case 原始字段，由 supervisor 映射）。 */
  'preview.frame': Record<string, unknown>
}

interface PendingRequest {
  readonly method: string
  readonly resolve: (value: unknown) => void
  readonly reject: (error: Error) => void
  readonly timer: ReturnType<typeof setTimeout>
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function readString(value: unknown): string {
  return typeof value === 'string' ? value : ''
}

function readNumber(value: unknown): number {
  return typeof value === 'number' && Number.isFinite(value) ? value : 0
}

function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : '未知错误'
}

function truncate(text: string): string {
  return text.length <= LOG_LINE_PREVIEW_CHARS ? text : `${text.slice(0, LOG_LINE_PREVIEW_CHARS)}…`
}

export class SensorRpcClient {
  private readonly input: Readable
  private readonly output: Writable
  private readonly log: SensorRpcLogger
  private readonly defaultTimeoutMs: number
  private readonly maxLineChars: number
  private readonly pending = new Map<number, PendingRequest>()
  private readonly listeners = new Map<SensorRpcEventName, Set<SensorRpcEventListener>>()

  private buffer = ''
  private nextId = 1
  private closed = false
  private closeReason = ''
  private oversizedLineWarned = false

  constructor(options: SensorRpcOptions) {
    this.input = options.input
    this.output = options.output
    this.defaultTimeoutMs = options.defaultTimeoutMs ?? SENSOR_RPC_DEFAULT_TIMEOUT_MS
    this.maxLineChars = options.maxLineChars ?? DEFAULT_MAX_LINE_CHARS
    this.log = options.logger ?? {
      info: (): void => undefined,
      warn: (): void => undefined,
    }

    this.input.setEncoding('utf8')
    this.input.on('data', this.handleChunk)
    this.input.on('end', () => {
      this.markClosed('采集引擎 stdout 已结束')
    })
    this.input.on('close', () => {
      this.markClosed('采集引擎 stdout 已关闭')
    })
    this.input.on('error', (error: Error) => {
      this.markClosed(`采集引擎 stdout 出错：${error.message}`)
    })
    // stdin 的 EPIPE 必须有人接住，否则会变成未捕获的流错误
    this.output.on('error', (error: Error) => {
      this.markClosed(`采集引擎 stdin 出错：${error.message}`)
    })
  }

  isClosed(): boolean {
    return this.closed
  }

  request<T>(method: string, params?: unknown, timeoutMs?: number): Promise<T> {
    if (this.closed) {
      return Promise.reject(
        new SensorRpcError('closed', `采集引擎连接已关闭：${this.closeReason}`),
      )
    }

    const id = this.nextId
    this.nextId += 1
    const effectiveTimeout = timeoutMs ?? this.defaultTimeoutMs

    return new Promise<T>((resolve, reject) => {
      const timer = setTimeout(() => {
        this.pending.delete(id)
        reject(new SensorRpcError('timeout', `采集引擎请求超时：${method}`))
      }, effectiveTimeout)
      timer.unref?.()

      this.pending.set(id, {
        method,
        resolve: (value: unknown) => {
          resolve(value as T)
        },
        reject,
        timer,
      })

      const message =
        params === undefined
          ? { id, method }
          : { id, method, params }
      try {
        this.output.write(`${JSON.stringify(message)}\n`)
      } catch (error) {
        this.settleRequest(id)
        reject(new SensorRpcError('internal', `写入采集引擎失败：${errorMessage(error)}`))
      }
    })
  }

  on<T extends SensorRpcEventName>(
    event: T,
    handler: (data: SensorRpcEventPayloadMap[T]) => void,
  ): () => void {
    let set = this.listeners.get(event)
    if (set === undefined) {
      set = new Set<SensorRpcEventListener>()
      this.listeners.set(event, set)
    }
    const listener = handler as SensorRpcEventListener
    set.add(listener)
    return () => {
      set?.delete(listener)
    }
  }

  /** 子进程退出 / 流断开时调用：拒绝全部未完成请求并广播 exit 事件。 */
  markClosed(reason: string): void {
    if (this.closed) return
    this.closed = true
    this.closeReason = reason

    for (const [id, pending] of this.pending) {
      clearTimeout(pending.timer)
      pending.reject(
        new SensorRpcError('closed', `采集引擎连接已关闭：${reason}（${pending.method}）`),
      )
      this.pending.delete(id)
    }

    this.emit('exit', { reason })
    this.listeners.delete('exit')
  }

  dispose(): void {
    this.markClosed('客户端已释放')
    this.listeners.clear()
    this.buffer = ''
  }

  private settleRequest(id: number): PendingRequest | undefined {
    const pending = this.pending.get(id)
    if (pending === undefined) return undefined
    this.pending.delete(id)
    clearTimeout(pending.timer)
    return pending
  }

  private readonly handleChunk = (chunk: string): void => {
    this.buffer += chunk

    let newlineIndex = this.buffer.indexOf('\n')
    while (newlineIndex >= 0) {
      const line = this.buffer.slice(0, newlineIndex)
      this.buffer = this.buffer.slice(newlineIndex + 1)
      this.handleLine(line)
      newlineIndex = this.buffer.indexOf('\n')
    }

    // 超长行（超过契约上限）直接丢弃，避免内存无限增长
    if (this.buffer.length > this.maxLineChars) {
      if (!this.oversizedLineWarned) {
        this.oversizedLineWarned = true
        this.log.warn('采集引擎单行输出超过上限，已丢弃', {
          maxLineChars: this.maxLineChars,
        })
      }
      this.buffer = ''
    }
  }

  private handleLine(raw: string): void {
    const line = raw.trim()
    if (line.length === 0) return

    let parsed: unknown
    try {
      parsed = JSON.parse(line)
    } catch (error) {
      if (!(error instanceof SyntaxError)) throw error
      // 引擎正常日志走文件/stderr；stdout 的杂行忽略即可，不能当致命错误
      this.log.warn('忽略采集引擎的非 JSON 输出', { line: truncate(line) })
      return
    }

    if (!isRecord(parsed)) {
      this.log.warn('忽略采集引擎的非对象消息', { line: truncate(line) })
      return
    }

    const id = parsed['id']
    if (typeof id === 'number') {
      this.handleResponse(id, parsed)
      return
    }

    const event = parsed['event']
    if (typeof event === 'string') {
      this.dispatch(event, parsed['data'])
      return
    }

    this.log.warn('忽略没有 id 或 event 的采集引擎消息', { line: truncate(line) })
  }

  private handleResponse(id: number, message: Record<string, unknown>): void {
    const pending = this.settleRequest(id)
    if (pending === undefined) {
      this.log.debug?.('忽略未知请求 id 的采集引擎响应', { id })
      return
    }

    if (message['ok'] === true) {
      pending.resolve(message['result'])
      return
    }

    const rawError = message['error']
    const code =
      isRecord(rawError) && typeof rawError['code'] === 'string'
        ? rawError['code']
        : 'internal'
    const text =
      isRecord(rawError) && typeof rawError['message'] === 'string'
        ? rawError['message']
        : `采集引擎调用失败：${pending.method}`
    pending.reject(new SensorRpcError(code, text))
  }

  private dispatch(event: string, data: unknown): void {
    if (
      event !== 'ready' &&
      event !== 'status' &&
      event !== 'exit' &&
      event !== 'preview.frame'
    ) {
      this.log.debug?.('忽略未知的采集引擎事件', { event })
      return
    }

    let payload: unknown = data
    if (event === 'ready') {
      const record = isRecord(data) ? data : {}
      payload = {
        version: readString(record['version']),
        pid: readNumber(record['pid']),
        platform: readString(record['platform']),
      } satisfies SensorReadyEvent
    } else if (event === 'exit') {
      const record = isRecord(data) ? data : {}
      payload = { reason: readString(record['reason']) } satisfies SensorExitEvent
    } else if (!isRecord(data)) {
      this.log.warn('忽略格式不正确的采集引擎事件数据', { event })
      return
    }

    this.emit(event, payload)
  }

  private emit(event: SensorRpcEventName, data: unknown): void {
    const set = this.listeners.get(event)
    if (set === undefined) return
    for (const listener of [...set]) {
      try {
        listener(data)
      } catch (error) {
        this.log.warn('采集引擎事件监听器抛错', { event, error: errorMessage(error) })
      }
    }
  }
}
