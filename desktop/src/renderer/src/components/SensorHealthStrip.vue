<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import type { Component } from 'vue'
import {
  ChevronDown,
  ChevronRight,
  CircleAlert,
  CircleCheck,
  FolderOpen,
  LoaderCircle,
  RotateCcw,
  ScanEye,
  ScrollText,
  TriangleAlert,
  Wifi,
} from 'lucide-vue-next'
import type { SensorStatus } from '../../../shared/types'
import { formatCount, formatDateTime } from '../lib/format'
import {
  authErrorTitle,
  loginTestDetail,
  sensorConnectionView,
  type LoginTestView,
  type SensorHealthView,
} from '../lib/sensor-health'
import { sensorStateMeta } from '../lib/sensor-status'

const props = withDefaults(
  defineProps<{
    health: SensorHealthView
    status?: SensorStatus | null
    statusError?: string | null
    serverUrl?: string
    loginResult?: LoginTestView | null
    loginBusy?: boolean
    restartBusy?: boolean
    logsBusy?: boolean
  }>(),
  {
    status: null,
    statusError: null,
    serverUrl: '',
    loginResult: null,
    loginBusy: false,
    restartBusy: false,
    logsBusy: false,
  },
)

const emit = defineEmits<{
  (event: 'test-login'): void
  (event: 'restart'): void
  (event: 'open-logs'): void
  (event: 'open-log-folder'): void
  (event: 'open-preview'): void
}>()

const expanded = ref(false)

const icon = computed<Component>(() => {
  if (props.health.tone === 'ok') return CircleCheck
  if (props.health.tone === 'warn') return TriangleAlert
  if (props.health.tone === 'danger') return CircleAlert
  return Wifi
})

const dotTone = computed(() => (props.health.tone === 'neutral' ? 'accent' : props.health.tone))
const connection = computed(() => sensorConnectionView(props.status))
const stateLabel = computed(() => sensorStateMeta(props.status?.state).label)
const queueLabel = computed(() =>
  props.status && props.status.running ? `${formatCount(props.status.queueSize)} 条` : '—',
)
const lastReportLabel = computed(() =>
  props.status?.lastEventAt ? formatDateTime(props.status.lastEventAt) : '暂无上报',
)
const pidLabel = computed(() =>
  props.status?.pid !== undefined && props.status.pid > 0 ? String(props.status.pid) : '—',
)
const authTitle = computed(() => authErrorTitle(props.status?.authError))
const loginResultDetail = computed(() =>
  props.loginResult ? loginTestDetail(props.loginResult) : '',
)

function toggleDetails(): void {
  expanded.value = !expanded.value
}

watch(
  () => props.loginResult,
  (value) => {
    if (value) expanded.value = true
  },
)
</script>

