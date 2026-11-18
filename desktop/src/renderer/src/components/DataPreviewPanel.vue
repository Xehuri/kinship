<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import {
  Accessibility,
  Activity,
  AppWindow,
  CircleAlert,
  ClipboardList,
  Gauge,
  ImageOff,
  ListTree,
  LoaderCircle,
  RefreshCw,
  ScanEye,
  ScanText,
  ShieldCheck,
  SlidersHorizontal,
  X,
} from 'lucide-vue-next'
import type {
  PreviewActivityBucket,
  PreviewAppRow,
  PreviewCaptureMode,
  PreviewConfigPatch,
  PreviewElementRect,
  PreviewFrame,
  PreviewOcr,
  PreviewOcrEngine,
  PreviewOcrEngineId,
  PreviewSourceKey,
  PreviewStatus,
  PreviewUiaNode,
} from '../../../shared/types'
import { useDataPreview } from '../composables/useDataPreview'
import { formatCount, formatDateTime } from '../lib/format'
import ToggleSwitch from './ToggleSwitch.vue'

const props = withDefaults(
  defineProps<{
    active?: boolean
  }>(),
  {
    active: true,
  },
)

interface SourceItem {
  key: PreviewSourceKey
  label: string
  hint: string
}

const SOURCE_ITEMS: readonly SourceItem[] = [
  { key: 'screen', label: '屏幕帧', hint: '定时截取屏幕，只保留变化较大的帧。' },
  { key: 'ocr', label: 'OCR 文本', hint: '识别屏幕上的文字，用于本机预览。' },
  {
    key: 'uia',
    label: 'UI Automation',
    hint: '读取前台窗口的可访问性树，作为结构化文本的首选来源。',
  },
  { key: 'apps', label: '应用时长', hint: '记录前台应用与窗口标题的停留时长。' },
  { key: 'clipboard', label: '剪贴板', hint: '记录本机复制的文本，关闭后不再读取。' },
  { key: 'activity', label: '活跃度', hint: '按分钟记录键鼠活跃时长与当前空闲秒数。' },
]

interface SourceStatusRow {
  key: PreviewSourceKey
  label: string
  tone: 'ok' | 'neutral' | 'danger'
  badge: string
  detail: string
}

interface OcrEntry {
  readonly frame: PreviewFrame
  readonly ocr: PreviewOcr
}

interface PreviewFormState {
  enabled: boolean
  intervalSeconds: number
  minIntervalSeconds: number
  captureMode: PreviewCaptureMode
  ocrEngine: string
  sources: Record<PreviewSourceKey, boolean>
}

const preview = useDataPreview()
const status = preview.status
const frames = preview.frames
const apps = preview.apps
const clipboard = preview.clipboard
const activity = preview.activity
const statusError = preview.statusError
const framesError = preview.framesError
const appsError = preview.appsError
const clipboardError = preview.clipboardError
const activityError = preview.activityError
const uiaTest = preview.uiaTest
const uiaTestError = preview.uiaTestError
const testingUia = preview.testingUia
const loading = preview.loading
const saving = preview.saving

const form = reactive<PreviewFormState>({
  enabled: false,
  intervalSeconds: 20,
  minIntervalSeconds: 3,
  captureMode: 'event',
  ocrEngine: 'auto',
  sources: {
    screen: false,
    ocr: false,
    uia: false,
    apps: false,
    clipboard: false,
    activity: false,
  },
})
const dirty = ref(false)
const saveMessage = ref('')
const saveTone = ref<'success' | 'danger'>('success')
const ocrEngineMessage = ref('')
const ocrEngineTone = ref<'success' | 'danger'>('success')

const lightboxOpen = ref(false)
const lightboxFrameId = ref('')
const lightboxLabel = ref('')
const lightboxImage = ref('')
const lightboxError = ref('')
const lightboxLoading = ref(false)
const lightboxClose = ref<HTMLButtonElement | null>(null)

watch(
  status,
  (next) => {
    if (next !== null && !dirty.value) seedForm(next)
  },
  { immediate: true },
)

watch(
  () => props.active,
  (active) => {
    if (active) preview.start()
    else preview.stop()
  },
  { immediate: true },
)

onMounted(() => {
  document.addEventListener('keydown', onKeydown)
})

onBeforeUnmount(() => {
  document.removeEventListener('keydown', onKeydown)
})

function seedForm(next: PreviewStatus): void {
  form.enabled = next.enabled
  form.intervalSeconds = next.intervalSeconds
  form.minIntervalSeconds = next.minIntervalSeconds ?? 3
  form.captureMode = next.captureMode === 'interval' ? 'interval' : 'event'
  const selectedEngine = next.ocr?.selected
  form.ocrEngine =
    typeof selectedEngine === 'string' && selectedEngine.length > 0 ? selectedEngine : 'auto'
  for (const item of SOURCE_ITEMS) {
    form.sources[item.key] = next.sources[item.key]?.enabled === true
  }
}

function markDirty(): void {
  dirty.value = true
  saveMessage.value = ''
}

function onEnabledChange(value: boolean): void {
  form.enabled = value
  markDirty()
}

function onSourceChange(key: PreviewSourceKey, value: boolean): void {
  form.sources[key] = value
  markDirty()
}

function buildPatch(): PreviewConfigPatch {
  const patch: PreviewConfigPatch = {
    enabled: form.enabled,
    intervalSeconds: Number(form.intervalSeconds),
    sources: {
      screen: form.sources.screen,
      ocr: form.sources.ocr,
      uia: form.sources.uia,
      apps: form.sources.apps,
      clipboard: form.sources.clipboard,
      activity: form.sources.activity,
    },
  }
  // 旧版引擎不会返回这些字段：只在下发目标认识它们时才带上，避免覆盖未知配置。
  if (status.value?.captureMode !== undefined) patch.captureMode = form.captureMode
  if (status.value?.minIntervalSeconds !== undefined) {
    patch.minIntervalSeconds = Number(form.minIntervalSeconds)
  }
  if (status.value?.ocr !== undefined) {
    patch.ocrEngine = form.ocrEngine as PreviewOcrEngineId
  }
  return patch
}

const intervalLabel = computed(() => (form.captureMode === 'event' ? '空闲兜底间隔' : '采集间隔'))
const intervalError = computed(() => {
  const value = Number(form.intervalSeconds)
  if (!Number.isFinite(value)) return '采集间隔需为数字'
  if (value < 5 || value > 600) return '采集间隔需在 5-600 秒之间'
  return ''
})

const minIntervalError = computed(() => {
  const value = Number(form.minIntervalSeconds)
  if (!Number.isFinite(value)) return '最小间隔需为数字'
  if (value < 1 || value > 60) return '最小间隔需在 1-60 秒之间'
  return ''
})

const canSave = computed(
  () =>
    status.value !== null &&
    !saving.value &&
    intervalError.value.length === 0 &&
    minIntervalError.value.length === 0,
)

const counters = computed(() => {
  const current = status.value
  if (current === null) return []
  return [
    { label: '已采集帧', value: formatCount(current.counters.frames) },
    { label: '跳过帧', value: formatCount(current.counters.skippedFrames) },
    { label: 'OCR 文本', value: formatCount(current.counters.ocrTexts) },
    { label: '应用切换', value: formatCount(current.counters.appEvents) },
    { label: '剪贴板', value: formatCount(current.counters.clipboardItems) },
  ]
})

const sourceStatusRows = computed<SourceStatusRow[]>(() => {
  const current = status.value
  if (current === null) return []
  return SOURCE_ITEMS.map((item) => {
    const source = current.sources[item.key]
    const detail = source.detail !== undefined ? source.detail.trim() : ''
    const engine = source.engine !== undefined ? source.engine.trim() : ''
    if (!source.available) {
      return {
        key: item.key,
        label: item.label,
        tone: 'danger',
        badge: '不可用',
        detail: detail.length > 0 ? detail : '采集端未提供原因',
      }
    }
    if (!source.enabled) {
      return {
        key: item.key,
        label: item.label,
        tone: 'neutral',
        badge: '已关闭',
        detail: detail.length > 0 ? detail : '在采集控制中开启后开始采集。',
      }
    }
    return {
      key: item.key,
      label: item.label,
      tone: 'ok',
      badge: '可用',
      detail: detail.length > 0 ? detail : engine.length > 0 ? `引擎 ${engine}` : '运行正常',
    }
  })
})

