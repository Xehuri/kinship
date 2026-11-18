<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import {
  Accessibility,
  ArrowLeft,
  CircleAlert,
  ImageOff,
  ListTree,
  LoaderCircle,
} from 'lucide-vue-next'
import type {
  PreviewFrame,
  PreviewUiaSnapshot,
  PreviewWindowEntry,
  PreviewWindows,
} from '../../../../shared/types'
import { formatCount, formatDateTime } from '../../lib/format'
import {
  formatPercent,
  formatRect,
  frameAligned,
  frameDedupedHits,
  frameElementCount,
  frameElements,
  frameOcrSummary,
  frameText,
  frameTextChars,
  frameTextHash,
  frameTriggerDetail,
  isSelfWindow,
  textSourceLabel,
  triggerLabel,
  truncateText,
  uiaNodeLines,
  windowLabel,
} from './preview-shared'

type PreviewDetailTab = 'text' | 'ocr' | 'elements'

const props = withDefaults(
  defineProps<{
    detail: PreviewFrame | null
    loading: boolean
    error: string | null
    emptyReason: 'no-selection' | 'no-frames'
    screenDisabled: boolean
    uiaTest: PreviewUiaSnapshot | null
    uiaTestError: string | null
    testingUia: boolean
    windows: PreviewWindows | null
    windowsError: string | null
    /**
     * 进入详情时定位的子标签。父组件从 OCR 列表跳转时传 'ocr'，从历史列表
     * 跳转时传 'text'；之后用户手动点子标签不再跟随。
     */
    initialTab?: PreviewDetailTab
  }>(),
  { initialTab: 'text' },
)

const emit = defineEmits<{
  (event: 'back'): void
  (event: 'open-lightbox'): void
  (event: 'read-uia', hwnd: number): void
  (event: 'load-windows'): void
  /** 详情里没有 OCR 内容时，请求父组件切到「OCR 文本」标签。 */
  (event: 'open-ocr-list'): void
}>()

const COUNTDOWN_SECONDS = 3
const UIA_TEST_NODE_LIMIT = 20
const WINDOW_OPTION_LIMIT = 20

const tab = ref<PreviewDetailTab>('text')

/**
 * 父组件指定初始子标签（从 OCR 列表直达时为 'ocr'，从历史列表跳转时为
 * 'text'）。只在 prop 变化时生效；用户手动点子标签后不会再被覆盖。
 */
watch(
  () => props.initialTab,
  (next) => {
    tab.value = next
  },
  { immediate: true },
)

const countdown = ref(0)
const windowOpen = ref(false)
let countdownTimer: ReturnType<typeof setInterval> | null = null

const heading = computed(() => {
  const current = props.detail
  if (current === null) return '采集详情'
  return current.title.length > 0 ? current.title : '无窗口标题'
})

const text = computed(() => (props.detail === null ? '' : frameText(props.detail)))
const ocrText = computed(() => {
  const current = props.detail
  if (current === null || current.ocr === null) return ''
  return typeof current.ocr.text === 'string' ? current.ocr.text : ''
})
const ocrEngineLabel = computed(() => {
  const ocr = props.detail?.ocr ?? null
  if (ocr === null) return '未知'
  return ocr.engine.trim().length > 0 ? ocr.engine : '未知'
})
const ocrElapsedMs = computed(() => props.detail?.ocr?.ms ?? 0)

/** 帧上的「本帧没跑 OCR」原因；旧引擎/旧帧缺失时按空串处理。 */
type PreviewFrameWithOcrSkip = PreviewFrame & { readonly ocrSkipReason?: string }
const ocrSkipReason = computed(() => {
  const frame = props.detail as PreviewFrameWithOcrSkip | null
  const reason = frame?.ocrSkipReason
  return typeof reason === 'string' ? reason.trim() : ''
})
const elements = computed(() => (props.detail === null ? [] : frameElements(props.detail)))
const detailUia = computed(() => props.detail?.uia ?? null)