<template>
  <div
    class="health-strip"
    :data-tone="health.tone"
    :data-expanded="expanded ? 'true' : 'false'"
    :role="health.tone === 'danger' ? 'alert' : 'status'"
    aria-live="polite"
    data-test="health-strip"
  >
    <span class="health-strip__mark" aria-hidden="true">
      <component :is="icon" :size="16" :stroke-width="2" />
    </span>

    <p class="health-strip__line">
      <span
        v-if="health.live"
        class="status-dot"
        :class="[
          `status-dot--${dotTone}`,
          { 'status-dot--live': health.tone === 'ok' },
        ]"
        aria-hidden="true"
      />
      <strong class="health-strip__title">{{ health.title }}</strong>
      <span v-if="health.detail" class="health-strip__detail" :title="health.detail">
        {{ health.detail }}
      </span>
    </p>

    <div class="health-strip__actions">
      <button
        type="button"
        class="link-btn health-strip__toggle"
        data-test="health-details"
        aria-controls="health-details-panel"
        :aria-expanded="expanded ? 'true' : 'false'"
        @click="toggleDetails"
      >
        <component :is="expanded ? ChevronDown : ChevronRight" :size="13" :stroke-width="2" aria-hidden="true" />
        {{ expanded ? '收起' : '详情' }}
      </button>
      <button
        v-if="health.canTestLogin"
        type="button"
        class="btn btn--sm"
        data-test="health-test-login"
        :disabled="loginBusy"
        @click="emit('test-login')"
      >
        <LoaderCircle v-if="loginBusy" class="spinner" :size="14" :stroke-width="2" />
        <Wifi v-else :size="14" :stroke-width="2" />
        {{ loginBusy ? '测试中…' : '测试登录' }}
      </button>
      <button
        v-else-if="health.canRestart"
        type="button"
        class="btn btn--sm"
        data-test="health-restart"
        :disabled="restartBusy"
        @click="emit('restart')"
      >
        <LoaderCircle v-if="restartBusy" class="spinner" :size="14" :stroke-width="2" />
        <RotateCcw v-else :size="14" :stroke-width="2" />
        {{ restartBusy ? '重启中…' : '重启采集端' }}
      </button>
    </div>

    <div
      v-if="expanded"
      id="health-details-panel"
      class="health-strip__panel"
      data-test="health-details-panel"
    >
      <p class="health-strip__full-detail" data-test="health-detail-text">{{ health.detail }}</p>

      <div
        v-if="statusError"
        class="notice notice--danger"
        role="alert"
        data-test="health-status-error"
      >
        <CircleAlert :size="15" :stroke-width="2" />
        <div>
          <strong>无法读取采集端状态</strong>
          {{ statusError }}
        </div>
      </div>

      <div
        v-if="status?.authError"
        class="notice notice--danger"
        role="alert"
        data-test="health-auth-alert"
      >
        <CircleAlert :size="15" :stroke-width="2" />
        <div>
          <strong>{{ authTitle }}</strong>
          <p v-if="authTitle !== status.authError" class="health-strip__alert-body">
            {{ status.authError }}
          </p>
          <p class="health-strip__alert-hint">
            采集端正在运行，但未能登录服务器。检查账号密码或访问令牌后点击「测试登录」。
          </p>
        </div>
      </div>

      <div
        v-if="status?.lastError && !status?.authError"
        class="notice notice--danger"
        role="alert"
        data-test="health-last-error"
      >
        <CircleAlert :size="15" :stroke-width="2" />
        <div>
          <strong>采集端报告错误</strong>
          {{ status.lastError }}
        </div>
      </div>

      <div
        v-if="loginResult"
        class="health-login"
        :class="loginResult.success ? 'health-login--ok' : 'health-login--danger'"
        :role="loginResult.success ? 'status' : 'alert'"
        data-test="login-test-result"
        :data-state="loginResult.success ? 'ok' : 'danger'"
      >
        <CircleCheck
          v-if="loginResult.success"
          :size="15"
          :stroke-width="2"
          aria-hidden="true"
        />
        <CircleAlert v-else :size="15" :stroke-width="2" aria-hidden="true" />
        <div>
          <strong>{{ loginResult.success ? '登录成功' : '登录失败' }}</strong>
          <p v-if="loginResultDetail" class="health-login__detail">{{ loginResultDetail }}</p>
        </div>
      </div>

      <dl class="health-facts">
        <div class="health-fact health-fact--wide">
          <dt>服务器地址</dt>
          <dd class="mono">{{ serverUrl || '未配置' }}</dd>
        </div>
        <div class="health-fact">
          <dt>服务器连接</dt>
          <dd class="health-fact__value" :data-tone="connection.tone">{{ connection.label }}</dd>
        </div>
        <div class="health-fact">
          <dt>采集进程</dt>
          <dd>{{ stateLabel }}</dd>
        </div>
        <div class="health-fact">
          <dt>待上传队列</dt>
          <dd>{{ queueLabel }}</dd>
        </div>
        <div class="health-fact">
          <dt>最后上报</dt>
          <dd>{{ lastReportLabel }}</dd>
        </div>
        <div class="health-fact">
          <dt>进程号</dt>
          <dd class="mono">{{ pidLabel }}</dd>
        </div>
      </dl>

      <div class="health-strip__panel-actions">
        <button
          type="button"
          class="btn btn--sm btn--ghost"
          data-test="health-open-logs"
          @click="emit('open-logs')"
        >
          <ScrollText :size="14" :stroke-width="2" />
          查看日志
        </button>
        <button
          type="button"
          class="btn btn--sm btn--ghost"
          data-test="health-open-log-folder"
          :disabled="logsBusy"
          @click="emit('open-log-folder')"
        >
          <LoaderCircle v-if="logsBusy" class="spinner" :size="14" :stroke-width="2" />
          <FolderOpen v-else :size="14" :stroke-width="2" />
          打开日志目录
        </button>
        <button
          type="button"
          class="btn btn--sm btn--ghost"
          data-test="health-open-preview"
          @click="emit('open-preview')"
        >
          <ScanEye :size="14" :stroke-width="2" />
          进入数据预览
        </button>
      </div>
    </div>
  </div>
</template>

<style scoped>
.health-strip {
  --health-tint: var(--text-faint);
  --health-ink: var(--text-muted);
  --health-border: var(--border);

  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px var(--space-3);
  padding: 6px 10px;
  border: 1px solid var(--health-border);
  border-radius: var(--radius-sm);
  background: var(--surface);
}

.health-strip[data-tone='ok'] {
  --health-tint: var(--success);
  --health-ink: var(--success-ink);
  --health-border: var(--success-border);
}

