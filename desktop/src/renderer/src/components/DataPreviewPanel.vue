<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { CircleAlert, X } from 'lucide-vue-next'
import type { PreviewFrame, PreviewOcrEngine } from '../../../shared/types'
import { useDataPreview } from '../composables/useDataPreview'
import { formatCount, formatDateTime } from '../lib/format'
import PreviewAuxPanel from './preview/PreviewAuxPanel.vue'
import PreviewDetailPane from './preview/PreviewDetailPane.vue'
import PreviewHistoryList from './preview/PreviewHistoryList.vue'
import PreviewOcrPanel from './preview/PreviewOcrPanel.vue'
import PreviewSettingsPanel from './preview/PreviewSettingsPanel.vue'
import PreviewTabs from './preview/PreviewTabs.vue'
import PreviewToolbar from './preview/PreviewToolbar.vue'
import { usePreviewConfigForm } from './preview/usePreviewConfigForm'
import type {
  PreviewCounterItem,
  PreviewTabKey,
  PreviewUploadStatusView,
} from './preview/preview-shared'
import { formatClock, statusViewOf } from './preview/preview-shared'

const props = withDefaults(
  defineProps<{
    active?: boolean
  }>(),
  {
    active: true,
  },
)

const emit = defineEmits<{
  (event: 'open-logs'): void
}>()

const preview = useDataPreview()
const {
  status,
  history,
  historyReady,
  detail,
  selectedId,
  windows,
  apps,
  clipboard,
  activity,
  statusError,
  historyError,
  detailError,
  windowsError,
  appsError,
  clipboardError,
  activityError,
  lastEventAt,
  eventFresh,
  pulseId,
  followLatest,
  capturing,
  captureMessage,
  captureTone,
  detailLoading,
  uiaTest,
  uiaTestError,
  testingUia,
} = preview

const configForm = usePreviewConfigForm({ status, save: preview.saveConfig })
const {
  form,
  saveMessage,
  saveTone,
  saving,
  maxFramesSupported,
  ocrTriggerSupported,
  uploadSupported,
  uploadImagesSupported,
  intervalError,
  minIntervalError,
  maxFramesError,
  ocrMinCharsError,
  ocrMinLinesError,
} = configForm

/** 当前标签；默认「采集历史」。 */
const activeTab = ref<PreviewTabKey>('history')

/** 详情面板的子标签类型（与 PreviewDetailPane 的 initialTab 对应）。 */
type PreviewDetailTabKey = 'text' | 'ocr' | 'elements'

/**
 * 进入「记录详情」时要定位的子标签：OCR 条目点「在详情中查看」传 'ocr'，
 * 点采集历史行传 'text'。离开详情标签后复位，保证下次跳转仍是值变化。
 */
const detailInitialTab = ref<PreviewDetailTabKey>('text')

watch(activeTab, (tab) => {
  if (tab !== 'detail') detailInitialTab.value = 'text'
})

const lightboxOpen = ref(false)
const lightboxFrameId = ref('')
const lightboxLabel = ref('')
const lightboxImage = ref('')
const lightboxError = ref('')
const lightboxLoading = ref(false)
const lightboxClose = ref<HTMLButtonElement | null>(null)

const ocrEngines = computed<readonly PreviewOcrEngine[]>(() => status.value?.ocr?.engines ?? [])

/** 上传状态（`status.upload`）；旧引擎缺失为 null，设置面板整组隐藏。 */
const uploadStatus = computed<PreviewUploadStatusView | null>(() => status.value?.upload ?? null)

const counters = computed<readonly PreviewCounterItem[]>(() => {
  const view = statusViewOf(status.value)
  if (view === null) return []
  const raw = view.counters
  const frameTotal = typeof raw.frameTotal === 'number' ? raw.frameTotal : raw.frames
  const items: PreviewCounterItem[] = [
    {
      key: 'frames',
      label: '帧',
      value: formatCount(frameTotal),
      hint: `累计采集；当前保存 ${formatCount(raw.frames)} 帧`,
    },
    { key: 'ocr', label: 'OCR', value: formatCount(raw.ocrTexts) },
  ]
  if (typeof raw.uiaTexts === 'number') {
    items.push({ key: 'structured', label: '结构化', value: formatCount(raw.uiaTexts) })
  }
  if (typeof raw.dedupedFrames === 'number') {
    items.push({ key: 'deduped', label: '合并', value: formatCount(raw.dedupedFrames) })
  }
  items.push({
    key: 'skipped',
    label: '跳过',
    value: formatCount(raw.skippedFrames),
    hint:
      typeof raw.skippedPrivacy === 'number'
        ? `其中隐私门跳过 ${formatCount(raw.skippedPrivacy)} 次`
        : undefined,
  })
  return items
})