const uiaSummary = computed(() => {
  const uia = detailUia.value
  if (uia === null || uia === undefined) return '无 UIA 数据'
  const parts = [
    uia.app.length > 0 ? uia.app : '未知应用',
    `${formatCount(uia.elements)} 元素`,
    `${formatCount(uia.chars)} 字符`,
    `${formatCount(uia.elapsedMs)} ms`,
  ]
  if (uia.title.length > 0) parts.push(uia.title)
  if (uia.detail.length > 0) parts.push(uia.detail)
  return parts.join(' · ')
})

const uiaTestNodes = computed(() => (props.uiaTest?.nodes ?? []).slice(0, UIA_TEST_NODE_LIMIT))
const uiaTestView = computed(() => {
  const snapshot = props.uiaTest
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

const windowOptions = computed<readonly PreviewWindowEntry[]>(() => {
  const list = props.windows?.windows ?? []
  return list.slice(0, WINDOW_OPTION_LIMIT)
})

const windowNote = computed(() => {
  const current = props.windows
  if (current === null) return ''
  return current.available ? '' : current.detail
})

function stopCountdown(): void {
  if (countdownTimer !== null) {
    clearInterval(countdownTimer)
    countdownTimer = null
  }
  countdown.value = 0
}

function startCountdown(): void {
  if (countdownTimer !== null || props.testingUia) return
  countdown.value = COUNTDOWN_SECONDS
  countdownTimer = setInterval(() => {
    if (countdown.value > 1) {
      countdown.value -= 1
      return
    }
    stopCountdown()
    emit('read-uia', 0)
  }, 1000)
}

function toggleWindows(): void {
  windowOpen.value = !windowOpen.value
  if (windowOpen.value) emit('load-windows')
}

function chooseWindow(entry: PreviewWindowEntry): void {
  windowOpen.value = false
  stopCountdown()
  emit('read-uia', entry.hwnd)
}

onBeforeUnmount(stopCountdown)
</script>

<template>
  <section class="preview-detail" data-test="preview-detail" aria-label="采集详情">
    <div class="preview-detail__bar">
      <button
        type="button"
        class="btn btn--ghost btn--sm"
        data-test="preview-detail-back"
        @click="emit('back')"
      >
        <ArrowLeft :size="13" :stroke-width="2" aria-hidden="true" />
        返回历史
      </button>
      <span
        v-if="detail !== null"
        class="mono preview-detail__current"
        data-test="preview-detail-current"
      >
        {{ detail.id }} · {{ formatDateTime(detail.ts) }}
      </span>
      <span v-else class="preview-detail__current preview-detail__current--empty">
        未选中记录
      </span>
    </div>

    <header class="preview-detail__head">
      <div class="preview-detail__heading">
        <h3 class="preview-detail__name">{{ heading }}</h3>
        <p v-if="detail !== null" class="preview-detail__sub">
          <span class="mono" data-test="preview-detail-time">{{ formatDateTime(detail.ts) }}</span>
          <span class="badge badge--accent" data-test="preview-frame-trigger">
            {{ triggerLabel(detail.trigger) }}
          </span>
          <span class="preview-detail__process">{{ detail.process }}</span>
        </p>
        <p v-else class="preview-detail__sub">选中一条采集记录查看帧详情与文本。</p>
      </div>
      <div class="preview-detail__actions">
        <button
          type="button"
          class="btn btn--sm"
          data-test="preview-detail-read-uia"
          :disabled="testingUia || countdown > 0"
          @click="startCountdown"
        >
          读取 UIA 树
        </button>
        <button
          type="button"
          class="btn btn--ghost btn--sm"
          data-test="preview-detail-original"
          :disabled="detail === null"
          @click="emit('open-lightbox')"
        >
          查看原图
        </button>
      </div>
    </header>

    <div v-if="detail !== null" class="preview-detail__body">
      <div class="preview-detail__overview">
        <button
          type="button"
          class="preview-detail__thumb"
          data-test="preview-frame-open"
          aria-label="查看该帧原图"
          @click="emit('open-lightbox')"
        >
          <img :src="detail.thumb" alt="采集帧缩略图" />
        </button>
        <dl class="kv preview-detail__kv">
          <dt>前台应用</dt>
          <dd data-test="preview-frame-app">{{ detail.process }}</dd>
          <dt>窗口标题</dt>
          <dd class="preview-detail__kv-title" data-test="preview-frame-title">
            {{ detail.title.length > 0 ? detail.title : '无窗口标题' }}
          </dd>
          <dt>触发</dt>
          <dd class="preview-detail__badges">
            <span
              v-if="frameTriggerDetail(detail).length > 0"
              class="preview-detail__trigger-detail"
            >
              {{ frameTriggerDetail(detail) }}
            </span>
            <span
              v-if="frameAligned(detail) === false"
              class="badge badge--warn"
              data-test="preview-frame-aligned-warning"
            >
              焦点已变，文本已丢弃
            </span>
            <span
              v-if="frameDedupedHits(detail) > 0"
              class="badge badge--warn"
              data-test="preview-frame-deduped"
            >
              合并 {{ formatCount(frameDedupedHits(detail)) }} 次
            </span>
          </dd>
          <dt>文本来源</dt>
          <dd>
            <span class="badge badge--accent" data-test="preview-frame-text-source">
              {{ textSourceLabel(detail.textSource) }}
            </span>
          </dd>
          <dt>元素</dt>
          <dd data-test="preview-frame-elements">{{ formatCount(frameElementCount(detail)) }} 个</dd>
          <dt>字符</dt>
          <dd data-test="preview-frame-text-chars">{{ formatCount(frameTextChars(detail)) }} 字</dd>
          <dt>变化率</dt>
          <dd>{{ formatPercent(detail.changeRatio) }}</dd>
          <dt>尺寸</dt>
          <dd class="mono">{{ detail.width }} × {{ detail.height }}</dd>
          <dt>OCR</dt>
          <dd>{{ frameOcrSummary(detail) }}</dd>
        </dl>
      </div>

      <div class="preview-detail__tabs" role="tablist" aria-label="详情文本">
        <button
          type="button"
          role="tab"
          class="preview-detail__tab"
          :class="{ 'is-active': tab === 'text' }"
          :aria-selected="tab === 'text'"
          data-test="preview-detail-tab-text"
          @click="tab = 'text'"
        >
          结构化文本
        </button>
        <button
          type="button"
          role="tab"
          class="preview-detail__tab"
          :class="{ 'is-active': tab === 'ocr' }"
          :aria-selected="tab === 'ocr'"
          data-test="preview-detail-tab-ocr"
          @click="tab = 'ocr'"
        >
          OCR 文本
        </button>
        <button
          type="button"
          role="tab"
          class="preview-detail__tab"
          :class="{ 'is-active': tab === 'elements' }"
          :aria-selected="tab === 'elements'"
          data-test="preview-detail-tab-elements"
          @click="tab = 'elements'"
        >
          元素表
        </button>
      </div>

      <div class="preview-detail__panels">
        <div v-show="tab === 'text'" class="preview-detail__panel" role="tabpanel" data-test="preview-detail-text">
          <p v-if="text.length > 0" class="preview-detail__text" data-test="preview-frame-text">
            {{ truncateText(text, 4000) }}
          </p>
          <p v-else class="preview-empty" data-test="preview-frame-text-empty">
            <ListTree :size="14" :stroke-width="2" aria-hidden="true" />
            该帧没有结构化文本
          </p>
        </div>

        <div v-show="tab === 'ocr'" class="preview-detail__panel" role="tabpanel" data-test="preview-detail-ocr">
          <template v-if="detail.ocr !== null">
            <p class="preview-detail__ocr-meta">
              引擎 {{ detail.ocr.engine.length > 0 ? detail.ocr.engine : '未知' }}
              <span>· {{ formatCount(detail.ocr.chars) }} 字</span>
              <span>· {{ formatCount(detail.ocr.ms) }} ms</span>
              <span v-if="detail.ocr.truncated" class="badge badge--warn">已截断</span>
            </p>
            <p
              v-if="ocrText.length > 0"
              class="preview-detail__text"
              data-test="preview-frame-ocr-text"
            >
              {{ truncateText(ocrText, 4000) }}
            </p>
            <div v-else class="preview-detail__ocr-empty" data-test="preview-detail-ocr-empty">
              <p class="preview-detail__ocr-empty-reason" data-test="preview-detail-ocr-empty-reason">
                该帧 OCR 没有识别到文字（引擎 {{ ocrEngineLabel }}，耗时 {{ formatCount(ocrElapsedMs) }} ms）。
              </p>
              <button
                type="button"
                class="btn btn--sm"
                data-test="preview-detail-open-ocr-list"
                @click="emit('open-ocr-list')"
              >
                去 OCR 文本列表
              </button>
            </div>
          </template>
          <div v-else class="preview-detail__ocr-empty" data-test="preview-detail-ocr-empty">
            <p
              v-if="ocrSkipReason.length > 0"
              class="preview-detail__ocr-empty-reason"
              data-test="preview-detail-ocr-skip"
            >
              本帧未跑 OCR：{{ ocrSkipReason }}
            </p>
            <p
              v-else
              class="preview-detail__ocr-empty-reason"
              data-test="preview-detail-ocr-empty-reason"
            >
              该帧没有 OCR 数据。可访问性树文本已经够用时引擎会跳过 OCR；可以到「OCR 文本」标签看命中 OCR 的其它帧。
            </p>
            <button
              type="button"
              class="btn btn--sm"
              data-test="preview-detail-open-ocr-list"
              @click="emit('open-ocr-list')"
            >
              去 OCR 文本列表
            </button>
          </div>
        </div>

        <div
          v-show="tab === 'elements'"
          class="preview-detail__panel"
          role="tabpanel"
          data-test="preview-detail-elements"
        >
          <table v-if="elements.length > 0" class="preview-elements" data-test="preview-frame-elements-table">
            <thead>
              <tr>
                <th scope="col">角色</th>
                <th scope="col">名称</th>
                <th scope="col">矩形</th>
                <th scope="col">深度</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="(node, index) in elements" :key="`${detail.id}-${index}`">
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
      </div>

      <details class="preview-detail__fold" data-test="preview-detail-trigger">
        <summary>触发与去重信息</summary>
        <dl class="kv preview-detail__fold-kv">
          <dt>触发</dt>
          <dd>{{ triggerLabel(detail.trigger) }}</dd>
          <dt>触发细节</dt>
          <dd>{{ frameTriggerDetail(detail).length > 0 ? frameTriggerDetail(detail) : '—' }}</dd>
          <dt>文本 hash</dt>
          <dd class="mono">{{ frameTextHash(detail).length > 0 ? frameTextHash(detail) : '—' }}</dd>
          <dt>焦点对齐</dt>
          <dd>{{ frameAligned(detail) === false ? '焦点已变，文本已丢弃' : '一致' }}</dd>
          <dt>合并次数</dt>
          <dd>{{ formatCount(frameDedupedHits(detail)) }}</dd>
          <dt>UIA 摘要</dt>
          <dd>{{ uiaSummary }}</dd>
        </dl>
      </details>
    </div>

    <p v-else-if="loading" class="preview-empty" data-test="preview-detail-loading">
      <LoaderCircle class="spinner" :size="14" :stroke-width="2" aria-hidden="true" />
      正在读取帧详情…
    </p>
    <div v-else-if="error" class="notice notice--danger" role="status" data-test="preview-detail-error">
      <CircleAlert :size="15" :stroke-width="2" aria-hidden="true" />
      <div>
        <strong>无法读取该帧详情</strong>
        {{ error }}
      </div>
    </div>
    <div v-else class="preview-detail__empty" data-test="preview-detail-empty">
      <ImageOff :size="18" :stroke-width="2" aria-hidden="true" />
      <p class="preview-detail__empty-title" data-test="preview-frame-empty">
        {{ emptyReason === 'no-frames' ? '等待采集…' : '在「采集历史」里选择一条采集记录' }}
      </p>
      <p class="preview-detail__empty-hint">
        {{
          screenDisabled
            ? '屏幕帧采集已关闭：在「采集设置」里开启后开始采集。'
            : emptyReason === 'no-frames'
              ? '还没有采集到任何屏幕帧，可点工具条上的「立即采集」。'
              : '切到「采集历史」标签，点任意一行即可查看该帧的缩略图、元数据与文本。'
        }}
      </p>
    </div>

    <section class="preview-uia" data-test="preview-uia" aria-label="UI Automation 读取">
      <header class="preview-uia__head">
        <h4 class="preview-uia__title">
          <Accessibility :size="13" :stroke-width="2" aria-hidden="true" />
          UI Automation 读取
        </h4>
        <p class="preview-uia__desc">
          读取指定窗口的可访问性树，只在本机内存使用。点「读取 UIA（3 秒后）」后请立刻切到要读取的窗口。
        </p>
      </header>

      <div class="preview-uia__actions">
        <button
          type="button"
          class="btn btn--sm"
          data-test="preview-uia-test"
          :disabled="testingUia || countdown > 0"
          @click="startCountdown"
        >
          <LoaderCircle v-if="testingUia" class="spinner" :size="13" :stroke-width="2" aria-hidden="true" />
          {{
            testingUia
              ? '读取中…'
              : countdown > 0
                ? `${countdown}`
                : '读取 UIA（3 秒后）'
          }}
        </button>
        <button
          type="button"
          class="btn btn--ghost btn--sm"
          data-test="preview-uia-window-select"
          :disabled="testingUia"
          @click="toggleWindows"
        >
          选择窗口…
        </button>
        <span class="preview-uia__hint">单次读取通常不到 2 秒，引擎硬超时 1.5 秒后放弃本次并给出原因。</span>
      </div>

      <p v-if="countdown > 0" class="preview-uia__countdown" data-test="preview-uia-countdown">
        {{ countdown }} 秒后读取前台窗口，请立刻切到要读取的窗口。
      </p>

      <div v-if="windowOpen" class="preview-uia__windows" data-test="preview-uia-windows">
        <p v-if="windowsError" class="preview-uia__windows-note" data-test="preview-uia-windows-error">
          {{ windowsError }}
        </p>
        <p
          v-else-if="windowOptions.length === 0"
          class="preview-uia__windows-note"
          data-test="preview-uia-windows-empty"
        >
          {{ windowNote.length > 0 ? windowNote : '没有可选的窗口。' }}
        </p>
        <ul v-else class="preview-uia__window-list">
          <li v-for="entry in windowOptions" :key="entry.hwnd">
            <button
              type="button"
              class="preview-uia__window-option"
              data-test="preview-uia-window-option"
              :data-hwnd="entry.hwnd"
              @click="chooseWindow(entry)"
            >
              <span class="preview-uia__window-label">{{ windowLabel(entry) }}</span>
              <span v-if="isSelfWindow(entry)" class="badge">本应用</span>
            </button>
          </li>
        </ul>
      </div>

      <p v-if="testingUia" class="preview-empty" data-test="preview-uia-test-loading">
        <LoaderCircle class="spinner" :size="14" :stroke-width="2" aria-hidden="true" />
        正在读取 UIA 树…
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
        尚未读取：可倒计时后读当前前台窗口，或从窗口列表里指定一个窗口。
      </p>
    </section>
  </section>
</template>

<style scoped>
.preview-detail {
  display: flex;
  min-width: 0;
  min-height: 0;
  flex-direction: column;
  gap: var(--space-3);
  padding: var(--space-3) var(--space-4);
  border: 1px solid var(--border);
  border-radius: var(--radius-card);
  background: var(--surface);
}

.preview-detail__bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--space-2) var(--space-3);
  padding-bottom: var(--space-2);
  border-bottom: 1px solid var(--border);
}