.health-strip[data-tone='warn'] {
  --health-tint: var(--warning);
  --health-ink: var(--warning-ink);
  --health-border: var(--warning-border);
}

.health-strip[data-tone='danger'] {
  --health-tint: var(--danger);
  --health-ink: var(--danger-ink);
  --health-border: var(--danger-border);
}

.health-strip__mark {
  display: grid;
  place-items: center;
  width: 24px;
  height: 24px;
  flex: none;
  border: 1px solid var(--health-border);
  border-radius: var(--radius-xs);
  background: color-mix(in srgb, var(--health-tint) 10%, var(--surface));
  color: var(--health-ink);
}

.health-strip__line {
  display: flex;
  flex: 1 1 auto;
  align-items: baseline;
  gap: 7px;
  min-width: 0;
  margin: 0;
  overflow: hidden;
  white-space: nowrap;
}

.health-strip__line .status-dot {
  flex: none;
  align-self: center;
}

.health-strip__title {
  flex: none;
  color: var(--health-ink);
  font-size: var(--text-sm);
  font-weight: 600;
  letter-spacing: -0.01em;
}

.health-strip[data-tone='neutral'] .health-strip__title {
  color: var(--text);
}

.health-strip__detail {
  min-width: 0;
  overflow: hidden;
  color: var(--text-muted);
  font-size: var(--text-xs);
  text-overflow: ellipsis;
  white-space: nowrap;
}

.health-strip[data-tone='danger'] .health-strip__detail {
  color: var(--danger-ink);
}

.health-strip__actions {
  display: flex;
  flex: none;
  align-items: center;
  gap: var(--space-2);
}

.health-strip__toggle {
  display: inline-flex;
  align-items: center;
  gap: 3px;
}

.health-strip__panel {
  display: flex;
  flex-basis: 100%;
  flex-direction: column;
  gap: var(--space-3);
  padding-top: var(--space-3);
  border-top: 1px solid var(--border);
}

.health-strip__full-detail {
  margin: 0;
  color: var(--text-muted);
  font-size: var(--text-xs);
  line-height: 1.65;
  overflow-wrap: anywhere;
}

.health-strip[data-tone='danger'] .health-strip__full-detail {
  color: var(--danger-ink);
}

.health-strip__alert-body {
  margin: 4px 0 0;
  color: var(--danger-ink);
  font-size: var(--text-sm);
  font-weight: 600;
}

.health-strip__alert-hint {
  margin: 5px 0 0;
  color: var(--text-muted);
  font-size: var(--text-xs);
  line-height: 1.6;
}

.health-login {
  display: flex;
  align-items: flex-start;
  gap: 9px;
  padding: 10px 12px;
  border: 1px solid var(--border);
  border-radius: var(--radius-md);
  background: var(--surface-sunken);
  font-size: var(--text-sm);
  line-height: 1.6;
}

.health-login > svg {
  margin-top: 1px;
}

.health-login strong {
  font-weight: 650;
}

.health-login__detail {
  margin: 3px 0 0;
  color: var(--text-muted);
  font-size: var(--text-xs);
  overflow-wrap: anywhere;
}

.health-login--ok {
  border-color: var(--success-border);
  background: var(--success-surface);
  color: var(--success-ink);
}

.health-login--ok strong {
  color: var(--success-ink);
}

.health-login--danger {
  border-color: var(--danger-border);
  background: var(--danger-surface);
  color: var(--danger-ink);
}

.health-login--danger strong {
  color: var(--danger-ink);
}

.health-facts {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: var(--space-3) var(--space-5);
  margin: 0;
}

.health-fact {
  min-width: 0;
}

.health-fact--wide {
  grid-column: 1 / -1;
}

.health-fact dt {
  color: var(--text-faint);
  font-size: var(--text-xs);
  font-weight: 600;
  letter-spacing: 0.02em;
}

.health-fact dd {
  margin: 3px 0 0;
  color: var(--text);
  font-size: var(--text-sm);
  font-weight: 600;
  overflow-wrap: anywhere;
}

.health-fact__value[data-tone='ok'] {
  color: var(--success-ink);
}

.health-fact__value[data-tone='warn'] {
  color: var(--warning-ink);
}

.health-fact__value[data-tone='danger'] {
  color: var(--danger-ink);
}

.health-fact__value[data-tone='neutral'] {
  color: var(--text-muted);
}

.health-strip__panel-actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--space-2);
}

@media (max-width: 900px) {
  .health-facts {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}

@media (max-width: 760px) {
  .health-strip__line {
    flex-basis: 100%;
  }

  .health-strip__actions {
    width: 100%;
    justify-content: flex-end;
  }

  .health-facts {
    grid-template-columns: minmax(0, 1fr);
  }
}
</style>
