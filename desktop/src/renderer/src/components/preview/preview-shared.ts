import type {
  PreviewElementRect,
  PreviewFrame,
  PreviewFrameSummary,
  PreviewOcrEngine,
  PreviewSourceKey,
  PreviewStatus,
  PreviewUiaNode,
  PreviewWindowEntry,
} from '../../../../shared/types'

/** 六个数据源开关的固定顺序与文案（「采集设置」面板按此渲染）。 */
export interface PreviewSourceItem {
  readonly key: PreviewSourceKey
  readonly label: string
  readonly hint: string
}

export const PREVIEW_SOURCE_ITEMS: readonly PreviewSourceItem[] = [
  { key: 'screen', label: '屏幕帧', hint: '定时截取屏幕，只保留变化较大的帧。' },
  { key: 'ocr', label: 'OCR 文本', hint: '识别屏幕上的文字，用于本机预览。' },
  {
    key: 'uia',
    label: 'UI Automation',
    hint: '读取窗口的可访问性树，作为结构化文本的首选来源。',
  },
  { key: 'apps', label: '应用时长', hint: '记录前台应用与窗口标题的停留时长。' },
  { key: 'clipboard', label: '剪贴板', hint: '记录本机复制的文本，关闭后不再读取。' },
  { key: 'activity', label: '活跃度', hint: '按分钟记录键鼠活跃时长与当前空闲秒数。' },
]

/** 数据预览分区的七个标签；顺序即标签栏渲染顺序。 */
export type PreviewTabKey =
  | 'history'
  | 'detail'
  | 'ocr'
  | 'apps'
  | 'clipboard'
  | 'activity'
  | 'settings'

export interface PreviewTabItem {
  readonly key: PreviewTabKey
  readonly label: string
}

export const PREVIEW_TABS: readonly PreviewTabItem[] = [
  { key: 'history', label: '采集历史' },
  { key: 'detail', label: '记录详情' },
  { key: 'ocr', label: 'OCR 文本' },
  { key: 'apps', label: '应用时长' },
  { key: 'clipboard', label: '剪贴板' },
  { key: 'activity', label: '活跃度' },
  { key: 'settings', label: '采集设置' },
]

/** 三个辅助数据面板（应用时长 / 剪贴板 / 活跃度），也是顶层标签的一部分。 */
export type PreviewAuxTabKey = 'apps' | 'clipboard' | 'activity'

/** 工具条计数行的一项（帧 / OCR / 结构化 / 合并 / 跳过）。 */
export interface PreviewCounterItem {
  readonly key: string
  readonly label: string
  readonly value: string
  readonly hint?: string
}

/**
 * 能力探测字段：引擎/桌面桥版本较旧时可能整块缺失，界面按缺失降级。
 * - `maxFrames`：环形缓冲容量（保留帧数）。
 * - `counters.frameTotal`：累计采集帧数（`frames` 是当前保存量）。
 * - `counters.uiaTexts`：结构化文本帧数。
 * - `counters.dedupedFrames`：去重合并命中次数。
 * - `counters.skippedPrivacy`：隐私门跳过次数。
 */
export interface PreviewCounterExtras {
  readonly frameTotal?: number
  readonly uiaTexts?: number
  readonly dedupedFrames?: number
  readonly skippedPrivacy?: number
}

/** 读取状态时附加能力探测字段的视图类型（与 `PreviewStatus` 结构兼容）。 */
export type PreviewStatusView = PreviewStatus & {
  readonly maxFrames?: number
  readonly counters: PreviewStatus['counters'] & PreviewCounterExtras
}

/** 上传状态视图（`status.upload`）；旧引擎缺失整块，界面按不支持隐藏。 */
export type PreviewUploadStatusView = NonNullable<PreviewStatus['upload']>

/** 历史摘要里附带的文本摘要（新引擎提供，旧引擎缺失）。 */
export type PreviewFrameSummaryView = PreviewFrameSummary & {
  readonly textHead?: string
}

/** 历史列表视图（摘要数组；字段缺失时按空处理）。 */
export interface PreviewHistoryView {
  readonly total: number
  readonly capacity: number
  readonly frames: readonly PreviewFrameSummaryView[]
}

export function statusViewOf(status: PreviewStatus | null): PreviewStatusView | null {
  return status as PreviewStatusView | null
}

const TRIGGER_LABELS: Readonly<Record<string, string>> = {
  app_switch: '应用切换',
  window_focus: '窗口焦点',
  clipboard: '剪贴板',
  typing_pause: '输入停顿',
  visual_change: '画面变化',
  idle: '空闲兜底',
  manual: '手动',
}

const TEXT_SOURCE_LABELS: Readonly<Record<string, string>> = {
  uia: '可访问性树',
  ocr: 'OCR',
  hybrid: '混合',
  none: '无',
}

export function triggerLabel(trigger?: string): string {
  const key = typeof trigger === 'string' ? trigger : ''
  return TRIGGER_LABELS[key] ?? (key.length > 0 ? key : '未知')
}

export function textSourceLabel(source?: string): string {
  const key = typeof source === 'string' ? source : ''
  return TEXT_SOURCE_LABELS[key] ?? (key.length > 0 ? key : '未知')
}

