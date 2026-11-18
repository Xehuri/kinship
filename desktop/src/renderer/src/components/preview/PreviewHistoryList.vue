<script setup lang="ts">
import { computed } from 'vue'
import { CircleAlert, LoaderCircle, RefreshCw } from 'lucide-vue-next'
import { formatCount } from '../../lib/format'
import ToggleSwitch from '../ToggleSwitch.vue'
import type { PreviewHistoryView } from './preview-shared'
import {
  formatClock,
  summaryTextHead,
  textSourceLabel,
  triggerLabel,
} from './preview-shared'

const props = defineProps<{
  history: PreviewHistoryView | null
  ready: boolean
  selectedId: string
  followLatest: boolean
  pulseId: string
  error: string | null
}>()

const emit = defineEmits<{
  (event: 'select', id: string): void
  (event: 'refresh'): void
  (event: 'update:follow-latest', value: boolean): void
}>()

const frames = computed(() => props.history?.frames ?? [])

const countText = computed(() => {
  const total = props.history?.total ?? 0
  const shown = frames.value.length
  const count = Math.max(total, shown)
  if (count === 0) return '暂无记录'
  const capacity = props.history?.capacity ?? 0
  return capacity > 0 ? `${count} / ${capacity} 条` : `${count} 条`
})

const showLoading = computed(() => !props.ready)
const showEmpty = computed(
  () => props.ready && frames.value.length === 0 && props.error === null,
)

function onRowClick(id: string): void {
  emit('select', id)
}
</script>

<template>
  <section class="preview-history" data-test="preview-history" aria-label="采集历史">
    <header class="preview-history__head">
      <h3 class="preview-history__title">采集历史</h3>
      <span class="preview-history__count mono">{{ countText }}</span>
      <label class="preview-history__follow">
        <ToggleSwitch
          :model-value="followLatest"
          label="跟随最新"
          test-id="preview-follow-latest"
          @update:model-value="emit('update:follow-latest', $event)"
        />
        <span>跟随最新</span>
      </label>
      <button
        type="button"
        class="link-btn preview-history__refresh"
        data-test="preview-history-refresh"
        @click="emit('refresh')"
      >
        <RefreshCw :size="11" :stroke-width="2" aria-hidden="true" />
        刷新
      </button>
    </header>

    <div v-if="error" class="notice notice--danger" role="status" data-test="preview-history-error">
      <CircleAlert :size="15" :stroke-width="2" aria-hidden="true" />
      <div>
        <strong>无法读取采集历史</strong>
        {{ error }}
      </div>
    </div>

    <p v-if="showLoading" class="preview-empty" data-test="preview-history-loading">
      <LoaderCircle class="spinner" :size="14" :stroke-width="2" aria-hidden="true" />
      正在读取采集历史…
    </p>
    <ul v-else-if="frames.length > 0" class="preview-history__list" data-test="preview-history-list">
      <li v-for="item in frames" :key="item.id" class="preview-history__row">
        <button
          type="button"
          class="preview-history__item"
          :class="{
            'is-selected': item.id === selectedId,
            'is-fresh': item.id === pulseId,
          }"
          :aria-current="item.id === selectedId ? 'true' : undefined"
          data-test="preview-history-item"
          :data-frame-id="item.id"
          @click="onRowClick(item.id)"
        >
          <span class="preview-history__top">
            <span class="preview-history__pulse" aria-hidden="true" />
            <span class="mono preview-history__time">{{ formatClock(item.ts) }}</span>
            <span class="badge badge--accent">{{ triggerLabel(item.trigger) }}</span>
            <span class="preview-history__process">{{ item.process.length > 0 ? item.process : '未知进程' }}</span>
          </span>
          <span class="preview-history__title">{{ item.title.length > 0 ? item.title : '无窗口标题' }}</span>
          <span
            class="preview-history__summary"
            :class="{ 'preview-history__summary--empty': summaryTextHead(item).length === 0 }"
          >
            {{ summaryTextHead(item).length > 0 ? summaryTextHead(item) : '无文本' }}
          </span>
          <span class="preview-history__foot">
            <span class="preview-history__chars">{{ formatCount(item.textChars) }} 字</span>
            <span class="badge">{{ textSourceLabel(item.textSource) }}</span>
            <span v-if="item.dedupedHits > 0" class="badge badge--warn">
              合并 {{ formatCount(item.dedupedHits) }} 次
            </span>
            <span v-if="item.aligned === false" class="badge badge--warn">焦点已变</span>
          </span>
        </button>
      </li>
    </ul>

    <p v-else-if="showEmpty" class="preview-empty" data-test="preview-history-empty">
      暂无采集记录。等待采集，或点上方「立即采集」。
    </p>
  </section>
