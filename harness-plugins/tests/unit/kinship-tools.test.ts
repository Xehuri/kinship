/**
 * Acceptance for `kinship-tools`: the five native Kinship tools that replace the
 * ai_mcp MCP server, driven over a fake `kinshipBridge` service and a fake Cordis
 * context.
 *
 * The cases pin the contract the Loom prompts already rely on: the tool names,
 * their arguments, the answer texts of `ai_mcp.py`, the reminder-board length
 * bound, the data-source status rendering, and the degradation paths (no bridge,
 * no pushed credentials), which must answer text instead of throwing.
 */

import type { Context } from '@deepseek-ai/cordis'
import type { ToolDefinition, ToolRunContext } from '@deepseek-ai/dsh-tools'
import type { Mock } from 'vitest'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { Config, apply, inject, name } from '../../packages/kinship-tools/src/index.js'
import type { ToolOutcome } from '../../packages/kinship-tools/src/index.js'

/** Outcome shape structurally mirroring `kinship-bridge`'s `ToolResult`. */
interface BridgeToolResult {
  readonly ok: boolean
  readonly status: number | null
  readonly data?: unknown
  readonly error?: string
}

interface BridgeAuthStatus {
  readonly configured: boolean
  readonly baseUrl: string | null
  readonly at: number | null
}

type NotifyMock = Mock<(input: { title: string, content: string }) => Promise<BridgeToolResult>>
type RemindMock = Mock<(input: { text: string }) => Promise<BridgeToolResult>>
type ListMock = Mock<() => Promise<BridgeToolResult>>
type DataSourcesStatusMock = Mock<() => Promise<BridgeToolResult>>
type TtsMock = Mock<(input: {
  text: string
  voice?: string
  style?: string
  user_id?: string
}) => Promise<BridgeToolResult>>

interface FakeBridge {
  readonly notify: NotifyMock
  readonly remind: RemindMock
  readonly listReminders: ListMock
  readonly dataSourcesStatus: DataSourcesStatusMock
  readonly tts: TtsMock
  readonly service: object
}

interface HarnessOptions {
  /** Mount no bridge at all: `ctx.get` answers undefined. */
  readonly bridge?: false
  /** Push credentials into the fake bridge; default true. */
  readonly configured?: boolean
  /** Make the bridge's `toolAuth()` throw. */
  readonly toolAuthThrows?: boolean
  /** Reminder-board length bound; default 2000. */
  readonly maxReminderChars?: number
}

interface Harness {
  readonly tools: ToolDefinition[]
  readonly defined: Map<string, ToolDefinition>
  readonly bridge: FakeBridge | null
  readonly info: string[]
  readonly warnings: string[]
  dispose(): void
}

const harnesses: Harness[] = []

/** Answer every bridge call with "backend said nothing useful". */
function emptyResult(): BridgeToolResult {
  return { ok: true, status: 200, data: {} }
}

function createFakeBridge(options: HarnessOptions): FakeBridge {
  const configured = options.configured ?? true
  const toolAuth = (): BridgeAuthStatus => {
    if (options.toolAuthThrows === true) throw new Error('bridge exploded')
    return configured
      ? { configured: true, baseUrl: 'http://127.0.0.1:18768', at: 1_794_759_000_000 }
      : { configured: false, baseUrl: null, at: null }
  }
  const notify = vi.fn<(input: { title: string, content: string }) => Promise<BridgeToolResult>>(
    async () => ({ ok: true, status: 200, data: { status: 'ok' } }),
  )
  const remind = vi.fn<(input: { text: string }) => Promise<BridgeToolResult>>(
    async () => emptyResult(),
  )
  const listReminders = vi.fn<() => Promise<BridgeToolResult>>(async () => emptyResult())
  const dataSourcesStatus = vi.fn<() => Promise<BridgeToolResult>>(async () => emptyResult())
  const tts = vi.fn<(input: {
    text: string
    voice?: string
    style?: string
    user_id?: string
  }) => Promise<BridgeToolResult>>(async () => ({ ok: true, status: 200, data: { status: 'ok' } }))
  return {
    notify,
    remind,
    listReminders,
    dataSourcesStatus,
    tts,
    service: { toolAuth, notify, remind, listReminders, dataSourcesStatus, tts },
  }
}

/**
 * Compose the plugin over a minimal fake Cordis context.
 *
 * @param options - which bridge, if any, this composition carries.
 * @returns the registered tools, the fake bridge, the log sinks, and a disposer.
 */
