// @vitest-environment node
import { describe, expect, it } from 'vitest'
import {
  mapPreviewFrameImage,
  mapPreviewFrames,
  mapPreviewStatus,
  mapPreviewUia,
  toPreviewConfigPatch,
} from '../../src/main/lib/sensor-preview'
import type { PreviewConfigPatch } from '../../src/shared/types'

// 这些用例守护「引擎缺字段/字段类型不对也不得抛」的防御约定（契约 v2 §3/§4）。
describe('sensor-preview mapping', () => {
  it('fills every source key when the engine omits sources', () => {
    const status = mapPreviewStatus({})
    expect(status.sources).toEqual({
      screen: { enabled: false, available: false },
      ocr: { enabled: false, available: false },
      uia: { enabled: false, available: false },
      apps: { enabled: false, available: false },
      clipboard: { enabled: false, available: false },
      activity: { enabled: false, available: false },
    })
    expect(status.uia).toBeUndefined()
    expect(status.ocr).toBeUndefined()
    expect(status.captureMode).toBeUndefined()
    expect(status.minIntervalSeconds).toBeUndefined()
  })

  it('tolerates non-object engine payloads', () => {
    for (const raw of [null, undefined, 42, 'nope', [], true]) {
      const status = mapPreviewStatus(raw)
      expect(status.enabled).toBe(false)
      expect(mapPreviewFrames(raw).frames).toEqual([])
      expect(mapPreviewUia(raw).error.length).toBeGreaterThan(0)
    }
  })

  it('maps a legacy frame by defaulting every v2 field', () => {
    const frames = mapPreviewFrames({
      total: 1,
      frames: [
        {
          id: 'f1',
          ts: '2026-11-18T12:30:00+08:00',
          thumb: 'data:,',
          width: 800,
          height: 600,
          change_ratio: 0.1,
          process: 'chrome.exe',
          title: '旧帧',
        },
      ],
    })
    const frame = frames.frames[0]
    expect(frame?.trigger).toBe('')
    expect(frame?.triggerDetail).toBe('')
    expect(frame?.textSource).toBe('')
    expect(frame?.text).toBe('')
    expect(frame?.textChars).toBe(0)
    expect(frame?.textHash).toBe('')
    // 旧引擎没有 aligned：默认已对齐，避免误报“焦点已变”。
    expect(frame?.aligned).toBe(true)
    expect(frame?.dedupedHits).toBe(0)
    expect(frame?.uia).toBeNull()
    expect(frame?.elementsPreview).toEqual([])
    expect(frame?.ocr).toBeNull()
  })

  it('rejects malformed UIA nodes and rects without throwing', () => {
    const frames = mapPreviewFrames({
      frames: [
        {
          id: 'f1',
          elements_preview: [
            { role: 'Button', name: 'ok', value: '', rect: [0, 0, 10, 20], depth: 1 },
            { role: 'Bad', rect: [0, 0, 'x', 20] },
            { role: 'Short', rect: [0, 0] },
            null,
            'nope',
          ],
          uia: 'not-an-object',
        },
      ],
    })
    const nodes = frames.frames[0]?.elementsPreview ?? []
    expect(nodes).toHaveLength(5)
    expect(nodes[0]).toEqual({
      role: 'Button',
      name: 'ok',
      value: '',
      rect: [0, 0, 10, 20],
      depth: 1,
    })
    expect(nodes[1]?.rect).toBeNull()
    expect(nodes[1]?.depth).toBe(0)
    expect(nodes[2]?.rect).toBeNull()
    expect(nodes[3]).toEqual({ role: '', name: '', value: '', rect: null, depth: 0 })
    expect(nodes[4]?.role).toBe('')
    expect(frames.frames[0]?.uia).toBeNull()
  })

  it('drops OCR engine entries without an id and keeps the rest', () => {
    const status = mapPreviewStatus({
      ocr: {
        selected: 'auto',
        engine: 'winsdk',
        available: true,
        detail: '',
        engines: [
          { id: 'auto', label: '自动', available: true, detail: '', lang: '' },
          { label: '缺少 id', available: true },
          null,
          { id: '  ', label: '空白 id' },
        ],
      },
    })
    expect(status.ocr?.engines).toEqual([
      { id: 'auto', label: '自动', available: true, detail: '', lang: '' },
    ])
  })

  it('maps the uia status and last probe defensively', () => {
    const status = mapPreviewStatus({
      uia: {
        selected: 'uiautomation',
        available: false,
        detail: 'UIA 读取超时（1500 ms），已隔离第 2 次',
        last: {
          app: 'chrome.exe',
          elements: 'many',
          elapsed_ms: 'nope',
          detail: '采集过程中焦点变化，文本已丢弃',
        },
      },
    })
    expect(status.uia?.available).toBe(false)
    expect(status.uia?.detail).toContain('已隔离')
    expect(status.uia?.last).toEqual({
      app: 'chrome.exe',
      title: '',
      url: '',
      elements: 0,
      chars: 0,
      elapsedMs: 0,
      error: '',
      detail: '采集过程中焦点变化，文本已丢弃',
    })
  })

  it('reads an envelope UIA snapshot from preview.uia.test', () => {
    const snapshot = mapPreviewUia({
      ok: true,
      snapshot: {
        app: 'chrome.exe',
        title: '标题',
        url: 'https://x',
        hwnd: 1,
        window_rect: [0, 0, 10, 20],
        elements: 2,
        chars: 30,
        truncated: true,
        elapsed_ms: 46,
        text_hash: 'h',
        error: '',
        text: '文',
        nodes: [
          { role: 'Document', name: '标题', value: '', rect: [0, 0, 10, 20], depth: 0 },
        ],
      },
    })
    expect(snapshot.app).toBe('chrome.exe')
    expect(snapshot.hwnd).toBe(1)
    expect(snapshot.windowRect).toEqual([0, 0, 10, 20])
    expect(snapshot.truncated).toBe(true)
    expect(snapshot.nodes[0]?.role).toBe('Document')
  })

  it('uses the engine error when the snapshot is missing', () => {
    expect(mapPreviewUia({ ok: false, error: 'UIA 不可用', detail: '未装' }).error).toBe(
      'UIA 不可用',
    )
    expect(mapPreviewUia({ ok: false, detail: '只有细节' }).error).toBe('只有细节')
    expect(mapPreviewUia({ ok: false }).error).toBe('UI Automation 读取失败')
  })

  it('reports a readable error for an empty envelope', () => {
    expect(mapPreviewUia({}).error).toBe('采集引擎未返回 UIA 快照')
  })

  it('maps camelCase config patches to contract snake_case keys', () => {
    expect(
      toPreviewConfigPatch({
        enabled: true,
        intervalSeconds: 60,
        minIntervalSeconds: 3,
        captureMode: 'event',
        ocrEngine: 'winsdk',
        ocrLang: '',
        ocrScale: 0,
        privacySkipProcesses: ['KeePass.exe'],
        sources: { screen: true, uia: false },
      }),
    ).toEqual({
      enabled: true,
      interval_seconds: 60,
      min_interval_seconds: 3,
      capture_mode: 'event',
      ocr_engine: 'winsdk',
      ocr_lang: '',
      ocr_scale: 0,
      privacy: { skip_processes: ['KeePass.exe'] },
      sources: { screen: true, uia: false },
    })
  })

  it('drops source keys outside the contract whitelist', () => {
    const patch = toPreviewConfigPatch({
      sources: { screen: true, bogus: true },
    } as unknown as PreviewConfigPatch)
    expect(patch).toEqual({ sources: { screen: true } })
  })

  it('keeps the frame image mime whitelist default', () => {
    expect(mapPreviewFrameImage({})).toEqual({ id: '', mime: 'image/jpeg', base64: '' })
  })
})
