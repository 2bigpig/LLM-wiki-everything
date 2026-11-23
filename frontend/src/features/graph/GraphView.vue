<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import cytoscape, { type Core, type NodeSingular, type StylesheetJson } from 'cytoscape'
import { api, type GraphData, type GraphDetail, type GraphEdge, type GraphNode, type Source, relationLabels } from '../../api'
import { graphRevision, notify } from '../../state'
import Icon from '../../components/Icon.vue'
import GraphInspector from './GraphInspector.vue'
import { readLayout, saveLayout } from './layout'

const route = useRoute(), router = useRouter(), canvas = ref<HTMLDivElement>(), drawer = ref<HTMLDialogElement>()
const data = ref<GraphData | null>(null), detail = ref<GraphDetail | null>(null)
const selected = ref<GraphNode | null>(null), selectedEdge = ref<GraphEdge | null>(null)
const q = ref(''), focus = ref(String(route.query.focus || '')), hops = ref<number | undefined>()
const since = ref(''), until = ref(''), archived = ref(false), kinds = ref(['record', 'resource', 'topic', 'wiki'])
const mode = ref(window.matchMedia('(max-width: 640px)').matches ? 'list' : 'graph')
const wideScreen = window.matchMedia('(min-width: 1100px)'), wide = ref(wideScreen.matches)
const loading = ref(false), error = ref(''), detailLoading = ref(false), detailError = ref(''), filtersOpen = ref(false)
const kindLabels: Record<string, string> = { record: '收藏事件', resource: '内容资源', topic: '主题', wiki: 'Wiki' }
const filterCount = computed(() => Number(!!since.value) + Number(!!until.value) + Number(archived.value) + Number(kinds.value.length !== 4))
let graph: Core | undefined, observer: ResizeObserver | undefined, controller: AbortController | undefined
let detailController: AbortController | undefined, initialLayout = false, returnFocus: HTMLElement | null = null
const savedLayout = readLayout()
let layoutTimer: ReturnType<typeof setTimeout> | undefined

function layoutKey() {
  return JSON.stringify([q.value.trim(), focus.value, hops.value, since.value, until.value,
    archived.value, [...kinds.value].sort(), wide.value ? 'desktop' : 'compact'])
}
function persistLayout() {
  if (graph && initialLayout && graph.nodes().length) saveLayout(savedLayout, graph, layoutKey())
}
function scheduleLayoutSave() {
  clearTimeout(layoutTimer)
  layoutTimer = setTimeout(persistLayout, 250)
}

async function load() {
  controller?.abort()
  const request = new AbortController(); controller = request
  loading.value = true; error.value = ''
  try {
    const params = new URLSearchParams({ q: q.value, include_archived: String(archived.value), kinds: kinds.value.join(',') })
    if (focus.value) params.set('focus', focus.value)
    if (hops.value) params.set('hops', String(hops.value))
    if (since.value) params.set('since', new Date(since.value + 'T00:00:00').toISOString())
    if (until.value) params.set('until', new Date(until.value + 'T23:59:59.999').toISOString())
    const result = await api<GraphData>('/graph?' + params, { signal: request.signal })
    if (request !== controller) return
    data.value = result; hops.value = result.limits.hops
    if (selected.value) {
      selected.value = result.nodes.find(node => node.id === selected.value?.id) || null
      if (selected.value) void readDetail(selected.value)
      else clearSelection()
    }
    if (selectedEdge.value) {
      selectedEdge.value = result.edges.find(edge => edge.id === selectedEdge.value?.id) || null
      if (!selectedEdge.value) clearSelection()
    }
    await nextTick(); draw()
  } catch (e) { if (!request.signal.aborted) error.value = (e as Error).message }
  finally { if (request === controller) loading.value = false }
}