const latestFrame = computed<PreviewFrame | null>(() => {
  const list = frames.value?.frames ?? []
  if (list.length === 0) return null
  const sorted = [...list].sort((left, right) => timestampOf(right.ts) - timestampOf(left.ts))
  return sorted[0] ?? null
})

const ocrEntries = computed<OcrEntry[]>(() => {
  const result: OcrEntry[] = []
  for (const frame of frames.value?.frames ?? []) {
    if (frame.ocr !== null) result.push({ frame, ocr: frame.ocr })
  }
  result.sort((left, right) => timestampOf(right.frame.ts) - timestampOf(left.frame.ts))
  return result.slice(0, 6)
})

const todayRows = computed<PreviewAppRow[]>(() => {
  const rows = apps.value?.today ?? []
  return [...rows].sort((left, right) => right.seconds - left.seconds).slice(0, 8)
})

const recentEvents = computed(() =>
  [...(apps.value?.events ?? [])]
    .sort((left, right) => timestampOf(right.ts) - timestampOf(left.ts))
    .slice(0, 10),
)

const clipboardItems = computed(() =>
  [...(clipboard.value?.items ?? [])]
    .sort((left, right) => timestampOf(right.ts) - timestampOf(left.ts))
    .slice(0, 10),
)

const activityBuckets = computed(() => (activity.value?.minutes ?? []).slice(-30))

const activityFirstMinute = computed(() => activityBuckets.value[0]?.minute ?? '')
const activityLastMinute = computed(
  () => activityBuckets.value[activityBuckets.value.length - 1]?.minute ?? '',
)

const ocrEngines = computed<readonly PreviewOcrEngine[]>(() => status.value?.ocr?.engines ?? [])
const ocrActiveEngine = computed(() => {
  const capability = status.value?.ocr
  const engine = capability !== undefined ? capability.engine.trim() : ''
  if (engine.length > 0) return engine
  return status.value?.sources.ocr.engine ?? ''
})

const uiaStatus = computed(() => status.value?.uia ?? null)
const uiaAvailable = computed(() => {
  const capability = uiaStatus.value
  if (capability !== null) return capability.available
  return status.value?.sources.uia.available === true
})
const uiaBadgeText = computed(() => {
  if (status.value?.uia === undefined) return '未知'
  return uiaAvailable.value ? '可用' : '不可用'
})
const uiaBadgeTone = computed<'ok' | 'danger' | 'neutral'>(() => {
  if (status.value?.uia === undefined) return 'neutral'
  return uiaAvailable.value ? 'ok' : 'danger'
})
const uiaEngineText = computed(() => {
  const selected = uiaStatus.value?.selected ?? ''
  const engine = status.value?.sources.uia.engine ?? ''
  if (selected.length > 0 && engine.length > 0 && selected !== engine) {
    return `${engine}（选中 ${selected}）`
  }
  return selected.length > 0 ? selected : engine.length > 0 ? engine : '未知'
})
const uiaDetailText = computed(() => {
  const capability = uiaStatus.value
  const detail = (capability?.detail ?? status.value?.sources.uia.detail ?? '').trim()
  if (detail.length > 0) return detail
  if (capability === null) return '采集端未提供 UIA 状态'
  return capability.available ? '运行正常' : '采集端未提供原因'
})
const uiaLastText = computed(() => {
  const last = uiaStatus.value?.last
  if (last === undefined) return '暂无'
  const parts = [last.app.length > 0 ? last.app : '未知应用']
  parts.push(`${formatCount(last.elements)} 元素`)
  parts.push(`${formatCount(last.chars)} 字符`)
  parts.push(`${formatCount(last.elapsedMs)} ms`)
  if (last.title.length > 0) parts.push(last.title)
  if (last.detail.length > 0) parts.push(last.detail)
  else if (last.error.length > 0) parts.push(`错误：${last.error}`)
  return parts.join(' · ')
})

const UIA_TEST_NODE_LIMIT = 20
const uiaTestNodes = computed(() =>
  (uiaTest.value?.nodes ?? []).slice(0, UIA_TEST_NODE_LIMIT),
)
const uiaTestView = computed(() => {
  const snapshot = uiaTest.value
  if (snapshot === null) return null
  return {
    app: snapshot.app.length > 0 ? snapshot.app : '未知',
    title: snapshot.title.length > 0 ? snapshot.title : '无窗口标题',
    url: snapshot.url.length > 0 ? snapshot.url : '—',
    elements: formatCount(snapshot.elements),
    chars: formatCount(snapshot.chars),
    elapsedMs: formatCount(snapshot.elapsedMs),
    error: snapshot.error.length > 0 ? snapshot.error : '无',
  }
})

const screenDisabled = computed(() => status.value?.sources.screen.enabled === false)
const ocrDisabled = computed(() => status.value?.sources.ocr.enabled === false)
const appsDisabled = computed(() => status.value?.sources.apps.enabled === false)
const activityDisabled = computed(() => status.value?.sources.activity.enabled === false)

const screenUnavailable = computed(() => reasonFor('screen'))
const ocrUnavailable = computed(() => reasonFor('ocr'))
const appsUnavailable = computed(() => {
  const reason = reasonFor('apps')
  if (reason.length > 0) return reason
  const data = apps.value
  return data !== null && !data.available ? '采集端未提供应用时长记录' : ''
})
const activityUnavailable = computed(() => {
  const reason = reasonFor('activity')
  if (reason.length > 0) return reason
  const data = activity.value
  return data !== null && !data.available ? '采集端未提供活跃度记录' : ''
})
const clipboardUnavailable = computed(() => {
  const reason = reasonFor('clipboard')
  if (reason.length > 0) return reason
  const data = clipboard.value
  return data !== null && !data.available ? '采集端未提供剪贴板记录' : ''
})

const clipboardDisabled = computed(() => {
  const data = clipboard.value
  if (data !== null) return !data.enabled
  return status.value?.sources.clipboard.enabled === false
})

function timestampOf(ts: string): number {
  const value = Date.parse(ts)
  return Number.isNaN(value) ? 0 : value
}

function reasonFor(key: PreviewSourceKey): string {
  const current = status.value
  if (current === null) return ''
  const source = current.sources[key]
  if (source.available) return ''
  return source.detail !== undefined && source.detail.length > 0 ? source.detail : '采集端未提供原因'
}

function formatPercent(value: number): string {
  if (!Number.isFinite(value)) return '—'
  const ratio = Math.max(0, Math.min(1, value))
  return `${Math.round(ratio * 100)}%`
}

function sharePercent(row: PreviewAppRow): string {
  const total = apps.value?.totalSeconds ?? 0
  const ratio = Number.isFinite(row.share)
    ? row.share
    : total > 0
      ? row.seconds / total
      : 0
  return formatPercent(ratio)
}

function formatSeconds(value: number): string {
  if (!Number.isFinite(value) || value <= 0) return '0 秒'
  const total = Math.round(value)
  const hours = Math.floor(total / 3600)
  const minutes = Math.floor((total % 3600) / 60)
  const seconds = total % 60
  if (hours > 0) return `${hours} 小时 ${minutes} 分`
  if (minutes > 0) return `${minutes} 分 ${seconds} 秒`
  return `${seconds} 秒`
}

function truncateText(text: string, max: number): string {
  if (text.length <= max) return text
  return `${text.slice(0, max)}…`
}

