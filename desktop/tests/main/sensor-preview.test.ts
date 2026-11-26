// @vitest-environment node
import { describe, expect, it } from 'vitest'
import {
  mapPreviewCaptureResult,
  mapPreviewEventPayload,
  mapPreviewFrameDetail,
  mapPreviewFrameImage,
  mapPreviewFrames,
  mapPreviewHistory,
  mapPreviewStatus,
  mapPreviewUia,
  mapPreviewWindows,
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
    // 旧引擎没有 ocr_skip：按空串处理（不显示“未跑 OCR”原因）。
    expect(frame?.ocrSkipReason).toBe('')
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

  it('maps preview.history entries and defaults every missing summary field', () => {
    const history = mapPreviewHistory({
      total: 2,
      capacity: 20,
      frames: [
        {
          id: 'f2',
          ts: '2026-11-18T12:31:00+08:00',
          trigger: 'manual',
          trigger_detail: '',
          process: 'notepad.exe',
          title: '记事本',
          text_source: 'uia',
          text_chars: 5,
          text_head: '摘要头部',
          ocr_engine: 'winsdk',
          ocr_chars: 3,
          ocr_ms: 10,
          elements: 7,
          aligned: false,
          deduped_hits: 2,
          ocr_skip: '文本已够用：0 字（门槛 40 字）',
        },
        { id: 'legacy' },
      ],
    })

    expect(history.total).toBe(2)
    expect(history.capacity).toBe(20)
    expect(history.frames[0]).toEqual({
      id: 'f2',
      ts: '2026-11-18T12:31:00+08:00',
      trigger: 'manual',
      triggerDetail: '',
      process: 'notepad.exe',
      title: '记事本',
      textSource: 'uia',
      textChars: 5,
      textHead: '摘要头部',
      ocrEngine: 'winsdk',
      ocrChars: 3,
      ocrMs: 10,
      elements: 7,
      aligned: false,
      dedupedHits: 2,
      ocrSkipReason: '文本已够用：0 字（门槛 40 字）',
    })
    expect(history.frames[1]).toEqual({
      id: 'legacy',
      ts: '',
      trigger: '',
      triggerDetail: '',
      process: '',
      title: '',
      textSource: '',
      textChars: 0,
      textHead: '',
      ocrEngine: '',
      ocrChars: 0,
      ocrMs: 0,
      elements: 0,
      aligned: true,
      dedupedHits: 0,
      ocrSkipReason: '',
    })
  })

  it('falls back to the frame count when preview.history omits total', () => {
    const history = mapPreviewHistory({ frames: [{ id: 'a' }, { id: 'b' }] })
    expect(history.total).toBe(2)
    expect(history.capacity).toBe(0)

    expect(mapPreviewHistory(undefined)).toEqual({ total: 0, capacity: 0, frames: [] })
    expect(mapPreviewHistory('nope')).toEqual({ total: 0, capacity: 0, frames: [] })
  })

  it('maps a frame detail from a bare record and from a { frame } envelope', () => {
    const record = {
      id: 'f1',
      ts: '2026-11-18T12:30:00+08:00',
      thumb: 'data:image/jpeg;base64,AA',
      width: 1920,
      height: 1080,
      change_ratio: 0.32,
      process: 'chrome.exe',
      title: '页面标题',
      trigger: 'visual_change',
      trigger_detail: 'chrome.exe → Code.exe',
      text_source: 'hybrid',
      text: '正文',
      text_chars: 2,
      text_hash: 'ab12',
      aligned: true,
      deduped_hits: 1,
      uia: { app: 'chrome.exe', title: '页面标题', elements: 128, elapsed_ms: 45 },
      elements_preview: [{ role: 'Document', name: '页面标题', value: '', rect: null, depth: 0 }],
      ocr: { engine: 'winsdk', ms: 10, chars: 3, text: 'OCR' },
      ocr_skip: 'OCR 限流：距上次识别不足 8 秒，本帧跳过',
    }

    const bare = mapPreviewFrameDetail(record)
    expect(bare.id).toBe('f1')
    expect(bare.thumb).toBe('data:image/jpeg;base64,AA')
    expect(bare.changeRatio).toBe(0.32)
    expect(bare.triggerDetail).toBe('chrome.exe → Code.exe')
    expect(bare.textSource).toBe('hybrid')
    expect(bare.text).toBe('正文')
    expect(bare.uia?.elements).toBe(128)
    expect(bare.elementsPreview[0]?.role).toBe('Document')
    expect(bare.ocr?.text).toBe('OCR')
    expect(bare.ocrSkipReason).toBe('OCR 限流：距上次识别不足 8 秒，本帧跳过')

    expect(mapPreviewFrameDetail({ frame: record }).id).toBe('f1')
  })

  it('gives a usable empty detail for a missing preview.frame payload', () => {
    const detail = mapPreviewFrameDetail({})
    expect(detail.id).toBe('')
    expect(detail.thumb).toBe('')
    expect(detail.text).toBe('')
    // 旧引擎缺 aligned 时按已对齐处理
    expect(detail.aligned).toBe(true)
    expect(detail.uia).toBeNull()
    expect(detail.elementsPreview).toEqual([])
    expect(detail.ocr).toBeNull()
    expect(detail.ocrSkipReason).toBe('')
  })

  it('maps the window list and tolerates the non-Windows fallback', () => {
    const windows = mapPreviewWindows({
      available: true,
      detail: '',
      windows: [{ hwnd: 132456, title: '记事本', process: 'notepad.exe', pid: 4242 }],
    })
    expect(windows).toEqual({
      available: true,
      detail: '',
      windows: [{ hwnd: 132456, title: '记事本', process: 'notepad.exe', pid: 4242 }],
    })

    expect(mapPreviewWindows({ available: false, detail: '非 Windows 平台' })).toEqual({
      available: false,
      detail: '非 Windows 平台',
      windows: [],
    })
    expect(mapPreviewWindows({})).toEqual({ available: false, detail: '', windows: [] })
    // 条目里缺字段也不能出现 undefined
    expect(mapPreviewWindows({ windows: [null, 'nope'] }).windows).toEqual([
      { hwnd: 0, title: '', process: '', pid: 0 },
      { hwnd: 0, title: '', process: '', pid: 0 },
    ])
  })

  it('maps the capture result and defaults a legacy envelope', () => {
    expect(mapPreviewCaptureResult({ ok: true, id: 'manual-1', reason: '' })).toEqual({
      ok: true,
      id: 'manual-1',
      reason: '',
    })
    expect(
      mapPreviewCaptureResult({ ok: false, id: '', reason: '隐私进程命中，已跳过' }),
    ).toEqual({ ok: false, id: '', reason: '隐私进程命中，已跳过' })
    expect(mapPreviewCaptureResult({ success: true, id: 'x' })).toEqual({
      ok: true,
      id: 'x',
      reason: '',
    })
    expect(mapPreviewCaptureResult(undefined)).toEqual({ ok: false, id: '', reason: '' })
  })

  it('maps the preview.frame event payload exactly like a history entry', () => {
    const payload = mapPreviewEventPayload({
      id: 'live-3',
      ts: '2026-11-18T12:40:00+08:00',
      trigger: 'window_focus',
      process: 'Code.exe',
      title: 'Kinship desktop',
      text_source: 'ocr',
      text_chars: 12,
      text_head: '实时摘要',
      ocr_engine: 'winsdk',
      ocr_chars: 12,
      ocr_ms: 30,
      elements: 4,
      deduped_hits: 0,
    })
    expect(payload.id).toBe('live-3')
    expect(payload.trigger).toBe('window_focus')
    expect(payload.textHead).toBe('实时摘要')
    expect(payload.ocrEngine).toBe('winsdk')
    expect(payload.aligned).toBe(true)
    expect(mapPreviewEventPayload(null).id).toBe('')
  })

  it('maps max_frames and the extra counters from preview.status', () => {
    const status = mapPreviewStatus({
      max_frames: 40,
      counters: {
        frames: 3,
        frame_total: 19,
        uia_texts: 7,
        deduped_frames: 2,
        skipped_privacy: 1,
      },
    })
    expect(status.maxFrames).toBe(40)
    expect(status.counters.frameTotal).toBe(19)
    expect(status.counters.uiaTexts).toBe(7)
    expect(status.counters.dedupedFrames).toBe(2)
    expect(status.counters.skippedPrivacy).toBe(1)
  })

  it('leaves maxFrames undefined and every counter at 0 for a legacy engine', () => {
    const status = mapPreviewStatus({})
    expect(status.maxFrames).toBeUndefined()
    expect(status.counters).toEqual({
      frames: 0,
      skippedFrames: 0,
      ocrTexts: 0,
      clipboardItems: 0,
      appEvents: 0,
      activityMinutes: 0,
      frameTotal: 0,
      uiaTexts: 0,
      dedupedFrames: 0,
      skippedPrivacy: 0,
    })
  })

  it('maps maxFrames to the engine max_frames patch key', () => {
    expect(toPreviewConfigPatch({ maxFrames: 12 })).toEqual({ max_frames: 12 })
    expect(toPreviewConfigPatch({ maxFrames: undefined })).toEqual({})
  })

  it('maps status.upload and only sets it when the engine provides the group', () => {
    // 旧引擎没有 upload 组：不设置字段（渲染层据此隐藏上传分组）。
    expect(mapPreviewStatus({}).upload).toBeUndefined()
    expect(mapPreviewStatus({ upload: 'always' }).upload).toBeUndefined()
    expect(mapPreviewStatus({ upload: null }).upload).toBeUndefined()

    const status = mapPreviewStatus({
      upload: {
        enabled: true,
        enqueued: 42,
        pending: 2,
        last_enqueue_at: '2026-11-25T11:26:21+08:00',
        last_upload_at: '2026-11-25T11:26:00+08:00',
        last_error: '',
        images_enqueued: 3,
        last_image_at: '2026-11-25T11:26:10+08:00',
        images_enabled: true,
        image_quality: 'thumb',
      },
    })
    expect(status.upload).toEqual({
      enabled: true,
      enqueued: 42,
      pending: 2,
      lastEnqueueAt: '2026-11-25T11:26:21+08:00',
      lastUploadAt: '2026-11-25T11:26:00+08:00',
      lastError: '',
      imagesEnqueued: 3,
      lastImageAt: '2026-11-25T11:26:10+08:00',
      uploadImagesEnabled: true,
      uploadImageQuality: 'thumb',
    })

    // 字段缺失或类型不对：给安全默认（false / 0 / 空串），不得抛。
    expect(
      mapPreviewStatus({
        upload: {
          enabled: 'yes',
          enqueued: 'many',
          pending: null,
          images_enqueued: 'many',
          last_image_at: 5,
        },
      }).upload,
    ).toEqual({
      enabled: false,
      enqueued: 0,
      pending: 0,
      lastEnqueueAt: '',
      lastUploadAt: '',
      lastError: '',
      imagesEnqueued: 0,
      lastImageAt: '',
    })
  })

  it('maps the upload config echo and keeps legacy engines capability-safe', () => {
    // 旧引擎没有 images_enabled / image_quality：可选字段不设置（渲染层回落到本地默认）。
    const legacy = mapPreviewStatus({ upload: { enabled: true } }).upload
    expect(legacy?.uploadImagesEnabled).toBeUndefined()
    expect(legacy?.uploadImageQuality).toBeUndefined()

    // 正常回显：开关布尔原样，质量只认 thumb，其余已给出的取值一律归默认 full。
    const echoed = mapPreviewStatus({
      upload: { images_enabled: false, image_quality: 'full' },
    }).upload
    expect(echoed?.uploadImagesEnabled).toBe(false)
    expect(echoed?.uploadImageQuality).toBe('full')
    expect(
      mapPreviewStatus({ upload: { image_quality: 'thumb' } }).upload?.uploadImageQuality,
    ).toBe('thumb')

    // 非法质量（拼写不符 / 大小写不符 / 非字符串）归默认 full（契约 §2.1）。
    expect(
      mapPreviewStatus({ upload: { image_quality: 'original' } }).upload?.uploadImageQuality,
    ).toBe('full')
    expect(
      mapPreviewStatus({ upload: { image_quality: 'THUMB' } }).upload?.uploadImageQuality,
    ).toBe('full')
    expect(mapPreviewStatus({ upload: { image_quality: 42 } }).upload?.uploadImageQuality).toBe(
      'full',
    )

    // images_enabled 只接受布尔：非布尔不设置，坏引擎不会被误判成支持截图上传。
    expect(
      mapPreviewStatus({ upload: { images_enabled: 'yes' } }).upload?.uploadImagesEnabled,
    ).toBeUndefined()
  })

  it('maps uploadImagesEnabled / uploadImageQuality to the engine patch keys', () => {
    expect(toPreviewConfigPatch({ uploadImagesEnabled: true })).toEqual({
      upload_images_enabled: true,
    })
    expect(toPreviewConfigPatch({ uploadImagesEnabled: false })).toEqual({
      upload_images_enabled: false,
    })
    expect(toPreviewConfigPatch({ uploadImageQuality: 'full' })).toEqual({
      upload_image_quality: 'full',
    })
    expect(toPreviewConfigPatch({ uploadImageQuality: 'thumb' })).toEqual({
      upload_image_quality: 'thumb',
    })
    // 与文本上传开关同时下发时键顺序无关、互不覆盖。
    expect(
      toPreviewConfigPatch({
        uploadEnabled: true,
        uploadImagesEnabled: true,
        uploadImageQuality: 'thumb',
      }),
    ).toEqual({
      upload_enabled: true,
      upload_images_enabled: true,
      upload_image_quality: 'thumb',
    })
    expect(
      toPreviewConfigPatch({ uploadImagesEnabled: undefined, uploadImageQuality: undefined }),
    ).toEqual({})
  })

  it('maps uploadEnabled to the engine upload_enabled patch key', () => {
    expect(toPreviewConfigPatch({ uploadEnabled: true })).toEqual({ upload_enabled: true })
    expect(toPreviewConfigPatch({ uploadEnabled: false })).toEqual({ upload_enabled: false })
    expect(toPreviewConfigPatch({ uploadEnabled: undefined })).toEqual({})
  })

  it('maps the OCR trigger config from preview.status', () => {
    const status = mapPreviewStatus({
      ocr: {
        selected: 'auto',
        engines: [],
        trigger: {
          mode: 'always',
          min_chars: 120,
          min_lines: 5,
          force_processes: [' chrome.exe ', '', 'Code.exe'],
        },
      },
    })
    expect(status.ocr?.trigger).toEqual({
      mode: 'always',
      minChars: 120,
      minLines: 5,
      forceProcesses: ['chrome.exe', 'Code.exe'],
    })

    // trigger 缺字段时走契约默认值（auto / 0 / 7 / 空列表）。
    expect(mapPreviewStatus({ ocr: { trigger: {} } }).ocr?.trigger).toEqual({
      mode: 'auto',
      minChars: 0,
      minLines: 7,
      forceProcesses: [],
    })
    // 未知 mode 归回 auto；非数组的 force_processes 视为空。
    expect(
      mapPreviewStatus({ ocr: { trigger: { mode: 'sometimes', force_processes: 'x' } } }).ocr
        ?.trigger,
    ).toEqual({ mode: 'auto', minChars: 0, minLines: 7, forceProcesses: [] })

    // 旧引擎没有 trigger：不设字段（渲染层据此隐藏触发条件控件）。
    expect(mapPreviewStatus({ ocr: { engines: [] } }).ocr?.trigger).toBeUndefined()
    expect(mapPreviewStatus({ ocr: { trigger: 'auto' } }).ocr?.trigger).toBeUndefined()
    expect(mapPreviewStatus({}).ocr).toBeUndefined()
  })

  it('maps the four OCR trigger patch keys to engine snake_case', () => {
    expect(
      toPreviewConfigPatch({
        ocrTriggerMode: 'always',
        ocrMinChars: 120,
        ocrMinLines: 3,
        ocrForceProcesses: [' chrome.exe ', 'Code.exe', '', '   '],
      }),
    ).toEqual({
      ocr_trigger_mode: 'always',
      ocr_min_chars: 120,
      ocr_min_lines: 3,
      ocr_force_processes: ['chrome.exe', 'Code.exe'],
    })

    // 空数组是合法值：只用内置终端名单。
    expect(toPreviewConfigPatch({ ocrForceProcesses: [] })).toEqual({
      ocr_force_processes: [],
    })
    // 映射层再兜一次最多 20 项。
    const many = Array.from({ length: 30 }, (_, index) => `app-${index}.exe`)
    expect(toPreviewConfigPatch({ ocrForceProcesses: many })).toEqual({
      ocr_force_processes: many.slice(0, 20),
    })
    expect(toPreviewConfigPatch({})).toEqual({})
  })

  it('maps ocr_skip on the preview.frame event payload', () => {
    expect(
      mapPreviewEventPayload({
        id: 'live-9',
        ocr_skip: '文本已够用：19 字（门槛 40 字）',
      }).ocrSkipReason,
    ).toBe('文本已够用：19 字（门槛 40 字）')
    expect(mapPreviewEventPayload({ id: 'live-9' }).ocrSkipReason).toBe('')
  })
})
