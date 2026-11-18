<script setup lang="ts">
import { computed, ref } from 'vue'
import { CircleAlert, LoaderCircle, SlidersHorizontal } from 'lucide-vue-next'
import type {
  PreviewCaptureMode,
  PreviewOcrEngine,
  PreviewSourceKey,
  PreviewStatus,
} from '../../../../shared/types'
import ToggleSwitch from '../ToggleSwitch.vue'
import type { PreviewFormState } from './usePreviewConfigForm'
import type { PreviewCounterItem } from './preview-shared'
import { ocrEngineLabel, PREVIEW_SOURCE_ITEMS } from './preview-shared'

interface SourceRow {
  readonly key: PreviewSourceKey
  readonly label: string
  readonly hint: string
  readonly note: string
  readonly tone: 'ok' | 'neutral' | 'danger'
}

const props = defineProps<{
  status: PreviewStatus | null
  statusError: string | null
  form: PreviewFormState
  ocrEngines: readonly PreviewOcrEngine[]
  counters: readonly PreviewCounterItem[]
  intervalError: string
  minIntervalError: string
  maxFramesError: string
  maxFramesSupported: boolean
  saving: boolean
  saveMessage: string
  saveTone: 'success' | 'danger'
  capturing: boolean
  captureMessage: string
  captureTone: 'success' | 'danger'
  eventFresh: boolean
  lastEventLabel: string
}>()

const emit = defineEmits<{
  (event: 'update:enabled', value: boolean): void
  (event: 'update:capture-mode', value: PreviewCaptureMode): void
  (event: 'update:interval', value: string): void
  (event: 'update:min-interval', value: string): void
  (event: 'update:max-frames', value: string): void
  (event: 'update:ocr-engine', value: string): void
  (event: 'update:source', key: PreviewSourceKey, value: boolean): void
  (event: 'capture-now'): void
}>()

const advancedOpen = ref(false)

const disabled = computed(() => props.status === null)

const sourceRows = computed<SourceRow[]>(() =>
  PREVIEW_SOURCE_ITEMS.map((item) => {
    const source = props.status?.sources[item.key]
    if (source === undefined) {
      return { ...item, note: '采集端未提供该数据源状态', tone: 'neutral' }
    }
    const detail = typeof source.detail === 'string' ? source.detail.trim() : ''
    const engine = typeof source.engine === 'string' ? source.engine.trim() : ''
    if (!source.available) {
      return {
        ...item,
        note: `不可用：${detail.length > 0 ? detail : '采集端未提供原因'}`,
        tone: 'danger',
      }
    }
    if (!source.enabled) {
      return { ...item, note: detail.length > 0 ? `已关闭 · ${detail}` : '已关闭', tone: 'neutral' }
    }
    const suffix = detail.length > 0 ? detail : engine.length > 0 ? `引擎 ${engine}` : '运行正常'
    return { ...item, note: `可用 · ${suffix}`, tone: 'ok' }
  }),
)

const ocrNote = computed(() => {
  const current = props.status
  if (current === null) return '正在读取 OCR 能力…'
  const ocr = current.ocr
  if (ocr === undefined) return '采集端未提供 OCR 引擎列表，按引擎默认处理。'
  if (!ocr.available) {
    return ocr.detail.trim().length > 0 ? `OCR 当前不可用：${ocr.detail.trim()}` : 'OCR 当前不可用。'
  }
  const engine = ocr.engine.trim()
  return engine.length > 0 ? `实际生效引擎：${engine}` : 'OCR 可用，等待首次识别。'
})

const privacyText = computed(() => {
  const text = props.status?.privacy?.trim() ?? ''
  return text.length > 0
    ? text
    : '屏幕帧、结构化文本、OCR、应用时长、剪贴板与活跃度只保存在本机内存，不上传服务器，也不写入磁盘。'
})

const realtimeText = computed(() => (props.eventFresh ? '实时' : '等待事件'))
const realtimeTitle = computed(() =>
  props.lastEventLabel.length > 0
    ? `最近一次实时事件：${props.lastEventLabel}`
    : '尚未收到实时事件，显示 3 秒兜底轮询的结果',
)

const engineOptions = computed<readonly PreviewOcrEngine[]>(() => props.ocrEngines)