.preview-detail__current {
  min-width: 0;
  overflow: hidden;
  color: var(--text-faint);
  font-size: 10.5px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.preview-detail__current--empty {
  color: var(--text-faint);
}

.preview-detail__head {
  display: flex;
  flex-wrap: wrap;
  align-items: flex-start;
  justify-content: space-between;
  gap: var(--space-2) var(--space-3);
}

.preview-detail__heading {
  min-width: 0;
}

.preview-detail__name {
  margin: 0;
  overflow-wrap: anywhere;
  color: var(--ink);
  font-family: var(--font-display);
  font-size: var(--text-base);
  font-weight: 600;
}

.preview-detail__sub {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 3px var(--space-2);
  margin: 2px 0 0;
  color: var(--text-faint);
  font-size: var(--text-xs);
}

.preview-detail__process {
  color: var(--text-muted);
}

.preview-detail__actions {
  display: flex;
  flex-wrap: wrap;
  gap: var(--space-2);
}

.preview-detail__body {
  display: flex;
  flex-direction: column;
  gap: var(--space-3);
  min-width: 0;
}

.preview-detail__overview {
  display: flex;
  flex-wrap: wrap;
  align-items: flex-start;
  gap: var(--space-3);
}

.preview-detail__thumb {
  width: 280px;
  max-width: 100%;
  padding: 0;
  overflow: hidden;
  border: 1px solid var(--border);
  border-radius: var(--radius-sm);
  background: var(--surface-sunken);
  aspect-ratio: 16 / 9;
  cursor: zoom-in;
}

.preview-detail__thumb:hover {
  border-color: var(--border-strong);
}

.preview-detail__thumb:focus-visible {
  outline: 2px solid var(--focus-ring);
  outline-offset: 1px;
}

.preview-detail__thumb img {
  display: block;
  width: 100%;
  height: 100%;
  object-fit: cover;
}

.preview-detail__kv {
  flex: 1;
  min-width: 240px;
  grid-template-columns: 68px minmax(0, 1fr);
  align-content: start;
}

.preview-detail__kv-title {
  overflow-wrap: anywhere;
}

.preview-detail__badges {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 3px var(--space-2);
}

.preview-detail__trigger-detail {
  color: var(--text-faint);
  font-size: var(--text-xs);
  overflow-wrap: anywhere;
}

.preview-detail__tabs {
  display: flex;
  flex-wrap: wrap;
  gap: 2px;
  padding: 2px;
  border: 1px solid var(--border);
  border-radius: var(--radius-sm);
  background: var(--surface-sunken);
}

.preview-detail__tab {
  min-height: 26px;
  padding: 0 10px;
  border: 0;
  border-radius: var(--radius-xs);
  background: transparent;
  color: var(--text-muted);
  font-size: var(--text-xs);
  cursor: pointer;
}

.preview-detail__tab:hover {
  color: var(--ink);
}

.preview-detail__tab.is-active {
  background: var(--surface);
  color: var(--ink);
  font-weight: 600;
}

.preview-detail__tab:focus-visible {
  outline: 2px solid var(--focus-ring);
  outline-offset: 1px;
}

.preview-detail__panels {
  min-height: 120px;
  padding: 10px;
  border: 1px solid var(--border);
  border-radius: var(--radius-sm);
  background: var(--surface-sunken);
}

.preview-detail__panel {
  min-width: 0;
}

.preview-detail__text {
  max-height: 360px;
  margin: 0;
  overflow-y: auto;
  color: var(--text);
  font-size: var(--text-sm);
  line-height: 1.7;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}

.preview-detail__ocr-meta {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 3px 6px;
  margin: 0 0 6px;
  color: var(--text-faint);
  font-size: var(--text-xs);
}

.preview-detail__ocr-empty {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: var(--space-2);
  padding: var(--space-3);
  border: 1px dashed var(--border);
  border-radius: var(--radius-sm);
}

.preview-detail__ocr-empty-reason {
  margin: 0;
  color: var(--text-muted);
  font-size: var(--text-xs);
  line-height: 1.7;
}

.preview-elements {
  width: 100%;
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

.preview-detail__fold {
  border: 1px solid var(--border);
  border-radius: var(--radius-sm);
  background: var(--surface-sunken);
}

.preview-detail__fold summary {
  padding: 7px 10px;
  color: var(--text-muted);
  font-size: var(--text-xs);
  list-style: none;
  cursor: pointer;
}

.preview-detail__fold summary::-webkit-details-marker {
  display: none;
}

.preview-detail__fold[open] summary {
  border-bottom: 1px solid var(--border);
  color: var(--ink);
}

.preview-detail__fold-kv {
  padding: 10px;
  grid-template-columns: 68px minmax(0, 1fr);
}

.preview-detail__empty {
  display: flex;
  min-height: 160px;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 5px;
  padding: var(--space-4);
  border: 1px dashed var(--border);
  border-radius: var(--radius-sm);
  color: var(--text-faint);
  text-align: center;
}

.preview-detail__empty-title {
  margin: 0;
  color: var(--text-muted);
  font-size: var(--text-sm);
  font-weight: 500;
}

.preview-detail__empty-hint {
  max-width: 380px;
  margin: 0;
  font-size: var(--text-xs);
  line-height: 1.6;
}

.preview-uia {
  display: flex;
  flex-direction: column;
  gap: var(--space-2);
  padding-top: var(--space-3);
  border-top: 1px solid var(--border);
}

.preview-uia__head {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 2px var(--space-3);
}

.preview-uia__title {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  margin: 0;
  color: var(--ink);
  font-size: var(--text-sm);
  font-weight: 600;
}

.preview-uia__title svg {
  color: var(--accent);
}

.preview-uia__desc {
  margin: 0;
  color: var(--text-faint);
  font-size: var(--text-xs);
  line-height: 1.6;
}

.preview-uia__actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--space-2) var(--space-3);
}

