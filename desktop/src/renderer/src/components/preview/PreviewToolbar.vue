<script setup lang="ts">
import { computed } from 'vue'
import { CircleAlert, LoaderCircle, ScrollText } from 'lucide-vue-next'
import type { PreviewStatus } from '../../../../shared/types'
import ToggleSwitch from '../ToggleSwitch.vue'
import type { PreviewCounterItem } from './preview-shared'

const props = defineProps<{
  status: PreviewStatus | null
  statusError: string | null
  enabled: boolean
  counters: readonly PreviewCounterItem[]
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
  (event: 'capture-now'): void
  (event: 'open-logs'): void
}>()

const disabled = computed(() => props.status === null)

const realtimeText = computed(() => (props.eventFresh ? '实时' : '等待事件'))
const realtimeTitle = computed(() =>
  props.lastEventLabel.length > 0
    ? `最近一次实时事件：${props.lastEventLabel}`
    : '尚未收到实时事件，显示 3 秒兜底轮询的结果',
)
</script>

<template>
  <section class="preview-toolbar" data-test="preview-toolbar" aria-label="采集控制">
    <div class="preview-toolbar__row">
      <div class="preview-toolbar__enable">
        <ToggleSwitch
          :model-value="enabled"
          label="本机预览采集"
          test-id="preview-enabled"
          :disabled="disabled"
          @update:model-value="emit('update:enabled', $event)"
        />
        <span class="preview-toolbar__enable-label">本机预览采集</span>
      </div>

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

      <p class="preview-counts" data-test="preview-counts">
        <span v-if="counters.length === 0" class="preview-counts__idle">暂无采集计数</span>
        <span v-for="item in counters" :key="item.key" class="preview-counts__item" :title="item.hint">
          {{ item.label }}
          <strong class="mono">{{ item.value }}</strong>
        </span>
      </p>

      <div class="preview-toolbar__actions">
        <button
          type="button"
          class="btn btn--sm"
          data-test="preview-capture-now"
          :disabled="disabled || capturing || !enabled"
          :title="enabled ? '立即采集一帧（触发原因记为手动）' : '先启用本机预览采集'"
          @click="emit('capture-now')"
        >
          <LoaderCircle v-if="capturing" class="spinner" :size="13" :stroke-width="2" aria-hidden="true" />
          {{ capturing ? '采集中…' : '立即采集' }}
        </button>
        <button
          type="button"
          class="btn btn--ghost btn--sm"
          data-test="preview-open-logs"
          title="查看桌面端与 PC 采集端的运行日志"
          @click="emit('open-logs')"
        >
          <ScrollText :size="13" :stroke-width="2" aria-hidden="true" />
          查看日志
        </button>
      </div>
    </div>

    <p
      v-if="saveMessage.length > 0 || saving || captureMessage.length > 0"
      class="preview-toolbar__status"
    >
      <span v-if="saving" class="preview-toolbar__saving">
        <LoaderCircle class="spinner" :size="13" :stroke-width="2" aria-hidden="true" />
        保存中
      </span>
      <span
        v-if="saveMessage.length > 0"
        class="preview-save-status"
        :data-tone="saveTone"
        data-test="preview-save-message"
        role="status"
      >
        {{ saveMessage }}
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
    </p>

    <div v-if="statusError" class="notice notice--danger" role="status" data-test="preview-status-error">
      <CircleAlert :size="15" :stroke-width="2" aria-hidden="true" />
      <div>
        <strong>无法读取采集配置</strong>
        {{ statusError }}
      </div>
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

/* 工具条保持一行：控件多时横向滚动，不折成多行。 */
.preview-toolbar__row {
  display: flex;
  align-items: center;
  gap: var(--space-2) var(--space-3);
  min-width: 0;
  overflow-x: auto;
  white-space: nowrap;
}

.preview-toolbar__enable {
  display: inline-flex;
  flex: none;
  align-items: center;
  gap: var(--space-2);
}

.preview-toolbar__enable-label {
  color: var(--ink);
  font-size: var(--text-sm);
  font-weight: 600;
}

.preview-toolbar__actions {
  display: inline-flex;
  flex: none;
  align-items: center;
  gap: var(--space-2);
  margin-left: auto;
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

.preview-toolbar__status {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 4px var(--space-3);
  margin: 0;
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
  flex: none;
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
  flex: none;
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
</style>
