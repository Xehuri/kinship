// @vitest-environment node
import { PassThrough } from 'node:stream'
import { describe, expect, it } from 'vitest'
import {
  SENSOR_RPC_DEFAULT_TIMEOUT_MS,
  SensorRpcClient,
  SensorRpcError,
} from '../../src/main/lib/sensor-rpc'
import type { SensorReadyEvent } from '../../src/main/lib/sensor-rpc'

interface Harness {
  readonly client: SensorRpcClient
  readonly input: PassThrough
  readonly writtenLines: string[]
  readonly logged: string[]
  push(line: string): void
  inputEnd(): void
  flush(): Promise<void>
}

function flush(): Promise<void> {
  return new Promise<void>((resolve) => {
    setTimeout(resolve, 0)
  })
}

function createHarness(): Harness {
  const input = new PassThrough()
  const output = new PassThrough()
  const writtenLines: string[] = []
  const logged: string[] = []
  let buffer = ''

  output.setEncoding('utf8')
  output.on('data', (chunk: string) => {
    buffer += chunk
    const lines = buffer.split('\n')
    buffer = lines.pop() ?? ''
    for (const line of lines) {
      if (line.trim().length > 0) writtenLines.push(line)
    }
  })

  const client = new SensorRpcClient({
    input,
    output,
    logger: {
      info: (message) => logged.push(`info:${message}`),
      warn: (message) => logged.push(`warn:${message}`),
      debug: (message) => logged.push(`debug:${message}`),
    },
  })

  return {
    client,
    input,
    writtenLines,
    logged,
    push(line: string): void {
      input.write(`${line}\n`)
    },
    inputEnd(): void {
      input.end()
    },
    flush,
  }
}

function parseLine(line: string | undefined): Record<string, unknown> {
  if (line === undefined) throw new Error('缺少写出的请求行')
  const parsed: unknown = JSON.parse(line)
  if (typeof parsed !== 'object' || parsed === null || Array.isArray(parsed)) {
    throw new Error('请求行不是对象')
  }
  return parsed as Record<string, unknown>
}

describe('SensorRpcClient.request', () => {
  it('writes one JSON line per request and resolves the response by id', async () => {
    const harness = createHarness()

    const first = harness.client.request<{ version: string }>('ping', { extra: 1 })
    const second = harness.client.request<unknown>('status.get')
    await harness.flush()

    expect(parseLine(harness.writtenLines[0])).toEqual({
      id: 1,
      method: 'ping',
      params: { extra: 1 },
    })
    expect(parseLine(harness.writtenLines[1])).toEqual({ id: 2, method: 'status.get' })

    harness.push(JSON.stringify({ id: 2, ok: true, result: { running: true } }))
    harness.push(JSON.stringify({ id: 1, ok: true, result: { version: '2.1.0' } }))

    await expect(first).resolves.toEqual({ version: '2.1.0' })
    await expect(second).resolves.toEqual({ running: true })
  })

  it('matches responses split across chunks', async () => {
    const harness = createHarness()
    const pending = harness.client.request<{ ok: boolean }>('ping')
    await harness.flush()

    const line = JSON.stringify({ id: 1, ok: true, result: { ok: true } })
    harness.input.write(line.slice(0, 8))
    harness.input.write(line.slice(8))
    harness.input.write('\n')

    await expect(pending).resolves.toEqual({ ok: true })
  })

  it('rejects with the engine error code and message', async () => {
    const harness = createHarness()
    const pending = harness.client.request<unknown>('preview.frame_image', { id: 'missing' })
    await harness.flush()

    harness.push(
      JSON.stringify({
        id: 1,
        ok: false,
        error: { code: 'invalid_params', message: '帧不存在' },
      }),
    )

    const error = await pending.catch((caught: unknown) => caught)
    expect(error).toBeInstanceOf(SensorRpcError)
    if (!(error instanceof SensorRpcError)) throw new Error('expected SensorRpcError')
    expect(error.code).toBe('invalid_params')
    expect(error.message).toBe('帧不存在')
  })

  it('rejects after the per-request timeout', async () => {
    const harness = createHarness()
    const error = await harness.client
      .request<unknown>('status.get', {}, 20)
      .catch((caught: unknown) => caught)

    expect(error).toBeInstanceOf(SensorRpcError)
    if (!(error instanceof SensorRpcError)) throw new Error('expected SensorRpcError')
    expect(error.code).toBe('timeout')
    expect(error.message).toContain('status.get')
  })

  it('exposes the default timeout of 8000ms', () => {
    expect(SENSOR_RPC_DEFAULT_TIMEOUT_MS).toBe(8000)
  })

  it('ignores non-JSON lines and keeps serving requests', async () => {
    const harness = createHarness()
    const pending = harness.client.request<unknown>('ping')
    await harness.flush()

    harness.push('engine boot banner')
    harness.push('[1,2,3]')
    harness.push(JSON.stringify({ hello: 'world' }))
    harness.push(JSON.stringify({ id: 1, ok: true, result: { ok: true } }))

    await expect(pending).resolves.toEqual({ ok: true })
    expect(harness.logged.some((line) => line.startsWith('warn:忽略采集引擎的非 JSON 输出'))).toBe(
      true,
    )
  })
})

