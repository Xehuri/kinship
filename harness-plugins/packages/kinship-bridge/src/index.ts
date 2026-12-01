/**
 * Host-level Kinship bridge plugin.
 *
 * One loopback HTTP server over the live dsh agent registry. It binds at most
 * one root Session whose agent preset is `kinship`; binding is persisted under
 * `$DSH_HOME/kinship/binding.json`.
 *
 * The same plugin serves the owner-facing panel API the dsh Web UI's Kinship
 * page reads and writes (see `./ui.ts`), so the adapter's configuration and its
 * bearer token are editable where a user runs the harness rather than by hand.
 *
 * @module kinship-bridge
 */

import { randomBytes } from 'node:crypto'
import {
  chmodSync,
  existsSync,
  mkdirSync,
  readFileSync,
  writeFileSync,
} from 'node:fs'
import { homedir } from 'node:os'
import { createRequire } from 'node:module'
import { dirname, isAbsolute, join } from 'node:path'
import type { Context } from '@deepseek-ai/cordis'
import type {} from '@deepseek-ai/cordis-plugin-loader'
import z from '@deepseek-ai/schemastery'
import { BindingStore, defaultBindingPath } from './binding.js'
import { BridgeError } from './errors.js'
import { createCordisHost } from './host.js'
import { PathsStore, defaultPathsPath } from './paths.js'
import type { PushedPaths, StoredPaths } from './paths.js'
import { ensureBoundSession } from './rehydrate.js'
import { startBridgeServer } from './server.js'
import { ToolAuthClient, ToolAuthStore } from './tool-auth.js'
import type { PushedToolAuth, ToolAuthStatus, ToolAuthView, ToolResult } from './tool-auth.js'
import { installUiRoutes, UiError } from './ui.js'
import type { UiConfigView, UiTokenInfo } from './ui.js'
import type {
  BindingPolicy,
  BindingSnapshot,
  BridgeServerHandle,
  IsolationReport,
} from './types.js'

export type {
  PushedToolAuth,
  ToolAuthStatus,
  ToolAuthView,
  ToolResult,
} from './tool-auth.js'
export type {
  IsolationReport,
  IsolationSectionReport,
  IsolationToolsReport,
} from './types.js'
export { TOOL_AUTH_SCHEMA, ToolAuthClient, ToolAuthStore } from './tool-auth.js'

/** Parsed plugin configuration. */
export interface Config {
  host: string
  port: number
  tokenEnv: string
  tokenFile: string
  policy: BindingPolicy
  sessionId: string
  rebindOnMissing: boolean
  bodyLimitBytes: number
}

/** Config schema shown by `dsh --dump-config-schema`. */
export const Config: z<Config> = z.object({
  host: z.string().default('127.0.0.1').description('Loopback bind address; only 127.0.0.1 or ::1.'),
  port: z.number().step(1).min(0).max(65_535).default(18_765).description('TCP port; 0 selects an ephemeral port.'),
  tokenEnv: z.string().default('KINSHIP_BRIDGE_TOKEN').description('Environment variable holding the bearer token.'),
  tokenFile: z.string().default('').description('Absolute secret-file path; wins over tokenEnv.'),
  policy: z.union([z.const('first' as const), z.const('manual' as const)]).default('first').description('Automatic first-kinship-session binding or manual switching.'),
  sessionId: z.string().default('').description('Optional Session id to bind at startup under manual policy.'),
  rebindOnMissing: z.boolean().default(false).description('Under first policy, bind another live kinship session when the bound one disappears.'),
  bodyLimitBytes: z.number().step(1).min(1).max(1_048_576).default(64 * 1024).description('Maximum JSON request body size.'),
})

/** Stable Cordis plugin name. */
export const name = 'kinship-bridge'

/** The live agent registry is the only required host service. */
export const inject = ['agents']

/** Bridge version reported by `GET /v1/health` and the dsh panel. */
export const BRIDGE_VERSION = '0.1.0'