function frameOcrSummary(frame: PreviewFrame): string {
  if (frame.ocr === null) return '无 OCR 数据'
  return `${formatCount(frame.ocr.chars)} 字 · ${formatCount(frame.ocr.ms)} ms`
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

function triggerLabel(trigger?: string): string {
  const key = typeof trigger === 'string' ? trigger : ''
  return TRIGGER_LABELS[key] ?? (key.length > 0 ? key : '未知')
}

function textSourceLabel(source?: string): string {
  const key = typeof source === 'string' ? source : ''
  return TEXT_SOURCE_LABELS[key] ?? (key.length > 0 ? key : '未知')
}

function ocrEngineLabel(engine: PreviewOcrEngine): string {
  const label = engine.label.length > 0 ? engine.label : engine.id
  if (engine.available) return label
  const reason = engine.detail.trim().length > 0 ? engine.detail.trim() : '原因未知'
  return `${label}（不可用：${reason}）`
}

function formatRect(rect: PreviewElementRect | null): string {
  if (rect === null) return '—'
  return `[${rect[0]}, ${rect[1]}, ${rect[2]}, ${rect[3]}]`
}

function frameText(frame: PreviewFrame): string {
  return frame.text ?? ''
}

function frameTextChars(frame: PreviewFrame): number {
  if (typeof frame.textChars === 'number' && Number.isFinite(frame.textChars)) {
    return frame.textChars
  }
  return frameText(frame).length
}

function frameElements(frame: PreviewFrame): PreviewUiaNode[] {
  return (frame.elementsPreview ?? []).slice(0, 40)
}

function frameElementCount(frame: PreviewFrame): number {
  const uia = frame.uia
  if (uia !== null && uia !== undefined) return uia.elements
  return (frame.elementsPreview ?? []).length
}

function frameTriggerDetail(frame: PreviewFrame): string {
  return frame.triggerDetail ?? ''
}

function frameDedupedHits(frame: PreviewFrame): number {
  if (typeof frame.dedupedHits === 'number' && Number.isFinite(frame.dedupedHits)) {
    return frame.dedupedHits
  }
  return 0
}

/** UIA 测试结果里的节点按“角色 | 名称 | 矩形 | 深度”逐行拼成纯文本。 */
function uiaNodeLines(nodes: readonly PreviewUiaNode[]): string {
  const header = '角色 | 名称 | 矩形 | 深度'
  const rows = nodes.map((node, index) => {
    const role = node.role.length > 0 ? node.role : '—'
    const name = node.name.length > 0 ? truncateText(node.name, 120) : '—'
    return `${index + 1}. ${role} | ${name} | ${formatRect(node.rect)} | ${node.depth}`
  })
  return [header, ...rows].join('\n')
}

function bucketHeight(bucket: PreviewActivityBucket): string {
  const seconds = Number.isFinite(bucket.activeSeconds) ? bucket.activeSeconds : 0
  return `${Math.max(4, Math.min(100, (seconds / 60) * 100))}%`
}

async function saveConfig(): Promise<void> {
  if (!canSave.value) return
  saveMessage.value = ''
  const result = await preview.saveConfig(buildPatch())
  if (!result.ok) {
    saveTone.value = 'danger'
    saveMessage.value = result.error
    return
  }
  dirty.value = false
  saveTone.value = 'success'
  saveMessage.value = '采集设置已保存，状态已刷新。'
}

/** OCR 引擎切换立即保存（只下发 ocrEngine，不动其他表单字段）。 */
async function onOcrEngineChange(event: Event): Promise<void> {
  ocrEngineMessage.value = ''
  if (status.value === null) return
  const target = event.target
  const engine =
    target instanceof HTMLSelectElement && target.value.length > 0 ? target.value : form.ocrEngine
  const result = await preview.saveConfig({ ocrEngine: engine as PreviewOcrEngineId })
  if (!result.ok) {
    ocrEngineTone.value = 'danger'
    ocrEngineMessage.value = result.error
    return
  }
  ocrEngineTone.value = 'success'
  ocrEngineMessage.value = 'OCR 引擎设置已保存，状态已刷新。'
}

function testUia(): void {
  void preview.testUia()
}

async function openLightbox(frame: PreviewFrame): Promise<void> {
  lightboxFrameId.value = frame.id
  lightboxLabel.value = `${formatDateTime(frame.ts)} · ${frame.process}`
  lightboxImage.value = ''
  lightboxError.value = ''
  lightboxOpen.value = true
  lightboxLoading.value = true
  void nextTick(() => {
    lightboxClose.value?.focus()
  })

  const result = await preview.loadFrameImage(frame.id)
  if (!lightboxOpen.value || lightboxFrameId.value !== frame.id) return
  lightboxLoading.value = false
  if (result.ok) lightboxImage.value = result.dataUrl
  else lightboxError.value = result.error
}

function closeLightbox(): void {
  lightboxOpen.value = false
  lightboxFrameId.value = ''
  lightboxLabel.value = ''
  lightboxImage.value = ''
  lightboxError.value = ''
  lightboxLoading.value = false
}

function onKeydown(event: KeyboardEvent): void {
  if (event.key !== 'Escape') return
  if (!lightboxOpen.value) return
  event.preventDefault()
  closeLightbox()
}

function refreshNow(): void {
  void preview.refresh()
}
</script>

<template>
  <div class="preview-panel" data-test="data-preview-panel">
    <div class="notice notice--accent preview-privacy" data-test="preview-privacy">
      <ShieldCheck :size="17" :stroke-width="2" aria-hidden="true" />
      <div>
        <strong>仅本机，不上传</strong>
        <p>
          屏幕帧、UI Automation 结构化文本、OCR 文本、应用时长、剪贴板与活跃度只保存在本机内存，不上传服务器，也不写入磁盘。
        </p>
      </div>
    </div>

    <section class="card preview-card" data-test="preview-config">
      <header class="preview-card__head">
        <h3 class="preview-card__title">
          <SlidersHorizontal :size="14" :stroke-width="2" aria-hidden="true" />
          采集控制
        </h3>
        <p class="preview-card__desc">保存后立即生效；采集间隔越小，占用越高。</p>
      </header>

      <div v-if="statusError" class="notice notice--danger" role="status" data-test="preview-status-error">
        <CircleAlert :size="15" :stroke-width="2" aria-hidden="true" />
        <div>
          <strong>无法读取采集配置</strong>
          {{ statusError }}
        </div>
      </div>

      <div class="switch-row preview-switch-row">
        <div class="switch-row__text">
          <strong>启用数据预览采集</strong>
          <small>关闭后采集端停止采集全部预览数据。</small>
        </div>
        <ToggleSwitch
          :model-value="form.enabled"
          label="启用数据预览采集"
          test-id="preview-enabled"
          :disabled="status === null"
          @update:model-value="onEnabledChange"
        />
      </div>

      <div class="field preview-interval">
        <label class="field__label" for="preview-interval">{{ intervalLabel }}</label>
        <div class="input-suffix">
          <input
            id="preview-interval"
            v-model.number="form.intervalSeconds"
            class="input mono"
            type="number"
            min="5"
            max="600"
            step="1"
            data-test="preview-interval"
            :class="{ 'input--invalid': intervalError.length > 0 }"
            :aria-invalid="intervalError.length > 0"
            :disabled="status === null"
            @input="markDirty"
          />
          <span>秒</span>
        </div>
        <p v-if="intervalError" class="field__error">{{ intervalError }}</p>
        <p v-else class="field__hint">
          范围 5-600 秒，默认 20 秒；事件模式下是无任何触发时的兜底间隔。
        </p>
      </div>

      <div class="field preview-min-interval">
        <label class="field__label" for="preview-min-interval">最小间隔</label>
        <div class="input-suffix">
          <input
            id="preview-min-interval"
            v-model.number="form.minIntervalSeconds"
            class="input mono"
            type="number"
            min="1"
            max="60"
            step="1"
            data-test="preview-min-interval"
            :class="{ 'input--invalid': minIntervalError.length > 0 }"
            :aria-invalid="minIntervalError.length > 0"
            :disabled="status === null"
            @input="markDirty"
          />
          <span>秒</span>
        </div>
        <p v-if="minIntervalError" class="field__error">{{ minIntervalError }}</p>
        <p v-else class="field__hint">
          软触发去抖窗口，范围 1-60 秒（默认 3 秒）；应用切换等硬触发不受限。
        </p>
      </div>

      <div class="field preview-capture-mode">
        <label class="field__label" for="preview-capture-mode">采集模式</label>
        <select
          id="preview-capture-mode"
          v-model="form.captureMode"
          class="input"
          data-test="preview-capture-mode"
          :disabled="status === null"
          @change="markDirty"
        >
          <option value="event">事件驱动（触发时采集）</option>
          <option value="interval">固定间隔</option>
        </select>
        <p class="field__hint">事件驱动按应用切换、窗口焦点等触发；固定间隔按上面的间隔轮询。</p>
      </div>

      <div class="preview-source-toggles">
        <div
          v-for="item in SOURCE_ITEMS"
          :key="item.key"
          class="switch-row preview-switch-row"
        >
          <div class="switch-row__text">
            <strong>{{ item.label }}</strong>
            <small>{{ item.hint }}</small>
          </div>
          <ToggleSwitch
            :model-value="form.sources[item.key]"
            :label="`${item.label}采集`"
            :test-id="`preview-source-${item.key}`"
            :disabled="status === null"
            @update:model-value="onSourceChange(item.key, $event)"
          />
        </div>
      </div>

      <div class="preview-config__actions">
        <button
          type="button"
          class="btn btn--primary btn--sm"
          data-test="preview-save"
          :disabled="!canSave"
          @click="saveConfig"
        >
          <LoaderCircle v-if="saving" class="spinner" :size="14" :stroke-width="2" />
          {{ saving ? '保存中…' : '保存采集设置' }}
        </button>
        <span v-if="dirty" class="preview-dirty" data-test="preview-dirty">有未保存的更改</span>
        <span
          v-if="saveMessage.length > 0"
          class="preview-save-message"
          :data-tone="saveTone"
          data-test="preview-save-message"
          role="status"
        >
          {{ saveMessage }}
        </span>
      </div>
    </section>

    <section class="card preview-card" data-test="preview-status">
      <header class="preview-card__head">
        <h3 class="preview-card__title">
          <Gauge :size="14" :stroke-width="2" aria-hidden="true" />
          采集状态
        </h3>
        <p class="preview-card__desc">
          最近采集：{{ status?.lastFrameAt ? formatDateTime(status.lastFrameAt) : '暂无' }}
          <button
            type="button"
            class="link-btn preview-refresh"
            data-test="preview-refresh"
            @click="refreshNow"
          >
            <RefreshCw :size="11" :stroke-width="2" aria-hidden="true" />
            立即刷新
          </button>
        </p>
      </header>

      <div v-if="statusError" class="notice notice--danger" role="status" data-test="preview-status-error-detail">
        <CircleAlert :size="15" :stroke-width="2" aria-hidden="true" />
        <div>
          <strong>无法读取采集状态</strong>
          {{ statusError }}
        </div>
      </div>

      <template v-else-if="status !== null">
        <dl class="preview-counters">
          <div v-for="counter in counters" :key="counter.label" class="preview-counter">
            <dt>{{ counter.label }}</dt>
            <dd>{{ counter.value }}</dd>
          </div>
        </dl>

        <ul class="preview-source-list">
          <li
            v-for="row in sourceStatusRows"
            :key="row.key"
            class="preview-source-row"
            :data-test="`preview-source-status-${row.key}`"
            :data-tone="row.tone"
          >
            <p class="preview-source-row__name">
              <span class="status-dot" :class="`status-dot--${row.tone}`" aria-hidden="true" />
              {{ row.label }}
              <span class="badge" :class="{ 'badge--ok': row.tone === 'ok', 'badge--danger': row.tone === 'danger' }">
                {{ row.badge }}
              </span>
            </p>
            <p class="preview-source-row__detail">{{ row.detail }}</p>
          </li>
        </ul>
      </template>

      <p v-else-if="loading" class="preview-empty" data-test="preview-status-loading">
        <LoaderCircle class="spinner" :size="14" :stroke-width="2" aria-hidden="true" />
        正在读取采集状态…
      </p>
      <p v-else class="preview-empty" data-test="preview-status-empty">
        <Activity :size="14" :stroke-width="2" aria-hidden="true" />
        暂无采集状态
      </p>
    </section>

    <section class="card preview-card" data-test="preview-frames">
      <header class="preview-card__head">
        <h3 class="preview-card__title">
          <ScanEye :size="14" :stroke-width="2" aria-hidden="true" />
          最新帧
        </h3>
        <p class="preview-card__desc">点击缩略图在本页放大原图，按 Esc 关闭。</p>
      </header>

      <div v-if="screenUnavailable.length > 0" class="notice notice--warning" role="status" data-test="preview-frames-unavailable">
        <CircleAlert :size="15" :stroke-width="2" aria-hidden="true" />
        <div>
          <strong>屏幕帧不可用</strong>
          {{ screenUnavailable }}
        </div>
      </div>
      <div v-else-if="framesError" class="notice notice--danger" role="status" data-test="preview-frames-error">
        <CircleAlert :size="15" :stroke-width="2" aria-hidden="true" />
        <div>
          <strong>无法读取屏幕帧</strong>
          {{ framesError }}
        </div>
      </div>
      <div v-else-if="latestFrame !== null" class="preview-frame">
        <button
          type="button"
          class="preview-frame__thumb"
          data-test="preview-frame-open"
          aria-label="查看最新屏幕帧原图"
          @click="openLightbox(latestFrame)"
        >
          <img :src="latestFrame.thumb" alt="最新屏幕帧缩略图" />
        </button>
        <dl class="kv preview-frame__meta">
          <dt>时间</dt>
          <dd class="mono">{{ formatDateTime(latestFrame.ts) }}</dd>
          <dt>前台应用</dt>
          <dd data-test="preview-frame-app">{{ latestFrame.process }}</dd>
          <dt>窗口标题</dt>
          <dd class="preview-frame__title" data-test="preview-frame-title">
            {{ latestFrame.title.length > 0 ? latestFrame.title : '无窗口标题' }}
          </dd>
          <dt>变化率</dt>
          <dd>{{ formatPercent(latestFrame.changeRatio) }}</dd>
          <dt>尺寸</dt>
          <dd class="mono">{{ latestFrame.width }} × {{ latestFrame.height }}</dd>
          <dt>OCR</dt>
          <dd>{{ frameOcrSummary(latestFrame) }}</dd>
          <dt>触发</dt>
          <dd class="preview-frame__badges">
            <span class="badge badge--accent" data-test="preview-frame-trigger">
              {{ triggerLabel(latestFrame.trigger) }}
            </span>
            <span
              v-if="frameTriggerDetail(latestFrame).length > 0"
              class="preview-frame__trigger-detail"
            >
              {{ frameTriggerDetail(latestFrame) }}
            </span>
          </dd>
          <dt>文本来源</dt>
          <dd class="preview-frame__badges">
            <span class="badge badge--accent" data-test="preview-frame-text-source">
              {{ textSourceLabel(latestFrame.textSource) }}
            </span>
            <span
              v-if="latestFrame.aligned === false"
              class="badge badge--warn"
              data-test="preview-frame-aligned-warning"
            >
              焦点已变，文本已丢弃
            </span>
            <span
              v-if="frameDedupedHits(latestFrame) > 0"
              class="badge badge--warn"
              data-test="preview-frame-deduped"
            >
              合并 {{ formatCount(frameDedupedHits(latestFrame)) }} 次
            </span>
          </dd>
          <dt>元素</dt>
          <dd data-test="preview-frame-elements">
            {{ formatCount(frameElementCount(latestFrame)) }} 个
          </dd>
          <dt>字符</dt>
          <dd data-test="preview-frame-text-chars">
            {{ formatCount(frameTextChars(latestFrame)) }} 字
          </dd>
        </dl>

        <details class="preview-frame__details" data-test="preview-frame-details">
          <summary>展开结构化文本与元素表</summary>

          <div class="preview-frame__details-body">
            <h4 class="preview-subhead">结构化文本</h4>
            <p
              v-if="frameText(latestFrame).length > 0"
              class="preview-frame__text"
              data-test="preview-frame-text"
            >
              {{ truncateText(frameText(latestFrame), 4000) }}
            </p>
            <p v-else class="preview-empty" data-test="preview-frame-text-empty">
              <ListTree :size="14" :stroke-width="2" aria-hidden="true" />
              该帧没有结构化文本
            </p>

            <h4 class="preview-subhead">
              元素表（{{ formatCount(frameElements(latestFrame).length) }} 行，最多 40 行）
            </h4>
            <table
              v-if="frameElements(latestFrame).length > 0"
              class="preview-elements"
              data-test="preview-frame-elements-table"
            >
              <thead>
                <tr>
                  <th scope="col">角色</th>
                  <th scope="col">名称</th>
                  <th scope="col">矩形</th>
                  <th scope="col">深度</th>
                </tr>
              </thead>
              <tbody>
                <tr
                  v-for="(node, index) in frameElements(latestFrame)"
                  :key="`${latestFrame.id}-${index}`"
                >
                  <td>{{ node.role.length > 0 ? node.role : '—' }}</td>
                  <td class="preview-elements__name">
                    {{ node.name.length > 0 ? truncateText(node.name, 120) : '—' }}
                  </td>
                  <td class="mono">{{ formatRect(node.rect) }}</td>
                  <td class="mono">{{ node.depth }}</td>
                </tr>
              </tbody>
            </table>
            <p v-else class="preview-empty" data-test="preview-frame-elements-empty">
              <ListTree :size="14" :stroke-width="2" aria-hidden="true" />
              该帧没有元素数据
            </p>
          </div>
        </details>
      </div>
      <p v-else class="preview-empty" data-test="preview-frame-empty">
        <ImageOff :size="14" :stroke-width="2" aria-hidden="true" />
        {{ screenDisabled ? '屏幕帧采集已关闭' : '等待采集…' }}
      </p>
    </section>

    <section class="card preview-card" data-test="preview-uia">
      <header class="preview-card__head">
        <h3 class="preview-card__title">
          <Accessibility :size="14" :stroke-width="2" aria-hidden="true" />
          UI Automation
        </h3>
        <p class="preview-card__desc">
          读取前台窗口的可访问性树，只在本机内存使用；可手动读取一次做诊断。
        </p>
      </header>

      <p v-if="status === null" class="preview-empty" data-test="preview-uia-status-empty">
        <Accessibility :size="14" :stroke-width="2" aria-hidden="true" />
        {{ loading ? '正在读取 UIA 状态…' : '暂无 UIA 状态' }}
      </p>
      <template v-else>
        <dl class="kv preview-uia__meta" data-test="preview-uia-status">
          <dt>状态</dt>
          <dd class="preview-frame__badges">
            <span
              class="badge"
              :class="{
                'badge--ok': uiaBadgeTone === 'ok',
                'badge--danger': uiaBadgeTone === 'danger',
              }"
              data-test="preview-uia-available"
            >
              {{ uiaBadgeText }}
            </span>
            <span class="mono preview-uia__engine" data-test="preview-uia-engine">
              引擎：{{ uiaEngineText }}
            </span>
          </dd>
          <dt>原因</dt>
          <dd class="preview-uia__detail" data-test="preview-uia-detail">{{ uiaDetailText }}</dd>
          <dt>最近探测</dt>
          <dd class="preview-uia__last" data-test="preview-uia-last">{{ uiaLastText }}</dd>
        </dl>

        <div class="preview-uia__actions">
          <button
            type="button"
            class="btn btn--sm"
            data-test="preview-uia-test"
            :disabled="testingUia"
            @click="testUia"
          >
            <LoaderCircle v-if="testingUia" class="spinner" :size="14" :stroke-width="2" />
            {{ testingUia ? '读取中…' : '测试读取 UIA' }}
          </button>
          <span class="preview-uia__hint">首次读取可能需要 1-8 秒。</span>
        </div>

        <p v-if="testingUia" class="preview-empty" data-test="preview-uia-test-loading">
          <LoaderCircle class="spinner" :size="14" :stroke-width="2" aria-hidden="true" />
          正在读取前台窗口的 UIA 树…
        </p>
        <div
          v-else-if="uiaTestError"
          class="notice notice--danger"
          role="status"
          data-test="preview-uia-test-error"
        >
          <CircleAlert :size="15" :stroke-width="2" aria-hidden="true" />
          <div>
            <strong>UIA 读取失败</strong>
            {{ uiaTestError }}
          </div>
        </div>
        <div
          v-else-if="uiaTest !== null"
          class="preview-uia__result"
          role="status"
          data-test="preview-uia-test-result"
        >
          <dl class="kv preview-uia__result-meta">
            <dt>应用</dt>
            <dd data-test="preview-uia-test-app">{{ uiaTestView?.app ?? '未知' }}</dd>
            <dt>窗口标题</dt>
            <dd class="preview-uia__result-title">{{ uiaTestView?.title ?? '无窗口标题' }}</dd>
            <dt>网址</dt>
            <dd class="mono">{{ uiaTestView?.url ?? '—' }}</dd>
            <dt>元素</dt>
            <dd>{{ uiaTestView?.elements ?? '0' }}</dd>
            <dt>字符</dt>
            <dd>{{ uiaTestView?.chars ?? '0' }}</dd>
            <dt>耗时</dt>
            <dd class="mono">{{ uiaTestView?.elapsedMs ?? '0' }} ms</dd>
            <dt>错误</dt>
            <dd class="preview-uia__result-error" data-test="preview-uia-test-error-field">
              {{ uiaTestView?.error ?? '无' }}
            </dd>
          </dl>
          <h4 class="preview-subhead">前 {{ uiaTestNodes.length }} 个节点</h4>
          <pre
            v-if="uiaTestNodes.length > 0"
            class="preview-uia__nodes"
            data-test="preview-uia-test-nodes"
          >{{ uiaNodeLines(uiaTestNodes) }}</pre>
          <p v-else class="preview-empty" data-test="preview-uia-test-nodes-empty">
            <ListTree :size="14" :stroke-width="2" aria-hidden="true" />
            未返回元素节点
          </p>
        </div>
        <p v-else class="preview-empty" data-test="preview-uia-test-idle">
          <Accessibility :size="14" :stroke-width="2" aria-hidden="true" />
          尚未测试，点击“测试读取 UIA”读取一次前台窗口。
        </p>
      </template>
    </section>

    <section class="card preview-card" data-test="preview-ocr">
      <header class="preview-card__head">
        <h3 class="preview-card__title">
          <ScanText :size="14" :stroke-width="2" aria-hidden="true" />
          OCR 文本
        </h3>
        <p class="preview-card__desc">
          最近 6 条，折叠显示。实际生效引擎：
          {{ ocrActiveEngine.length > 0 ? ocrActiveEngine : '未知' }}
        </p>
      </header>

      <div class="field preview-ocr-engine">
        <label class="field__label" for="preview-ocr-engine">OCR 引擎</label>
        <select
          id="preview-ocr-engine"
          v-model="form.ocrEngine"
          class="input"
          data-test="preview-ocr-engine"
          :disabled="status === null || saving"
          @change="onOcrEngineChange"
        >
          <option v-for="engine in ocrEngines" :key="engine.id" :value="engine.id">
            {{ ocrEngineLabel(engine) }}
          </option>
          <option v-if="ocrEngines.length === 0" value="auto">
            未知（采集端未提供 OCR 引擎列表）
          </option>
        </select>
        <p class="field__hint">不可用的引擎会标注原因；选择后立即保存并刷新状态。</p>
        <p
          v-if="ocrEngineMessage.length > 0"
          class="preview-save-message"
          :data-tone="ocrEngineTone"
          data-test="preview-ocr-engine-message"
          role="status"
        >
          {{ ocrEngineMessage }}
        </p>
      </div>

      <div v-if="ocrUnavailable.length > 0" class="notice notice--warning" role="status" data-test="preview-ocr-unavailable">
        <CircleAlert :size="15" :stroke-width="2" aria-hidden="true" />
        <div>
          <strong>OCR 不可用</strong>
          {{ ocrUnavailable }}
        </div>
      </div>
      <div v-else-if="framesError" class="notice notice--danger" role="status" data-test="preview-ocr-error">
        <CircleAlert :size="15" :stroke-width="2" aria-hidden="true" />
        <div>
          <strong>无法读取 OCR 文本</strong>
          {{ framesError }}
        </div>
      </div>
      <ul v-else-if="ocrEntries.length > 0" class="preview-ocr" data-test="preview-ocr-list">
        <li v-for="entry in ocrEntries" :key="entry.frame.id">
          <details class="preview-ocr__item" :data-test="`preview-ocr-item-${entry.frame.id}`">
            <summary>
              <span class="mono preview-ocr__time">{{ formatDateTime(entry.frame.ts) }}</span>
              <span class="badge">{{ entry.ocr.engine }}</span>
              <span class="preview-ocr__meta">
                {{ formatCount(entry.ocr.chars) }} 字 · {{ formatCount(entry.ocr.ms) }} ms
              </span>
              <span v-if="entry.ocr.truncated" class="badge badge--warn">已截断</span>
            </summary>
            <p class="preview-ocr__text">{{ truncateText(entry.ocr.text, 600) }}</p>
          </details>
        </li>
      </ul>
      <p v-else class="preview-empty" data-test="preview-ocr-empty">
        <ScanText :size="14" :stroke-width="2" aria-hidden="true" />
        {{ ocrDisabled ? 'OCR 采集已关闭' : '暂无 OCR 文本' }}
      </p>
    </section>

    <section class="card preview-card" data-test="preview-apps">
      <header class="preview-card__head">
        <h3 class="preview-card__title">
          <AppWindow :size="14" :stroke-width="2" aria-hidden="true" />
          应用时长
        </h3>
        <p class="preview-card__desc">
          今日合计：{{ apps !== null ? formatSeconds(apps.totalSeconds) : '正在读取…' }}
          <span v-if="apps?.current">· 当前：{{ apps.current.process }}</span>
        </p>
      </header>

      <div v-if="appsUnavailable.length > 0" class="notice notice--warning" role="status" data-test="preview-apps-unavailable">
        <CircleAlert :size="15" :stroke-width="2" aria-hidden="true" />
        <div>
          <strong>应用时长不可用</strong>
          {{ appsUnavailable }}
        </div>
      </div>
      <div v-else-if="appsError" class="notice notice--danger" role="status" data-test="preview-apps-error">
        <CircleAlert :size="15" :stroke-width="2" aria-hidden="true" />
        <div>
          <strong>无法读取应用时长</strong>
          {{ appsError }}
        </div>
      </div>
      <template v-else-if="apps !== null">
        <div v-if="apps.current !== null" class="preview-current" data-test="preview-apps-current">
          当前前台：<strong>{{ apps.current.process }}</strong>
          <span class="preview-current__title">{{ apps.current.title }}</span>
          <span class="mono">{{ formatSeconds(apps.current.seconds) }}</span>
        </div>

        <h4 class="preview-subhead">今日按进程</h4>
        <ul v-if="todayRows.length > 0" class="preview-app-list" data-test="preview-apps-today">
          <li v-for="row in todayRows" :key="`${row.process}-${row.title}`" class="preview-app-row">
            <div class="preview-app-row__head">
              <span class="preview-app-row__name">{{ row.process }}</span>
              <span class="mono preview-app-row__time">{{ formatSeconds(row.seconds) }}</span>
            </div>
            <div class="preview-bar" aria-hidden="true">
              <span class="preview-bar__fill" :style="{ width: sharePercent(row) }" />
            </div>
            <p v-if="row.title.length > 0" class="preview-app-row__title">{{ row.title }}</p>
          </li>
        </ul>
        <p v-else class="preview-empty">今天还没有应用使用记录。</p>

        <h4 class="preview-subhead">最近切换</h4>
        <ul v-if="recentEvents.length > 0" class="preview-events" data-test="preview-apps-events">
          <li v-for="event in recentEvents" :key="`${event.ts}-${event.process}`" class="preview-event">
            <span class="mono preview-event__time">{{ formatDateTime(event.ts) }}</span>
            <span class="preview-event__process">{{ event.process }}</span>
            <span class="preview-event__title">{{ event.title.length > 0 ? event.title : '无窗口标题' }}</span>
            <span class="mono preview-event__seconds">{{ formatSeconds(event.seconds) }}</span>
          </li>
        </ul>
        <p v-else class="preview-empty">暂无应用切换记录。</p>
      </template>
      <p v-else class="preview-empty" data-test="preview-apps-empty">
        <AppWindow :size="14" :stroke-width="2" aria-hidden="true" />
        {{ appsDisabled ? '应用时长采集已关闭' : '正在读取应用时长…' }}
      </p>
    </section>

    <section class="card preview-card" data-test="preview-clipboard">
      <header class="preview-card__head">
        <h3 class="preview-card__title">
          <ClipboardList :size="14" :stroke-width="2" aria-hidden="true" />
          剪贴板
        </h3>
        <p class="preview-card__desc">最近 10 条，每条最多显示前 200 字，只在本机内存。</p>
      </header>

      <div v-if="clipboardUnavailable.length > 0" class="notice notice--warning" role="status" data-test="preview-clipboard-unavailable">
        <CircleAlert :size="15" :stroke-width="2" aria-hidden="true" />
        <div>
          <strong>剪贴板不可用</strong>
          {{ clipboardUnavailable }}
        </div>
      </div>
      <div v-else-if="clipboardError" class="notice notice--danger" role="status" data-test="preview-clipboard-error">
        <CircleAlert :size="15" :stroke-width="2" aria-hidden="true" />
        <div>
          <strong>无法读取剪贴板</strong>
          {{ clipboardError }}
        </div>
      </div>
      <div v-else-if="clipboardDisabled" class="notice" role="status" data-test="preview-clipboard-disabled">
        <ClipboardList :size="15" :stroke-width="2" aria-hidden="true" />
        <div>
          <strong>已关闭（仅本机）</strong>
          剪贴板采集已关闭，开启后只在本机内存记录复制文本，不上传服务器。
        </div>
      </div>
      <ul v-else-if="clipboardItems.length > 0" class="preview-clipboard" data-test="preview-clipboard-list">
        <li v-for="item in clipboardItems" :key="item.id" class="preview-clipboard__item">
          <div class="preview-clipboard__head">
            <span class="mono">{{ formatDateTime(item.ts) }}</span>
            <span>{{ formatCount(item.chars) }} 字</span>
            <span v-if="item.truncated" class="badge badge--warn">已截断</span>
          </div>
          <p class="preview-clipboard__text">{{ truncateText(item.text, 200) }}</p>
        </li>
      </ul>
      <p v-else class="preview-empty" data-test="preview-clipboard-empty">
        <ClipboardList :size="14" :stroke-width="2" aria-hidden="true" />
        暂无剪贴板记录
      </p>
    </section>

    <section class="card preview-card" data-test="preview-activity">
      <header class="preview-card__head">
        <h3 class="preview-card__title">
          <Activity :size="14" :stroke-width="2" aria-hidden="true" />
          活跃度
        </h3>
        <p class="preview-card__desc">最近 30 分钟的键鼠活跃时长，柱高按每分钟活跃秒数折算。</p>
      </header>

      <div v-if="activityUnavailable.length > 0" class="notice notice--warning" role="status" data-test="preview-activity-unavailable">
        <CircleAlert :size="15" :stroke-width="2" aria-hidden="true" />
        <div>
          <strong>活跃度不可用</strong>
          {{ activityUnavailable }}
        </div>
      </div>
      <div v-else-if="activityError" class="notice notice--danger" role="status" data-test="preview-activity-error">
        <CircleAlert :size="15" :stroke-width="2" aria-hidden="true" />
        <div>
          <strong>无法读取活跃度</strong>
          {{ activityError }}
        </div>
      </div>
      <template v-else-if="activity !== null">
        <p class="preview-activity__idle" data-test="preview-activity-idle">
          当前空闲
          <strong class="mono">{{ formatCount(activity.idleSeconds) }} 秒</strong>
        </p>
        <div
          v-if="activityBuckets.length > 0"
          class="preview-activity__chart"
          role="img"
          aria-label="最近 30 分钟活跃度柱状图"
          data-test="preview-activity-chart"
        >
          <div
            v-for="bucket in activityBuckets"
            :key="bucket.minute"
            class="preview-activity__bucket"
            :title="`${bucket.minute} · 活跃 ${formatCount(bucket.activeSeconds)} 秒`"
          >
            <span
              class="preview-activity__bar"
              :class="{ 'preview-activity__bar--idle': bucket.activeSeconds <= 0 }"
              :style="{ height: bucketHeight(bucket) }"
            />
          </div>
        </div>
        <p v-else class="preview-empty">暂无活跃度记录。</p>
        <div v-if="activityBuckets.length > 0" class="preview-activity__axis" aria-hidden="true">
          <span>{{ activityFirstMinute }}</span>
          <span>{{ activityLastMinute }}</span>
        </div>
      </template>
      <p v-else class="preview-empty" data-test="preview-activity-empty">
        <Activity :size="14" :stroke-width="2" aria-hidden="true" />
        {{ activityDisabled ? '活跃度采集已关闭' : '正在读取活跃度…' }}
      </p>
    </section>

    <div
      v-if="lightboxOpen"
      class="preview-lightbox"
      data-test="preview-lightbox"
      role="dialog"
      aria-modal="true"
      aria-label="查看屏幕帧原图"
      @click.self="closeLightbox"
    >
      <div class="preview-lightbox__body">
        <div class="preview-lightbox__head">
          <span class="mono preview-lightbox__label">{{ lightboxLabel }}</span>
          <button
            ref="lightboxClose"
            type="button"
            class="preview-lightbox__close"
            data-test="preview-lightbox-close"
            @click="closeLightbox"
          >
            <X :size="14" :stroke-width="2" aria-hidden="true" />
            关闭
          </button>
        </div>
        <p v-if="lightboxLoading" class="preview-lightbox__status" data-test="preview-lightbox-loading">
          正在读取原图…
        </p>
        <div v-else-if="lightboxError" class="notice notice--danger" data-test="preview-lightbox-error">
          <CircleAlert :size="15" :stroke-width="2" aria-hidden="true" />
          <div>{{ lightboxError }}</div>
        </div>
        <img
          v-else
          :src="lightboxImage"
          :alt="`屏幕帧原图 ${lightboxLabel}`"
          class="preview-lightbox__image"
          data-test="preview-lightbox-image"
        />
      </div>
    </div>
  </div>
