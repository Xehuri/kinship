import type { SpawnOptions } from 'node:child_process'

export interface SensorArgsOptions {
  readonly appScript: string
  readonly dataDir: string
  readonly parentPid: number
}

// 采集引擎以 stdio JSON-RPC 模式运行：不再监听端口，也不再依赖 --silent/--no-tray。
export function buildSensorArgs(options: SensorArgsOptions): string[] {
  return [
    options.appScript,
    '--stdio',
    '--data-dir',
    options.dataDir,
    '--parent-pid',
    String(options.parentPid),
  ]
}

export function buildSensorSpawnOptions(appDir: string): SpawnOptions {
  return {
    cwd: appDir,
    windowsHide: true,
    stdio: ['pipe', 'pipe', 'pipe'],
  }
}