function createHarness(options: HarnessOptions = {}): Harness {
  const tools: ToolDefinition[] = []
  const info: string[] = []
  const warnings: string[] = []
  const disposers: (() => void)[] = []
  const bridge = options.bridge === false ? null : createFakeBridge(options)

  const ctx = {
    tools: {
      register: (definition: ToolDefinition) => {
        tools.push(definition)
        return () => {
          const index = tools.indexOf(definition)
          if (index >= 0) tools.splice(index, 1)
        }
      },
    },
    get: (key: string) => (key === 'kinshipBridge' ? bridge?.service : undefined),
    logger: {
      info: (format: string) => {
        info.push(format)
      },
      warn: (format: string) => {
        warnings.push(format)
      },
      error: () => undefined,
      debug: () => undefined,
    },
    effect: (execute: () => () => void) => {
      disposers.push(execute())
      return () => undefined
    },
  } as unknown as Context

  apply(ctx, { maxReminderChars: options.maxReminderChars ?? 2_000 })

  const defined = new Map(tools.map(tool => [tool.name, tool]))
  const harness: Harness = {
    tools,
    defined,
    bridge,
    info,
    warnings,
    dispose: () => {
      for (const dispose of disposers.splice(0)) dispose()
    },
  }
  harnesses.push(harness)
  return harness
}

/** Look one tool up, failing loudly when the name is not registered. */
function toolOf(harness: Harness, toolName: string): ToolDefinition {
  const tool = harness.defined.get(toolName)
  if (tool === undefined) throw new Error(`tool ${toolName} is not registered`)
  return tool
}

/** Invoke the tool body the way the executor does, with only what it reads. */
async function callTool(
  tool: ToolDefinition,
  args: Record<string, unknown>,
): Promise<ToolOutcome> {
  const exec = {
    signal: new AbortController().signal,
    deferContext: () => undefined,
    concludeTurn: () => undefined,
  } as unknown as ToolRunContext
  return await tool.execute(args, exec) as ToolOutcome
}

/** Project one canonical outcome to its model-facing text. */
function contentText(tool: ToolDefinition, value: ToolOutcome): string {
  const render = tool.output.render
  const blocks = render({}, value as unknown as Parameters<typeof render>[1])
  return blocks.map(block => (block.type === 'text' ? block.text : '')).join('')
}

const TOOL_NAMES = [
  'ai-mcp_send_notification',
  'ai-mcp_send_reminder',
  'ai-mcp_list_reminders',
  'tts_speak',
  'ai-mcp_get_data_sources_status',
] as const

afterEach(() => {
  while (harnesses.length > 0) harnesses.pop()?.dispose()
})

describe('kinship-tools plugin surface', () => {
  it('declares the stable identity and injects the tool and bridge seams', () => {
    expect(name).toBe('kinship-tools')
    expect(inject).toEqual(['tools', 'kinshipBridge'])
    expect(Config).toBeDefined()
  })

  it('registers exactly the five Loom-compatible tool names', () => {
    const harness = createHarness()
    expect(harness.tools.map(tool => tool.name)).toEqual([...TOOL_NAMES])
    expect(harness.info.some(line => line.includes('ai-mcp_send_notification'))).toBe(true)
  })

  it('declares the Loom argument surface for every tool', () => {
    const harness = createHarness()
    const notification = toolOf(harness, 'ai-mcp_send_notification').parameters
    expect(notification['required']).toEqual(['title', 'content'])
    const notificationProps = notification['properties'] as Record<string, Record<string, unknown>>
    expect(notificationProps['response_format']?.['enum']).toEqual(['markdown', 'json'])

    const reminder = toolOf(harness, 'ai-mcp_send_reminder').parameters
    expect(reminder['required']).toEqual(['text'])

    const list = toolOf(harness, 'ai-mcp_list_reminders').parameters
    expect(list['required']).toBeUndefined()

    const tts = toolOf(harness, 'tts_speak').parameters
    expect(tts['required']).toEqual(['text'])
    const ttsProps = tts['properties'] as Record<string, Record<string, unknown>>
    expect(Object.keys(ttsProps).sort()).toEqual(
      ['response_format', 'style', 'text', 'user_id', 'voice'],
    )
  })

  it('declares the data-source status argument surface', () => {
    const harness = createHarness()
    const status = toolOf(harness, 'ai-mcp_get_data_sources_status').parameters
    expect(status['required']).toBeUndefined()
    const props = status['properties'] as Record<string, Record<string, unknown>>
    expect(Object.keys(props).sort()).toEqual(['client', 'detail', 'response_format'])
    expect(props['client']?.['enum']).toEqual(['all', 'phone', 'pc'])
    expect(props['client']?.['default']).toBe('all')
    expect(props['detail']?.['enum']).toEqual(['summary', 'full'])
    expect(props['detail']?.['default']).toBe('full')
    expect(props['response_format']?.['enum']).toEqual(['markdown', 'json'])
  })

  it('unregisters every tool on dispose', () => {
    const harness = createHarness()
    expect(harness.tools).toHaveLength(5)
    harness.dispose()
    expect(harness.tools).toHaveLength(0)
  })
})