/** Host service exposed for diagnostics and tests. */
export interface KinshipBridgeService {
  port(): number
  status(): BindingSnapshot
  close(): Promise<void>
  /**
   * Last paths pushed by the Kinship backend, or null before the first push.
   *
   * The document is durable (`$DSH_HOME/kinship/paths.json`), so a sibling
   * plugin reads the same layout after a harness restart without depending on
   * the environment variables the backend used to own.
   */
  paths(): PushedPaths | null
  /**
   * Deliver one plain-text user message into the bound Kinship Session,
   * resuming that Session first when it is not live. Used by sibling plugins
   * that must wake the agent (for example the plan scheduler).
   */
  deliver(text: string): Promise<{ readonly sessionId: string; readonly messageId: string }>
  /**
   * Tool credentials pushed by the Kinship backend, or the unconfigured
   * projection before the first push. Never contains the service token.
   */
  toolAuth(): ToolAuthStatus
  /** `POST /api/notification/send` on the pushed backend. */
  notify(input: { readonly title: string; readonly content: string }): Promise<ToolResult>
  /** `POST /api/reminders` on the pushed backend (whole-board overwrite). */
  remind(input: { readonly text: string }): Promise<ToolResult>
  /** `GET /api/reminders` on the pushed backend. */
  listReminders(): Promise<ToolResult>
  /**
   * `GET /api/sources/status` on the pushed backend: the merged data-source
   * status (client online state, per-source switches/config/rules, server health).
   */
  dataSourcesStatus(): Promise<ToolResult>
  /** `POST /api/screen/tts/speak` on the pushed backend. */
  tts(input: {
    readonly text: string
    readonly voice?: string
    readonly style?: string
    readonly user_id?: string
  }): Promise<ToolResult>
  /**
   * 接收 kinship-isolation 上报的排异状态，直接替换内存里的旧报告。
   *
   * 报告不落盘、不写日志；面板从 `/api/kinship/ui/state` 读取同一份状态。
   */
  reportIsolation(report: IsolationReport): void
  /**
   * 只清除 instance 与参数相同的报告。
   *
   * HMR 会短暂出现新旧两个插件实例：旧实例卸载时不能删掉新实例刚上报的状态。
   */
  clearIsolation(instance: string): void
}

declare module '@deepseek-ai/cordis' {
  interface Context {
    kinshipBridge: KinshipBridgeService
  }
  interface Events {
    /**
     * The accepted paths document changed: emitted after every accepted push
     * and once at startup when a persisted document was replayed. Sibling
     * plugins react instead of polling the route.
     */
    'kinship/paths'(paths: PushedPaths | null): void
    /**
     * A tool-auth push was accepted and replaced the in-memory credentials.
     * The payload carries no token, so a listener can log it as-is.
     */
    'kinship/tool-auth'(status: ToolAuthStatus): void
  }
}

/** The logging surface the token rotation reports through. */
export interface TokenLogger {
  readonly logger: { info(message: string, ...args: unknown[]): void }
}

