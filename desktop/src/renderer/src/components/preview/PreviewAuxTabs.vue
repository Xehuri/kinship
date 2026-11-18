<script setup lang="ts">
import { computed, ref } from 'vue'
import { Activity, AppWindow, CircleAlert, ClipboardList } from 'lucide-vue-next'
import type {
  PreviewActivity,
  PreviewActivityBucket,
  PreviewAppRow,
  PreviewApps,
  PreviewClipboard,
  PreviewStatus,
} from '../../../../shared/types'
import { formatCount, formatDateTime } from '../../lib/format'
import { formatSeconds, truncateText } from './preview-shared'
import { formatPercent } from './preview-shared'

type AuxTab = 'apps' | 'clipboard' | 'activity'

const props = defineProps<{
  status: PreviewStatus | null
  apps: PreviewApps | null
  clipboard: PreviewClipboard | null
  activity: PreviewActivity | null
  appsError: string | null
  clipboardError: string | null
  activityError: string | null
}>()

const tab = ref<AuxTab>('apps')

function sourceReason(key: 'apps' | 'clipboard' | 'activity'): string {
  const source = props.status?.sources[key]
  if (source === undefined || source.available) return ''
  const detail = typeof source.detail === 'string' ? source.detail.trim() : ''
  return detail.length > 0 ? detail : '采集端未提供原因'
}

const appsUnavailable = computed(() => {
  const reason = sourceReason('apps')
  if (reason.length > 0) return reason
  return props.apps !== null && !props.apps.available ? '采集端未提供应用时长记录' : ''
})

const clipboardUnavailable = computed(() => {
  const reason = sourceReason('clipboard')
  if (reason.length > 0) return reason
  return props.clipboard !== null && !props.clipboard.available ? '采集端未提供剪贴板记录' : ''
})

const activityUnavailable = computed(() => {
  const reason = sourceReason('activity')
  if (reason.length > 0) return reason
  return props.activity !== null && !props.activity.available ? '采集端未提供活跃度记录' : ''
})

const appsDisabled = computed(() => props.status?.sources.apps.enabled === false)
const activityDisabled = computed(() => props.status?.sources.activity.enabled === false)
const clipboardDisabled = computed(() => {
  const data = props.clipboard
  if (data !== null) return !data.enabled
  return props.status?.sources.clipboard.enabled === false
})

const todayRows = computed<PreviewAppRow[]>(() =>
  [...(props.apps?.today ?? [])].sort((left, right) => right.seconds - left.seconds).slice(0, 8),
)

const recentEvents = computed(() =>
  [...(props.apps?.events ?? [])]
    .sort((left, right) => timestampOf(right.ts) - timestampOf(left.ts))
    .slice(0, 10),
)

const clipboardItems = computed(() =>
  [...(props.clipboard?.items ?? [])]
    .sort((left, right) => timestampOf(right.ts) - timestampOf(left.ts))
    .slice(0, 10),
)

const activityBuckets = computed(() => (props.activity?.minutes ?? []).slice(-30))
const activityFirstMinute = computed(() => activityBuckets.value[0]?.minute ?? '')
const activityLastMinute = computed(
  () => activityBuckets.value[activityBuckets.value.length - 1]?.minute ?? '',
)

function timestampOf(ts: string): number {
  const value = Date.parse(ts)
  return Number.isNaN(value) ? 0 : value
}

function sharePercent(row: PreviewAppRow): string {
  const total = props.apps?.totalSeconds ?? 0
  const ratio = Number.isFinite(row.share) ? row.share : total > 0 ? row.seconds / total : 0
  return formatPercent(ratio)
}

function bucketHeight(bucket: PreviewActivityBucket): string {
  const seconds = Number.isFinite(bucket.activeSeconds) ? bucket.activeSeconds : 0
  return `${Math.max(4, Math.min(100, (seconds / 60) * 100))}%`
}
</script>