describe('kinship-tools without a usable bridge', () => {
  it('degrades a malformed clients envelope to 未知', async () => {
    const harness = createHarness()
    const bridge = harness.bridge
    if (bridge === null) throw new Error('fake bridge missing')
    bridge.dataSourcesStatus.mockResolvedValue({
      ok: true,
      status: 200,
      data: { schema: 1, clients: 'nope', server: {} },
    })

    const value = await callTool(toolOf(harness, 'ai-mcp_get_data_sources_status'), {})

    expect(value.ok).toBe(true)
    expect(value.text).toContain('（客户端状态未知）')
    expect(value.text).toContain('- 数据源健康：未知')
  })

  it('answers a readable text when no bridge is mounted', async () => {
    const harness = createHarness({ bridge: false })
    const value = await callTool(toolOf(harness, 'ai-mcp_send_notification'), {
      title: '标题',
      content: '正文',
    })
    expect(value.ok).toBe(false)
    expect(value.text).toContain('Kinship 桥服务不可用')
    expect(contentText(toolOf(harness, 'ai-mcp_send_notification'), value)).toBe(value.text)
  })

  it('answers a readable text when the backend never pushed credentials', async () => {
    const harness = createHarness({ configured: false })
    const bridge = harness.bridge
    if (bridge === null) throw new Error('fake bridge missing')
    const value = await callTool(toolOf(harness, 'ai-mcp_list_reminders'), {})
    expect(value.ok).toBe(false)
    expect(value.text).toContain('尚未收到后端的工具授权')
    expect(bridge.listReminders).not.toHaveBeenCalled()
  })

  it('treats a throwing toolAuth as unconfigured', async () => {
    const harness = createHarness({ toolAuthThrows: true })
    const value = await callTool(toolOf(harness, 'tts_speak'), { text: '你好' })
    expect(value.ok).toBe(false)
    expect(value.text).toContain('尚未收到后端的工具授权')
  })

  it('folds a throwing bridge call into an error text', async () => {
    const harness = createHarness()
    const bridge = harness.bridge
    if (bridge === null) throw new Error('fake bridge missing')
    bridge.notify.mockRejectedValue(new Error('socket hang up'))

    const value = await callTool(toolOf(harness, 'ai-mcp_send_notification'), {
      title: '标题',
      content: '正文',
    })
    expect(value.ok).toBe(false)
    expect(value.text).toContain('Kinship 桥调用失败：socket hang up')
  })
})

