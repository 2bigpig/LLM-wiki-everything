<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { type GraphData, type GraphDetail, type GraphEdge, type GraphNode, relationLabels } from '../../api'
import Icon from '../../components/Icon.vue'

const props = defineProps<{
  node: GraphNode | null; edge: GraphEdge | null; detail: GraphDetail | null
  data: GraphData | null; loading: boolean; error: string
}>()
const emit = defineEmits<{
  close: []; retry: []; expand: []; node: [value: GraphNode]; edge: [value: GraphEdge]
  source: [id: string]; feedback: [value: string]
}>()
const tab = ref('history'), imageFailed = ref(false)
const kinds: Record<string, string> = { record: '收藏事件', resource: '内容资源', topic: '主题', wiki: 'Wiki' }
watch(() => props.node?.id || props.edge?.id, () => { tab.value = props.edge ? 'evidence' : 'history'; imageFailed.value = false }, { immediate: true })
watch(() => props.detail?.preview?.thumbnail_url, () => { imageFailed.value = false })
const connections = computed(() => props.node ? (props.data?.edges || []).filter(
  edge => edge.source === props.node?.id || edge.target === props.node?.id) : [])
const related = computed(() => {
  const ids = new Set(connections.value.flatMap(edge => [edge.source, edge.target]))
  return (props.data?.nodes || []).filter(node => node.id !== props.node?.id && ids.has(node.id))
})
const preview = computed(() => props.detail?.preview)
const targetRecord = computed(() => props.detail?.media_record_id ? '/records/' + props.detail.media_record_id : props.node?.href)
const external = computed(() => {
  // 封面始终走本站，外链只允许用户主动打开HTTP/HTTPS地址。
  try { const url = new URL(props.detail?.url || preview.value?.source_url || ''); return ['http:', 'https:'].includes(url.protocol) ? url.href : '' }
  catch { return '' }
})
const relationTitle = (edge: GraphEdge) => relationLabels[edge.label] || edge.label
const evidenceState = (edge: GraphEdge) => edge.feedback === 'fact' ? '系统事实' : edge.feedback === 'accepted' ? '已认可' : 'AI 建议 · 待核对'
const failure = computed(() => props.detail?.previews.find(item => item.error_message)?.error_message)
const date = (value: string) => new Date(value).toLocaleDateString('zh-CN', { year: 'numeric', month: '2-digit', day: '2-digit' })
function changeTab(event: KeyboardEvent, value: string) {
  tab.value = value
  const target = event.currentTarget as HTMLElement
  const next = value === 'history' ? target.previousElementSibling : target.nextElementSibling
  ;(next as HTMLElement | null)?.focus()
}
</script>