.preview-uia__actions .btn:first-child {
  min-width: 108px;
}

.preview-uia__hint {
  color: var(--text-faint);
  font-size: var(--text-xs);
}

.preview-uia__countdown {
  margin: 0;
  padding: 6px 10px;
  border-radius: var(--radius-sm);
  background: var(--focus-soft);
  color: var(--accent);
  font-size: var(--text-xs);
}

.preview-uia__windows {
  border: 1px solid var(--border);
  border-radius: var(--radius-sm);
  background: var(--surface-sunken);
}

.preview-uia__windows-note {
  margin: 0;
  padding: 9px 10px;
  color: var(--text-muted);
  font-size: var(--text-xs);
}

.preview-uia__window-list {
  display: flex;
  max-height: 240px;
  flex-direction: column;
  margin: 0;
  padding: 4px;
  overflow-y: auto;
  list-style: none;
}

.preview-uia__window-option {
  display: flex;
  width: 100%;
  align-items: center;
  justify-content: space-between;
  gap: var(--space-2);
  padding: 6px 8px;
  border: 0;
  border-radius: var(--radius-xs);
  background: transparent;
  color: var(--ink);
  font-size: var(--text-xs);
  text-align: left;
  cursor: pointer;
}

.preview-uia__window-option:hover {
  background: var(--focus-soft);
}

.preview-uia__window-option:focus-visible {
  outline: 2px solid var(--focus-ring);
  outline-offset: 1px;
}

.preview-uia__window-label {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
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
  grid-template-columns: 68px minmax(0, 1fr);
}

.preview-uia__result-title {
  overflow-wrap: anywhere;
}

.preview-uia__result-error {
  color: var(--danger-ink);
  overflow-wrap: anywhere;
}

.preview-uia__nodes {
  max-height: 320px;
  margin: 0;
  padding: 10px;
  overflow: auto;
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

.preview-subhead {
  margin: var(--space-1) 0 0;
  color: var(--text-faint);
  font-size: 10px;
  font-weight: 600;
  letter-spacing: 0.08em;
  text-transform: uppercase;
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

@media (max-width: 720px) {
  .preview-detail__thumb {
    width: 100%;
  }

  .preview-detail__kv {
    grid-template-columns: 60px minmax(0, 1fr);
  }
}
</style>
