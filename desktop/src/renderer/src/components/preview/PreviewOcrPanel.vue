<script setup lang="ts">
import { computed, onBeforeUnmount, reactive, ref } from 'vue'
import {
  ChevronDown,
  ChevronRight,
  CircleAlert,
  ExternalLink,
  LoaderCircle,
  ScanLine,
} from 'lucide-vue-next'
import type { PreviewFrameDetail, PreviewOcr, PreviewStatus } from '../../../../shared/types'
import { formatCount, formatDateTime } from '../../lib/format'
import type { PreviewFrameFetch } from '../../composables/useDataPreview'
import type { PreviewFrameSummaryView, PreviewHistoryView } from './preview-shared'
import { formatClock, triggerLabel, truncateText } from './preview-shared'
import { ocrTriggerOf } from './usePreviewConfigForm'

/** OCR 条目最多展示 20 条（最近优先）。 */
const OCR_LIST_LIMIT = 20
/** 展开区最多显示 4000 字，超出时提示。 */
const OCR_TEXT_LIMIT = 4000

type OcrDetailState =
  | { readonly status: 'loading' }
  | { readonly status: 'ready'; readonly detail: PreviewFrameDetail }
  | { readonly status: 'error'; readonly error: string }

const props = defineProps<{
  status: PreviewStatus | null
  history: PreviewHistoryView | null
  fetchFrameDetail: (id: string) => Promise<PreviewFrameFetch>
}>()

const emit = defineEmits<{
  /** 请求父组件切到「记录详情」并定位该帧的 OCR 子标签。 */
  (event: 'open-detail', id: string): void
}>()

const expandedId = ref('')
const details = reactive<Record<string, OcrDetailState>>({})
let disposed = false

onBeforeUnmount(() => {
  disposed = true
})

const frames = computed<readonly PreviewFrameSummaryView[]>(() => props.history?.frames ?? [])

const ocrEntries = computed<readonly PreviewFrameSummaryView[]>(() =>
  frames.value.filter((item) => typeof item.ocrChars === 'number' && item.ocrChars > 0),
)

const ocrRows = computed<readonly PreviewFrameSummaryView[]>(() =>
  ocrEntries.value.slice(0, OCR_LIST_LIMIT),
)

const engineText = computed(() => {
  const ocr = props.status?.ocr
  if (ocr === undefined) return '读取中'
  const engine = ocr.engine.trim()
  return engine.length > 0 ? engine : '未生效'
})

const selectedText = computed(() => {
  const ocr = props.status?.ocr
  if (ocr === undefined) return '读取中'
  const selected = ocr.selected.trim()
  return selected.length > 0 ? selected : '未确定'
})

const availabilityState = computed<'loading' | 'ok' | 'danger'>(() => {
  const ocr = props.status?.ocr
  if (ocr === undefined) return 'loading'
  return ocr.available ? 'ok' : 'danger'
})

const availabilityText = computed(() => {
  const state = availabilityState.value
  if (state === 'loading') return '读取中'
  return state === 'ok' ? '可用' : '不可用'
})

/**
 * 触发摘要：旧引擎没有 `status.ocr.trigger` 时不显示。
 *
 * - auto：`触发：自动（少于 {minChars} 字或少于 {minLines} 行时跑 OCR）`，
 *   `minLines === 0` 时省略行数部分；
 * - always：`触发：总是 OCR`；
 * - 有强制进程时追加 `· 强制进程 {n} 个`。
 */
const triggerSummary = computed(() => {
  const trigger = ocrTriggerOf(props.status)
  if (trigger === null) return ''
  const forceCount = Array.isArray(trigger.forceProcesses) ? trigger.forceProcesses.length : 0
  const forcePart = forceCount > 0 ? ` · 强制进程 ${forceCount} 个` : ''
  if (trigger.mode === 'always') return `触发：总是 OCR${forcePart}`
  const minChars = typeof trigger.minChars === 'number' ? trigger.minChars : 0
  const minLines = typeof trigger.minLines === 'number' ? trigger.minLines : 0
  const linesPart = minLines > 0 ? `或少于 ${minLines} 行` : ''
  return `触发：自动（少于 ${minChars} 字${linesPart}时跑 OCR）${forcePart}`
})

const unavailableReason = computed(() => {
  const ocr = props.status?.ocr
  if (ocr === undefined || ocr.available) return ''
  const detail = ocr.detail.trim()
  return detail.length > 0 ? detail : '采集端未说明引擎不可用的原因。'
})

/**
 * 空态原因只给一条，顺序固定：数据源关闭 → 引擎关闭 → 引擎不可用 →
 * 有帧但都没识别到文字 → 还没有采集记录。
 */