/** Where the bridge bearer token comes from, plus its current value. */
export interface TokenState {
  readonly token: string
  readonly source: 'env' | 'file' | 'generated'
  readonly env: string | null
  readonly path: string | null
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function resolveDshVersion(): string {
  const fromEnv = process.env['DSH_VERSION']
  if (fromEnv !== undefined && fromEnv.trim() !== '') return fromEnv
  try {
    const manifest: unknown = createRequire(import.meta.url)('@deepseek-ai/dsh/package.json')
    if (isRecord(manifest) && typeof manifest['version'] === 'string') return manifest['version']
  } catch {
    // A non-CLI embedder may not expose the dsh manifest; health still works.
  }
  return 'unknown'
}

function harnessHome(): string {
  const home = process.env['DSH_HOME']
  return home !== undefined && home.trim() !== '' ? home : join(homedir(), '.dsh')
}

/**
 * Resolve the bearer token and remember where it lives.
 *
 * The precedence matches the documented contract: an absolute secret file wins,
 * then the named environment variable, then a generated harness-home file.
 *
 * @param ctx - plugin context, used for the one generation warning.
 * @param config - validated token source fields.
 * @returns the current token and its source metadata.
 */
function resolveToken(ctx: Context, config: Config): TokenState {
  const configuredFile = config.tokenFile.trim()
  if (configuredFile !== '') {
    if (!isAbsolute(configuredFile)) {
      throw new Error(`kinship-bridge: tokenFile must be absolute: ${configuredFile}`)
    }
    let value: string
    try {
      value = readFileSync(configuredFile, 'utf8').trim()
    } catch (error) {
      throw new Error(
        `kinship-bridge: cannot read tokenFile ${configuredFile}: ${error instanceof Error ? error.message : String(error)}`,
      )
    }
    if (value === '') throw new Error(`kinship-bridge: tokenFile ${configuredFile} is empty`)
    return { token: value, source: 'file', env: null, path: configuredFile }
  }

  const fromEnv = process.env[config.tokenEnv]
  if (fromEnv !== undefined && fromEnv.trim() !== '') {
    return { token: fromEnv, source: 'env', env: config.tokenEnv, path: null }
  }

  const dir = join(harnessHome(), 'kinship')
  mkdirSync(dir, { recursive: true })
  const file = join(dir, 'bridge-token')
  if (existsSync(file)) {
    const existing = readFileSync(file, 'utf8').trim()
    if (existing !== '') return { token: existing, source: 'generated', env: null, path: file }
  }
  const generated = randomBytes(32).toString('hex')
  writeFileSync(file, `${generated}\n`, { encoding: 'utf8', mode: 0o600 })
  try {
    chmodSync(file, 0o600)
  } catch (error) {
    ctx.logger.warn(
      'kinship-bridge: could not set mode 0600 on %s: %s',
      file,
      error instanceof Error ? error.message : String(error),
    )
  }
  ctx.logger.info('kinship-bridge: generated bearer token at %s', file)
  return { token: generated, source: 'generated', env: null, path: file }
}

/**
 * Replace the token wherever the running bridge reads it from.
 *
 * An environment-sourced token belongs to the deployment, so rotating it from
 * the panel is refused instead of appearing to succeed until the next restart.
 *
 * @param ctx - plugin context, used for the rotation log line.
 * @param current - the token state the bridge is running with.
 * @returns the replacement token state.
 * @throws {UiError} `409 token_env_managed` or `500 token_write_failed`.
 */
export function rotateToken(ctx: TokenLogger, current: TokenState): TokenState {
  if (current.source === 'env') {
    throw new UiError(
      409,
      'token_env_managed',
      `The bearer token comes from ${current.env ?? 'the environment'}; change that variable and restart dsh to replace it.`,
    )
  }
  const path = current.path
  if (path === null) throw new UiError(500, 'token_unavailable', 'The bridge has no token file to rewrite.')
  const next = randomBytes(32).toString('hex')
  try {
    mkdirSync(dirname(path), { recursive: true })
    writeFileSync(path, `${next}\n`, { encoding: 'utf8', mode: 0o600 })
    chmodSync(path, 0o600)
  } catch (error) {
    throw new UiError(
      500,
      'token_write_failed',
      `Could not write ${path}: ${error instanceof Error ? error.message : String(error)}`,
    )
  }
  ctx.logger.info('kinship-bridge: rotated the bearer token at %s', path)
  return { token: next, source: current.source, env: null, path }
}

/** Panel projection of one token state; the value itself needs `reveal`. */
function tokenInfoOf(state: TokenState): UiTokenInfo {
  return { source: state.source, env: state.env, path: state.path, length: state.token.length }
}

/**
 * 排异报告的内存存储。
 *
 * `kinship-isolation` 在 preset 作用域里执行遮蔽与工具限制，把结果通过
 * `kinshipBridge` 服务写到这里；bridge 只保存最近一份快照，不落盘、不写日志，
 * 面板读取它来渲染「排异」tab。
 */
class IsolationStore {
  #report: IsolationReport | null = null

  /** 当前报告，尚未收到上报时为 null。 */
  current(): IsolationReport | null {
    return this.#report
  }

  /** 用新报告替换存储（同一实例的后续同步也走这里）。 */
  report(next: IsolationReport): void {
    this.#report = next
  }