function inputValue(event: Event): string {
  const target = event.target
  return target instanceof HTMLInputElement ? target.value : ''
}

function selectValue(event: Event): string {
  const target = event.target
  return target instanceof HTMLSelectElement ? target.value : ''
}

function onCaptureModeChange(event: Event): void {
  emit('update:capture-mode', selectValue(event) === 'interval' ? 'interval' : 'event')
}

function onOcrEngineChange(event: Event): void {
  emit('update:ocr-engine', selectValue(event))
}
</script>

<template>
  <section class="preview-toolbar" data-test="preview-toolbar" aria-label="采集控制">
    <div class="preview-toolbar__row">
      <div class="preview-toolbar__enable">
        <ToggleSwitch
          :model-value="form.enabled"
          label="本机预览采集"
          test-id="preview-enabled"
          :disabled="disabled"
          @update:model-value="emit('update:enabled', $event)"
        />
        <span class="preview-toolbar__enable-label">本机预览采集</span>
      </div>

      <label class="preview-toolbar__field">
        <span class="preview-toolbar__field-label">采集模式</span>
        <select
          class="input"
          data-test="preview-capture-mode"
          :value="form.captureMode"
          :disabled="disabled"
          @change="onCaptureModeChange"
        >
          <option value="event">事件驱动</option>
          <option value="interval">固定间隔</option>
        </select>
      </label>

      <button
        type="button"
        class="btn btn--sm"
        data-test="preview-capture-now"
        :disabled="disabled || capturing || !form.enabled"
        :title="form.enabled ? '立即采集一帧（触发原因记为手动）' : '先启用本机预览采集'"
        @click="emit('capture-now')"
      >
        <LoaderCircle v-if="capturing" class="spinner" :size="13" :stroke-width="2" aria-hidden="true" />
        {{ capturing ? '采集中…' : '立即采集' }}
      </button>

      <span
        class="preview-realtime"
        :data-state="eventFresh ? 'live' : 'waiting'"
        data-test="preview-realtime-badge"
        :title="realtimeTitle"
      >
        <span class="preview-realtime__dot" aria-hidden="true" />
        <span class="preview-realtime__text">{{ realtimeText }}</span>
        <span v-if="lastEventLabel.length > 0" class="preview-realtime__time mono">
          {{ lastEventLabel }}
        </span>
      </span>

      <button
        type="button"
        class="btn btn--ghost btn--sm preview-toolbar__advanced-toggle"
        data-test="preview-advanced-toggle"
        :aria-expanded="advancedOpen"
        @click="advancedOpen = !advancedOpen"
      >
        <SlidersHorizontal :size="13" :stroke-width="2" aria-hidden="true" />
        {{ advancedOpen ? '收起设置' : '更多设置' }}
      </button>

      <span
        v-if="saveMessage.length > 0"
        class="preview-save-status"
        :data-tone="saveTone"
        data-test="preview-save-message"
        role="status"
      >
        {{ saveMessage }}
      </span>
      <span v-if="saving" class="preview-toolbar__saving">
        <LoaderCircle class="spinner" :size="13" :stroke-width="2" aria-hidden="true" />
        保存中
      </span>
      <span
        v-if="captureMessage.length > 0"
        class="preview-capture-status"
        :data-tone="captureTone"
        data-test="preview-capture-message"
        role="status"
      >
        {{ captureMessage }}
      </span>
    </div>

    <p class="preview-counts" data-test="preview-counts">
      <span v-if="counters.length === 0" class="preview-counts__idle">暂无采集计数</span>
      <span v-for="item in counters" :key="item.key" class="preview-counts__item" :title="item.hint">
        {{ item.label }}
        <strong class="mono">{{ item.value }}</strong>
      </span>
    </p>

    <div v-if="statusError" class="notice notice--danger" role="status" data-test="preview-status-error">
      <CircleAlert :size="15" :stroke-width="2" aria-hidden="true" />
      <div>
        <strong>无法读取采集配置</strong>
        {{ statusError }}
      </div>
    </div>

    <div v-if="advancedOpen" class="preview-advanced" data-test="preview-advanced">
      <div class="preview-advanced__grid">
        <div class="field">
          <label class="field__label" for="preview-interval">
            {{ form.captureMode === 'event' ? '空闲兜底间隔' : '采集间隔' }}
          </label>
          <div class="input-suffix">
            <input
              id="preview-interval"
              class="input mono"
              type="number"
              min="5"
              max="600"
              step="1"
              data-test="preview-interval"
              :value="form.intervalSeconds"
              :class="{ 'input--invalid': intervalError.length > 0 }"
              :aria-invalid="intervalError.length > 0"
              :disabled="disabled"
              @input="emit('update:interval', inputValue($event))"
            />
            <span>秒</span>
          </div>
          <p v-if="intervalError" class="field__error">{{ intervalError }}</p>
          <p v-else class="field__hint">范围 5-600 秒；事件模式下是无触发时的兜底间隔。</p>
        </div>

        <div class="field">
          <label class="field__label" for="preview-min-interval">最小间隔</label>
          <div class="input-suffix">
            <input
              id="preview-min-interval"
              class="input mono"
              type="number"
              min="1"
              max="60"
              step="1"
              data-test="preview-min-interval"
              :value="form.minIntervalSeconds"
              :class="{ 'input--invalid': minIntervalError.length > 0 }"
              :aria-invalid="minIntervalError.length > 0"
              :disabled="disabled"
              @input="emit('update:min-interval', inputValue($event))"
            />
            <span>秒</span>
          </div>
          <p v-if="minIntervalError" class="field__error">{{ minIntervalError }}</p>
          <p v-else class="field__hint">软触发去抖窗口，范围 1-60 秒；硬触发不受限。</p>
        </div>

        <div v-if="maxFramesSupported" class="field">
          <label class="field__label" for="preview-max-frames">保留帧数</label>
          <div class="input-suffix">
            <input
              id="preview-max-frames"
              class="input mono"
              type="number"
              min="1"
              max="60"
              step="1"
              data-test="preview-max-frames"
              :value="form.maxFrames"
              :class="{ 'input--invalid': maxFramesError.length > 0 }"
              :aria-invalid="maxFramesError.length > 0"
              :disabled="disabled"
              @input="emit('update:max-frames', inputValue($event))"
            />
            <span>帧</span>
          </div>
          <p v-if="maxFramesError" class="field__error">{{ maxFramesError }}</p>
          <p v-else class="field__hint">内存环形缓冲容量，1-60 帧；超出后淘汰最旧一帧。</p>
        </div>

        <div class="field preview-advanced__engine">
          <label class="field__label" for="preview-ocr-engine">OCR 引擎</label>
          <select
            id="preview-ocr-engine"
            class="input"
            data-test="preview-ocr-engine"
            :value="form.ocrEngine"
            :disabled="disabled || saving"
            @change="onOcrEngineChange"
          >
            <option v-for="engine in engineOptions" :key="engine.id" :value="engine.id">
              {{ ocrEngineLabel(engine) }}
            </option>
            <option v-if="engineOptions.length === 0" value="auto">
              未知（采集端未提供 OCR 引擎列表）
            </option>
          </select>
          <p class="field__hint" data-test="preview-ocr-engine-note">{{ ocrNote }}</p>
        </div>
      </div>

      <div class="preview-advanced__sources">
        <div v-for="row in sourceRows" :key="row.key" class="preview-advanced__source">
          <div class="preview-advanced__source-text">
            <span class="preview-advanced__source-label">
              <span class="status-dot" :class="`status-dot--${row.tone}`" aria-hidden="true" />
              {{ row.label }}
            </span>
            <small class="preview-advanced__source-hint">{{ row.hint }}</small>
            <small
              class="preview-advanced__source-note"
              :data-tone="row.tone"
              :data-test="`preview-source-note-${row.key}`"
            >
              {{ row.note }}
            </small>
          </div>
          <ToggleSwitch
            :model-value="form.sources[row.key]"
            :label="`${row.label}采集`"
            :test-id="`preview-source-${row.key}`"
            :disabled="disabled"
            @update:model-value="emit('update:source', row.key, $event)"
          />
        </div>
      </div>

      <p class="notice notice--accent preview-privacy" data-test="preview-privacy">
        <strong>仅本机，不上传</strong>
        {{ privacyText }}
      </p>
    </div>
  </section>