function graphStyle(): StylesheetJson {
  const palette = getComputedStyle(document.documentElement)
  const ink = palette.getPropertyValue('--secondary').trim(), accent = palette.getPropertyValue('--accent').trim()
  return [
    { selector: 'node', style: { label: 'data(label)', 'font-family': palette.getPropertyValue('--font').trim(),
      'font-size': 11, 'text-wrap': 'ellipsis', 'text-max-width': '116px', 'text-valign': 'bottom', 'text-margin-y': 6,
      'min-zoomed-font-size': 9, color: ink, shape: 'ellipse', 'background-color': '#a2aab6',
      width: 'data(size)', height: 'data(size)', 'border-width': 0 } },
    { selector: 'node[kind = "record"]', style: { 'background-color': '#8596b0' } },
    { selector: 'node[kind = "resource"]', style: { 'background-color': '#a5adba' } },
    { selector: 'node[kind = "topic"]', style: { 'background-color': '#6b86af' } },
    { selector: 'node[kind = "wiki"]', style: { 'background-color': '#727d90' } },
    { selector: 'edge', style: { width: 0.8, 'line-color': '#b9c2cf', 'target-arrow-color': accent,
      'target-arrow-shape': 'none', 'curve-style': 'bezier', opacity: 0.7 } },
    { selector: 'edge[feedback = "suggested"]', style: { 'line-style': 'dashed' } },
    { selector: '.graph-muted', style: { opacity: 0.2, 'text-opacity': 0.2 } },
    { selector: 'node.graph-neighbor', style: { 'background-color': '#8baaf0', 'text-opacity': 1, 'min-zoomed-font-size': 0 } },
    { selector: 'edge.graph-neighbor', style: { 'line-color': accent, opacity: 0.85, width: 1.1 } },
    { selector: 'node.graph-focused', style: { 'background-color': accent, color: palette.getPropertyValue('--ink').trim(),
      'font-size': 13, 'font-weight': 500, 'text-opacity': 1, 'min-zoomed-font-size': 0, 'border-width': 3, 'border-color': '#dce6ff' } },
    { selector: 'edge.graph-focused', style: { 'line-color': accent, width: 1.5, opacity: 1, label: 'data(title)',
      'font-size': 11, 'text-background-color': '#ffffff', 'text-background-opacity': 1, 'text-background-padding': '4px' } },
    { selector: 'edge.graph-focused[?directed]', style: { 'target-arrow-shape': 'triangle', 'arrow-scale': 0.65 } },
  ]
}

function highlight(hoverId?: string) {
  if (!graph) return
  graph.batch(() => {
    graph!.elements().removeClass('graph-muted graph-neighbor graph-focused')
    const id = selected.value?.id || selectedEdge.value?.id || hoverId
    if (!id) return
    const current = graph!.getElementById(id)
    if (!current.length) return
    const neighborhood = current.isNode() ? current.closedNeighborhood()
      : graph!.edges().filter(edge => edge.id() === id).connectedNodes().union(current)
    graph!.elements().difference(neighborhood).addClass('graph-muted')
    neighborhood.addClass('graph-neighbor'); current.addClass('graph-focused')
  })
}