describe('SensorRpcClient events', () => {
  it('dispatches ready and status events and unsubscribes', async () => {
    const harness = createHarness()
    const ready: SensorReadyEvent[] = []
    const statuses: Record<string, unknown>[] = []
    const offReady = harness.client.on('ready', (data) => ready.push(data))
    harness.client.on('status', (data) => statuses.push(data))

    harness.push(
      JSON.stringify({
        event: 'ready',
        data: { version: '2.1.0', pid: 1234, platform: 'win32' },
      }),
    )
    harness.push(JSON.stringify({ event: 'status', data: { running: true, logged_in: true } }))
    await harness.flush()

    expect(ready).toEqual([{ version: '2.1.0', pid: 1234, platform: 'win32' }])
    expect(statuses).toEqual([{ running: true, logged_in: true }])

    offReady()
    harness.push(JSON.stringify({ event: 'ready', data: { version: '2.2.0', pid: 1 } }))
    await harness.flush()
    expect(ready).toHaveLength(1)
  })

  it('dispatches preview.frame events with the raw summary record', async () => {
    const harness = createHarness()
    const payloads: Record<string, unknown>[] = []
    const off = harness.client.on('preview.frame', (data) => payloads.push(data))

    harness.push(
      JSON.stringify({ event: 'preview.frame', data: { id: 'f1', text_chars: 12 } }),
    )
    await harness.flush()

    expect(payloads).toEqual([{ id: 'f1', text_chars: 12 }])

    off()
    harness.push(JSON.stringify({ event: 'preview.frame', data: { id: 'f2' } }))
    await harness.flush()
    expect(payloads).toHaveLength(1)
  })

  it('ignores unknown events and malformed preview.frame payloads', async () => {
    const harness = createHarness()
    const payloads: Record<string, unknown>[] = []
    harness.client.on('preview.frame', (data) => payloads.push(data))

    harness.push(JSON.stringify({ event: 'preview.frame', data: 'nope' }))
    harness.push(JSON.stringify({ event: 'preview.mystery', data: { id: 'x' } }))
    await harness.flush()

    expect(payloads).toEqual([])
    expect(
      harness.logged.some((line) => line.startsWith('debug:忽略未知的采集引擎事件')),
    ).toBe(true)
    expect(
      harness.logged.some((line) => line.startsWith('warn:忽略格式不正确的采集引擎事件数据')),
    ).toBe(true)
  })

  it('rejects every pending request when stdout closes and emits exit once', async () => {
    const harness = createHarness()
    const exits: string[] = []
    harness.client.on('exit', (event) => exits.push(event.reason))

    const first = harness.client.request<unknown>('ping')
    const second = harness.client.request<unknown>('status.get')
    await harness.flush()
    harness.inputEnd()

    const firstError = await first.catch((caught: unknown) => caught)
    const secondError = await second.catch((caught: unknown) => caught)
    expect(firstError).toBeInstanceOf(SensorRpcError)
    expect(secondError).toBeInstanceOf(SensorRpcError)
    expect(exits).toHaveLength(1)
    expect(harness.client.isClosed()).toBe(true)
  })

  it('rejects pending requests on dispose and refuses new ones', async () => {
    const harness = createHarness()
    const pending = harness.client.request<unknown>('ping')
    await harness.flush()

    harness.client.dispose()

    const error = await pending.catch((caught: unknown) => caught)
    expect(error).toBeInstanceOf(SensorRpcError)
    if (!(error instanceof SensorRpcError)) throw new Error('expected SensorRpcError')
    expect(error.code).toBe('closed')

    const next = await harness.client.request<unknown>('ping').catch((caught: unknown) => caught)
    expect(next).toBeInstanceOf(SensorRpcError)
  })

  it('rejects all pending requests when the supervisor marks the child gone', async () => {
    const harness = createHarness()
    const pending = harness.client.request<unknown>('ping')
    await harness.flush()

    harness.client.markClosed('采集端进程退出')

    const error = await pending.catch((caught: unknown) => caught)
    expect(error).toBeInstanceOf(SensorRpcError)
    if (!(error instanceof SensorRpcError)) throw new Error('expected SensorRpcError')
    expect(error.code).toBe('closed')
    expect(error.message).toContain('采集端进程退出')
  })
})
