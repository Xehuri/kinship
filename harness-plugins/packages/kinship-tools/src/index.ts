/**
 * Kinship notification, reminder-board, TTS and data-source status tools for
 * the dsh preset.
 *
 * Loom ships these features as one MCP server (`ai-template/mcp/ai_mcp.py`)
 * that talks HTTPS to the Kinship backend. On dsh they are native preset tools
 * that reach the same backend through the sibling `kinship-bridge` service, so a
 * Kinship Session needs no extra MCP process and no backend address or token of
 * its own: the backend pushes both to the bridge (`POST /v1/kinship/tool-auth`)
 * and the bridge keeps them in memory.
 *
 * The model-facing names, arguments and answer texts mirror the Loom MCP tools,
 * because the Kinship prompts and the daily workflow already reference them. The
 * bridge is resolved structurally (`ctx.get('kinshipBridge')`) instead of by
 * importing the bridge package, so the two plugins stay independently
 * installable; with no bridge or no pushed credentials every tool answers with a
 * clear text and never throws.
 *
 * @module kinship-tools
 */

import type { Context } from '@deepseek-ai/cordis'
import { defineTool } from '@deepseek-ai/dsh-tools'
import type { ToolDefinition } from '@deepseek-ai/dsh-tools'
import type { JsonValue } from '@deepseek-ai/dsh-util-values'
import z from '@deepseek-ai/schemastery'

/** Parsed plugin configuration. */
export interface Config {
  /** Upper bound for one reminder-board body, measured after trimming. */
  maxReminderChars: number
}

/** Config schema shown by `dsh --dump-config-schema`. */
export const Config: z<Config> = z.object({
  maxReminderChars: z.number().step(1).min(1).default(2_000).description(
    'Maximum reminder-board body length in characters after trimming; matches the backend board limit.',
  ),
})

/** Stable Cordis plugin name. */
export const name = 'kinship-tools'

/** The tool registry plus the sibling bridge service that reaches the backend. */
export const inject = ['tools', 'kinshipBridge']

/** Outcome of one backend call, structurally mirroring `kinship-bridge`. */
export interface BridgeToolResult {
  readonly ok: boolean
  readonly status: number | null
  readonly data?: unknown
  readonly error?: string
}

/** Token-free tool-auth projection, structurally mirroring `kinship-bridge`. */
export interface BridgeToolAuthStatus {
  readonly configured: boolean
  readonly baseUrl: string | null
  readonly at: number | null
}

/** The bridge surface these tools need; every method stays optional. */
interface BridgeService {
  toolAuth?(): BridgeToolAuthStatus
  notify?(input: { readonly title: string; readonly content: string }): Promise<BridgeToolResult>
  remind?(input: { readonly text: string }): Promise<BridgeToolResult>
  listReminders?(): Promise<BridgeToolResult>
  /** Aggregated data-source status (`GET /api/sources/status`). */
  dataSourcesStatus?(): Promise<BridgeToolResult>
  tts?(input: {
    readonly text: string
    readonly voice?: string
    readonly style?: string
    readonly user_id?: string
  }): Promise<BridgeToolResult>
}

/** One bridge method this package calls. */
type BridgeMethod = 'notify' | 'remind' | 'listReminders' | 'dataSourcesStatus' | 'tts'

/** Canonical tool value: the model-facing text plus the raw backend payload. */
export interface ToolOutcome {
  readonly ok: boolean
  readonly text: string
  readonly data?: JsonValue
}

/** Answer when this composition mounted no bridge at all. */
const BRIDGE_UNAVAILABLE = 'Kinship 桥服务不可用（本次启动未挂载 kinshipBridge），手机通知、提醒板和语音工具暂时不可用。'

/** Answer when the bridge exists but the backend never pushed its credentials. */
const TOOL_AUTH_MISSING = 'Kinship 桥尚未收到后端的工具授权（POST /v1/kinship/tool-auth），手机通知、提醒板和语音工具暂时不可用。'

/** Voice used when a TTS call omits `voice`; mirrors the Loom MCP tool. */
const DEFAULT_VOICE = 'mimo_default'

/** Longest TTS preview the acknowledgement quotes, mirroring the Loom tool. */
const TTS_PREVIEW_CHARS = 50

const OUTCOME_SCHEMA = {
  type: 'object' as const,
  additionalProperties: false,
  properties: {
    ok: { type: 'boolean' as const, required: true },
    text: { type: 'string' as const, required: true },
    data: { type: 'json' as const },
  },
} as const

const RESPONSE_FORMAT = {
  type: 'string' as const,
  enum: ['markdown', 'json'] as const,
  description: '输出格式：markdown（默认，便于直接读）或 json（返回后端原始 JSON）。',
}