describe('ai-mcp_send_notification', () => {
  it('reports the sent title in markdown mode', async () => {
    const harness = createHarness()
    const tool = toolOf(harness, 'ai-mcp_send_notification')

    const value = await callTool(tool, { title: '系统提醒', content: '任务完成' })

    expect(value).toEqual({ ok: true, text: '通知已发送: 系统提醒', data: { status: 'ok' } })
    expect(contentText(tool, value)).toBe('通知已发送: 系统提醒')
    expect(harness.bridge?.notify).toHaveBeenCalledWith({ title: '系统提醒', content: '任务完成' })
  })

  it('returns the raw backend envelope in json mode', async () => {
    const harness = createHarness()
    const tool = toolOf(harness, 'ai-mcp_send_notification')
    const bridge = harness.bridge
    if (bridge === null) throw new Error('fake bridge missing')
    bridge.notify.mockResolvedValue({ ok: true, status: 200, data: { status: 'ok', message_id: 7 } })

    const value = await callTool(tool, { title: 't', content: 'c', response_format: 'json' })

    expect(value.ok).toBe(true)
    expect(JSON.parse(value.text)).toEqual({ status: 'ok', message_id: 7 })
  })

  it('reports a backend status that is not ok', async () => {
    const harness = createHarness()
    const bridge = harness.bridge
    if (bridge === null) throw new Error('fake bridge missing')
    bridge.notify.mockResolvedValue({ ok: true, status: 200, data: { status: 'error', message: '推送失败' } })

    const value = await callTool(toolOf(harness, 'ai-mcp_send_notification'), {
      title: 't',
      content: 'c',
    })
    expect(value).toEqual({ ok: false, text: '通知发送失败: 推送失败', data: { status: 'error', message: '推送失败' } })
  })

  it('mirrors the Loom error texts for the backend failures', async () => {
    const harness = createHarness()
    const bridge = harness.bridge
    if (bridge === null) throw new Error('fake bridge missing')
    const tool = toolOf(harness, 'ai-mcp_send_notification')

    bridge.notify.mockResolvedValue({ ok: false, status: 401, error: 'HTTP 401' })
    expect((await callTool(tool, { title: 't', content: 'c' })).text)
      .toBe('Error: Authentication failed. Token may be expired.')

    bridge.notify.mockResolvedValue({ ok: false, status: 403, error: 'HTTP 403' })
    expect((await callTool(tool, { title: 't', content: 'c' })).text)
      .toBe("Error: Permission denied. You don't have access to this resource.")

    bridge.notify.mockResolvedValue({ ok: false, status: 429, error: 'HTTP 429' })
    expect((await callTool(tool, { title: 't', content: 'c' })).text)
      .toBe('Error: Rate limit exceeded. Please wait before making more requests.')

    bridge.notify.mockResolvedValue({ ok: false, status: 502, error: 'HTTP 502' })
    expect((await callTool(tool, { title: 't', content: 'c' })).text)
      .toBe('Error: API request failed with status 502')

    bridge.notify.mockResolvedValue({ ok: false, status: null, error: 'connect ECONNREFUSED 127.0.0.1:8768' })
    expect((await callTool(tool, { title: 't', content: 'c' })).text)
      .toBe('Error: Cannot connect to backend. Make sure the Kinship backend is running.')

    bridge.notify.mockResolvedValue({ ok: false, status: null, error: 'request timed out after 30000ms' })
    expect((await callTool(tool, { title: 't', content: 'c' })).text)
      .toBe('Error: Request timed out. Please try again.')
  })

  it('refuses a blank title before calling the backend', async () => {
    const harness = createHarness()
    const value = await callTool(toolOf(harness, 'ai-mcp_send_notification'), {
      title: '   ',
      content: '正文',
    })
    expect(value).toEqual({ ok: false, text: '通知发送失败: title 不能为空' })
    expect(harness.bridge?.notify).not.toHaveBeenCalled()
  })
})

describe('ai-mcp_send_reminder', () => {
  it('trims the body and reports the board update time', async () => {
    const harness = createHarness()
    const tool = toolOf(harness, 'ai-mcp_send_reminder')
    const bridge = harness.bridge
    if (bridge === null) throw new Error('fake bridge missing')
    bridge.remind.mockResolvedValue({
      ok: true,
      status: 200,
      data: { text: '记得喝水', updated_at: 1_794_759_000 },
    })

    const value = await callTool(tool, { text: '  记得喝水  ' })

    expect(value.ok).toBe(true)
    expect(value.text).toMatch(/^提醒板已更新（\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}）$/)
    expect(bridge.remind).toHaveBeenCalledWith({ text: '记得喝水' })
  })

  it('reports a cleared board for an empty body', async () => {
    const harness = createHarness()
    const bridge = harness.bridge
    if (bridge === null) throw new Error('fake bridge missing')
    bridge.remind.mockResolvedValue({ ok: true, status: 200, data: { text: '', updated_at: 1 } })

    const value = await callTool(toolOf(harness, 'ai-mcp_send_reminder'), { text: '' })

    expect(value).toEqual({ ok: true, text: '提醒板已清空', data: { text: '', updated_at: 1 } })
    expect(bridge.remind).toHaveBeenCalledWith({ text: '' })
  })

  it('refuses a body over the character bound without calling the backend', async () => {
    const harness = createHarness({ maxReminderChars: 5 })
    const tool = toolOf(harness, 'ai-mcp_send_reminder')

    const tooLong = await callTool(tool, { text: ' 123456 ' })
    expect(tooLong.ok).toBe(false)
    expect(tooLong.text).toBe('提醒板写入失败: 全文 6 字符，超过上限 5 字符')

    const exact = await callTool(tool, { text: '12345' })
    expect(exact.text).not.toContain('超过上限')
    expect(harness.bridge?.remind).toHaveBeenCalledTimes(1)
  })

  it('reports a missing text field from the backend envelope', async () => {
    const harness = createHarness()
    const bridge = harness.bridge
    if (bridge === null) throw new Error('fake bridge missing')
    bridge.remind.mockResolvedValue({ ok: true, status: 200, data: { detail: 'text 太长' } })

    const value = await callTool(toolOf(harness, 'ai-mcp_send_reminder'), { text: 'x' })
    expect(value).toEqual({ ok: false, text: '提醒板写入失败: text 太长', data: { detail: 'text 太长' } })
  })

  it('returns the raw envelope in json mode', async () => {
    const harness = createHarness()
    const bridge = harness.bridge
    if (bridge === null) throw new Error('fake bridge missing')
    bridge.remind.mockResolvedValue({ ok: true, status: 200, data: { text: 'x', updated_at: 2 } })

    const value = await callTool(toolOf(harness, 'ai-mcp_send_reminder'), {
      text: 'x',
      response_format: 'json',
    })
    expect(JSON.parse(value.text)).toEqual({ text: 'x', updated_at: 2 })
  })
})

