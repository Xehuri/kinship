// 假 PC 采集端 fixture（stdio JSON-RPC 版）。
// 生成一个 fixture 根目录：runtime/python.exe（指向假引擎的启动脚本）+ app/pc_sensor_app.py 占位。
// 桌面端通过 AXEUH_PC_SENSOR_ROOT 指向该根目录，即可像真实内置采集端一样被 supervisor 拉起。
import { spawn } from 'node:child_process'
import {
  chmodSync,
  existsSync,
  mkdirSync,
  mkdtempSync,
  readFileSync,
  rmSync,
  writeFileSync,
} from 'node:fs'
import { tmpdir } from 'node:os'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'

const FIXTURE_DIR = dirname(fileURLToPath(import.meta.url))
export const ENGINE_PATH = join(FIXTURE_DIR, 'fake-sensor-engine.mjs')
const DEFAULT_BACKEND_TOKEN = 'fixture-backend-token'

function readJson(path, fallback) {
  try {
    return JSON.parse(readFileSync(path, 'utf8'))
  } catch {
    return fallback
  }
}

function readRequestsFile(path) {
  if (!existsSync(path)) return []
  const requests = []
  for (const line of readFileSync(path, 'utf8').split('\n')) {
    const trimmed = line.trim()
    if (trimmed.length === 0) continue
    try {
      const parsed = JSON.parse(trimmed)
      if (typeof parsed === 'object' && parsed !== null) requests.push(parsed)
    } catch {
      // 半行写入时忽略
    }
  }
  return requests
}

function sleep(ms) {
  return new Promise((resolve) => {
    setTimeout(resolve, ms)
  })
}

function spawnFakeEngine(root, stateDir, env, engines) {
  const child = spawn(
    process.execPath,
    [
      ENGINE_PATH,
      '--stdio',
      '--data-dir',
      join(root, 'data'),
      '--parent-pid',
      String(process.pid),
    ],
    {
      cwd: join(root, 'app'),
      env: { ...process.env, ...env },
      stdio: ['pipe', 'pipe', 'pipe'],
      windowsHide: true,
    },
  )

  const pending = new Map()
  const listeners = { ready: [], status: [], exit: [] }
  let nextId = 1
  let buffer = ''
  let exited = false
  let resolveReady
  let rejectReady
  let resolveExit
  const ready = new Promise((resolve, reject) => {
    resolveReady = resolve
    rejectReady = reject
  })
  const exitPromise = new Promise((resolve) => {
    resolveExit = resolve
  })

  function rejectPending(reason) {
    for (const [, call] of pending) {
      call.reject(Object.assign(new Error(reason), { code: 'closed' }))
    }
    pending.clear()
  }

  function handleLine(line) {
    const trimmed = line.trim()
    if (trimmed.length === 0) return
    let message
    try {
      message = JSON.parse(trimmed)
    } catch {
      return
    }
    if (typeof message !== 'object' || message === null) return

    if (typeof message.id === 'number') {
      const call = pending.get(message.id)
      if (call === undefined) return
      pending.delete(message.id)
      if (message.ok === true) {
        call.resolve(message.result)
      } else {
        const error = message.error ?? {}
        call.reject(
          Object.assign(new Error(String(error.message ?? '采集引擎调用失败')), {
            code: String(error.code ?? 'internal'),
          }),
        )
      }
      return
    }

    if (typeof message.event === 'string') {
      if (message.event === 'ready') resolveReady(message.data ?? {})
      for (const listener of listeners[message.event] ?? []) listener(message.data)
    }
  }

  child.stdout.setEncoding('utf8')
  child.stdout.on('data', (chunk) => {
    buffer += chunk
    const lines = buffer.split('\n')
    buffer = lines.pop() ?? ''
    for (const line of lines) handleLine(line)
  })
  child.stderr.setEncoding('utf8')
  child.stderr.on('data', () => {
    // 假引擎的 stderr 只用于异常输出，测试不消费
  })
  child.on('error', (error) => {
    rejectReady(error)
    rejectPending(error.message)
  })
  child.on('exit', () => {
    exited = true
    rejectPending('假采集引擎已退出')
    resolveExit()
  })

  function request(method, params = {}) {
    if (exited) {
      return Promise.reject(Object.assign(new Error('假采集引擎已退出'), { code: 'closed' }))
    }
    const id = nextId
    nextId += 1
    return new Promise((resolve, reject) => {
      pending.set(id, { resolve, reject })
      child.stdin.write(`${JSON.stringify({ id, method, params })}\n`)
    })
  }

  const handle = {
    request,
    on(event, listener) {
      const list = listeners[event] ?? []
      list.push(listener)
      listeners[event] = list
      return () => {
        const index = list.indexOf(listener)
        if (index >= 0) list.splice(index, 1)
      }
    },
    waitExit() {
      return exitPromise
    },
    async close() {
      if (!exited) {
        try {
          await request('shutdown')
        } catch {
          // 引擎可能已退出
        }
        await Promise.race([exitPromise, sleep(2000)])
      }
      if (!exited) {
        child.kill()
        await Promise.race([exitPromise, sleep(1000)])
      }
    },
  }
  engines.push(handle)

  return Promise.race([
    ready.then(() => handle),
    sleep(5000).then(() => {
      rejectReady(new Error('假采集引擎未在 5 秒内发出 ready'))
      child.kill()
      throw new Error('假采集引擎未在 5 秒内发出 ready')
    }),
  ]).catch((error) => {
    child.kill()
    throw error
  })
}