</template>

<style scoped>
.preview-toolbar {
  display: flex;
  flex-direction: column;
  gap: var(--space-2);
  min-width: 0;
  padding: var(--space-3) var(--space-4);
  border: 1px solid var(--border);
  border-radius: var(--radius-card);
  background: var(--surface);
}

.preview-toolbar__row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--space-2) var(--space-3);
}

.preview-toolbar__enable {
  display: inline-flex;
  align-items: center;
  gap: var(--space-2);
}

.preview-toolbar__enable-label {
  color: var(--ink);
  font-size: var(--text-sm);
  font-weight: 600;
}

.preview-toolbar__field {
  display: inline-flex;
  align-items: center;
  gap: var(--space-2);
  white-space: nowrap;
}

.preview-toolbar__field-label {
  color: var(--text-muted);
  font-size: var(--text-xs);
  white-space: nowrap;
}

.preview-toolbar__field .input {
  min-height: 28px;
  padding: 0 8px;
  font-size: var(--text-xs);
}

.preview-toolbar__advanced-toggle svg {
  color: var(--text-muted);
}

.preview-save-status,
.preview-capture-status {
  font-size: var(--text-xs);
}

.preview-save-status[data-tone='success'],
.preview-capture-status[data-tone='success'] {
  color: var(--success-ink);
}

