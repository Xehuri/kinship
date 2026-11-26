// @vitest-environment node
import { describe, expect, it } from 'vitest'
import {
  clampPreviewHistoryLimit,
  clampPreviewWindowsLimit,
  normalizePreviewFrameId,
  normalizePreviewPatch,
  normalizePreviewUiaTestOptions,
  resolveTransportServerUrl,
  validateSensorConfigPatch,
  validateServerUrlInput,
  validateTransportConfig,
} from '../../src/shared/validation'

describe('validateServerUrlInput', () => {
  it('returns the normalized origin for a valid address', () => {
    expect(validateServerUrlInput('example.com')).toEqual({
      ok: true,
      url: 'https://example.com',
    })
  })

  it('explains an empty address', () => {
    expect(validateServerUrlInput('   ')).toEqual({
      ok: false,
      code: 'EMPTY_URL',
      message: '请输入服务器地址',
    })
  })

  it('explains an unsupported scheme', () => {
    expect(validateServerUrlInput('ftp://host')).toEqual({
      ok: false,
      code: 'UNSUPPORTED_SCHEME',
      message: '仅支持 http:// 或 https:// 地址',
    })
  })

  it('explains embedded credentials', () => {
    expect(validateServerUrlInput('https://user:pass@host')).toEqual({
      ok: false,
      code: 'URL_HAS_CREDENTIALS',
      message: '服务器地址不能包含用户名或密码',
    })
  })

  it('explains a base path', () => {
    expect(validateServerUrlInput('https://host/mobile/')).toEqual({
      ok: false,
      code: 'URL_HAS_PATH',
      message: '服务器地址只能包含协议、主机和端口，不能带路径',
    })
  })

  it('uses the generic message for malformed input', () => {
    expect(validateServerUrlInput('https://exa mple.com')).toEqual({
      ok: false,
      code: 'URL_INVALID',
      message: '服务器地址格式不正确',
    })
  })
})

describe('validateSensorConfigPatch', () => {
  it('accepts an empty patch', () => {
    expect(validateSensorConfigPatch({})).toEqual({ ok: true })
  })

  it('accepts an offline collector without credentials', () => {
    expect(
      validateSensorConfigPatch({ agentId: 'desk-01', idleThreshold: 300 }),
    ).toEqual({ ok: true })
  })

  it.each([30, 300, 3600])('accepts idleThreshold %i', (threshold) => {
    expect(validateSensorConfigPatch({ idleThreshold: threshold })).toEqual({ ok: true })
  })

  it.each([0, 29, 3601, 30.5])('rejects idleThreshold %d', (threshold) => {
    expect(validateSensorConfigPatch({ idleThreshold: threshold })).toEqual({
      ok: false,
      message: '无人判定阈值需在 30-3600 秒之间',
    })
  })

  it('validates the trimmed agent id length', () => {
    expect(validateSensorConfigPatch({ agentId: '   ' })).toEqual({
      ok: false,
      message: '设备 ID 需为 1-64 个字符',
    })
    expect(validateSensorConfigPatch({ agentId: 'x'.repeat(64) })).toEqual({ ok: true })
    expect(validateSensorConfigPatch({ agentId: 'x'.repeat(65) })).toEqual({
      ok: false,
      message: '设备 ID 需为 1-64 个字符',
    })
  })

  it('validates the trimmed agent name length', () => {
    expect(validateSensorConfigPatch({ agentName: 'x'.repeat(64) })).toEqual({ ok: true })
    expect(validateSensorConfigPatch({ agentName: 'x'.repeat(65) })).toEqual({
      ok: false,
      message: '设备名称不能超过 64 个字符',
    })
  })

  it('validates an optional password length', () => {
    expect(validateSensorConfigPatch({ password: '' })).toEqual({
      ok: false,
      message: '密码需为 1-256 个字符',
    })
    expect(validateSensorConfigPatch({ password: 'p'.repeat(256) })).toEqual({ ok: true })
    expect(validateSensorConfigPatch({ password: 'p'.repeat(257) })).toEqual({
      ok: false,
      message: '密码需为 1-256 个字符',
    })
  })

  it('validates an optional backend token length', () => {
    expect(validateSensorConfigPatch({ backendToken: '' })).toEqual({
      ok: false,
      message: '后端令牌需为 1-512 个字符',
    })
    expect(validateSensorConfigPatch({ backendToken: 't'.repeat(512) })).toEqual({ ok: true })
    expect(validateSensorConfigPatch({ backendToken: 't'.repeat(513) })).toEqual({
      ok: false,
      message: '后端令牌需为 1-512 个字符',
    })
  })

  it('does not validate the shell-synced serverUrl', () => {
    expect(validateSensorConfigPatch({ serverUrl: 'javascript:alert(1)' })).toEqual({ ok: true })
  })
})

