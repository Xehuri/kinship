// @vitest-environment node
import { describe, expect, it } from 'vitest'
import {
  buildSensorArgs,
  buildSensorSpawnOptions,
} from '../../src/main/lib/sensor-command'

describe('buildSensorArgs', () => {
  it('runs the bundled engine in stdio mode without port or tray flags', () => {
    const args = buildSensorArgs({
      appScript: 'C:\\app\\pc_sensor_app.py',
      dataDir: 'C:\\Users\\user\\AppData\\Roaming\\Axeuh Health\\pc-sensor',
      parentPid: 4321,
    })

    expect(args).toEqual([
      'C:\\app\\pc_sensor_app.py',
      '--stdio',
      '--data-dir',
      'C:\\Users\\user\\AppData\\Roaming\\Axeuh Health\\pc-sensor',
      '--parent-pid',
      '4321',
    ])
    expect(args).not.toContain('--silent')
    expect(args).not.toContain('--no-tray')
    expect(args).not.toContain('--port')
  })
})

describe('buildSensorSpawnOptions', () => {
  it('runs from the app directory with a piped stdio channel', () => {
    expect(buildSensorSpawnOptions('C:\\app')).toEqual({
      cwd: 'C:\\app',
      windowsHide: true,
      stdio: ['pipe', 'pipe', 'pipe'],
    })
  })
})