describe('ai-mcp_list_reminders', () => {
  it('reports an empty board', async () => {
    const harness = createHarness()
    const bridge = harness.bridge
    if (bridge === null) throw new Error('fake bridge missing')
    bridge.listReminders.mockResolvedValue({ ok: true, status: 200, data: { text: '', updated_at: 0 } })

    const value = await callTool(toolOf(harness, 'ai-mcp_list_reminders'), {})
    expect(value).toEqual({
      ok: true,
      text: '提醒板当前为空（updated_at=0）',
      data: { text: '', updated_at: 0 },
    })
  })

  it('wraps the board body in a fenced block', async () => {
    const harness = createHarness()
    const bridge = harness.bridge
    if (bridge === null) throw new Error('fake bridge missing')
    bridge.listReminders.mockResolvedValue({
      ok: true,
      status: 200,
      data: { text: '第一行\n第二行', updated_at: 1_794_759_000 },
    })

    const value = await callTool(toolOf(harness, 'ai-mcp_list_reminders'), {})

    expect(value.ok).toBe(true)
    expect(value.text).toContain('提醒板全文（updated_at=1794759000，')
    expect(value.text).toContain('```\n第一行\n第二行\n```')
  })

  it('returns the raw envelope in json mode', async () => {
    const harness = createHarness()
    const bridge = harness.bridge
    if (bridge === null) throw new Error('fake bridge missing')
    bridge.listReminders.mockResolvedValue({ ok: true, status: 200, data: { text: 'a', updated_at: 3 } })

    const value = await callTool(toolOf(harness, 'ai-mcp_list_reminders'), {
      response_format: 'json',
    })
    expect(JSON.parse(value.text)).toEqual({ text: 'a', updated_at: 3 })
  })
})

describe('tts_speak', () => {
  it('sends the default voice and quotes a preview', async () => {
    const harness = createHarness()
    const tool = toolOf(harness, 'tts_speak')

    const value = await callTool(tool, { text: '你好呀' })

    expect(value).toEqual({ ok: true, text: 'TTS语音已成功发送: "你好呀"', data: { status: 'ok' } })
    expect(harness.bridge?.tts).toHaveBeenCalledWith({ text: '你好呀', voice: 'mimo_default' })
  })

  it('truncates the preview to the Loom 50-character window', async () => {
    const harness = createHarness()
    const text = 'a'.repeat(60)
    const value = await callTool(toolOf(harness, 'tts_speak'), { text })
    expect(value.text).toBe(`TTS语音已成功发送: "${'a'.repeat(50)}..."`)
  })

  it('passes voice, style and user_id through when present', async () => {
    const harness = createHarness()
    await callTool(toolOf(harness, 'tts_speak'), {
      text: '你好',
      voice: 'v2',
      style: '开心',
      user_id: 'u1',
    })
    expect(harness.bridge?.tts).toHaveBeenCalledWith({
      text: '你好',
      voice: 'v2',
      style: '开心',
      user_id: 'u1',
    })
  })

  it('reports a backend rejection', async () => {
    const harness = createHarness()
    const bridge = harness.bridge
    if (bridge === null) throw new Error('fake bridge missing')
    bridge.tts.mockResolvedValue({ ok: true, status: 200, data: { status: 'error', message: '声纹未就绪' } })

    const value = await callTool(toolOf(harness, 'tts_speak'), { text: '你好' })
    expect(value).toEqual({ ok: false, text: 'TTS发送失败: 声纹未就绪', data: { status: 'error', message: '声纹未就绪' } })
  })

  it('refuses blank text before calling the backend', async () => {
    const harness = createHarness()
    const value = await callTool(toolOf(harness, 'tts_speak'), { text: '  ' })
    expect(value).toEqual({ ok: false, text: 'TTS发送失败: text 不能为空' })
    expect(harness.bridge?.tts).not.toHaveBeenCalled()
  })
})