<template>
  <section class="preview-aux" data-test="preview-aux-tabs" aria-label="其他预览数据">
    <div class="preview-aux__tabs" role="tablist" aria-label="其他预览数据">
      <button
        type="button"
        role="tab"
        class="preview-aux__tab"
        :class="{ 'is-active': tab === 'apps' }"
        :aria-selected="tab === 'apps'"
        data-test="preview-aux-tab-apps"
        @click="tab = 'apps'"
      >
        <AppWindow :size="12" :stroke-width="2" aria-hidden="true" />
        应用时长
      </button>
      <button
        type="button"
        role="tab"
        class="preview-aux__tab"
        :class="{ 'is-active': tab === 'clipboard' }"
        :aria-selected="tab === 'clipboard'"
        data-test="preview-aux-tab-clipboard"
        @click="tab = 'clipboard'"
      >
        <ClipboardList :size="12" :stroke-width="2" aria-hidden="true" />
        剪贴板
      </button>
      <button
        type="button"
        role="tab"
        class="preview-aux__tab"
        :class="{ 'is-active': tab === 'activity' }"
        :aria-selected="tab === 'activity'"
        data-test="preview-aux-tab-activity"
        @click="tab = 'activity'"
      >
        <Activity :size="12" :stroke-width="2" aria-hidden="true" />
        活跃度
      </button>
    </div>

    <div
      v-show="tab === 'apps'"
      class="preview-aux__panel"
      role="tabpanel"
      data-test="preview-aux-panel-apps"
    >
      <div data-test="preview-apps">
        <p class="preview-aux__summary">
          今日合计：{{ apps !== null ? formatSeconds(apps.totalSeconds) : '正在读取…' }}
          <span v-if="apps?.current">· 当前：{{ apps.current.process }}</span>
        </p>

        <div
          v-if="appsUnavailable.length > 0"
          class="notice notice--warning"
          role="status"
          data-test="preview-apps-unavailable"
        >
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
      </div>
    </div>

    <div
      v-show="tab === 'clipboard'"
      class="preview-aux__panel"
      role="tabpanel"
      data-test="preview-aux-panel-clipboard"
    >
      <div data-test="preview-clipboard">
        <p class="preview-aux__summary">最近 10 条，每条最多显示前 200 字，只在本机内存。</p>

        <div
          v-if="clipboardUnavailable.length > 0"
          class="notice notice--warning"
          role="status"
          data-test="preview-clipboard-unavailable"
        >
          <CircleAlert :size="15" :stroke-width="2" aria-hidden="true" />
          <div>
            <strong>剪贴板不可用</strong>
            {{ clipboardUnavailable }}
          </div>
        </div>
        <div
          v-else-if="clipboardError"
          class="notice notice--danger"
          role="status"
          data-test="preview-clipboard-error"
        >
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
      </div>
    </div>

    <div
      v-show="tab === 'activity'"
      class="preview-aux__panel"
      role="tabpanel"
      data-test="preview-aux-panel-activity"
    >
      <div data-test="preview-activity">
        <p class="preview-aux__summary">最近 30 分钟的键鼠活跃时长，柱高按每分钟活跃秒数折算。</p>

        <div
          v-if="activityUnavailable.length > 0"
          class="notice notice--warning"
          role="status"
          data-test="preview-activity-unavailable"
        >
          <CircleAlert :size="15" :stroke-width="2" aria-hidden="true" />
          <div>
            <strong>活跃度不可用</strong>
            {{ activityUnavailable }}
          </div>
        </div>
        <div
          v-else-if="activityError"
          class="notice notice--danger"
          role="status"
          data-test="preview-activity-error"
        >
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
      </div>
    </div>
  </section>
</template>

<style scoped>
.preview-aux {
  display: flex;
  flex-direction: column;
  gap: var(--space-2);
  min-width: 0;
  padding: var(--space-3) var(--space-4);
  border: 1px solid var(--border);
  border-radius: var(--radius-card);
  background: var(--surface);
}

.preview-aux__tabs {
  display: flex;
  flex-wrap: wrap;
  gap: 2px;
  padding: 2px;
  border: 1px solid var(--border);
  border-radius: var(--radius-sm);
  background: var(--surface-sunken);
}

.preview-aux__tab {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  min-height: 26px;
  padding: 0 10px;
  border: 0;
  border-radius: var(--radius-xs);
  background: transparent;
  color: var(--text-muted);
  font-size: var(--text-xs);
  cursor: pointer;
}

.preview-aux__tab:hover {
  color: var(--ink);
}

.preview-aux__tab.is-active {
  background: var(--surface);
  color: var(--ink);
  font-weight: 600;
}

.preview-aux__tab:focus-visible {
  outline: 2px solid var(--focus-ring);
  outline-offset: 1px;
}

.preview-aux__panel {
  min-height: 96px;
  min-width: 0;
}

.preview-aux__summary {
  margin: 0 0 var(--space-2);
  color: var(--text-muted);
  font-size: var(--text-xs);
}

.preview-subhead {
  margin: var(--space-3) 0 var(--space-2);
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
</style>