const emptyReason = computed(() => {
  const current = props.status
  if (current !== null) {
    const source = current.sources.ocr
    if (source !== undefined && source.enabled === false) {
      return 'OCR 文本数据源已关闭，去「采集设置」打开它。'
    }
    const ocr = current.ocr
    if (ocr !== undefined && ocr.selected === 'off') {
      return 'OCR 引擎被设为「关闭」，现在只用可访问性树文本。'
    }
    if (ocr !== undefined && !ocr.available) {
      return ocr.detail.trim().length > 0 ? ocr.detail.trim() : 'OCR 引擎当前不可用。'
    }
  }
  if (props.history === null) return ''
  if (frames.value.length > 0) {
    return `最近 ${formatCount(frames.value.length)} 帧都没有识别到文字：可访问性树文本已经够用时引擎会跳过 OCR（终端类应用才会强制走 OCR）。想验证引擎本身，可切到 RapidOCR 并打开一个纯图片窗口。`
  }
  return '还没有采集记录。'
})

const showEmpty = computed(() => ocrRows.value.length === 0 && emptyReason.value.length > 0)
const showPending = computed(() => ocrRows.value.length === 0 && emptyReason.value.length === 0)

function stateOf(id: string): OcrDetailState | null {
  return details[id] ?? null
}

function isLoading(id: string): boolean {
  return stateOf(id)?.status === 'loading'
}

function errorOf(id: string): string {
  const state = stateOf(id)
  return state?.status === 'error' ? state.error : ''
}

function detailOf(id: string): PreviewFrameDetail | null {
  const state = stateOf(id)
  return state?.status === 'ready' ? state.detail : null
}

function ocrOf(id: string): PreviewOcr | null {
  return detailOf(id)?.ocr ?? null
}

function ocrTextOf(id: string): string {
  const ocr = ocrOf(id)
  return ocr === null || typeof ocr.text !== 'string' ? '' : ocr.text
}

function ocrMetaOf(id: string): string {
  const ocr = ocrOf(id)
  if (ocr === null) return ''
  const engine = ocr.engine.trim().length > 0 ? ocr.engine : '未知引擎'
  return `引擎 ${engine} · ${formatCount(ocr.chars)} 字 · ${formatCount(ocr.ms)} ms`
}

function rowTruncated(item: PreviewFrameSummaryView): boolean {
  const ocr = ocrOf(item.id)
  if (ocr !== null) return ocr.truncated
  // 摘要里没有 truncated 字段：OCR 文本上限 4000 字，达到上限即视为可能截断。
  return typeof item.ocrChars === 'number' && item.ocrChars >= OCR_TEXT_LIMIT
}

async function toggle(id: string): Promise<void> {
  if (expandedId.value === id) {
    expandedId.value = ''
    return
  }
  expandedId.value = id
  const current = stateOf(id)
  if (current?.status === 'ready') return
  details[id] = { status: 'loading' }
  try {
    const result = await props.fetchFrameDetail(id)
    if (disposed) return
    details[id] = result.ok
      ? { status: 'ready', detail: result.data }
      : { status: 'error', error: result.error }
  } catch {
    if (disposed) return
    details[id] = { status: 'error', error: '无法读取该帧 OCR 文本' }
  }
}
</script>