/** One representative `GET /api/sources/status` envelope used by the cases. */
const STATUS_PAYLOAD = {
  schema: 1,
  generated_at: '2026-11-30T00:46:12+08:00',
  clients: [
    {
      client_type: 'phone',
      client_id: '手机',
      name: '手机',
      online: true,
      state: 'online',
      last_seen: '2026-11-30T00:46:02+08:00',
      last_seen_age_s: 10,
      presence_source: 'heartbeat',
      presence: { battery: 84, foreground_app: 'RustDesk', locked: false },
      report: {
        received_at: '2026-11-30T00:45:02+08:00',
        reported_at: '2026-11-30T00:45:00+08:00',
        age_s: 70,
        fresh: true,
        app_version: '1.2.3',
        platform: 'android 15',
      },
      sources: [
        {
          id: 'gps',
          name: '位置',
          group: '采集与上传',
          known: true,
          reported: true,
          enabled: true,
          running: true,
          detail: '',
          config: { interval_ms: 300_000 },
          rules: [{ key: 'interval', label: '采集间隔', value: '5 分钟' }],
        },
        {
          id: 'notification',
          name: '通知',
          group: '采集与上传',
          known: true,
          reported: true,
          enabled: false,
          running: false,
          detail: '未授予通知权限',
        },
        {
          id: 'audio',
          name: '环境音频',
          group: '采集与上传',
          known: true,
          reported: false,
          enabled: null,
          running: null,
        },
        {
          id: 'custom',
          name: '自定义源',
          known: false,
          reported: true,
          enabled: true,
          config: { x: 1 },
        },
      ],
      settings: { loop_ms: 30_000 },
      rules: [{ key: 'upload_mode', label: '上传模式', value: 'interval' }],
    },
    {
      client_type: 'pc',
      client_id: 'PC-01',
      name: '工作站',
      online: false,
      state: 'stale',
      last_seen_age_s: 900,
      presence_source: 'report',
      presence: { agent_name: '我的电脑', last_event_at: '2026-11-30T00:30:00+08:00' },
      report: null,
      sources: [
        {
          id: 'window',
          name: '前台窗口',
          group: '基础感知',
          known: true,
          reported: true,
          enabled: true,
          running: true,
        },
      ],
      settings: null,
      rules: null,
    },
  ],
  server: {
    health: [
      {
        id: 'phone_health',
        name: '手机健康数据',
        status: 'ok',
        last_sync: '2026-11-30T00:45:00+08:00',
        records: 763,
        detail: '',
      },
      {
        id: 'pc_sensor',
        name: 'PC 采集',
        status: 'attention',
        records: 0,
        detail: '无近期事件',
      },
    ],
    services: [{ id: 'kernel', state: 'ready', reason_code: '', detail: '' }],
    ai_runtime: {
      backend: 'dsh',
      dsh: { status: 'online', version: '0.1.0', age_s: 3.8 },
      loom: { status: 'unknown', version: null, age_s: null },
    },
  },
  summary: { phone_online: true, pc_online: false },
}

/** The full-mode markdown the fixture renders to, pinned byte for byte. */
const STATUS_MARKDOWN_FULL = [
  '# 数据源状态',
  '',
  '生成时间：2026-11-30T00:46:12+08:00（schema 1）',
  '',
  '## 手机（phone）',
  '- 在线态：online（在线）',
  '- 最后在线：2026-11-30T00:46:02+08:00（10 秒前）',
  '- presence：电量 84%，前台应用 RustDesk，未锁屏',
  '- 上报：收到于 2026-11-30T00:45:02+08:00，70 秒前，新鲜',
  '- 开关计数：开 2 / 关 1 / 未上报 1',
  '- 数据源：',
  '  - [开] 位置（gps）：配置 interval_ms=300000；规则 采集间隔=5 分钟',
  '  - [关] 通知（notification）：详情 未授予通知权限',
  '  - [未上报] 环境音频（audio）',
  '  - [开] 自定义源（custom）：客户端自报；配置 x=1',
  '- 客户端配置：loop_ms=30000',
  '- 客户端规则：上传模式=interval',
  '',
  '## 工作站（pc，id=PC-01）',
  '- 在线态：stale（已过期）',
  '- 最后在线：未知（900 秒前）',
  '- presence：agent_name=我的电脑，last_event_at=2026-11-30T00:30:00+08:00',
  '- 上报：未上报',
  '- 开关计数：开 1 / 关 0 / 未上报 0',
  '- 数据源：',
  '  - [开] 前台窗口（window）',
  '- 客户端配置：未上报',
  '- 客户端规则：未上报',
  '',
  '## 服务端',
  '',
  '### 数据源健康',
  '- ok 手机健康数据（phone_health）：last_sync=2026-11-30T00:45:00+08:00，records=763，detail=无',
  '- attention PC 采集（pc_sensor）：last_sync=未知，records=0，detail=无近期事件',
  '',
  '### 编排服务',
  '- 编排服务：kernel=ready',
  '',
  '### AI 运行时',
  '- AI 运行时：backend=dsh；dsh=online（version=0.1.0，3.8 秒前）；loom=unknown',
].join('\n')