const lastEventLabel = computed(() => {
  const ms = lastEventAt.value
  if (!Number.isFinite(ms) || ms <= 0) return ''
  return formatClock(new Date(ms).toISOString())
})

const screenDisabled = computed(() => status.value?.sources.screen.enabled === false)

const emptyReason = computed<'no-selection' | 'no-frames'>(() => {
  const frames = history.value?.frames ?? []
  return frames.length === 0 ? 'no-frames' : 'no-selection'
})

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
  configForm.dispose()
})

/** 点历史行：先选中该帧，再自动切到「记录详情」并停在结构化文本子标签。 */
function onHistorySelect(id: string): void {
  detailInitialTab.value = 'text'
  activeTab.value = 'detail'
  void preview.selectFrame(id)
}

/**
 * 点 OCR 条目的「在详情中查看」：选中该帧（关闭「跟随最新」并拉详情）、
 * 切到「记录详情」，并让详情面板直接停在 OCR 子标签。
 */
function onOcrOpenDetail(id: string): void {
  if (id.length === 0) return
  detailInitialTab.value = 'ocr'
  activeTab.value = 'detail'
  void preview.selectFrame(id)
}

/** 详情面板里没有 OCR 内容时的引导按钮：切回「OCR 文本」标签。 */
function onDetailOpenOcrList(): void {
  activeTab.value = 'ocr'
}

function onDetailBack(): void {
  activeTab.value = 'history'
}

function openDetailLightbox(): void {
  const frame = detail.value
  if (frame === null) return
  void openLightbox(frame)
}