export async function startFakeSensor(options = {}) {
  const root = mkdtempSync(join(tmpdir(), 'axeuh-fake-sensor-'))
  const stateDir = join(root, 'state')
  const runtimeDir = join(root, 'runtime')
  const appDir = join(root, 'app')
  mkdirSync(stateDir, { recursive: true })
  mkdirSync(runtimeDir, { recursive: true })
  mkdirSync(appDir, { recursive: true })

  writeFileSync(join(appDir, 'pc_sensor_app.py'), '# 假采集引擎占位（e2e fixture）\n', 'utf8')
  const pythonExe = join(runtimeDir, 'python.exe')
  writeFileSync(
    pythonExe,
    `#!/bin/sh\nexec "${process.execPath}" "${ENGINE_PATH}" "$@"\n`,
    'utf8',
  )
  chmodSync(pythonExe, 0o755)

  const env = {
    AXEUH_PC_SENSOR_ROOT: root,
    AXEUH_FAKE_SENSOR_STATE_DIR: stateDir,
    AXEUH_FAKE_SENSOR_INSTANCE_ID: options.instanceId ?? 'fixture-instance',
    AXEUH_FAKE_SENSOR_AGENT_ID: options.agentId ?? 'fixture-agent',
    AXEUH_FAKE_SENSOR_AGENT_NAME: options.agentName ?? 'Fixture PC',
    AXEUH_FAKE_SENSOR_BACKEND_TOKEN: options.backendToken ?? DEFAULT_BACKEND_TOKEN,
    AXEUH_FAKE_SENSOR_LOGGED_IN: options.loggedIn === false ? '0' : '1',
    // 实时帧推送间隔（毫秒）；传 0 关掉周期事件，只保留静态种子帧。
    ...(options.liveFrameMs === undefined
      ? {}
      : { AXEUH_FAKE_SENSOR_LIVE_FRAME_MS: String(options.liveFrameMs) }),
  }

  const engines = []
  let closed = false

  function readState() {
    const state = readJson(join(stateDir, 'engine-state.json'), {})
    return typeof state === 'object' && state !== null ? state : {}
  }

  return {
    root,
    stateDir,
    env,
    token: 'e2e-sensor-token',
    instanceId: env.AXEUH_FAKE_SENSOR_INSTANCE_ID,
    get requests() {
      return readRequestsFile(join(stateDir, 'requests.jsonl'))
    },
    get config() {
      const state = readState()
      const config = state.config
      return typeof config === 'object' && config !== null ? config : {}
    },
    get stopped() {
      return readState().stopped === true
    },
    setBackendToken(token) {
      writeFileSync(join(stateDir, 'backend-token.txt'), String(token), 'utf8')
    },
    spawnEngine() {
      return spawnFakeEngine(root, stateDir, env, engines)
    },
    async close() {
      if (closed) return
      closed = true
      for (const engine of engines) {
        try {
          await engine.close()
        } catch {
          // 已退出
        }
      }
      rmSync(root, { recursive: true, force: true })
    },
  }
}