describe('validateTransportConfig', () => {
  it('defaults missing fields to auto mode with no candidates', () => {
    expect(validateTransportConfig({})).toEqual({
      ok: true,
      transport: { mode: 'auto', endpointCandidates: [] },
    })
  })

  it('normalizes candidate origins and keeps the selected endpoint', () => {
    expect(
      validateTransportConfig({
        mode: 'frp',
        endpointCandidates: [
          { name: ' ipv6 ', url: 'https://ipv6.example:8443/', priority: 10 },
          { name: 'frp', url: 'frp.example', priority: 90 },
        ],
        currentEndpoint: ' frp ',
      }),
    ).toEqual({
      ok: true,
      transport: {
        mode: 'frp',
        endpointCandidates: [
          { name: 'ipv6', url: 'https://ipv6.example:8443', priority: 10 },
          { name: 'frp', url: 'https://frp.example', priority: 90 },
        ],
        currentEndpoint: 'frp',
      },
    })
  })

  it('drops a stale current endpoint instead of failing the whole config', () => {
    expect(
      validateTransportConfig({
        mode: 'auto',
        endpointCandidates: [{ name: 'ipv6', url: 'https://ipv6.example', priority: 10 }],
        currentEndpoint: 'missing',
      }),
    ).toEqual({
      ok: true,
      transport: {
        mode: 'auto',
        endpointCandidates: [{ name: 'ipv6', url: 'https://ipv6.example', priority: 10 }],
      },
    })
  })

  it.each([
    [{ mode: 'turbo' }, '传输模式只能是 auto 或 frp'],
    [{ endpointCandidates: {} }, '端点候选必须是数组'],
    [{ endpointCandidates: [{ name: '', url: 'https://host', priority: 1 }] }, '第 1 个端点的名称需为 1-64 个字符'],
    [
      { endpointCandidates: [{ name: 'ipv6', url: 'http://example.com', priority: 1 }] },
      '端点 ipv6 必须使用 https（仅 localhost 允许 http）',
    ],
    [
      {
        endpointCandidates: [
          { name: 'dup', url: 'https://one.example', priority: 1 },
          { name: 'dup', url: 'https://two.example', priority: 2 },
        ],
      },
      '端点名称重复：dup',
    ],
    [
      { endpointCandidates: [{ name: 'ipv6', url: 'https://ipv6.example', priority: 1.5 }] },
      '端点 ipv6 的优先级必须是整数',
    ],
  ])('rejects invalid transport config %#', (value, message) => {
    expect(validateTransportConfig(value)).toEqual({ ok: false, message })
  })
})

describe('resolveTransportServerUrl', () => {
  it('returns the selected candidate url', () => {
    expect(
      resolveTransportServerUrl(
        {
          mode: 'auto',
          endpointCandidates: [
            { name: 'ipv6', url: 'https://ipv6.example:8443', priority: 10 },
            { name: 'frp', url: 'https://frp.example:8443', priority: 90 },
          ],
          currentEndpoint: 'frp',
        },
        'https://server.example',
      ),
    ).toBe('https://frp.example:8443')
  })

  it('falls back to the server url when no endpoint is selected', () => {
    expect(
      resolveTransportServerUrl(
        {
          mode: 'auto',
          endpointCandidates: [{ name: 'ipv6', url: 'https://ipv6.example', priority: 10 }],
        },
        ' https://server.example ',
      ),
    ).toBe('https://server.example')
  })
})

