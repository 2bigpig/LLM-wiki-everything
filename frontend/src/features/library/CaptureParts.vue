<script setup lang="ts">
import type { CapturePart } from '../../api'
defineProps<{ parts: CapturePart[]; disabled: boolean; archived: boolean }>()
defineEmits<{ retry: [id: string] }>()
const status: Record<string, string> = { queued: '等待读取', succeeded: '已读取', failed: '读取失败',
  waiting_browser: '等待浏览器处理', unavailable: '未取得有效内容', skipped: '已跳过' }
function label(part: CapturePart) {
  if (part.status === 'succeeded' && ['audio', 'remote_audio'].includes(part.kind)) return '转写完成'
  if (part.status === 'succeeded' && ['image', 'remote_image', 'pdf_ocr'].includes(part.kind)) return '识别完成'
  return status[part.status] || part.status
}
</script>
<template>
  <ul class="content-parts" aria-label="各部分读取状态">
    <li v-for="part in parts" :key="part.id"><div><strong>{{ part.label }}</strong><small>{{ label(part) }}</small><p v-if="part.error" class="warning-text">{{ part.error }}</p><p v-for="detail in part.details" :key="detail" class="subtle">{{ detail }}</p></div><button v-if="!archived && ['failed', 'waiting_browser', 'unavailable'].includes(part.status)" class="button small" :disabled="disabled" :aria-label="'重试' + part.label" @click="$emit('retry', part.id)">重试此部分</button></li>
  </ul>
</template>
<style scoped>
.content-parts { list-style:none; padding:0; margin:12px 0 0; display:grid; gap:10px; }.content-parts li { display:flex; align-items:flex-start; justify-content:space-between; gap:12px; padding:10px 0; border-top:1px solid var(--line); }.content-parts li > div { min-width:0; }.content-parts strong { font-size:12px; font-weight:500; }.content-parts small { display:block; font-size:11px; color:var(--muted); margin-top:3px; }.content-parts p { font-size:12px; overflow-wrap:anywhere; }.content-parts button { flex-shrink:0; }
@media(max-width:400px) { .content-parts li { flex-wrap:wrap; } }
</style>