<template>
  <section class="graph-inspector" aria-label="内容详情" :aria-busy="loading">
    <header class="graph-inspector-heading"><div><span class="graph-meta">{{ node ? kinds[node.kind] : edge ? evidenceState(edge) : '内容探索' }}</span><h2 id="graph-detail-title">{{ node?.label || (edge ? relationTitle(edge) : '沿着联系，找到内容') }}</h2></div><button v-if="node || edge" class="icon-button" aria-label="关闭详情" @click="emit('close')"><Icon name="close" /></button></header>
    <div v-if="!node && !edge" class="graph-inspector-idle"><Icon name="branch" :size="32" /><p>选择一个节点，查看原始内容与收藏历史</p><small>选择连线，核对关系背后的依据</small></div>
    <template v-else>
      <p v-if="loading" class="graph-detail-status" role="status">正在读取内容…</p>
      <div v-else-if="error" class="graph-detail-status" role="alert"><p>{{ error }}</p><button class="text-link" @click="emit('retry')">重新读取</button></div>
      <template v-else-if="detail && node">
        <RouterLink v-if="preview?.thumbnail_url && !imageFailed && targetRecord" :to="targetRecord" class="graph-media" aria-label="打开媒体收藏详情"><img :src="preview.thumbnail_url" :alt="preview.label || node.label" @error="imageFailed = true" /><span v-if="preview.kind === 'video'" class="graph-media-play"><Icon name="play" :size="24" /></span><span v-if="preview.origin === 'page_screenshot'" class="graph-media-caption">网页快照</span></RouterLink>
        <p v-else-if="imageFailed || detail.preview_status === 'unavailable' || detail.preview_status === 'pending'" class="graph-preview-status">{{ imageFailed ? '预览文件暂不可用，可打开收藏查看原件' : detail.preview_status === 'pending' ? '预览正在准备，可先查看文字内容' : failure || '暂未取得可用画面' }}</p>
        <a v-if="external" :href="external" target="_blank" rel="noopener noreferrer" class="button small graph-original-link">{{ preview?.kind === 'video' ? '打开原视频' : '打开原始链接' }}<Icon name="arrow" :size="16" /></a>
        <div v-if="detail.summary || detail.content" class="graph-summary"><span class="graph-meta">{{ detail.summary_label || 'Wiki 内容' }}</span><p>{{ detail.summary || detail.content }}</p></div>
        <p v-else-if="detail.record?.content" class="graph-summary graph-original-text">{{ detail.record.content }}</p>
        <div class="graph-detail-actions"><RouterLink v-if="targetRecord" :to="targetRecord" class="text-link">{{ node.kind === 'wiki' ? '打开 Wiki' : '打开收藏' }}<Icon name="arrow" :size="14" /></RouterLink><button class="text-link" @click="emit('expand')">以此为中心展开</button></div>
      </template>
      <div class="graph-detail-tabs" role="tablist" aria-label="内容详情分类"><button id="graph-history-tab" role="tab" :aria-selected="tab === 'history'" :tabindex="tab === 'history' ? 0 : -1" aria-controls="graph-tab-content" @click="tab = 'history'" @keydown.right.prevent="changeTab($event, 'evidence')">收藏历史<span v-if="detail?.capture_count != null">{{ detail.capture_count }}</span></button><button id="graph-evidence-tab" role="tab" :aria-selected="tab === 'evidence'" :tabindex="tab === 'evidence' ? 0 : -1" aria-controls="graph-tab-content" @click="tab = 'evidence'" @keydown.left.prevent="changeTab($event, 'history')">关联依据</button></div>
      <div id="graph-tab-content" role="tabpanel" :aria-labelledby="tab === 'history' ? 'graph-history-tab' : 'graph-evidence-tab'" class="graph-tab-content">
        <template v-if="tab === 'history'"><ol v-if="detail?.timeline.length" class="capture-timeline"><li v-for="record in detail.timeline" :key="record.id"><time :datetime="record.created_at">{{ date(record.created_at) }}</time><RouterLink :to="'/records/' + record.id">{{ record.title }}</RouterLink><p v-if="record.notes">{{ record.notes }}</p><span v-if="record.archived" class="graph-meta">已归档</span></li></ol><p v-else class="graph-meta">{{ node?.kind === 'topic' || node?.kind === 'wiki' ? '可通过下方相关内容查看具体收藏' : '选择内容资源可查看它的收藏时间线' }}</p><p v-if="detail?.truncated" class="notice">共 {{ detail.capture_count }} 次收藏，当前展示最近 {{ detail.timeline.length }} 次</p></template>
        <template v-else>
          <template v-if="edge"><span class="graph-relation-state">{{ evidenceState(edge) }}</span><h3>{{ relationTitle(edge) }}</h3><p>{{ edge.explanation || '该关系来自已保存的收藏与来源' }}</p><blockquote v-for="item in edge.evidence" :key="item.source_id"><p v-if="item.quote">{{ item.quote }}</p><span class="graph-meta">来源版本 v{{ item.version }} · </span><button class="text-link" @click="emit('source', item.source_id)">核对来源</button></blockquote><p v-if="!edge.evidence.length && edge.feedback !== 'fact'" class="graph-meta">来自主题整理，尚无片段级来源映射</p><div v-if="['topic', 'relation'].includes(edge.kind) && edge.reference_id" class="button-row"><button class="button small" @click="emit('feedback', 'accepted')">认可关系</button><button class="button small" @click="emit('feedback', 'ignored')">忽略关系</button></div></template>
          <template v-else-if="connections.length"><button v-for="item in connections" :key="item.id" class="graph-evidence-row" @click="emit('edge', item)"><span>{{ relationTitle(item) }}</span><small>{{ evidenceState(item) }}</small><Icon name="arrow" :size="14" /></button></template><p v-else class="graph-meta">当前图中暂无关联依据</p>
        </template>
      </div>
      <section v-if="node && related.length" class="graph-related"><h3>当前图中的相关内容</h3><button v-for="item in related" :key="item.id" @click="emit('node', item)"><span><small>{{ kinds[item.kind] }}</small>{{ item.label }}</span><Icon name="arrow" :size="14" /></button></section>
      <p v-if="node?.kind === 'resource' && detail?.capture_count && detail.capture_count > 1" class="graph-recapture"><Icon name="clock" :size="16" />再次收藏 · 同一资源有 {{ detail.capture_count }} 次收藏记录</p>
    </template>
  </section>
</template>