<template>
  <section class="preview-ocr" data-test="preview-ocr" aria-label="OCR 文本">
    <header class="preview-ocr__status" data-test="preview-ocr-status">
      <p class="preview-ocr__engine">
        实际引擎：<strong>{{ engineText }}</strong>（选择：{{ selectedText }}）
        <span
          class="badge"
          :class="{
            'badge--ok': availabilityState === 'ok',
            'badge--danger': availabilityState === 'danger',
          }"
          data-test="preview-ocr-availability"
        >
          {{ availabilityText }}        </span>
      </p>
      <p v-if="unavailableReason.length > 0" class="preview-ocr__reason" data-test="preview-ocr-engine-reason">
        {{ unavailableReason }}
      </p>
      <p class="preview-ocr__summary" data-test="preview-ocr-summary">
        最近 {{ formatCount(frames.length) }} 帧中 {{ formatCount(ocrEntries.length) }} 条有 OCR 文本。
        <span v-if="ocrEntries.length > OCR_LIST_LIMIT" class="preview-ocr__summary-hint">
          列表只显示最近 {{ OCR_LIST_LIMIT }} 条。
        </span>
      </p>
      <p
        v-if="triggerSummary.length > 0"
        class="preview-ocr__summary"
        data-test="preview-ocr-trigger-summary"
      >
        {{ triggerSummary }}
      </p>
    </header>

    <ul v-if="ocrRows.length > 0" class="preview-ocr__list" data-test="preview-ocr-list">
      <li v-for="item in ocrRows" :key="item.id" class="preview-ocr__row">
        <div class="preview-ocr__head">
          <button
            type="button"
            class="preview-ocr__entry"
            data-test="preview-ocr-item"
            :data-frame-id="item.id"
            :aria-expanded="expandedId === item.id"
            @click="toggle(item.id)"
          >
            <span class="preview-ocr__top">
              <span class="mono preview-ocr__time" :title="formatDateTime(item.ts)">
                {{ formatClock(item.ts) }}
              </span>
              <span class="badge badge--accent">{{ triggerLabel(item.trigger) }}</span>
              <span class="preview-ocr__process">
                {{ item.process.length > 0 ? item.process : '未知进程' }}
              </span>
              <span class="preview-ocr__title">
                {{ item.title.length > 0 ? item.title : '无窗口标题' }}
              </span>
            </span>
            <span class="preview-ocr__foot">
              <span>引擎 {{ item.ocrEngine.length > 0 ? item.ocrEngine : '未知' }}</span>
              <span>{{ formatCount(item.ocrChars) }} 字</span>
              <span>{{ formatCount(item.ocrMs) }} ms</span>
              <span v-if="rowTruncated(item)" class="badge badge--warn">已截断</span>
            </span>
          </button>
          <div class="preview-ocr__actions">
            <button
              type="button"
              class="link-btn preview-ocr__toggle"
              data-test="preview-ocr-toggle"
              :aria-label="expandedId === item.id ? '收起 OCR 全文' : '展开 OCR 全文'"
              @click="toggle(item.id)"
            >
              <ChevronDown v-if="expandedId === item.id" :size="12" :stroke-width="2" aria-hidden="true" />
              <ChevronRight v-else :size="12" :stroke-width="2" aria-hidden="true" />
              {{ expandedId === item.id ? '收起' : '展开' }}
            </button>
            <button
              type="button"
              class="link-btn preview-ocr__open-detail"
              data-test="preview-ocr-open-detail"
              :data-frame-id="item.id"
              :aria-label="`在记录详情里查看 ${formatClock(item.ts)} 这一帧的 OCR`"
              @click="emit('open-detail', item.id)"
            >
              <ExternalLink :size="12" :stroke-width="2" aria-hidden="true" />
              在详情中查看
            </button>
          </div>
        </div>

        <div v-if="expandedId === item.id" class="preview-ocr__expand">
          <p v-if="isLoading(item.id)" class="preview-empty" data-test="preview-ocr-loading">
            <LoaderCircle class="spinner" :size="14" :stroke-width="2" aria-hidden="true" />
            正在读取 OCR 全文…
          </p>
          <div
            v-else-if="errorOf(item.id).length > 0"
            class="notice notice--danger"
            role="status"
            data-test="preview-ocr-error"
          >
            <CircleAlert :size="15" :stroke-width="2" aria-hidden="true" />
            <div>
              <strong>无法读取 OCR 全文</strong>
              {{ errorOf(item.id) }}
            </div>
          </div>
          <template v-else-if="detailOf(item.id) !== null">
            <p class="preview-ocr__meta">
              {{ ocrMetaOf(item.id) }}
              <span v-if="ocrOf(item.id)?.truncated" class="badge badge--warn">已截断</span>
            </p>
            <pre
              v-if="ocrTextOf(item.id).length > 0"
              class="preview-ocr__text"
              data-test="preview-ocr-text"
            >{{ truncateText(ocrTextOf(item.id), OCR_TEXT_LIMIT) }}</pre>
            <p v-else class="preview-empty" data-test="preview-ocr-text-empty">
              该帧没有 OCR 文本
            </p>
            <p
              v-if="ocrTextOf(item.id).length > OCR_TEXT_LIMIT || ocrOf(item.id)?.truncated"
              class="preview-ocr__truncated-hint"
              data-test="preview-ocr-truncated-hint"
            >
              全文超过 {{ formatCount(OCR_TEXT_LIMIT) }} 字，这里只显示前
              {{ formatCount(OCR_TEXT_LIMIT) }} 字。
            </p>
          </template>
        </div>
      </li>
    </ul>

    <div v-else-if="showEmpty" class="preview-ocr__empty" data-test="preview-ocr-empty">
      <ScanLine :size="18" :stroke-width="2" aria-hidden="true" />
      <p class="preview-ocr__empty-reason" data-test="preview-ocr-empty-reason">
        {{ emptyReason }}
      </p>
    </div>

    <p v-else-if="showPending" class="preview-empty" data-test="preview-ocr-pending">
      <LoaderCircle class="spinner" :size="14" :stroke-width="2" aria-hidden="true" />
      正在读取 OCR 状态与采集历史…
    </p>
  </section>
</template>

