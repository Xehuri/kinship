<script setup lang="ts">
import { computed } from 'vue'
import type {
  PreviewCaptureMode,
  PreviewOcrEngine,
  PreviewOcrTriggerMode,
  PreviewSourceKey,
  PreviewStatus,
} from '../../../../shared/types'
import ToggleSwitch from '../ToggleSwitch.vue'
import type { PreviewFormState } from './usePreviewConfigForm'
import {
  PREVIEW_OCR_MIN_CHARS_MAX,
  PREVIEW_OCR_MIN_CHARS_MIN,
  PREVIEW_OCR_MIN_LINES_MAX,
  PREVIEW_OCR_MIN_LINES_MIN,
} from './usePreviewConfigForm'
import type { PreviewUploadStatusView } from './preview-shared'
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
  form: PreviewFormState
  ocrEngines: readonly PreviewOcrEngine[]
  maxFramesSupported: boolean
  intervalError: string
  minIntervalError: string
  maxFramesError: string
  saving: boolean
  /** 能力探测：旧引擎没有 `status.ocr.trigger` 时整组隐藏。 */
  ocrTriggerSupported: boolean
  ocrMinCharsError: string
  ocrMinLinesError: string
  /** 上传到服务器开关的表单值（开关立即 patch）。 */
  uploadEnabled: boolean
  /** 上传状态（`status.upload`）；旧引擎缺失为 null。 */
  uploadStatus: PreviewUploadStatusView | null
  /** 能力探测：旧引擎没有 `status.upload` 时整组隐藏。 */
  uploadSupported: boolean
}>()

const emit = defineEmits<{
  (event: 'update:capture-mode', value: PreviewCaptureMode): void
  (event: 'update:interval', value: string): void
  (event: 'update:min-interval', value: string): void
  (event: 'update:max-frames', value: string): void
  (event: 'update:ocr-engine', value: string): void
  (event: 'update:source', key: PreviewSourceKey, value: boolean): void
  (event: 'update:ocr-trigger-mode', value: PreviewOcrTriggerMode): void
  (event: 'update:ocr-min-chars', value: string): void
  (event: 'update:ocr-min-lines', value: string): void
  (event: 'update:ocr-force-processes', value: string): void
  (event: 'update:upload-enabled', value: boolean): void
}>()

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

/** 隐私提示标题：开启上传后不能再写「仅本机」，改成「上传已开启（仅文本）」。 */
const privacyTitle = computed(() =>
  props.uploadStatus?.enabled === true ? '上传已开启（仅文本）' : '默认仅本机',
)

const privacyText = computed(() => {
  const text = props.status?.privacy?.trim() ?? ''
  return text.length > 0
    ? text
    : '屏幕帧、结构化文本、OCR、应用时长、剪贴板与活跃度默认只保存在本机内存；开启上传后只上传文本与元数据，不上传截图；所有数据都不写入磁盘。'
})

const engineOptions = computed<readonly PreviewOcrEngine[]>(() => props.ocrEngines)

function uploadCount(value: number): number {
  return typeof value === 'number' && Number.isFinite(value) ? Math.trunc(value) : 0
}

/**
 * 上传状态行三态（契约 §5.1）：
 * - 关闭：`未开启上传；数据只在本机内存。`
 * - 开启：`已上传 N 帧 · 队列 M 条 · 最近 <时间或 —>`
 * - 有错误：在开启文案后追加 ` · 最近错误：<原因>`，并用警示色。
 */
const uploadStatusText = computed(() => {
  const upload = props.uploadStatus
  if (upload === null || upload.enabled !== true) return '未开启上传；数据只在本机内存。'
  const lastUploadAt = typeof upload.lastUploadAt === 'string' ? upload.lastUploadAt.trim() : ''
  const parts = [
    `已上传 ${uploadCount(upload.enqueued)} 帧`,
    `队列 ${uploadCount(upload.pending)} 条`,
    `最近 ${lastUploadAt.length > 0 ? lastUploadAt : '—'}`,
  ]
  const error = typeof upload.lastError === 'string' ? upload.lastError.trim() : ''
  if (error.length > 0) parts.push(`最近错误：${error}`)
  return parts.join(' · ')
})

const uploadStatusTone = computed<'ok' | 'neutral' | 'danger'>(() => {
  const upload = props.uploadStatus
  if (upload === null || upload.enabled !== true) return 'neutral'
  const error = typeof upload.lastError === 'string' ? upload.lastError.trim() : ''
  return error.length > 0 ? 'danger' : 'ok'
})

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

function onOcrTriggerModeChange(event: Event): void {
  emit('update:ocr-trigger-mode', selectValue(event) === 'always' ? 'always' : 'auto')
}
</script>