</template>

<style scoped>
.preview-panel {
  display: flex;
  flex-direction: column;
  gap: var(--space-3);
  min-width: 0;
}

.preview-privacy p {
  margin: 3px 0 0;
  color: var(--text-muted);
  font-size: var(--text-xs);
  line-height: 1.6;
}

.preview-card {
  display: flex;
  flex-direction: column;
  gap: var(--space-3);
  min-width: 0;
  padding: var(--space-4);
}

.preview-card__head {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 2px var(--space-3);
}

.preview-card__title {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  margin: 0;
  color: var(--ink);
  font-family: var(--font-display);
  font-size: var(--text-base);
  font-weight: 600;
}

.preview-card__title svg {
  color: var(--accent);
}

.preview-card__desc {
  margin: 0;
  color: var(--text-muted);
  font-size: var(--text-xs);
  line-height: 1.6;
}

.preview-switch-row {
  padding: 8px 0;
}

.preview-source-toggles .preview-switch-row:first-child {
  border-top: 1px solid var(--border);
}

.preview-interval {
  max-width: 220px;
}

.preview-min-interval {
  max-width: 220px;
}

.preview-capture-mode {
  max-width: 320px;
}

.preview-ocr-engine {
  max-width: 460px;
}

.preview-config__actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--space-3);
}