/** The summary-mode markdown for the same fixture. */
const STATUS_MARKDOWN_SUMMARY = [
  '# 数据源状态',
  '',
  '生成时间：2026-11-30T00:46:12+08:00（schema 1）',
  '',
  '## 手机（phone）',
  '- 在线态：online（在线）',
  '- 开关计数：开 2 / 关 1 / 未上报 1',
  '',
  '## 工作站（pc，id=PC-01）',
  '- 在线态：stale（已过期）',
  '- 开关计数：开 1 / 关 0 / 未上报 0',
  '',
  '## 服务端',
  '- 数据源健康：正常 1 / 需关注 1（手机健康数据=ok，PC 采集=attention）',
].join('\n')

describe('ai-mcp_get_data_sources_status', () => {
  it('renders the full markdown digest of every client and both server halves', async () => {
    const harness = createHarness()
    const bridge = harness.bridge
    if (bridge === null) throw new Error('fake bridge missing')
    bridge.dataSourcesStatus.mockResolvedValue({ ok: true, status: 200, data: STATUS_PAYLOAD })
    const tool = toolOf(harness, 'ai-mcp_get_data_sources_status')

    const value = await callTool(tool, {})

    expect(value.ok).toBe(true)
    expect(value.text).toBe(STATUS_MARKDOWN_FULL)
    expect(contentText(tool, value)).toBe(STATUS_MARKDOWN_FULL)
    expect(bridge.dataSourcesStatus).toHaveBeenCalledTimes(1)
  })

  it('renders counts and one server line in summary mode', async () => {
    const harness = createHarness()
    const bridge = harness.bridge
    if (bridge === null) throw new Error('fake bridge missing')
    bridge.dataSourcesStatus.mockResolvedValue({ ok: true, status: 200, data: STATUS_PAYLOAD })

    const value = await callTool(toolOf(harness, 'ai-mcp_get_data_sources_status'), {
      detail: 'summary',
    })

    expect(value.ok).toBe(true)
    expect(value.text).toBe(STATUS_MARKDOWN_SUMMARY)
    expect(value.text).not.toContain('[开]')
  })

  it('filters to one client type while keeping the server half', async () => {
    const harness = createHarness()
    const bridge = harness.bridge
    if (bridge === null) throw new Error('fake bridge missing')
    bridge.dataSourcesStatus.mockResolvedValue({ ok: true, status: 200, data: STATUS_PAYLOAD })

    const value = await callTool(toolOf(harness, 'ai-mcp_get_data_sources_status'), {
      client: 'pc',
    })

    expect(value.ok).toBe(true)
    expect(value.text).toContain('## 工作站（pc，id=PC-01）')
    expect(value.text).not.toContain('## 手机（phone）')
    expect(value.text).toContain('## 服务端')
  })

  it('says so when there is no client to report', async () => {
    const harness = createHarness()
    const bridge = harness.bridge
    if (bridge === null) throw new Error('fake bridge missing')
    bridge.dataSourcesStatus.mockResolvedValue({
      ok: true,
      status: 200,
      data: {
        schema: 1,
        generated_at: '2026-11-30T00:46:12+08:00',
        clients: [],
        server: { health: [] },
      },
    })

    const value = await callTool(toolOf(harness, 'ai-mcp_get_data_sources_status'), {})

    expect(value.ok).toBe(true)
    expect(value.text).toContain('（没有符合条件的客户端状态）')
    expect(value.text).toContain('- 数据源健康：无')
    expect(value.text).toContain('- 编排服务：未知')
    expect(value.text).toContain('- AI 运行时：未知')
  })

  it('marks a client that never reported and one with no online evidence', async () => {
    const harness = createHarness()
    const bridge = harness.bridge
    if (bridge === null) throw new Error('fake bridge missing')
    bridge.dataSourcesStatus.mockResolvedValue({
      ok: true,
      status: 200,
      data: {
        schema: 1,
        clients: [
          {
            client_type: 'phone',
            client_id: '手机',
            name: '手机',
            state: 'offline',
            report: null,
            sources: [],
          },
        ],
        server: { health: [] },
      },
    })

    const value = await callTool(toolOf(harness, 'ai-mcp_get_data_sources_status'), {})

    expect(value.ok).toBe(true)
    expect(value.text).toContain('- 在线态：offline（离线）')
    expect(value.text).toContain('- 最后在线：未知')
    expect(value.text).toContain('- 上报：未上报')
    expect(value.text).toContain('- 数据源：无')
  })

  it('returns the raw backend envelope in json mode', async () => {
    const harness = createHarness()
    const bridge = harness.bridge
    if (bridge === null) throw new Error('fake bridge missing')
    bridge.dataSourcesStatus.mockResolvedValue({ ok: true, status: 200, data: STATUS_PAYLOAD })

    const value = await callTool(toolOf(harness, 'ai-mcp_get_data_sources_status'), {
      response_format: 'json',
    })

    expect(value.ok).toBe(true)
    expect(JSON.parse(value.text)).toEqual(STATUS_PAYLOAD)
    expect(value.data).toEqual(STATUS_PAYLOAD)
  })

  it('degrades every malformed field to 未知 instead of throwing', async () => {
    const harness = createHarness()
    const bridge = harness.bridge
    if (bridge === null) throw new Error('fake bridge missing')
    bridge.dataSourcesStatus.mockResolvedValue({
      ok: true,
      status: 200,
      data: {
        schema: 'bad',
        clients: [
          {
            client_type: 'phone',
            state: 42,
            last_seen: 5,
            presence: { battery: 'high' },
            report: {},
            sources: 'bad',
            settings: 7,
            rules: 'x',
          },
        ],
        server: { health: [null, { id: 'x' }], services: 'bad', ai_runtime: 7 },
      },
    })

    const value = await callTool(toolOf(harness, 'ai-mcp_get_data_sources_status'), {})

    expect(value.ok).toBe(true)
    expect(value.text).toContain('生成时间：未知（schema 未知）')
    expect(value.text).toContain('## 未知客户端（phone）')
    expect(value.text).toContain('- 在线态：未知')
    expect(value.text).toContain('- presence：未知')
    expect(value.text).toContain('- 开关计数：未知')
    expect(value.text).toContain('- 数据源：未知')
    expect(value.text).toContain('- 客户端配置：未上报')
    expect(value.text).toContain('- 客户端规则：未上报')
    expect(value.text).toContain('- 未知：状态未知')
    expect(value.text).toContain('- 编排服务：未知')
    expect(value.text).toContain('- AI 运行时：未知')
  })

  it('answers a readable text when no bridge is mounted', async () => {
    const harness = createHarness({ bridge: false })
    const value = await callTool(toolOf(harness, 'ai-mcp_get_data_sources_status'), {})
    expect(value.ok).toBe(false)
    expect(value.text).toContain('Kinship 桥服务不可用')
  })

  it('answers a readable text when the backend never pushed credentials', async () => {
    const harness = createHarness({ configured: false })
    const bridge = harness.bridge
    if (bridge === null) throw new Error('fake bridge missing')
    const value = await callTool(toolOf(harness, 'ai-mcp_get_data_sources_status'), {})
    expect(value.ok).toBe(false)
    expect(value.text).toContain('尚未收到后端的工具授权')
    expect(bridge.dataSourcesStatus).not.toHaveBeenCalled()
  })

  it('mirrors the Loom error text for a backend 500', async () => {
    const harness = createHarness()
    const bridge = harness.bridge
    if (bridge === null) throw new Error('fake bridge missing')
    bridge.dataSourcesStatus.mockResolvedValue({
      ok: false,
      status: 500,
      error: 'HTTP 500: 数据源状态检查失败',
    })

    const value = await callTool(toolOf(harness, 'ai-mcp_get_data_sources_status'), {})

    expect(value.ok).toBe(false)
    expect(value.text).toBe('Error: Server error. The Kinship backend may not be running.')
  })

  it('reports a backend rejection that is not a JSON object', async () => {
    const harness = createHarness()
    const bridge = harness.bridge
    if (bridge === null) throw new Error('fake bridge missing')
    bridge.dataSourcesStatus.mockResolvedValue({ ok: true, status: 200, data: 'nope' })

    const value = await callTool(toolOf(harness, 'ai-mcp_get_data_sources_status'), {})

    expect(value.ok).toBe(false)
    expect(value.text).toBe('数据源状态读取失败: 后端返回的不是对象')
  })
})