describe('preview IPC input normalizers', () => {
  it('clamps the history limit to 1..60 with a default of 30', () => {
    expect(clampPreviewHistoryLimit(undefined)).toBe(30)
    expect(clampPreviewHistoryLimit('20')).toBe(30)
    expect(clampPreviewHistoryLimit(0)).toBe(1)
    expect(clampPreviewHistoryLimit(-5)).toBe(1)
    expect(clampPreviewHistoryLimit(999)).toBe(60)
    expect(clampPreviewHistoryLimit(12.6)).toBe(13)
  })

  it('clamps the window limit to 1..50 with a default of 20', () => {
    expect(clampPreviewWindowsLimit(undefined)).toBe(20)
    expect(clampPreviewWindowsLimit(0)).toBe(1)
    expect(clampPreviewWindowsLimit(999)).toBe(50)
    expect(clampPreviewWindowsLimit(8)).toBe(8)
  })

  it('accepts only non-empty short frame ids', () => {
    expect(normalizePreviewFrameId(' f1 ')).toBe('f1')
    expect(normalizePreviewFrameId('')).toBeNull()
    expect(normalizePreviewFrameId('   ')).toBeNull()
    expect(normalizePreviewFrameId(42)).toBeNull()
    expect(normalizePreviewFrameId(null)).toBeNull()
    expect(normalizePreviewFrameId('x'.repeat(65))).toBeNull()
  })

  it('normalizes the optional UIA test options', () => {
    expect(normalizePreviewUiaTestOptions(undefined)).toEqual({})
    expect(normalizePreviewUiaTestOptions('nope')).toEqual({})
    expect(normalizePreviewUiaTestOptions({ hwnd: 0, maxElements: 20 })).toEqual({
      hwnd: 0,
      maxElements: 20,
    })
    // hwnd 必须是非负整数，非法值直接丢弃（回落到前台窗口）
    expect(normalizePreviewUiaTestOptions({ hwnd: -1 })).toEqual({})
    expect(normalizePreviewUiaTestOptions({ hwnd: 1.5 })).toEqual({})
    expect(normalizePreviewUiaTestOptions({ hwnd: '1234' })).toEqual({})
    // maxElements 取整并 clamp 1..200（引擎侧 UIA_TEST_NODE_LIMIT_MAX）
    expect(normalizePreviewUiaTestOptions({ maxElements: 0 })).toEqual({ maxElements: 1 })
    expect(normalizePreviewUiaTestOptions({ maxElements: 99999 })).toEqual({
      maxElements: 200,
    })
    expect(normalizePreviewUiaTestOptions({ maxElements: 12.4 })).toEqual({ maxElements: 12 })
  })

  it('whitelists maxFrames in the preview patch and clamps it to 1..60', () => {
    expect(normalizePreviewPatch({ maxFrames: 12, unknown: true })).toEqual({ maxFrames: 12 })
    expect(normalizePreviewPatch({ maxFrames: 0 })).toEqual({ maxFrames: 1 })
    expect(normalizePreviewPatch({ maxFrames: 999 })).toEqual({ maxFrames: 60 })
    expect(normalizePreviewPatch({ maxFrames: 20.6 })).toEqual({ maxFrames: 21 })
    expect(normalizePreviewPatch({ maxFrames: 'lots' })).toEqual({})
  })

  it('whitelists uploadEnabled as a boolean-only preview patch key', () => {
    expect(normalizePreviewPatch({ uploadEnabled: true })).toEqual({ uploadEnabled: true })
    expect(normalizePreviewPatch({ uploadEnabled: false })).toEqual({ uploadEnabled: false })
    // 只接受布尔值：字符串 / 数字 / null 一律丢弃。
    expect(normalizePreviewPatch({ uploadEnabled: 'true' })).toEqual({})
    expect(normalizePreviewPatch({ uploadEnabled: 1 })).toEqual({})
    expect(normalizePreviewPatch({ uploadEnabled: null })).toEqual({})

    // 与其它键组合时互不影响；OCR 数值仍是既定范围（0..4000 / 0..400）。
    expect(
      normalizePreviewPatch({ uploadEnabled: true, ocrMinChars: 0, ocrMinLines: 7, unknown: 1 }),
    ).toEqual({ uploadEnabled: true, ocrMinChars: 0, ocrMinLines: 7 })
  })

  it('whitelists the screenshot upload keys (boolean + quality enum)', () => {
    expect(normalizePreviewPatch({ uploadImagesEnabled: true })).toEqual({
      uploadImagesEnabled: true,
    })
    expect(normalizePreviewPatch({ uploadImagesEnabled: false })).toEqual({
      uploadImagesEnabled: false,
    })
    // 开关只接受布尔值：字符串 / 数字 / null 一律丢弃。
    expect(normalizePreviewPatch({ uploadImagesEnabled: 'true' })).toEqual({})
    expect(normalizePreviewPatch({ uploadImagesEnabled: 1 })).toEqual({})
    expect(normalizePreviewPatch({ uploadImagesEnabled: null })).toEqual({})

    // 质量只接受 full / thumb（大小写敏感），非法值丢弃。
    expect(normalizePreviewPatch({ uploadImageQuality: 'full' })).toEqual({
      uploadImageQuality: 'full',
    })
    expect(normalizePreviewPatch({ uploadImageQuality: 'thumb' })).toEqual({
      uploadImageQuality: 'thumb',
    })
    expect(normalizePreviewPatch({ uploadImageQuality: 'original' })).toEqual({})
    expect(normalizePreviewPatch({ uploadImageQuality: 'FULL' })).toEqual({})
    expect(normalizePreviewPatch({ uploadImageQuality: 1 })).toEqual({})
    expect(normalizePreviewPatch({ uploadImageQuality: null })).toEqual({})

    // 与 uploadEnabled 组合时互不影响；白名单外的键仍丢弃。
    expect(
      normalizePreviewPatch({
        uploadEnabled: true,
        uploadImagesEnabled: true,
        uploadImageQuality: 'thumb',
        unknown: true,
      }),
    ).toEqual({ uploadEnabled: true, uploadImagesEnabled: true, uploadImageQuality: 'thumb' })
  })

  it('whitelists the four OCR trigger keys and clamps the numbers', () => {
    expect(
      normalizePreviewPatch({
        ocrTriggerMode: 'always',
        ocrMinChars: 120,
        ocrMinLines: 3,
        ocrForceProcesses: ['chrome.exe'],
        unknown: true,
      }),
    ).toEqual({
      ocrTriggerMode: 'always',
      ocrMinChars: 120,
      ocrMinLines: 3,
      ocrForceProcesses: ['chrome.exe'],
    })

    // 非法 mode 丢弃；0 是合法值（表示关闭该条判断）。
    expect(normalizePreviewPatch({ ocrTriggerMode: 'sometimes' })).toEqual({})
    expect(normalizePreviewPatch({ ocrTriggerMode: 1 })).toEqual({})
    expect(normalizePreviewPatch({ ocrMinChars: 0, ocrMinLines: 0 })).toEqual({
      ocrMinChars: 0,
      ocrMinLines: 0,
    })

    // 整数 clamp：字符数 0..4000、行数 0..400。
    expect(normalizePreviewPatch({ ocrMinChars: -5, ocrMinLines: -1 })).toEqual({
      ocrMinChars: 0,
      ocrMinLines: 0,
    })
    expect(normalizePreviewPatch({ ocrMinChars: 99999, ocrMinLines: 9999 })).toEqual({
      ocrMinChars: 4000,
      ocrMinLines: 400,
    })
    expect(normalizePreviewPatch({ ocrMinChars: 12.6, ocrMinLines: 2.4 })).toEqual({
      ocrMinChars: 13,
      ocrMinLines: 2,
    })
    expect(normalizePreviewPatch({ ocrMinChars: 'lots', ocrMinLines: null })).toEqual({})
  })

  it('normalizes the OCR force process list', () => {
    // trim、丢弃非字符串/空白/超长项、大小写不敏感去重（保留首次写法）。
    expect(
      normalizePreviewPatch({
        ocrForceProcesses: [
          ' chrome.exe ',
          'CHROME.EXE',
          'Code.exe',
          '',
          '   ',
          42,
          null,
          'x'.repeat(81),
        ],
      }),
    ).toEqual({ ocrForceProcesses: ['chrome.exe', 'Code.exe'] })

    // 80 字符是允许的最长单项。
    expect(normalizePreviewPatch({ ocrForceProcesses: ['y'.repeat(80)] })).toEqual({
      ocrForceProcesses: ['y'.repeat(80)],
    })

    // 空数组合法（只用内置终端名单）；非数组丢弃。
    expect(normalizePreviewPatch({ ocrForceProcesses: [] })).toEqual({ ocrForceProcesses: [] })
    expect(normalizePreviewPatch({ ocrForceProcesses: 'chrome.exe' })).toEqual({})

    // 最多 20 项。
    const many = Array.from({ length: 30 }, (_, index) => `app-${index}.exe`)
    expect(normalizePreviewPatch({ ocrForceProcesses: many })).toEqual({
      ocrForceProcesses: many.slice(0, 20),
    })
  })
})