/** `client` argument of the data-source status tool. */
const CLIENT_FILTER = {
  type: 'string' as const,
  enum: ['all', 'phone', 'pc'] as const,
  default: 'all',
  description: '查询范围：all（默认，手机与 PC 都查）、phone（只看手机）、pc（只看 PC）。',
}

/** `detail` argument of the data-source status tool. */
const DETAIL_LEVEL = {
  type: 'string' as const,
  enum: ['summary', 'full'] as const,
  default: 'full',
  description:
    'detail=full（默认）逐个数据源给出开关态、采集规则与配置摘要；'
    + 'detail=summary 只给每个客户端的在线态与开关计数，以及服务端健康一行摘要。',
}

function renderOutcome(_args: unknown, value: ToolOutcome): { type: 'text'; text: string }[] {
  return [{ type: 'text', text: value.text }]
}

function messageOf(error: unknown): string {
  return error instanceof Error ? error.message : String(error)
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

/** Build one canonical outcome, omitting `data` when the backend sent none. */
function outcome(ok: boolean, text: string, data?: unknown): ToolOutcome {
  return data === undefined ? { ok, text } : { ok, text, data: toJsonValue(data) }
}

/**
 * Copy one backend payload into the lossless JSON value a tool may return.
 *
 * The bridge hands over `JSON.parse` output, so this normally copies plain JSON;
 * a value that cannot represent JSON (a fake bridge in a test, a programming
 * error) degrades to `null` instead of failing the call the model is waiting on.
 */
function toJsonValue(value: unknown): JsonValue {
  if (value === null || typeof value === 'string' || typeof value === 'boolean') return value
  if (typeof value === 'number') return Number.isFinite(value) ? value : null
  if (Array.isArray(value)) return value.map(item => toJsonValue(item))
  if (isRecord(value)) {
    const record: { [key: string]: JsonValue } = {}
    for (const [key, item] of Object.entries(value)) record[key] = toJsonValue(item)
    return record
  }
  return null
}

/** Read one string field off an unknown JSON payload, or null. */
function payloadString(payload: unknown, key: string): string | null {
  if (!isRecord(payload)) return null
  const value = payload[key]
  return typeof value === 'string' ? value : null
}

/** True when the payload carries the field at all, even with a null value. */
function payloadHas(payload: unknown, key: string): boolean {
  return isRecord(payload) && Object.hasOwn(payload, key)
}

/** `data.status in ("ok", "sent")`, mirroring the Loom tools. */
function payloadSucceeded(payload: unknown): boolean {
  const status = payloadString(payload, 'status')
  return status === 'ok' || status === 'sent'
}

/**
 * Format one reminder-board timestamp.
 *
 * The backend stores Unix seconds; an invalid value falls back to its raw string
 * so rendering never crashes on an unexpected payload.
 */
function formatBoardTimestamp(value: unknown): string {
  const seconds = typeof value === 'number' ? value : Number(value)
  if (!Number.isFinite(seconds)) return String(value)
  const date = new Date(seconds * 1_000)
  if (Number.isNaN(date.getTime())) return String(value)
  const pad = (input: number): string => String(input).padStart(2, '0')
  return `${String(date.getFullYear())}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} `
    + `${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(date.getSeconds())}`
}

/** Placeholder shown for a missing or mistyped field; rendering never throws. */
const UNKNOWN = '未知'

/** Longest config/rules summary one source line quotes before it is clipped. */
const SUMMARY_MAX_CHARS = 240

/** Human labels for the contract's client state enum. */
const STATE_LABELS: Record<string, string> = {
  online: '在线',
  stale: '已过期',
  offline: '离线',
  unknown: '未知',
}

/** Read one display string, treating blank or mistyped values as absent. */
function displayString(value: unknown): string | null {
  return typeof value === 'string' && value.trim() !== '' ? value : null
}

/** Read one finite number, treating mistyped values as absent. */
function displayNumber(value: unknown): number | null {
  return typeof value === 'number' && Number.isFinite(value) ? value : null
}

/** Clip one generated summary so a nested config cannot flood the answer. */
function clipSummary(text: string): string {
  return text.length > SUMMARY_MAX_CHARS ? `${text.slice(0, SUMMARY_MAX_CHARS)}...` : text
}

/** Render one config value in a stable one-line form. */
function configValueText(value: unknown): string {
  if (typeof value === 'string') return value
  if (typeof value === 'number') return Number.isFinite(value) ? String(value) : UNKNOWN
  if (typeof value === 'boolean') return value ? 'true' : 'false'
  if (value === null) return 'null'
  if (value === undefined) return UNKNOWN
  try {
    return clipSummary(JSON.stringify(toJsonValue(value)))
  } catch {
    return UNKNOWN
  }
}

/** `key=value` summary of one config object; null when the field is not an object. */
function summarizeConfig(config: unknown): string | null {
  if (!isRecord(config)) return null
  const parts = Object.entries(config).map(([key, value]) => `${key}=${configValueText(value)}`)
  return parts.length === 0 ? '无' : clipSummary(parts.join('，'))
}

/** `label=value` summary of one rules array; null when the field is not an array. */
function summarizeRules(rules: unknown): string | null {
  if (!Array.isArray(rules)) return null
  const parts: string[] = []
  for (const rule of rules) {
    if (!isRecord(rule)) continue
    const label = displayString(rule['label']) ?? displayString(rule['key']) ?? UNKNOWN
    parts.push(`${label}=${configValueText(rule['value'])}`)
  }
  return parts.length === 0 ? '无' : clipSummary(parts.join('，'))
}

/** `[开]` / `[关]` / `[未上报]` for one source entry. */
function sourceMarker(source: Record<string, unknown>): string {
  const enabled = source['enabled']
  if (enabled === true) return '[开]'
  if (enabled === false) return '[关]'
  return '[未上报]'
}

/** Switch tally of one client, split the way the contract reports it. */
interface SourceCounts {
  readonly enabled: number
  readonly disabled: number
  readonly unknown: number
}

/** Count the switches of one client; null when the sources field is not an array. */
function countSources(sources: unknown): SourceCounts | null {
  if (!Array.isArray(sources)) return null
  const counts = { enabled: 0, disabled: 0, unknown: 0 }
  for (const source of sources) {
    const enabled = isRecord(source) ? source['enabled'] : undefined
    if (enabled === true) counts.enabled += 1
    else if (enabled === false) counts.disabled += 1
    else counts.unknown += 1
  }
  return counts
}

function countsText(counts: SourceCounts | null): string {
  if (counts === null) return UNKNOWN
  return `开 ${String(counts.enabled)} / 关 ${String(counts.disabled)} / 未上报 ${String(counts.unknown)}`
}

/** `## <name>（<client_type>[, id=<id>]）` for one client. */
function clientHeading(client: Record<string, unknown>): string {
  const id = displayString(client['client_id'])
  const name = displayString(client['name']) ?? id ?? '未知客户端'
  const type = displayString(client['client_type']) ?? '未知类型'
  const idPart = id !== null && id !== name ? `，id=${id}` : ''
  return `## ${name}（${type}${idPart}）`
}

/** `- 在线态：online（在线）`, degrading to 未知 for a missing state. */
function stateLine(client: Record<string, unknown>): string {
  const state = displayString(client['state'])
  if (state === null) return `- 在线态：${UNKNOWN}`
  const label = STATE_LABELS[state]
  return `- 在线态：${label === undefined ? state : `${state}（${label}）`}`
}

function lastSeenLine(client: Record<string, unknown>): string {
  const lastSeen = displayString(client['last_seen']) ?? UNKNOWN
  const age = displayNumber(client['last_seen_age_s'])
  return `- 最后在线：${lastSeen}${age === null ? '' : `（${String(age)} 秒前）`}`
}

/** One-line presence digest: phone battery/app/lock and PC agent name. */
function presenceLine(client: Record<string, unknown>): string {
  const presence = client['presence']
  if (!isRecord(presence)) return `- presence：${UNKNOWN}`
  const parts: string[] = []
  const battery = displayNumber(presence['battery'])
  if (battery !== null) parts.push(`电量 ${String(battery)}%`)
  const foreground = displayString(presence['foreground_app'])
  if (foreground !== null) parts.push(`前台应用 ${foreground}`)
  const locked = presence['locked']
  if (typeof locked === 'boolean') parts.push(locked ? '已锁屏' : '未锁屏')
  const agent = displayString(presence['agent_name'])
  if (agent !== null) parts.push(`agent_name=${agent}`)
  const lastEvent = displayString(presence['last_event_at'])
  if (lastEvent !== null) parts.push(`last_event_at=${lastEvent}`)
  return `- presence：${parts.length === 0 ? UNKNOWN : parts.join('，')}`
}

/** Report freshness line; a client that never reported says so explicitly. */
function reportLine(client: Record<string, unknown>): string {
  const report = client['report']
  if (!isRecord(report)) return '- 上报：未上报'
  const parts: string[] = []
  const receivedAt = displayString(report['received_at'])
  if (receivedAt !== null) parts.push(`收到于 ${receivedAt}`)
  const age = displayNumber(report['age_s'])
  if (age !== null) parts.push(`${String(age)} 秒前`)
  const fresh = report['fresh']
  if (typeof fresh === 'boolean') parts.push(fresh ? '新鲜' : '已过期')
  return `- 上报：${parts.length === 0 ? '已上报' : parts.join('，')}`
}

/** One indented line per switch, with detail/config/rules digests in full mode. */
function sourceLines(sources: unknown): string[] {
  if (!Array.isArray(sources)) return [`- 数据源：${UNKNOWN}`]
  if (sources.length === 0) return ['- 数据源：无']
  const lines = ['- 数据源：']
  for (const source of sources) {
    if (!isRecord(source)) {
      lines.push(`  - [未上报] ${UNKNOWN}`)
      continue
    }
    const id = displayString(source['id'])
    const name = displayString(source['name']) ?? id ?? UNKNOWN
    const parts: string[] = []
    // A client-reported source absent from the backend catalog says so.
    if (source['known'] === false) parts.push('客户端自报')
    const detail = displayString(source['detail'])
    if (detail !== null) parts.push(`详情 ${detail}`)
    const config = summarizeConfig(source['config'])
    if (config !== null) parts.push(`配置 ${config}`)
    const rules = summarizeRules(source['rules'])
    if (rules !== null) parts.push(`规则 ${rules}`)
    const idPart = id !== null && id !== name ? `（${id}）` : ''
    const suffix = parts.length === 0 ? '' : `：${parts.join('；')}`
    lines.push(`  - ${sourceMarker(source)} ${name}${idPart}${suffix}`)
  }
  return lines
}

function settingsLine(client: Record<string, unknown>): string {
  const settings = summarizeConfig(client['settings'])
  return `- 客户端配置：${settings === null ? '未上报' : settings}`
}

function clientRulesLine(client: Record<string, unknown>): string {
  const rules = summarizeRules(client['rules'])
  return `- 客户端规则：${rules === null ? '未上报' : rules}`
}

/** One full client block: identity, presence, report freshness, switches, settings. */
function fullClientBlock(client: unknown): string {
  if (!isRecord(client)) return `## ${UNKNOWN}\n- 在线态：${UNKNOWN}`
  const sources = client['sources']
  return [
    clientHeading(client),
    stateLine(client),
    lastSeenLine(client),
    presenceLine(client),
    reportLine(client),
    `- 开关计数：${countsText(countSources(sources))}`,
    ...sourceLines(sources),
    settingsLine(client),
    clientRulesLine(client),
  ].join('\n')
}

/** One summary client block: identity, online state, switch counts only. */
function summaryClientBlock(client: unknown): string {
  if (!isRecord(client)) return `## ${UNKNOWN}\n- 在线态：${UNKNOWN}\n- 开关计数：${UNKNOWN}`
  return [
    clientHeading(client),
    stateLine(client),
    `- 开关计数：${countsText(countSources(client['sources']))}`,
  ].join('\n')
}

function numberText(value: unknown): string {
  const number = displayNumber(value)
  return number === null ? UNKNOWN : String(number)
}

/** One server health row: status, name/id, last_sync, records, detail. */
function healthRow(row: unknown): string {
  if (!isRecord(row)) return `- ${UNKNOWN}：状态${UNKNOWN}`
  const status = displayString(row['status']) ?? UNKNOWN
  const id = displayString(row['id'])
  const name = displayString(row['name']) ?? id ?? UNKNOWN
  const idPart = id !== null && id !== name ? `（${id}）` : ''
  const detail = displayString(row['detail']) ?? '无'
  const lastSync = displayString(row['last_sync']) ?? UNKNOWN
  return `- ${status} ${name}${idPart}：last_sync=${lastSync}，records=${numberText(row['records'])}，detail=${detail}`
}

/** One-line orchestrator-services digest. */
function servicesLine(services: unknown): string {
  if (!Array.isArray(services)) return `- 编排服务：${UNKNOWN}`
  if (services.length === 0) return '- 编排服务：无'
  const parts: string[] = []
  for (const service of services) {
    if (!isRecord(service)) continue
    const id = displayString(service['id']) ?? UNKNOWN
    const state = displayString(service['state']) ?? UNKNOWN
    const extras = [displayString(service['reason_code']), displayString(service['detail'])]
      .filter((item): item is string => item !== null)
    parts.push(extras.length === 0 ? `${id}=${state}` : `${id}=${state}（${extras.join('，')}）`)
  }
  return `- 编排服务：${parts.length === 0 ? UNKNOWN : parts.join('；')}`
}

/** One-line AI-runtime digest: backend plus the dsh/loom health caches. */
function runtimeLine(runtime: unknown): string {
  if (!isRecord(runtime)) return `- AI 运行时：${UNKNOWN}`
  const parts = [`backend=${displayString(runtime['backend']) ?? UNKNOWN}`]
  for (const key of ['dsh', 'loom'] as const) {
    const entry = runtime[key]
    if (!isRecord(entry)) {
      parts.push(`${key}=${UNKNOWN}`)
      continue
    }
    const status = displayString(entry['status']) ?? UNKNOWN
    const extras: string[] = []
    const version = displayString(entry['version'])
    if (version !== null) extras.push(`version=${version}`)
    const age = displayNumber(entry['age_s'])
    if (age !== null) extras.push(`${String(age)} 秒前`)
    parts.push(extras.length === 0 ? `${key}=${status}` : `${key}=${status}（${extras.join('，')}）`)
  }
  return `- AI 运行时：${parts.join('；')}`
}

/** One-line server health digest used by `detail=summary`. */
function healthSummaryLine(server: unknown): string {
  const health = isRecord(server) ? server['health'] : undefined
  if (!Array.isArray(health)) return `- 数据源健康：${UNKNOWN}`
  let normal = 0
  const parts: string[] = []
  for (const row of health) {
    if (!isRecord(row)) {
      parts.push(`${UNKNOWN}=${UNKNOWN}`)
      continue
    }
    const status = displayString(row['status']) ?? UNKNOWN
    if (status === 'ok') normal += 1
    const name = displayString(row['name']) ?? displayString(row['id']) ?? UNKNOWN
    parts.push(`${name}=${status}`)
  }
  const suffix = parts.length === 0 ? '' : `（${parts.join('，')}）`
  return `- 数据源健康：正常 ${String(normal)} / 需关注 ${String(health.length - normal)}${suffix}`
}

/** The server-side half in full mode: six health rows plus services and runtime. */
function fullServerBlock(payload: Record<string, unknown>): string {
  const server = isRecord(payload['server']) ? payload['server'] : null
  const health = server === null ? undefined : server['health']
  const lines = ['## 服务端', '', '### 数据源健康']
  if (!Array.isArray(health)) lines.push(`- 数据源健康：${UNKNOWN}`)
  else if (health.length === 0) lines.push('- 数据源健康：无')
  else for (const row of health) lines.push(healthRow(row))
  lines.push('', '### 编排服务', servicesLine(server === null ? undefined : server['services']))
  lines.push('', '### AI 运行时', runtimeLine(server === null ? undefined : server['ai_runtime']))
  return lines.join('\n')
}

/** The server-side half in summary mode: one health digest line. */
function summaryServerBlock(payload: Record<string, unknown>): string {
  return ['## 服务端', healthSummaryLine(payload['server'])].join('\n')
}

/** Client scope one call may ask for, normalized from the model arguments. */
type ClientFilter = 'all' | 'phone' | 'pc'

function clientFilterOf(value: unknown): ClientFilter {
  return value === 'phone' || value === 'pc' ? value : 'all'
}

function detailLevelOf(value: unknown): 'summary' | 'full' {
  return value === 'summary' ? 'summary' : 'full'
}

function clientMatches(client: unknown, filter: ClientFilter): boolean {
  if (filter === 'all') return true
  return isRecord(client) && client['client_type'] === filter
}

/**
 * Render the aggregated data-source status as stable markdown.
 *
 * Every field is read through a tolerant accessor, so a missing or mistyped
 * field renders 未知 instead of throwing: this text feeds the model, and the
 * call must always produce an answer.
 *
 * @param payload - backend `GET /api/sources/status` envelope.
 * @param detail - `full` lists every switch; `summary` keeps counts only.
 * @param filter - `all`, `phone`, or `pc`.
 * @returns the markdown answer, with no trailing newline.
 */
function renderDataSourcesStatus(
  payload: Record<string, unknown>,
  detail: 'summary' | 'full',
  filter: ClientFilter,
): string {
  const generatedAt = displayString(payload['generated_at']) ?? UNKNOWN
  const schema = numberText(payload['schema'])
  const blocks = [`# 数据源状态\n\n生成时间：${generatedAt}（schema ${schema}）`]
  const clients = payload['clients']
  if (!Array.isArray(clients)) {
    blocks.push(`（客户端状态${UNKNOWN}）`)
  } else {
    const selected = clients.filter(client => clientMatches(client, filter))
    if (selected.length === 0) {
      blocks.push('（没有符合条件的客户端状态）')
    } else {
      for (const client of selected) {
        blocks.push(detail === 'full' ? fullClientBlock(client) : summaryClientBlock(client))
      }
    }
  }
  blocks.push(detail === 'full' ? fullServerBlock(payload) : summaryServerBlock(payload))
  return blocks.join('\n\n')
}

/**
 * Fold one failed bridge call into the Loom tool's error text.
 *
 * `ai_mcp.py` mapped `httpx` failures to a fixed set of sentences; the bridge
 * performs the same request, so the same mapping applies to its status code and
 * to the connection/timeout cases it reports with a null status.
 */
function describeFailure(result: BridgeToolResult): string {
  const status = result.status
  if (status === null) {
    const detail = result.error ?? ''
    if (/timed? ?out/i.test(detail)) return 'Error: Request timed out. Please try again.'
    return 'Error: Cannot connect to backend. Make sure the Kinship backend is running.'
  }
  switch (status) {
    case 401:
      return 'Error: Authentication failed. Token may be expired.'
    case 403:
      return "Error: Permission denied. You don't have access to this resource."
    case 404:
      return 'Error: Resource not found. Please check the ID is correct.'
    case 429:
      return 'Error: Rate limit exceeded. Please wait before making more requests.'
    case 500:
      return 'Error: Server error. The Kinship backend may not be running.'
    default:
      return `Error: API request failed with status ${String(status)}`
  }
}

/** Render one canonical outcome as the model-facing string it stands for. */
function toJsonText(payload: unknown): string {
  return payload === undefined ? '{}' : JSON.stringify(toJsonValue(payload), null, 2)
}

/** Resolve the sibling bridge service, or null when this composition has none. */
function bridgeOf(ctx: Context): BridgeService | null {
  try {
    const service = ctx.get('kinshipBridge') as BridgeService | undefined
    return service === undefined || service === null ? null : service
  } catch {
    return null
  }
}

/** True when the backend already pushed its tool auth into the bridge. */
function toolAuthConfigured(bridge: BridgeService): boolean {
  try {
    return bridge.toolAuth?.().configured === true
  } catch {
    return false
  }
}

/** Answer of one bridge call: either the backend result or a local failure text. */
type BridgeCall =
  | { readonly ok: true; readonly result: BridgeToolResult }
  | { readonly ok: false; readonly text: string }

/**
 * Invoke one bridge method, folding the local failure modes into a text.
 *
 * A missing service, a bridge that never received the push, and a throwing
 * service all answer a readable sentence: the model must be able to react
 * without a harness-level tool error.
 *
 * @param ctx - preset context carrying the bridge service.
 * @param method - bridge method name, used only to check it exists.
 * @param invoke - the actual call, run only when the bridge can serve it.
 * @returns the backend result, or the local failure text.
 */
async function callBridge(
  ctx: Context,
  method: BridgeMethod,
  invoke: (bridge: BridgeService) => Promise<BridgeToolResult>,
): Promise<BridgeCall> {
  const bridge = bridgeOf(ctx)
  if (bridge === null || typeof bridge[method] !== 'function') {
    return { ok: false, text: BRIDGE_UNAVAILABLE }
  }
  if (!toolAuthConfigured(bridge)) return { ok: false, text: TOOL_AUTH_MISSING }
  try {
    return { ok: true, result: await invoke(bridge) }
  } catch (error) {
    return { ok: false, text: `Kinship 桥调用失败：${messageOf(error)}` }
  }
}

/** True when the call asked for the raw JSON envelope. */
function wantsJson(format: string | undefined): boolean {
  return format === 'json'
}

/**
 * Mount the five Kinship tools over `ctx.tools` and the sibling bridge.
 *
 * @param ctx - preset context: the tool registry plus `kinshipBridge`.
 * @param config - reminder-board length bound.
 */
export function apply(ctx: Context, config: Config): void {
  const maxReminderChars = config.maxReminderChars

  const sendNotification: ToolDefinition = defineTool({
    name: 'ai-mcp_send_notification',
    description:
      '给用户的手机发送一条系统通知。当你想提醒用户重要事项、系统状态、任务完成、倒计时等场景时使用；'
      + '通知会推送至用户的手机并在通知栏显示。返回发送结果文本。',
    parameters: {
      title: { type: 'string', required: true, description: '通知标题，如「系统提醒」「任务完成」。' },
      content: { type: 'string', required: true, description: '通知正文，简要说明通知内容。' },
      response_format: RESPONSE_FORMAT,
    },
    output: {
      schema: OUTCOME_SCHEMA,
      render: renderOutcome,
    },
    async execute(args): Promise<ToolOutcome> {
      const title = args.title
      const content = args.content
      if (title.trim() === '') return outcome(false, '通知发送失败: title 不能为空')
      if (content.trim() === '') return outcome(false, '通知发送失败: content 不能为空')

      const call = await callBridge(ctx, 'notify', bridge => {
        if (bridge.notify === undefined) throw new Error('notify is unavailable')
        return bridge.notify({ title, content })
      })
      if (!call.ok) return outcome(false, call.text)

      const result = call.result
      if (!result.ok) return outcome(false, describeFailure(result))
      if (wantsJson(args.response_format)) {
        return outcome(true, toJsonText(result.data), result.data)
      }
      if (payloadSucceeded(result.data)) return outcome(true, `通知已发送: ${title}`, result.data)
      const message = payloadString(result.data, 'message') ?? '未知错误'
      return outcome(false, `通知发送失败: ${message}`, result.data)
    },
  })

  const sendReminder: ToolDefinition = defineTool({
    name: 'ai-mcp_send_reminder',
    description:
      '整块覆盖写入桌面「AI 提醒」板（单一文本板模型）。标准工作流：先 list_reminders 读当前全文 → '
      + '在其基础上编辑（增改删）→ 本工具写回整段（传空串清空提醒板）。本工具是全量覆盖：'
      + `没包含进 text 的旧内容会直接消失，务必先读后写；去首尾空白后上限 ${String(maxReminderChars)} 字符。`,
    parameters: {
      text: {
        type: 'string',
        required: true,
        description: `提醒板全文（整块覆盖；去首尾空白后上限 ${String(maxReminderChars)} 字符；空串 = 清空整块提醒板）。`,
      },
      response_format: RESPONSE_FORMAT,
    },
    output: {
      schema: OUTCOME_SCHEMA,
      render: renderOutcome,
    },
    async execute(args): Promise<ToolOutcome> {
      const text = args.text.trim()
      if (text.length > maxReminderChars) {
        return outcome(
          false,
          `提醒板写入失败: 全文 ${String(text.length)} 字符，超过上限 ${String(maxReminderChars)} 字符`,
        )
      }

      const call = await callBridge(ctx, 'remind', bridge => {
        if (bridge.remind === undefined) throw new Error('remind is unavailable')
        return bridge.remind({ text })
      })
      if (!call.ok) return outcome(false, call.text)

      const result = call.result
      if (!result.ok) return outcome(false, describeFailure(result))
      if (wantsJson(args.response_format)) {
        return outcome(true, toJsonText(result.data), result.data)
      }
      if (!payloadHas(result.data, 'text')) {
        const detail = payloadString(result.data, 'detail')
          ?? payloadString(result.data, 'message')
          ?? '未知错误'
        return outcome(false, `提醒板写入失败: ${detail}`, result.data)
      }
      if (payloadString(result.data, 'text') === '') {
        return outcome(true, '提醒板已清空', result.data)
      }
      const updatedAt = isRecord(result.data) ? result.data['updated_at'] : undefined
      return outcome(true, `提醒板已更新（${formatBoardTimestamp(updatedAt ?? 0)}）`, result.data)
    },
  })

  const listReminders: ToolDefinition = defineTool({
    name: 'ai-mcp_list_reminders',
    description:
      '读取当前用户「AI 提醒」板的全文（单一文本板）。标准工作流第一步：send_reminder 整块覆盖之前'
      + '必须先经本工具读回当前全文，在其基础上编辑后整段写回，否则没写回的旧内容会丢失。'
      + '用户问「我现在的提醒/待办有哪些」时也用它。',
    parameters: {
      response_format: RESPONSE_FORMAT,
    },
    output: {
      schema: OUTCOME_SCHEMA,
      render: renderOutcome,
    },
    async execute(args): Promise<ToolOutcome> {
      const call = await callBridge(ctx, 'listReminders', bridge => {
        if (bridge.listReminders === undefined) throw new Error('listReminders is unavailable')
        return bridge.listReminders()
      })
      if (!call.ok) return outcome(false, call.text)

      const result = call.result
      if (!result.ok) return outcome(false, describeFailure(result))
      if (wantsJson(args.response_format)) {
        return outcome(true, toJsonText(result.data), result.data)
      }
      if (!isRecord(result.data)) {
        return outcome(false, '提醒板读取失败: 后端返回的不是对象', result.data)
      }
      const text = payloadString(result.data, 'text') ?? ''
      const updatedAt = result.data['updated_at'] ?? 0
      if (text === '') {
        return outcome(true, `提醒板当前为空（updated_at=${String(updatedAt)}）`, result.data)
      }
      return outcome(
        true,
        `提醒板全文（updated_at=${String(updatedAt)}，${formatBoardTimestamp(updatedAt)}）:\n`
        + `\`\`\`\n${text}\n\`\`\``,
        result.data,
      )
    },
  })

  const ttsSpeak: ToolDefinition = defineTool({
    name: 'tts_speak',
    description:
      '使用 TTS 语音合成并播放文本。当需要语音回复用户时使用；工具在成功发送请求后立即返回，'
      + '不等待播放完成，说话人会听到这段语音。',
    parameters: {
      text: { type: 'string', required: true, description: '要朗读的文本内容。' },
      voice: { type: 'string', description: `音色，默认 ${DEFAULT_VOICE}。` },
      style: { type: 'string', description: '风格，如开心、悲伤、东北话等。' },
      user_id: { type: 'string', description: '目标用户 ID，不传则广播给所有用户。' },
      response_format: RESPONSE_FORMAT,
    },
    output: {
      schema: OUTCOME_SCHEMA,
      render: renderOutcome,
    },
    async execute(args): Promise<ToolOutcome> {
      const text = args.text
      if (text.trim() === '') return outcome(false, 'TTS发送失败: text 不能为空')
      const voice = args.voice === undefined || args.voice.trim() === '' ? DEFAULT_VOICE : args.voice

      const call = await callBridge(ctx, 'tts', bridge => {
        if (bridge.tts === undefined) throw new Error('tts is unavailable')
        return bridge.tts({
          text,
          voice,
          ...(args.style === undefined ? {} : { style: args.style }),
          ...(args.user_id === undefined ? {} : { user_id: args.user_id }),
        })
      })
      if (!call.ok) return outcome(false, call.text)

      const result = call.result
      if (!result.ok) return outcome(false, describeFailure(result))
      if (wantsJson(args.response_format)) {
        return outcome(true, toJsonText(result.data), result.data)
      }
      if (payloadSucceeded(result.data)) {
        const preview = text.slice(0, TTS_PREVIEW_CHARS)
          + (text.length > TTS_PREVIEW_CHARS ? '...' : '')
        return outcome(true, `TTS语音已成功发送: "${preview}"`, result.data)
      }
      const message = payloadString(result.data, 'message') ?? '未知错误'
      return outcome(false, `TTS发送失败: ${message}`, result.data)
    },
  })

  const getDataSourcesStatus: ToolDefinition = defineTool({
    name: 'ai-mcp_get_data_sources_status',
    description:
      '查询手机与 PC 每个数据采集开关是否开启、采集规则、配置，以及数据源/设备在线情况。'
      + '返回每个客户端的在线态（online/stale/offline/unknown）、最后在线时间、presence 摘要、'
      + '上报新鲜度，逐开关的开关态（开/关/未上报）与规则/配置摘要，以及服务端六个数据源的健康状态、'
      + '编排服务与 AI 运行时状态。用于回答「哪些采集开着」「设备在线吗」「为什么某类数据没有上报」等问题。',
    parameters: {
      client: CLIENT_FILTER,
      detail: DETAIL_LEVEL,
      response_format: RESPONSE_FORMAT,
    },
    output: {
      schema: OUTCOME_SCHEMA,
      render: renderOutcome,
    },
    async execute(args): Promise<ToolOutcome> {
      const call = await callBridge(ctx, 'dataSourcesStatus', bridge => {
        if (bridge.dataSourcesStatus === undefined) {
          throw new Error('dataSourcesStatus is unavailable')
        }
        return bridge.dataSourcesStatus()
      })
      if (!call.ok) return outcome(false, call.text)

      const result = call.result
      if (!result.ok) return outcome(false, describeFailure(result))
      if (wantsJson(args.response_format)) {
        return outcome(true, toJsonText(result.data), result.data)
      }
      if (!isRecord(result.data)) {
        return outcome(false, '数据源状态读取失败: 后端返回的不是对象', result.data)
      }
      return outcome(
        true,
        renderDataSourcesStatus(
          result.data,
          detailLevelOf(args.detail),
          clientFilterOf(args.client),
        ),
        result.data,
      )
    },
  })

  const disposed: ToolDefinition[] = [
    sendNotification,
    sendReminder,
    listReminders,
    ttsSpeak,
    getDataSourcesStatus,
  ]
  const disposers = disposed.map(definition => ctx.tools.register(definition))
  ctx.effect(() => () => {
    for (const dispose of disposers.splice(0)) dispose()
  }, 'kinship-tools registrations')

  ctx.logger.info(
    `kinship-tools: mounted ${disposed.map(definition => definition.name).join(', ')}`,
  )
}