  /** 只在存储的实例 id 与参数一致时清除，避免旧实例卸载时覆盖新实例。 */
  clear(instance: string): void {
    if (this.#report !== null && this.#report.instance === instance) this.#report = null
  }
}

/**
 * Mount the bridge HTTP server and its durable binding.
 *
 * @param ctx - host context carrying `agents`.
 * @param config - validated bind address, token source, and binding policy.
 */
export async function apply(ctx: Context, config: Config): Promise<void> {
  const binding = new BindingStore({
    path: defaultBindingPath(),
    policy: config.policy,
    sessionId: config.sessionId,
    rebindOnMissing: config.rebindOnMissing,
    logger: ctx.logger,
  })
  const host = createCordisHost(ctx)
  const reconcile = (): void => {
    try {
      binding.reconcile(host)
    } catch (error) {
      ctx.logger.warn(
        'kinship-bridge: binding reconcile failed: %s',
        error instanceof Error ? error.message : String(error),
      )
    }
  }
  reconcile()

  /**
   * Durable paths document pushed by the Kinship backend. The backend owns the
   * deployment layout, so replaying the last push keeps every path-derived
   * feature on the same roots after a harness restart.
   */
  const paths = new PathsStore({ path: defaultPathsPath(), logger: ctx.logger })
  const replayedPaths = paths.load()
  if (replayedPaths !== null) {
    ctx.logger.info(
      'kinship-bridge: replayed kinship paths from %s (stored_at=%s)',
      paths.path(),
      String(replayedPaths.stored_at),
    )
  }

  /**
   * Publish the current paths document to sibling plugins.
   *
   * A listener must never fail a push that already reached the durable store,
   * so a throwing listener is logged instead of reaching the HTTP caller.
   */
  const emitPaths = (value: StoredPaths | null): void => {
    try {
      ctx.emit('kinship/paths', value)
    } catch (error) {
      ctx.logger.warn(
        'kinship-bridge: kinship/paths listener failed: %s',
        error instanceof Error ? error.message : String(error),
      )
    }
  }

  /**
   * Persist one accepted push, then announce it.
   *
   * The order matters: after the event, a sibling may read the paths back from
   * the service, so memory and disk are already updated.
   */
  const savePaths = (input: PushedPaths): StoredPaths => {
    const stored = paths.save(input)
    ctx.logger.info(
      'kinship-bridge: stored kinship paths from %s (ai_root=%s)',
      stored.source,
      stored.ai_root,
    )
    emitPaths(stored)
    return stored
  }

  let tokenState = resolveToken(ctx, config)
  const dshVersion = resolveDshVersion()

  /**
   * Tool credentials the backend pushed. They live in memory only, so a harness
   * restart drops them and the next push restores the tools; the client below
   * reads the store lazily on every call instead of caching a snapshot.
   */
  const toolAuth = new ToolAuthStore()
  const toolClient = new ToolAuthClient({ auth: () => toolAuth.current() })

  /**
   * 排异报告的内存存储。kinship-isolation 卸载时按实例 id 清除自己的报告，
   * 所以 HMR 期间新旧实例不会互相覆盖。
   */
  const isolation = new IsolationStore()

  /**
   * Accept one tool-auth push, then announce it.
   *
   * Only the token-free projection is logged and emitted: the token stays inside
   * the store and the HTTP client.
   */
  const saveToolAuth = (input: PushedToolAuth): ToolAuthView => {
    const stored = toolAuth.configure(input)
    const status = toolAuth.status()
    ctx.logger.info(
      'kinship-bridge: stored kinship tool auth from %s (base_url=%s, at=%s)',
      stored.source,
      stored.base_url,
      String(stored.generated_at),
    )
    try {
      ctx.emit('kinship/tool-auth', status)
    } catch (error) {
      ctx.logger.warn(
        'kinship-bridge: kinship/tool-auth listener failed: %s',
        error instanceof Error ? error.message : String(error),
      )
    }
    return toolAuth.view()
  }

  const server: BridgeServerHandle = await startBridgeServer({
    host,
    binding,
    token: tokenState.token,
    hostname: config.host,
    port: config.port,
    version: BRIDGE_VERSION,
    dshVersion,
    bodyLimitBytes: config.bodyLimitBytes,
    logger: ctx.logger,
    paths: () => paths.current(),
    savePaths,
    toolAuth: () => toolAuth.view(),
    saveToolAuth,
  })

  ctx.effect(() => () => server.close(), 'kinship-bridge server')
  ctx.effect(() => ctx.provide('kinshipBridge', {
    port: () => server.port(),
    status: () => binding.snapshot(),
    close: () => server.close(),
    paths: () => paths.current(),
    /**
     * Wake the bound Session with one plain-text message.
     *
     * A sibling plugin runs inside the same harness process but owns no HTTP
     * client, so it needs the send path `POST /v1/session/messages` uses. The
     * Session is resolved through `ensureBoundSession` first, which resumes a
     * Session a harness restart left live-less instead of answering 409.
     *
     * The wake lands on the same next-step boundary as every other Kinship
     * message: a running turn picks it up at its next request instead of
     * waiting for the turn to end, and an idle Session is woken into a turn.
     *
     * @param text - message text; surrounding whitespace is trimmed.
     * @returns the bound Session id and the created message id.
     * @throws {BridgeError} `422 invalid_message` for whitespace-only text, or
     * the 409 `ensureBoundSession` raises when the Session cannot be resolved.
     */
    deliver: async (text: string) => {
      const trimmed = text.trim()
      if (trimmed === '') {
        throw new BridgeError(422, 'invalid_message', 'Delivered text must be a non-empty string.')
      }
      const bound = await ensureBoundSession(binding, host)
      const messageId = bound.session.send(trimmed, { kind: 'bridge', source: 'plan-scheduler' })
      return { sessionId: bound.session.info().id, messageId }
    },
    toolAuth: () => toolAuth.status(),
    notify: input => toolClient.notify(input),
    remind: input => toolClient.remind(input),
    listReminders: () => toolClient.listReminders(),
    dataSourcesStatus: () => toolClient.dataSourcesStatus(),
    tts: input => toolClient.tts(input),
    reportIsolation: (report: IsolationReport) => { isolation.report(report) },
    clearIsolation: (instance: string) => { isolation.clear(instance) },
  }), 'kinship-bridge service')

  // Announce the replayed document once the service can answer for it, so a
  // sibling reacting to the event reads the same paths back without a second
  // source of truth. Siblings mounted later read `paths()` instead.
  if (replayedPaths !== null) emitPaths(paths.current())

  const offCreated = ctx.on('agent/created', () => {
    reconcile()
    return undefined
  })
  const offDisposed = ctx.on('agent/disposed', () => {
    reconcile()
    return undefined
  })
  ctx.effect(() => () => {
    offCreated()
    offDisposed()
  }, 'kinship-bridge agent listeners')

  /**
   * Startup rehydration: a restart leaves the agent registry empty while the
   * durable binding still names the last Kinship Session. The optional
   * `sessionController` service resumes that Session exactly like opening it
   * in the dsh Web UI, so the Kinship backend needs no manual step after a
   * restart. The attempt is fire-and-forget: without the service, with no
   * binding, or on failure the bridge keeps its previous behavior.
   */
  let startupRehydrationStarted = false
  ctx.inject(['sessionController'], () => {
    // A replaced/reloaded service must not resume the same Session again.
    if (startupRehydrationStarted) return
    startupRehydrationStarted = true
    void ensureBoundSession(binding, host).then(
      (bound) => {
        ctx.logger.info('kinship-bridge: bound session %s rehydrated after restart', bound.id)
      },
      (error: unknown) => {
        const message = error instanceof Error ? error.message : String(error)
        if (
          error instanceof BridgeError &&
          (error.code === 'no_kinship_session' || error.code === 'bound_session_missing')
        ) {
          ctx.logger.info('kinship-bridge: startup session rehydration skipped: %s', message)
          return
        }
        ctx.logger.warn('kinship-bridge: startup session rehydration failed: %s', message)
      },
    )
  })

  const configView = (): UiConfigView => ({
    host: config.host,
    port: config.port,
    tokenEnv: config.tokenEnv,
    tokenFile: config.tokenFile,
    policy: config.policy,
    sessionId: config.sessionId,
    rebindOnMissing: config.rebindOnMissing,
    bodyLimitBytes: config.bodyLimitBytes,
  })

  /**
   * The dsh Web panel talks to this plugin over the Connection's authenticated
   * Fetch channel, so it exists only in compositions that serve the web client.
   * Saving configuration needs `configEditor`; without it the page stays
   * read-only instead of pretending to save.
   */
  ctx.inject(['connection'], (scope) => {
    installUiRoutes(scope, {
      host,
      binding,
      bridge: () => ({ host: config.host, port: server.port(), version: BRIDGE_VERSION, dsh: dshVersion }),
      config: configView,
      editable: () => {
        const editor = scope.get('configEditor')
        const entry = ctx.fiber.entry
        if (editor === undefined || entry === undefined) return false
        try {
          return editor.entries().includes(entry)
        } catch {
          return false
        }
      },
      tokenInfo: () => tokenInfoOf(tokenState),
      token: (action) => {
        if (action === 'reveal') return { token: tokenState.token, info: tokenInfoOf(tokenState) }
        const rotated = rotateToken(ctx, tokenState)
        server.setToken(rotated.token)
        tokenState = rotated
        return { token: rotated.token, info: tokenInfoOf(rotated) }
      },
      saveConfig: async (next) => {
        const editor = scope.get('configEditor')
        const entry = ctx.fiber.entry
        if (editor === undefined || entry === undefined) {
          throw new UiError(409, 'config_read_only', 'This deployment has no configuration editor for the bridge row.')
        }
        const candidate: Record<string, unknown> = { ...next }
        try {
          await editor.edit(entry, () => candidate)
        } catch (error) {
          throw new UiError(
            400,
            'save_failed',
            error instanceof Error ? error.message : String(error),
          )
        }
      },
      bind: (sessionId) => binding.bind(sessionId, host),
      isolation: () => isolation.current(),
    })
    ctx.logger.info('kinship-bridge: panel API registered on /api/kinship/ui')
  })

  ctx.logger.info(
    'kinship-bridge: listening on http://%s:%s (policy=%s)',
    config.host,
    String(server.port()),
    config.policy,
  )
  if (binding.snapshot().status === 'unbound') {
    ctx.logger.info('kinship-bridge: no kinship session bound yet')
  }
}