<template>
  <section class="preview-settings" data-test="preview-settings" aria-label="采集设置">
    <h3 class="preview-settings__title">采集设置</h3>
    <p class="preview-settings__hint">改动立即保存，不需要额外提交；所有预览数据只在本机内存。</p>

    <div class="preview-settings__grid">
      <div class="field">
        <label class="field__label" for="preview-capture-mode">采集模式</label>
        <select
          id="preview-capture-mode"
          class="input"
          data-test="preview-capture-mode"
          :value="form.captureMode"
          :disabled="disabled"
          @change="onCaptureModeChange"
        >
          <option value="event">事件驱动</option>
          <option value="interval">固定间隔</option>
        </select>
        <p class="field__hint">事件驱动：应用切换、窗口焦点或画面变化时采集；固定间隔：按下面的间隔定时采集。</p>
      </div>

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

      <div class="field preview-settings__engine">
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

    <section
      v-if="ocrTriggerSupported"
      class="preview-settings__trigger"
      aria-label="OCR 触发条件"
    >
      <h4 class="preview-settings__subtitle">OCR 触发条件</h4>
      <div class="preview-settings__grid">
        <div class="field">
          <label class="field__label" for="preview-ocr-trigger-mode">触发策略</label>
          <select
            id="preview-ocr-trigger-mode"
            class="input"
            data-test="preview-ocr-trigger-mode"
            :value="form.ocrTriggerMode"
            :disabled="disabled"
            @change="onOcrTriggerModeChange"
          >
            <option value="auto">自动（文本优先）</option>
            <option value="always">总是 OCR（每帧都跑）</option>
          </select>
          <p class="field__hint">自动按下面的文本条件判断；总是 OCR 每帧都跑（仍受引擎可用性与限流约束）。</p>
        </div>

        <div class="field">
          <label class="field__label" for="preview-ocr-min-chars">最少字符数</label>
          <div class="input-suffix">
            <input
              id="preview-ocr-min-chars"
              class="input mono"
              type="number"
              :min="PREVIEW_OCR_MIN_CHARS_MIN"
              :max="PREVIEW_OCR_MIN_CHARS_MAX"
              step="1"
              data-test="preview-ocr-min-chars"
              :value="form.ocrMinChars"
              :class="{ 'input--invalid': ocrMinCharsError.length > 0 }"
              :aria-invalid="ocrMinCharsError.length > 0"
              :disabled="disabled"
              @input="emit('update:ocr-min-chars', inputValue($event))"
            />
            <span>字</span>
          </div>
          <p v-if="ocrMinCharsError" class="field__error">{{ ocrMinCharsError }}</p>
          <p v-else class="field__hint">范围 0-4000；树文本字符数低于该值就跑 OCR，0 表示不按字符数判断。</p>
        </div>

        <div class="field">
          <label class="field__label" for="preview-ocr-min-lines">最少行数</label>
          <div class="input-suffix">
            <input
              id="preview-ocr-min-lines"
              class="input mono"
              type="number"
              :min="PREVIEW_OCR_MIN_LINES_MIN"
              :max="PREVIEW_OCR_MIN_LINES_MAX"
              step="1"
              data-test="preview-ocr-min-lines"
              :value="form.ocrMinLines"
              :class="{ 'input--invalid': ocrMinLinesError.length > 0 }"
              :aria-invalid="ocrMinLinesError.length > 0"
              :disabled="disabled"
              @input="emit('update:ocr-min-lines', inputValue($event))"
            />
            <span>行</span>
          </div>
          <p v-if="ocrMinLinesError" class="field__error">{{ ocrMinLinesError }}</p>
          <p v-else class="field__hint">范围 0-400；树文本非空行数低于该值就跑 OCR，0 表示不启用。</p>
        </div>

        <div class="field preview-settings__force">
          <label class="field__label" for="preview-ocr-force-processes">强制 OCR 进程</label>
          <input
            id="preview-ocr-force-processes"
            class="input mono"
            type="text"
            data-test="preview-ocr-force-processes"
            :value="form.ocrForceProcesses"
            placeholder="例如 chrome.exe, code.exe"
            :disabled="disabled"
            @input="emit('update:ocr-force-processes', inputValue($event))"
          />
          <p class="field__hint">逗号或空格分隔进程名，留空表示只用内置终端名单；最多 20 个。</p>
        </div>
      </div>
      <p class="preview-settings__hint">
        自动模式下满足任一条件就跑 OCR：树文本为空 / 少于「最少字符数」/ 少于「最少行数」/ 进程在强制名单里。行数按可访问性树文本的非空行数计算。
      </p>
    </section>

    <section
      v-if="uploadSupported"
      class="preview-settings__upload"
      aria-label="上传到服务器"
    >
      <div class="preview-settings__upload-row">
        <div class="preview-settings__upload-text">
          <span class="preview-settings__upload-label">上传到服务器</span>
          <small class="preview-settings__upload-hint">
            默认关闭。开启后把每次采集的文本与元数据上传到服务器。
          </small>
        </div>
        <ToggleSwitch
          :model-value="uploadEnabled"
          label="上传到服务器"
          test-id="preview-upload-enabled"
          :disabled="disabled"
          @update:model-value="emit('update:upload-enabled', $event)"
        />
      </div>
      <p class="preview-settings__upload-note">
        只上传文本与元数据（时间、触发、应用/窗口/网址、结构化文本、OCR 文本、字数、来源），不上传截图或缩略图。走现有 PC 采集上报通道。
      </p>
      <p
        class="preview-settings__upload-status"
        :data-tone="uploadStatusTone"
        data-test="preview-upload-status"
      >
        {{ uploadStatusText }}
      </p>
    </section>

    <div class="preview-settings__sources">
      <div v-for="row in sourceRows" :key="row.key" class="preview-settings__source">
        <div class="preview-settings__source-text">
          <span class="preview-settings__source-label">
            <span class="status-dot" :class="`status-dot--${row.tone}`" aria-hidden="true" />
            {{ row.label }}
          </span>
          <small class="preview-settings__source-hint">{{ row.hint }}</small>
          <small
            class="preview-settings__source-note"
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

    <p class="notice notice--accent preview-settings__privacy" data-test="preview-privacy">
      <strong>{{ privacyTitle }}</strong>
      {{ privacyText }}
    </p>

    <p class="preview-settings__foot">
      本机预览采集总开关在工具条上（{{ form.enabled ? '当前已启用' : '当前已停用' }}）。
    </p>
  </section>