function draw() {
  if (!canvas.value || !data.value) return
  if (!graph) {
    graph = cytoscape({ container: canvas.value, elements: [], style: graphStyle(),
      layout: { name: 'preset' }, minZoom: 0.15, maxZoom: 3, wheelSensitivity: 0.25 })
    graph.on('tap', 'node', event => { void pickNode(event.target.data() as GraphNode) })
    graph.on('tap', 'edge', event => pickEdge(event.target.data() as GraphEdge))
    graph.on('tap', event => { if (event.target === graph) clearSelection() })
    graph.on('mouseover', 'node', event => highlight(event.target.id()))
    graph.on('mouseout', 'node', () => highlight())
    graph.on('dragfree pan zoom', scheduleLayoutSave)
  }
  const ids = new Set([...data.value.nodes, ...data.value.edges].map(item => item.id))
  const existing = new Set([...graph.nodes().map(node => node.id()), ...Object.keys(savedLayout.positions)])
  // 只修改节点/边的集合差异；已有坐标和用户的缩放平移不会被刷新重置。
  graph.batch(() => {
    graph!.elements().filter(item => !ids.has(item.id())).remove()
    for (const node of data.value!.nodes) {
      const current = graph!.getElementById(node.id)
      if (current.length) current.data(node)
      else graph!.add({ group: 'nodes', data: { ...node, size: 12 }, position: savedLayout.positions[node.id] })
    }
    for (const edge of data.value!.edges) {
      const value = { ...edge, title: relationLabels[edge.label] || edge.label,
        directed: edge.kind !== 'relation' || edge.label === 'extends' }
      const current = graph!.getElementById(edge.id)
      if (current.length) current.data(value)
      else graph!.add({ group: 'edges', data: value })
    }
    graph!.nodes().forEach(node => { node.data('size', 8 + Math.min(14, Math.sqrt(node.degree(false)) * 3)) })
    const center = { x: (graph!.width() / 2 - graph!.pan().x) / graph!.zoom(), y: (graph!.height() / 2 - graph!.pan().y) / graph!.zoom() }
    graph!.nodes().filter(node => !existing.has(node.id())).forEach((node, index) => {
      const neighbor = node.neighborhood().nodes().filter(item => existing.has(item.id())).first()
      const anchor = neighbor.length ? (neighbor as NodeSingular).position() : center
      const angle = index * 2.39996, radius = 64 + Math.floor(index / 8) * 24
      node.position({ x: anchor.x + Math.cos(angle) * radius, y: anchor.y + Math.sin(angle) * radius })
    })
  })
  if (!initialLayout && mode.value === 'graph' && graph.nodes().length) {
    if (graph.nodes().map(node => node.id()).some(id => !!savedLayout.positions[id])) {
      initialLayout = true; graph.resize()
      const view = savedLayout.views[layoutKey()]
      // 窗口尺寸相近时精确恢复视角，换屏幕尺寸则只适应画布，节点坐标不动。
      if (view && Math.abs(view.width - graph.width()) < 32 && Math.abs(view.height - graph.height()) < 32) {
        graph.zoom(view.zoom); graph.pan(view.pan)
      } else fitGraph()
    } else relayout()
  }
  persistLayout()
  highlight()
}
function relayout() {
  if (!graph?.nodes().length) return
  graph.resize()
  // CoSE过长的弹簧在小图中可能收敛到节点重叠；较短弹簧配合排斥力保留阅读间距。
  graph.layout({ name: 'cose', animate: false, fit: false, randomize: true,
    padding: 48, nodeDimensionsIncludeLabels: false, nodeRepulsion: () => 11000,
    idealEdgeLength: () => 64, edgeElasticity: () => 100, componentSpacing: 100 }).run()
  initialLayout = true; fitGraph()
  persistLayout()
}
function fitGraph() {
  if (!graph?.nodes().length) return
  graph.resize(); graph.fit(undefined, 64)
  if (graph.zoom() > 1.35) { graph.zoom(1.35); graph.center() }
}
function zoom(factor: number) {
  if (graph) graph.zoom({ level: Math.max(0.15, Math.min(3, graph.zoom() * factor)),
    renderedPosition: { x: graph.width() / 2, y: graph.height() / 2 } })
}