.preview-dirty {
  color: var(--warning-ink);
  font-size: var(--text-xs);
}

.preview-save-message {
  font-size: var(--text-xs);
}

.preview-save-message[data-tone='success'] {
  color: var(--success-ink);
}

.preview-save-message[data-tone='danger'] {
  color: var(--danger-ink);
}

.preview-refresh {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  margin-left: 6px;
  font-size: var(--text-xs);
}

.preview-counters {
  display: grid;
  grid-template-columns: repeat(5, minmax(0, 1fr));
  gap: var(--space-2);
  margin: 0;
}

.preview-counter {
  min-width: 0;
  padding: 8px 10px;
  border: 1px solid var(--border);
  border-radius: var(--radius-sm);
  background: var(--surface-sunken);
}

.preview-counter dt {
  color: var(--text-faint);
  font-size: 10px;
  font-weight: 600;
  letter-spacing: 0.02em;
}

.preview-counter dd {
  margin: 2px 0 0;
  color: var(--ink);
  font-family: var(--font-mono);
  font-size: var(--text-lg);
  font-weight: 600;
  font-variant-numeric: tabular-nums;
}

.preview-source-list {
  display: flex;
  flex-direction: column;
  margin: 0;
  padding: 0;
  list-style: none;
}

.preview-source-row {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  justify-content: space-between;
  gap: 3px var(--space-3);
  padding: 7px 0;
  border-top: 1px solid var(--border);
}