</template>

<style scoped>
.preview-settings {
  display: flex;
  flex-direction: column;
  gap: var(--space-3);
  padding: var(--space-3) var(--space-4);
  border: 1px solid var(--border);
  border-radius: var(--radius-card);
  background: var(--surface);
}

.preview-settings__title {
  margin: 0;
  color: var(--ink);
  font-family: var(--font-display);
  font-size: var(--text-base);
  font-weight: 600;
}

.preview-settings__hint {
  margin: 0;
  color: var(--text-faint);
  font-size: var(--text-xs);
  line-height: 1.6;
}

.preview-settings__grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(190px, 1fr));
  gap: var(--space-3);
}

.preview-settings__engine {
  max-width: 420px;
}

.preview-settings__trigger {
  display: flex;
  flex-direction: column;
  gap: var(--space-2);
  padding-top: var(--space-2);
  border-top: 1px solid var(--border);
}

.preview-settings__subtitle {
  margin: 0;
  color: var(--ink);
  font-family: var(--font-display);
  font-size: var(--text-sm);
  font-weight: 600;
}

.preview-settings__force {
  grid-column: 1 / -1;
  max-width: 560px;
}

.preview-settings__upload {
  display: flex;
  flex-direction: column;
  gap: var(--space-2);
  padding-top: var(--space-2);
  border-top: 1px solid var(--border);
}

.preview-settings__upload-row {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: var(--space-3);
}

.preview-settings__upload-text {
  display: flex;
  min-width: 0;
  flex-direction: column;
  gap: 2px;
}

.preview-settings__upload-label {
  color: var(--ink);
  font-size: var(--text-sm);
  font-weight: 500;
}

.preview-settings__upload-hint {
  color: var(--text-faint);
  font-size: var(--text-xs);
  line-height: 1.5;
}

.preview-settings__upload-note {
  margin: 0;
  color: var(--text-faint);
  font-size: var(--text-xs);
  line-height: 1.6;
}

.preview-settings__upload-status {
  margin: 0;
  color: var(--text-muted);
  font-size: var(--text-xs);
  line-height: 1.6;
  overflow-wrap: anywhere;
}

.preview-settings__upload-status[data-tone='ok'] {
  color: var(--success-ink);
}

.preview-settings__upload-status[data-tone='danger'] {
  color: var(--danger-ink);
}

.preview-settings__sources {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(260px, 1fr));
  gap: 2px var(--space-4);
  padding-top: var(--space-2);
  border-top: 1px solid var(--border);
}

.preview-settings__source {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: var(--space-2);
  padding: 7px 0;
  border-top: 1px solid var(--border);
}

.preview-settings__source:nth-child(-n + 2) {
  border-top: 0;
}

.preview-settings__source-text {
  display: flex;
  min-width: 0;
  flex-direction: column;
  gap: 1px;
}

.preview-settings__source-label {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  color: var(--ink);
  font-size: var(--text-sm);
  font-weight: 500;
}

.preview-settings__source-hint {
  color: var(--text-faint);
  font-size: var(--text-xs);
  line-height: 1.5;
}

.preview-settings__source-note {
  color: var(--text-muted);
  font-size: var(--text-xs);
  line-height: 1.5;
  overflow-wrap: anywhere;
}

.preview-settings__source-note[data-tone='danger'] {
  color: var(--danger-ink);
}

.preview-settings__privacy {
  align-items: flex-start;
  margin: 0;
  font-size: var(--text-xs);
  line-height: 1.6;
}

.preview-settings__privacy strong {
  margin-right: 6px;
}

.preview-settings__foot {
  margin: 0;
  color: var(--text-faint);
  font-size: var(--text-xs);
}

@media (max-width: 720px) {
  .preview-settings__sources {
    grid-template-columns: minmax(0, 1fr);
  }

  .preview-settings__source:nth-child(2) {
    border-top: 1px solid var(--border);
  }
}
</style>