.preview-save-status[data-tone='danger'],
.preview-capture-status[data-tone='danger'] {
  color: var(--danger-ink);
}

.preview-toolbar__saving {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  color: var(--text-faint);
  font-size: var(--text-xs);
}

.preview-realtime {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 3px 9px;
  border: 1px solid var(--border);
  border-radius: var(--radius-pill);
  color: var(--text-muted);
  font-size: var(--text-xs);
}

.preview-realtime__dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--border-strong);
}

.preview-realtime[data-state='live'] {
  border-color: var(--success-border);
  background: var(--success-surface);
  color: var(--success-ink);
}

.preview-realtime[data-state='live'] .preview-realtime__dot {
  background: var(--success);
  animation: preview-pulse 1.6s ease-out infinite;
}

.preview-realtime[data-state='waiting'] {
  border-style: dashed;
  color: var(--text-faint);
}

.preview-realtime__time {
  color: var(--text-faint);
  font-size: 10.5px;
  font-variant-numeric: tabular-nums;
}

@keyframes preview-pulse {
  0% {
    box-shadow: 0 0 0 0 var(--success-surface);
  }

  60% {
    box-shadow: 0 0 0 4px transparent;
  }

  100% {
    box-shadow: 0 0 0 0 transparent;
  }
}

.preview-counts {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 2px var(--space-3);
  margin: 0;
  color: var(--text-faint);
  font-size: var(--text-xs);
}

.preview-counts__item strong {
  color: var(--ink);
  font-weight: 600;
  font-variant-numeric: tabular-nums;
}

.preview-counts__idle {
  color: var(--text-faint);
}

.preview-advanced {
  display: flex;
  flex-direction: column;
  gap: var(--space-3);
  padding-top: var(--space-3);
  border-top: 1px solid var(--border);
}

.preview-advanced__grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(190px, 1fr));
  gap: var(--space-3);
}

.preview-advanced__engine {
  max-width: 420px;
}

.preview-advanced__sources {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(260px, 1fr));
  gap: 2px var(--space-4);
}

.preview-advanced__source {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: var(--space-2);
  padding: 7px 0;
  border-top: 1px solid var(--border);
}

.preview-advanced__source-text {
  display: flex;
  min-width: 0;
  flex-direction: column;
  gap: 1px;
}

.preview-advanced__source-label {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  color: var(--ink);
  font-size: var(--text-sm);
  font-weight: 500;
}

.preview-advanced__source-hint {
  color: var(--text-faint);
  font-size: var(--text-xs);
  line-height: 1.5;
}

.preview-advanced__source-note {
  color: var(--text-muted);
  font-size: var(--text-xs);
  line-height: 1.5;
  overflow-wrap: anywhere;
}

.preview-advanced__source-note[data-tone='danger'] {
  color: var(--danger-ink);
}

.preview-privacy {
  align-items: flex-start;
  margin-top: var(--space-1);
  font-size: var(--text-xs);
  line-height: 1.6;
}

.preview-privacy strong {
  margin-right: 6px;
}

@media (max-width: 720px) {
  .preview-advanced__sources {
    grid-template-columns: minmax(0, 1fr);
  }
}
</style>