.preview-source-row:first-child {
  border-top: 0;
}

.preview-source-row__name {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  margin: 0;
  color: var(--ink);
  font-size: var(--text-sm);
  font-weight: 500;
}

.preview-source-row__detail {
  margin: 0;
  color: var(--text-muted);
  font-size: var(--text-xs);
  line-height: 1.55;
  overflow-wrap: anywhere;
}

.preview-source-row[data-tone='danger'] .preview-source-row__detail {
  color: var(--danger-ink);
}

.preview-frame {
  display: flex;
  flex-wrap: wrap;
  align-items: flex-start;
  gap: var(--space-4);
}

.preview-frame__thumb {
  width: 260px;
  max-width: 100%;
  padding: 0;
  overflow: hidden;
  border: 1px solid var(--border);
  border-radius: var(--radius-sm);
  background: var(--surface-sunken);
  aspect-ratio: 16 / 9;
  cursor: zoom-in;
}

.preview-frame__thumb:hover {
  border-color: var(--border-strong);
}

.preview-frame__thumb:focus-visible {
  outline: 2px solid var(--focus-ring);
  outline-offset: 1px;
}

.preview-frame__thumb img {
  display: block;
  width: 100%;
  height: 100%;
  object-fit: cover;
}

.preview-frame__meta {
  flex: 1;
  min-width: 220px;
  grid-template-columns: 76px minmax(0, 1fr);
}

