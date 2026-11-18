<script setup lang="ts">
import type { Component } from 'vue'
import {
  Activity,
  AppWindow,
  ClipboardList,
  FileText,
  History,
  ScanLine,
  Settings,
} from 'lucide-vue-next'
import type { PreviewTabKey } from './preview-shared'
import { PREVIEW_TABS } from './preview-shared'

defineProps<{
  modelValue: PreviewTabKey
}>()

const emit = defineEmits<{
  (event: 'update:modelValue', value: PreviewTabKey): void
}>()

/** 每个标签一个固定图标（只用作装饰，标签文字始终可见）。 */
const TAB_ICONS: Readonly<Record<PreviewTabKey, Component>> = {
  history: History,
  detail: FileText,
  ocr: ScanLine,
  apps: AppWindow,
  clipboard: ClipboardList,
  activity: Activity,
  settings: Settings,
}

function tabPanelId(key: PreviewTabKey): string {
  return `preview-tabpanel-${key}`
}
</script>

<template>
  <div class="preview-tabs" role="tablist" aria-label="数据预览" data-test="preview-tabs">
    <button
      v-for="item in PREVIEW_TABS"
      :id="`preview-tab-${item.key}`"
      :key="item.key"
      type="button"
      role="tab"
      class="preview-tabs__tab"
      :class="{ 'is-active': modelValue === item.key }"
      :aria-selected="modelValue === item.key"
      :aria-controls="tabPanelId(item.key)"
      :data-test="`preview-tab-${item.key}`"
      @click="emit('update:modelValue', item.key)"
    >
      <component :is="TAB_ICONS[item.key]" :size="12" :stroke-width="2" aria-hidden="true" />
      {{ item.label }}
    </button>
  </div>
</template>

<style scoped>
.preview-tabs {
  display: flex;
  flex-wrap: wrap;
  gap: 2px;
  padding: 3px;
  border: 1px solid var(--border);
  border-radius: var(--radius-sm);
  background: var(--surface-sunken);
}

.preview-tabs__tab {
  display: inline-flex;
  flex: 1 1 auto;
  align-items: center;
  justify-content: center;
  gap: 5px;
  min-height: 28px;
  padding: 0 10px;
  border: 0;
  border-radius: var(--radius-xs);
  background: transparent;
  color: var(--text-muted);
  font-size: var(--text-xs);
  white-space: nowrap;
  cursor: pointer;
}

.preview-tabs__tab:hover {
  color: var(--ink);
}

.preview-tabs__tab.is-active {
  background: var(--surface);
  color: var(--ink);
  font-weight: 600;
}

.preview-tabs__tab:focus-visible {
  outline: 2px solid var(--focus-ring);
  outline-offset: 1px;
}

.preview-tabs__tab.is-active svg {
  color: var(--accent);
}
</style>