export function truncateText(text: string, max: number): string {
  if (max <= 0) return ''
  if (text.length <= max) return text
  return `${text.slice(0, max)}…`
}

/** 历史行的时间只到秒（HH:MM:SS）。 */
export function formatClock(value?: string): string {
  if (!value) return '—'
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return value
  const pad = (part: number): string => String(part).padStart(2, '0')
  return `${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(date.getSeconds())}`
}

export function formatPercent(value: number): string {
  if (!Number.isFinite(value)) return '—'
  const ratio = Math.max(0, Math.min(1, value))
  return `${Math.round(ratio * 100)}%`
}

export function formatSeconds(value: number): string {
  if (!Number.isFinite(value) || value <= 0) return '0 秒'
  const total = Math.round(value)
  const hours = Math.floor(total / 3600)
  const minutes = Math.floor((total % 3600) / 60)
  const seconds = total % 60
  if (hours > 0) return `${hours} 小时 ${minutes} 分`
  if (minutes > 0) return `${minutes} 分 ${seconds} 秒`
  return `${seconds} 秒`
}

export function formatRect(rect: PreviewElementRect | null): string {
  if (rect === null) return '—'
  return `[${rect[0]}, ${rect[1]}, ${rect[2]}, ${rect[3]}]`
}

/** 帧文本字符数：优先引擎给的 textChars，旧帧回退到文本长度。 */
export function frameTextChars(frame: PreviewFrame): number {
  if (typeof frame.textChars === 'number' && Number.isFinite(frame.textChars)) {
    return frame.textChars
  }
  return frameText(frame).length
}

export function frameText(frame: PreviewFrame): string {
  return typeof frame.text === 'string' ? frame.text : ''
}

export function frameTextHash(frame: PreviewFrame): string {
  return typeof frame.textHash === 'string' ? frame.textHash : ''
}

export function frameTriggerDetail(frame: PreviewFrame): string {
  return typeof frame.triggerDetail === 'string' ? frame.triggerDetail : ''
}

export function frameDedupedHits(frame: PreviewFrame): number {
  if (typeof frame.dedupedHits === 'number' && Number.isFinite(frame.dedupedHits)) {
    return frame.dedupedHits
  }
  return 0
}

export function frameAligned(frame: PreviewFrame): boolean | undefined {
  return typeof frame.aligned === 'boolean' ? frame.aligned : undefined
}

export function frameOcrSummary(frame: PreviewFrame): string {
  if (frame.ocr === null) return '无 OCR 数据'
  const chars = typeof frame.ocr.chars === 'number' ? frame.ocr.chars : 0
  const ms = typeof frame.ocr.ms === 'number' ? frame.ocr.ms : 0
  return `${chars} 字 · ${ms} ms`
}

/** 元素预览最多 40 行（引擎侧上限），界面不再二次放大。 */
export function frameElements(frame: PreviewFrame): readonly PreviewUiaNode[] {
  const nodes = frame.elementsPreview
  return nodes === undefined ? [] : nodes.slice(0, 40)
}

export function frameElementCount(frame: PreviewFrame): number {
  const uia = frame.uia
  if (uia !== null && uia !== undefined && typeof uia.elements === 'number') return uia.elements
  return frameElements(frame).length
}

export function ocrEngineLabel(engine: PreviewOcrEngine): string {
  const label = engine.label.length > 0 ? engine.label : engine.id
  if (engine.available) return label
  const reason = engine.detail.trim().length > 0 ? engine.detail.trim() : '原因未知'
  return `${label}（不可用：${reason}）`
}

export function summaryTextHead(item: PreviewFrameSummaryView): string {
  return typeof item.textHead === 'string' ? item.textHead.trim() : ''
}

/** 窗口选项文案：`进程名 · 标题`，标题截断到 60 字。 */
export function windowLabel(entry: PreviewWindowEntry): string {
  const process = entry.process.length > 0 ? entry.process : '未知进程'
  const title = entry.title.trim().length > 0 ? truncateText(entry.title.trim(), 60) : '无窗口标题'
  return `${process} · ${title}`
}

/**
 * 是否是 Kinship 桌面端自己的窗口：进程名含 Kinship，或没有 `.exe` 后缀
 * （Electron 窗口常见）。这类窗口仍允许选择，只加「本应用」标注。
 */
export function isSelfWindow(entry: PreviewWindowEntry): boolean {
  const process = entry.process.trim()
  if (process.toLowerCase().includes('kinship')) return true
  const lower = process.toLowerCase()
  return lower.length > 0 && !lower.endsWith('.exe')
}

/** UIA 测试结果的节点表：按「角色 | 名称 | 矩形 | 深度」逐行拼成纯文本。 */
export function uiaNodeLines(nodes: readonly PreviewUiaNode[]): string {
  const header = '角色 | 名称 | 矩形 | 深度'
  const rows = nodes.map((node, index) => {
    const role = node.role.length > 0 ? node.role : '—'
    const name = node.name.length > 0 ? truncateText(node.name, 120) : '—'
    return `${index + 1}. ${role} | ${name} | ${formatRect(node.rect)} | ${node.depth}`
  })
  return [header, ...rows].join('\n')
}