function rememberFocus() {
  if (drawer.value?.open) return
  returnFocus = document.activeElement instanceof HTMLElement && document.activeElement !== document.body
    ? document.activeElement : canvas.value || null
}
async function syncDrawer() {
  await nextTick()
  if (!drawer.value) return
  if (!wide.value && (selected.value || selectedEdge.value)) {
    if (!drawer.value.open) drawer.value.showModal()
  } else if (drawer.value.open) drawer.value.close()
}
function clearSelection() {
  detailController?.abort(); selected.value = null; selectedEdge.value = null; detail.value = null
  detailLoading.value = false; detailError.value = ''; highlight()
  const wasOpen = drawer.value?.open
  drawer.value?.close()
  if (wasOpen) void nextTick(() => { if (returnFocus?.isConnected) returnFocus.focus() })
}
async function readDetail(node: GraphNode) {
  detailController?.abort()
  const request = new AbortController(); detailController = request
  detailLoading.value = true; detailError.value = ''; detail.value = null
  try {
    const [kind, id] = node.id.split(':')
    const result = await api<GraphDetail>(`/graph/nodes/${kind}/${id}?include_archived=${archived.value}`, { signal: request.signal })
    if (request === detailController && selected.value?.id === node.id) detail.value = result
  } catch (e) { if (!request.signal.aborted && request === detailController) detailError.value = (e as Error).message }
  finally { if (request === detailController) detailLoading.value = false }
}
async function pickNode(node: GraphNode) {
  rememberFocus(); selected.value = node; selectedEdge.value = null
  highlight(); void syncDrawer(); await readDetail(node)
}
function pickEdge(edge: GraphEdge) {
  rememberFocus(); detailController?.abort(); selectedEdge.value = edge; selected.value = null
  detail.value = null; detailLoading.value = false; detailError.value = ''
  highlight(); void syncDrawer()
}
async function edgeFeedback(feedback: string) {
  const edge = selectedEdge.value
  if (!edge?.reference_id) return
  try { await api((edge.kind === 'topic' ? '/graph/topics/' : '/relations/') + edge.reference_id,
    { method: 'PATCH', body: JSON.stringify({ feedback }) }); await load() }
  catch (e) { notify((e as Error).message, true) }
}
async function openSource(id: string) {
  try { const source = await api<Source>('/sources/' + id); await router.push('/records/' + source.record_id + '#source-' + id) }
  catch (e) { notify((e as Error).message, true) }
}
function expand() {
  if (!selected.value || !data.value) return
  focus.value = selected.value.id; hops.value = Math.min((hops.value || 1) + 1, data.value.limits.max_hops)
  void load()
}
function search() { focus.value = ''; filtersOpen.value = false; void load() }
function label(id: string) { return data.value?.nodes.find(node => node.id === id)?.label || id }
function screenChanged() { wide.value = wideScreen.matches; void syncDrawer() }
watch(mode, async () => { await nextTick(); graph?.resize(); if (!initialLayout) draw() })
watch(graphRevision, () => { if (data.value) void load() })
watch(() => route.query.focus, value => { focus.value = String(value || ''); void load() })
onMounted(() => {
  void load(); wideScreen.addEventListener('change', screenChanged)
  window.addEventListener('pagehide', persistLayout)
  observer = new ResizeObserver(() => { graph?.resize() })
  if (canvas.value) observer.observe(canvas.value)
})
onUnmounted(() => {
  clearTimeout(layoutTimer); persistLayout()
  controller?.abort(); detailController?.abort(); observer?.disconnect(); graph?.destroy()
  window.removeEventListener('pagehide', persistLayout)
  wideScreen.removeEventListener('change', screenChanged); drawer.value?.close()
})
</script>