<style scoped>
.preview-ocr {
  display: flex;
  flex-direction: column;
  gap: var(--space-2);
  padding: var(--space-3) var(--space-4);
  border: 1px solid var(--border);
  border-radius: var(--radius-card);
  background: var(--surface);
}

.preview-ocr__status {
  display: flex;
  flex-direction: column;
  gap: 3px;
  padding-bottom: var(--space-2);
  border-bottom: 1px solid var(--border);
}

.preview-ocr__engine {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 4px 6px;
  margin: 0;
  color: var(--text-muted);
  font-size: var(--text-xs);
}

.preview-ocr__engine strong {
  color: var(--ink);
  font-family: var(--font-mono);
  font-weight: 600;
}

.preview-ocr__reason {
  margin: 0;
  color: var(--danger-ink);
  font-size: var(--text-xs);
  line-height: 1.6;
}

.preview-ocr__summary {
  margin: 0;
  color: var(--text-faint);
  font-size: var(--text-xs);
}

.preview-ocr__summary-hint {
  color: var(--text-faint);
}

.preview-ocr__list {
  display: flex;
  flex-direction: column;
  gap: 2px;
  margin: 0;
  padding: 0;
  list-style: none;
}

.preview-ocr__row {
  border-top: 1px solid var(--border);
}

.preview-ocr__row:first-child {
  border-top: 0;
}

.preview-ocr__head {
  display: flex;
  align-items: flex-start;
  gap: var(--space-2);
}

.preview-ocr__entry {
  display: flex;
  flex: 1;
  min-width: 0;
  flex-direction: column;
  gap: 3px;
  padding: 7px 8px;
  border: 1px solid transparent;
  border-radius: var(--radius-sm);
  background: transparent;
  color: inherit;
  text-align: left;
  cursor: pointer;
}

.preview-ocr__entry:hover {
  background: var(--surface-sunken);
}

.preview-ocr__entry:focus-visible {
  outline: 2px solid var(--focus-ring);
  outline-offset: 1px;
}

.preview-ocr__entry[aria-expanded='true'] {
  border-color: color-mix(in srgb, var(--accent) 24%, transparent);
  background: var(--focus-soft);
}

.preview-ocr__top {
  display: flex;
  min-width: 0;
  flex-wrap: wrap;
  align-items: center;
  gap: 4px var(--space-2);
}

.preview-ocr__time {
  color: var(--text-faint);
  font-size: 10.5px;
  font-variant-numeric: tabular-nums;
}

.preview-ocr__process {
  min-width: 0;
  color: var(--ink);
  font-size: var(--text-xs);
  font-weight: 500;
}

.preview-ocr__title {
  min-width: 0;
  flex: 1;
  overflow: hidden;
  color: var(--text-muted);
  font-size: var(--text-xs);
  text-overflow: ellipsis;
  white-space: nowrap;
}

.preview-ocr__foot {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 4px var(--space-2);
  color: var(--text-faint);
  font-size: 10.5px;
}

.preview-ocr__toggle {
  display: inline-flex;
  flex: none;
  align-items: center;
  gap: 3px;
  padding: 4px 2px;
  color: var(--text-muted);
  font-size: var(--text-xs);
  white-space: nowrap;
}

.preview-ocr__actions {
  display: flex;
  flex: none;
  flex-direction: column;
  align-items: flex-end;
  gap: 2px;
}

.preview-ocr__open-detail {
  display: inline-flex;
  align-items: center;
  gap: 3px;
  padding: 4px 2px;
  color: var(--accent);
  font-size: var(--text-xs);
  white-space: nowrap;
}

.preview-ocr__expand {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 8px 10px 10px;
}

.preview-ocr__meta {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 4px 6px;
  margin: 0;
  color: var(--text-faint);
  font-size: var(--text-xs);
}

.preview-ocr__text {
  max-height: 320px;
  margin: 0;
  padding: 10px;
  overflow: auto;
  border: 1px solid var(--border);
  border-radius: var(--radius-sm);
  background: var(--surface-sunken);
  color: var(--text);
  font-family: var(--font-sans);
  font-size: var(--text-sm);
  line-height: 1.7;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}

.preview-ocr__truncated-hint {
  margin: 0;
  color: var(--warning-ink);
  font-size: var(--text-xs);
}

.preview-ocr__empty {
  display: flex;
  min-height: 120px;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 8px;
  padding: var(--space-4);
  border: 1px dashed var(--border);
  border-radius: var(--radius-sm);
  color: var(--text-faint);
  text-align: center;
}

.preview-ocr__empty-reason {
  max-width: 560px;
  margin: 0;
  color: var(--text-muted);
  font-size: var(--text-xs);
  line-height: 1.7;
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
</style>