function readUiaForWindow(hwnd: number): void {
  void preview.testUia({ hwnd })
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
</script>

<template>
  <div class="preview-panel" data-test="data-preview-panel">
    <PreviewToolbar
      :status="status"
      :status-error="statusError"
      :enabled="form.enabled"
      :counters="counters"
      :saving="saving"
      :save-message="saveMessage"
      :save-tone="saveTone"
      :capturing="capturing"
      :capture-message="captureMessage"
      :capture-tone="captureTone"
      :event-fresh="eventFresh"
      :last-event-label="lastEventLabel"
      @update:enabled="configForm.setEnabled"
      @capture-now="preview.captureNow"
      @open-logs="emit('open-logs')"
    />

    <PreviewTabs v-model="activeTab" />

    <div class="preview-panel__body">
      <div
        v-if="activeTab === 'history'"
        id="preview-tabpanel-history"
        role="tabpanel"
        aria-labelledby="preview-tab-history"
        data-test="preview-panel-history"
        class="preview-panel__host"
      >
        <PreviewHistoryList
          :history="history"
          :ready="historyReady"
          :selected-id="selectedId"
          :follow-latest="followLatest"
          :pulse-id="pulseId"
          :error="historyError"
          @select="onHistorySelect"
          @refresh="preview.refreshHistory"
          @update:follow-latest="preview.setFollowLatest"
        />
      </div>

      <div
        v-else-if="activeTab === 'detail'"
        id="preview-tabpanel-detail"
        role="tabpanel"
        aria-labelledby="preview-tab-detail"
        data-test="preview-panel-detail"
        class="preview-panel__host preview-panel__host--scroll"
      >
        <PreviewDetailPane
          :detail="detail"
          :loading="detailLoading"
          :error="detailError"
          :empty-reason="emptyReason"
          :screen-disabled="screenDisabled"
          :uia-test="uiaTest"
          :uia-test-error="uiaTestError"
          :testing-uia="testingUia"
          :windows="windows"
          :windows-error="windowsError"
          :initial-tab="detailInitialTab"
          @back="onDetailBack"
          @open-lightbox="openDetailLightbox"
          @read-uia="readUiaForWindow"
          @load-windows="preview.loadWindows"
          @open-ocr-list="onDetailOpenOcrList"
        />
      </div>

      <div
        v-else-if="activeTab === 'ocr'"
        id="preview-tabpanel-ocr"
        role="tabpanel"
        aria-labelledby="preview-tab-ocr"
        data-test="preview-panel-ocr"
        class="preview-panel__host preview-panel__host--scroll"
      >
        <PreviewOcrPanel
          :status="status"
          :history="history"
          :fetch-frame-detail="preview.fetchFrameDetail"
          @open-detail="onOcrOpenDetail"
        />
      </div>

      <div
        v-else-if="activeTab === 'apps'"
        id="preview-tabpanel-apps"
        role="tabpanel"
        aria-labelledby="preview-tab-apps"
        data-test="preview-panel-apps"
        class="preview-panel__host preview-panel__host--scroll"
      >
        <PreviewAuxPanel
          tab="apps"
          :status="status"
          :apps="apps"
          :clipboard="clipboard"
          :activity="activity"
          :apps-error="appsError"
          :clipboard-error="clipboardError"
          :activity-error="activityError"
        />
      </div>

      <div
        v-else-if="activeTab === 'clipboard'"
        id="preview-tabpanel-clipboard"
        role="tabpanel"
        aria-labelledby="preview-tab-clipboard"
        data-test="preview-panel-clipboard"
        class="preview-panel__host preview-panel__host--scroll"
      >
        <PreviewAuxPanel
          tab="clipboard"
          :status="status"
          :apps="apps"
          :clipboard="clipboard"
          :activity="activity"
          :apps-error="appsError"
          :clipboard-error="clipboardError"
          :activity-error="activityError"
        />
      </div>

      <div
        v-else-if="activeTab === 'activity'"
        id="preview-tabpanel-activity"
        role="tabpanel"
        aria-labelledby="preview-tab-activity"
        data-test="preview-panel-activity"
        class="preview-panel__host preview-panel__host--scroll"
      >
        <PreviewAuxPanel
          tab="activity"
          :status="status"
          :apps="apps"
          :clipboard="clipboard"
          :activity="activity"
          :apps-error="appsError"
          :clipboard-error="clipboardError"
          :activity-error="activityError"
        />
      </div>

      <div
        v-else-if="activeTab === 'settings'"
        id="preview-tabpanel-settings"
        role="tabpanel"
        aria-labelledby="preview-tab-settings"
        data-test="preview-panel-settings"
        class="preview-panel__host preview-panel__host--scroll"
      >
        <PreviewSettingsPanel
          :status="status"
          :form="form"
          :ocr-engines="ocrEngines"
          :max-frames-supported="maxFramesSupported"
          :interval-error="intervalError"
          :min-interval-error="minIntervalError"
          :max-frames-error="maxFramesError"
          :saving="saving"
          :ocr-trigger-supported="ocrTriggerSupported"
          :ocr-min-chars-error="ocrMinCharsError"
          :ocr-min-lines-error="ocrMinLinesError"
          :upload-enabled="form.uploadEnabled"
          :upload-images-enabled="form.uploadImagesEnabled"
          :upload-image-quality="form.uploadImageQuality"
          :upload-status="uploadStatus"
          :upload-supported="uploadSupported"
          :upload-images-supported="uploadImagesSupported"
          @update:capture-mode="configForm.setCaptureMode"
          @update:interval="configForm.setIntervalSeconds"
          @update:min-interval="configForm.setMinIntervalSeconds"
          @update:max-frames="configForm.setMaxFrames"
          @update:ocr-engine="configForm.setOcrEngine"
          @update:source="(key, value) => configForm.setSource(key, value)"
          @update:ocr-trigger-mode="configForm.setOcrTriggerMode"
          @update:ocr-min-chars="configForm.setOcrMinChars"
          @update:ocr-min-lines="configForm.setOcrMinLines"
          @update:ocr-force-processes="configForm.setOcrForceProcesses"
          @update:upload-enabled="configForm.setUploadEnabled"
          @update:upload-images-enabled="configForm.setUploadImagesEnabled"
          @update:upload-image-quality="configForm.setUploadImageQuality"
        />
      </div>
    </div>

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

.preview-panel__body {
  min-width: 0;
}

/* 每个面板自己限高滚动，避免把设置页整页撑长。 */
.preview-panel__host--scroll {
  max-height: calc(100vh - 320px);
  overflow-y: auto;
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
</style>