.preview-frame__title {
  overflow-wrap: anywhere;
}

.preview-frame__badges {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 4px var(--space-2);
}

.preview-frame__trigger-detail {
  color: var(--text-faint);
  font-size: var(--text-xs);
  overflow-wrap: anywhere;
}

.preview-frame__details {
  flex: 1 0 100%;
  min-width: 0;
  border: 1px solid var(--border);
  border-radius: var(--radius-sm);
  background: var(--surface-sunken);
}

.preview-frame__details summary {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 4px var(--space-2);
  padding: 8px 10px;
  color: var(--text-muted);
  font-size: var(--text-xs);
  list-style: none;
  cursor: pointer;
}

.preview-frame__details summary::-webkit-details-marker {
  display: none;
}

.preview-frame__details[open] summary {
  border-bottom: 1px solid var(--border);
  color: var(--ink);
}

.preview-frame__details-body {
  padding: 0 10px 10px;
}

.preview-frame__text {
  margin: 0;
  color: var(--text);
  font-size: var(--text-sm);
  line-height: 1.7;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}

.preview-elements {
  width: 100%;
  margin: 0;
  border-collapse: collapse;
  font-size: var(--text-xs);
}

.preview-elements th,
.preview-elements td {
  padding: 5px 8px;
  border-top: 1px solid var(--border);
  text-align: left;
  vertical-align: top;
}

.preview-elements thead th {
  border-top: 0;
  color: var(--text-faint);
  font-weight: 600;
}

.preview-elements td {
  color: var(--text-muted);
}