</template>

<style scoped>
.preview-history {
  display: flex;
  width: 100%;
  flex-direction: column;
  gap: var(--space-2);
  min-width: 0;
  min-height: 0;
  padding: var(--space-3);
  border: 1px solid var(--border);
  border-radius: var(--radius-card);
  background: var(--surface);
}

.preview-history__head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 4px var(--space-2);
}

.preview-history__title {
  margin: 0;
  color: var(--ink);
  font-family: var(--font-display);
  font-size: var(--text-base);
  font-weight: 600;
}

.preview-history__count {
  color: var(--text-faint);
  font-size: var(--text-xs);
}

.preview-history__follow {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  margin-left: auto;
  color: var(--text-muted);
  font-size: var(--text-xs);
  cursor: pointer;
}

.preview-history__refresh {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  font-size: var(--text-xs);
}

.preview-history__list {
  display: flex;
  max-height: calc(100vh - 380px);
  flex-direction: column;
  gap: 2px;
  margin: 0;
  padding: 0;
  overflow-y: auto;
  list-style: none;
}

.preview-history__row {
  min-width: 0;
}

.preview-history__item {
  display: flex;
  width: 100%;
  flex-direction: column;
  gap: 3px;
  padding: 8px 9px;
  border: 1px solid transparent;
  border-radius: var(--radius-sm);
  background: transparent;
  color: inherit;
  text-align: left;
  cursor: pointer;
  transition:
    background var(--motion-fast) var(--ease),
    border-color var(--motion-fast) var(--ease);
}

.preview-history__item:hover {
  background: var(--surface-sunken);
}

.preview-history__item:focus-visible {
  outline: 2px solid var(--focus-ring);
  outline-offset: 1px;
}

.preview-history__item.is-selected {
  border-color: color-mix(in srgb, var(--accent) 26%, transparent);
  background: var(--focus-soft);
}

.preview-history__item.is-fresh {
  animation: preview-row-flash 1.4s ease-out;
}

.preview-history__top {
  display: flex;
  min-width: 0;
  flex-wrap: wrap;
  align-items: center;
  gap: 4px var(--space-2);
}

.preview-history__pulse {
  width: 5px;
  height: 5px;
  flex: none;
  border-radius: 50%;
  background: transparent;
}

.preview-history__item.is-fresh .preview-history__pulse {
  background: var(--accent);
  animation: preview-dot-pulse 1.2s ease-out 2;
}

.preview-history__time {
  color: var(--text-faint);
  font-size: 10.5px;
  font-variant-numeric: tabular-nums;
}

.preview-history__process {
  min-width: 0;
  overflow: hidden;
  color: var(--ink);
  font-size: var(--text-xs);
  font-weight: 500;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.preview-history__title {
  overflow: hidden;
  color: var(--text-muted);
  font-size: var(--text-sm);
  text-overflow: ellipsis;
  white-space: nowrap;
}

.preview-history__summary {
  display: -webkit-box;
  overflow: hidden;
  color: var(--text-muted);
  font-size: var(--text-xs);
  line-height: 1.55;
  overflow-wrap: anywhere;
  -webkit-box-orient: vertical;
  -webkit-line-clamp: 2;
}

.preview-history__summary--empty {
  color: var(--text-faint);
}

.preview-history__foot {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 4px 6px;
}

.preview-history__chars {
  color: var(--text-faint);
  font-size: 10.5px;
  font-variant-numeric: tabular-nums;
}

@keyframes preview-row-flash {
  0% {
    background: var(--focus-soft);
  }

  100% {
    background: transparent;
  }
}

@keyframes preview-dot-pulse {
  0% {
    box-shadow: 0 0 0 0 var(--focus-ring);
    opacity: 1;
  }

  100% {
    box-shadow: 0 0 0 5px transparent;
    opacity: 0.4;
  }
}

@media (max-width: 900px) {
  .preview-history__list {
    max-height: 320px;
  }
}
</style>