<template>
  <div class="graph-workspace">
    <header class="graph-header"><h1>知识图谱</h1><form class="graph-search" role="search" @submit.prevent="search"><Icon name="search" :size="16" /><input v-model="q" aria-label="搜索图谱" placeholder="搜索内容或主题" /><button type="submit" class="text-link" :disabled="loading">查找</button></form><button class="button small" :aria-expanded="filtersOpen" aria-controls="graph-filters" @click="filtersOpen = !filtersOpen"><Icon name="settings" :size="16" />筛选<span v-if="filterCount">{{ filterCount }}</span></button><button class="icon-button graph-refresh" aria-label="刷新图谱" :disabled="loading" @click="load"><Icon name="refresh" :size="16" /></button></header>
    <form v-if="filtersOpen" id="graph-filters" class="graph-filters" @submit.prevent="search"><label class="field">开始日期<input v-model="since" type="date" /></label><label class="field">结束日期<input v-model="until" type="date" /></label><label class="field">展开层数<select v-model.number="hops"><option v-for="value in data?.limits.max_hops || 0" :key="value" :value="value">{{ value }} 跳</option></select></label><fieldset><legend>节点类型</legend><label v-for="(title, kind) in kindLabels" :key="kind"><input v-model="kinds" type="checkbox" :value="kind" :disabled="kinds.length === 1 && kinds.includes(String(kind))" />{{ title }}</label></fieldset><label class="graph-archive-option"><input v-model="archived" type="checkbox" />含归档历史</label><button class="button small primary" :disabled="loading">应用筛选</button></form>
    <div class="graph-context"><span>{{ selected?.label || '全部内容' }}</span><span v-if="focus" class="graph-meta">局部图谱</span><div class="graph-view-switch"><button :aria-pressed="mode === 'graph'" @click="mode = 'graph'">图形</button><button :aria-pressed="mode === 'list'" @click="mode = 'list'">关系列表</button></div></div>
    <p v-if="error" class="error-message graph-message" role="alert">{{ error }}</p><p v-if="data?.truncated" class="notice graph-message" role="status">已达到容量上限，请筛选或以节点为中心展开。每次最多 {{ data.limits.nodes }} 个节点、{{ data.limits.edges }} 条关系。</p>
    <div class="graph-explorer"><section class="graph-main" :aria-busy="loading" aria-label="知识关系网络">
      <div v-show="mode === 'graph'" ref="canvas" class="graph-canvas" tabindex="0" role="img" aria-label="知识关系图，可切换关系列表使用键盘浏览" />
      <div v-if="mode === 'list'" class="graph-list"><h2>节点</h2><button v-for="node in data?.nodes" :key="node.id" class="graph-node-button" :aria-pressed="selected?.id === node.id" @click="pickNode(node)"><span class="graph-kind-dot" :class="node.kind" /><span><small>{{ kindLabels[node.kind] }}</small>{{ node.label }}</span><Icon name="arrow" :size="14" /></button><h2 v-if="data?.edges.length">关系</h2><button v-for="edge in data?.edges" :key="edge.id" class="graph-edge-button" @click="pickEdge(edge)"><span>{{ label(edge.source) }}</span><small>{{ relationLabels[edge.label] || edge.label }} · {{ edge.feedback === 'fact' ? '系统事实' : edge.feedback === 'accepted' ? '已认可' : 'AI 建议' }}</small><span>{{ label(edge.target) }}</span></button></div>
      <div v-if="!loading && !data?.nodes.length" class="graph-empty"><Icon name="branch" :size="32" /><h2>还没有匹配的内容</h2><p>保存内容后，来源和主题会逐步连接起来</p><RouterLink to="/capture" class="text-link">记录内容<Icon name="arrow" :size="14" /></RouterLink></div>
      <div v-if="mode === 'graph'" class="graph-floating-footer"><span class="graph-line-legend"><span>实线 系统事实或已认可</span><span>虚线 AI 建议</span></span><div class="graph-zoom"><button aria-label="缩小图谱" @click="zoom(1 / 1.25)">−</button><button aria-label="适应画布" @click="fitGraph"><Icon name="fit" :size="16" /></button><button aria-label="放大图谱" @click="zoom(1.25)">+</button></div></div>
    </section><aside v-if="wide" class="graph-detail"><GraphInspector :node="selected" :edge="selectedEdge" :detail="detail" :data="data" :loading="detailLoading" :error="detailError" @close="clearSelection" @retry="selected && readDetail(selected)" @expand="expand" @node="pickNode" @edge="pickEdge" @source="openSource" @feedback="edgeFeedback" /></aside></div>
    <footer class="graph-statusbar"><span>{{ data?.nodes.length || 0 }} 个节点 · {{ data?.edges.length || 0 }} 条关系<span v-if="loading"> · 正在更新</span></span><span class="graph-size-hint">圆点大小表示当前图中的连接数</span><button v-if="mode === 'graph'" class="text-link" @click="relayout">重新布局</button></footer>
    <dialog v-if="!wide" ref="drawer" class="graph-drawer" aria-labelledby="graph-detail-title" @cancel.prevent="clearSelection" @click="event => { if (event.target === drawer) clearSelection() }"><GraphInspector :node="selected" :edge="selectedEdge" :detail="detail" :data="data" :loading="detailLoading" :error="detailError" @close="clearSelection" @retry="selected && readDetail(selected)" @expand="expand" @node="pickNode" @edge="pickEdge" @source="openSource" @feedback="edgeFeedback" /></dialog>
  </div>
</template>