.preview-elements__name {
  max-width: 320px;
  overflow-wrap: anywhere;
}

.preview-uia__meta {
  grid-template-columns: 76px minmax(0, 1fr);
}

.preview-uia__engine {
  color: var(--text-muted);
  font-size: var(--text-xs);
}

.preview-uia__detail,
.preview-uia__last {
  margin: 0;
  color: var(--text-muted);
  font-size: var(--text-xs);
  line-height: 1.6;
  overflow-wrap: anywhere;
}

.preview-uia__actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--space-2) var(--space-3);
}

.preview-uia__hint {
  color: var(--text-faint);
  font-size: var(--text-xs);
}

.preview-uia__result {
  display: flex;
  flex-direction: column;
  gap: var(--space-2);
  padding: 10px;
  border: 1px solid var(--border);
  border-radius: var(--radius-sm);
  background: var(--surface-sunken);
}

.preview-uia__result-meta {
  grid-template-columns: 76px minmax(0, 1fr);
}

.preview-uia__result-title {
  overflow-wrap: anywhere;
}

.preview-uia__result-error {
  color: var(--danger-ink);
  overflow-wrap: anywhere;
}

.preview-uia__nodes {
  margin: 0;
  padding: 10px;
  border: 1px solid var(--border);
  border-radius: var(--radius-sm);
  background: var(--inset);
  color: var(--text);
  font-family: var(--font-mono);
  font-size: var(--text-xs);
  line-height: 1.6;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}

.preview-ocr {
  display: flex;
  flex-direction: column;
  gap: var(--space-2);
  margin: 0;
  padding: 0;
  list-style: none;
}

.preview-ocr__item {
  border: 1px solid var(--border);
  border-radius: var(--radius-sm);
  background: var(--surface-sunken);
}

.preview-ocr__item summary {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 4px var(--space-2);
  padding: 8px 10px;
  color: var(--text-muted);
  font-size: var(--text-xs);
  list-style: none;
  cursor: pointer;
}

.preview-ocr__item summary::-webkit-details-marker {
  display: none;
}

.preview-ocr__item[open] summary {
  border-bottom: 1px solid var(--border);
  color: var(--ink);
}

.preview-ocr__time {
  color: var(--text-faint);
}

.preview-ocr__meta {
  color: var(--text-muted);
}

.preview-ocr__text {
  margin: 0;
  padding: 10px;
  color: var(--text);
  font-size: var(--text-sm);
  line-height: 1.7;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}

.preview-subhead {
  margin: var(--space-1) 0 0;
  color: var(--text-faint);
  font-size: 10px;
  font-weight: 600;
  letter-spacing: 0.08em;
  text-transform: uppercase;
}

.preview-current {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 4px var(--space-2);
  padding: 9px 11px;
  border: 1px solid var(--border);
  border-radius: var(--radius-sm);
  background: var(--surface-sunken);
  color: var(--text-muted);
  font-size: var(--text-xs);
}

.preview-current strong {
  color: var(--ink);
  font-weight: 600;
}

.preview-current__title {
  flex: 1;
  min-width: 120px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.preview-app-list,
.preview-events,
.preview-clipboard {
  display: flex;
  flex-direction: column;
  gap: var(--space-2);
  margin: 0;
  padding: 0;
  list-style: none;
}

.preview-app-row__head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: var(--space-3);
}

.preview-app-row__name {
  color: var(--ink);
  font-size: var(--text-sm);
  font-weight: 500;
}

.preview-app-row__time {
  color: var(--text-muted);
  font-size: var(--text-xs);
}

.preview-app-row__title {
  margin: 3px 0 0;
  overflow: hidden;
  color: var(--text-faint);
  font-size: var(--text-xs);
  text-overflow: ellipsis;
  white-space: nowrap;
}

.preview-bar {
  height: 5px;
  margin-top: 4px;
  overflow: hidden;
  border-radius: var(--radius-pill);
  background: var(--inset);
}

.preview-bar__fill {
  display: block;
  height: 100%;
  border-radius: inherit;
  background: var(--accent);
}

.preview-event {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 2px var(--space-2);
  padding: 6px 0;
  border-top: 1px solid var(--border);
  font-size: var(--text-xs);
}

.preview-event:first-child {
  border-top: 0;
}

.preview-event__time {
  color: var(--text-faint);
  font-size: 10.5px;
}

.preview-event__process {
  color: var(--ink);
  font-weight: 500;
}

.preview-event__title {
  flex: 1;
  min-width: 120px;
  overflow: hidden;
  color: var(--text-muted);
  text-overflow: ellipsis;
  white-space: nowrap;
}

.preview-event__seconds {
  color: var(--text-muted);
}

.preview-clipboard__item {
  padding: 8px 0;
  border-top: 1px solid var(--border);
}

.preview-clipboard__item:first-child {
  padding-top: 0;
  border-top: 0;
}

.preview-clipboard__head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 4px var(--space-2);
  color: var(--text-faint);
  font-size: 10.5px;
}

.preview-clipboard__text {
  margin: 4px 0 0;
  color: var(--text);
  font-size: var(--text-sm);
  line-height: 1.65;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}

.preview-activity__idle {
  margin: 0;
  color: var(--text-muted);
  font-size: var(--text-xs);
}

.preview-activity__idle strong {
  color: var(--ink);
  font-size: var(--text-sm);
}

.preview-activity__chart {
  display: flex;
  align-items: flex-end;
  gap: 2px;
  height: 64px;
  padding: 0 2px;
  border-bottom: 1px solid var(--border);
}

.preview-activity__bucket {
  display: flex;
  flex: 1;
  align-items: flex-end;
  height: 100%;
  min-width: 0;
}

.preview-activity__bar {
  display: block;
  width: 100%;
  min-height: 2px;
  border-radius: 2px 2px 0 0;
  background: var(--accent);
  opacity: 0.72;
}

.preview-activity__bar--idle {
  background: var(--border-strong);
  opacity: 0.5;
}

.preview-activity__axis {
  display: flex;
  justify-content: space-between;
  color: var(--text-faint);
  font-size: 10px;
  font-variant-numeric: tabular-nums;
}

.preview-empty {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 8px;
  margin: 0;
  padding: var(--space-4);
  border: 1px dashed var(--border);
  border-radius: var(--radius-sm);
  color: var(--text-faint);
  font-size: var(--text-xs);
  text-align: center;
}

.preview-lightbox {
  position: fixed;
  inset: 0;
  z-index: 90;
  display: grid;
  place-items: center;
  padding: var(--space-6);
  background: color-mix(in srgb, var(--code-surface) 82%, transparent);
}

.preview-lightbox__body {
  display: flex;
  flex-direction: column;
  gap: var(--space-2);
  max-width: min(1180px, 100%);
  max-height: 100%;
}

.preview-lightbox__head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--space-3);
}

.preview-lightbox__label {
  color: var(--code-text);
  font-size: var(--text-xs);
}

.preview-lightbox__close {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  min-height: 30px;
  padding: 0 10px;
  border: 1px solid var(--code-border);
  border-radius: var(--radius-sm);
  background: transparent;
  color: var(--code-text);
  font-size: var(--text-xs);
  cursor: pointer;
}

.preview-lightbox__close:hover {
  background: color-mix(in srgb, var(--code-text) 12%, transparent);
}

.preview-lightbox__close:focus-visible {
  outline: 2px solid var(--focus-ring);
  outline-offset: 1px;
}

.preview-lightbox__status {
  margin: 0;
  padding: var(--space-4);
  color: var(--code-text);
  font-size: var(--text-sm);
  text-align: center;
}

.preview-lightbox__image {
  display: block;
  max-width: 100%;
  max-height: calc(100vh - 150px);
  border: 1px solid var(--code-border);
  border-radius: var(--radius-sm);
  background: var(--code-surface);
  object-fit: contain;
}

@media (max-width: 720px) {
  .preview-counters {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }

  .preview-frame__meta {
    grid-template-columns: 68px minmax(0, 1fr);
  }

  .preview-frame__thumb {
    width: 100%;
  }
}
</style>
