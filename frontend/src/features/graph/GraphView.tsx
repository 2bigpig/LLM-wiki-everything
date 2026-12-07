import { useLayoutEffect, useRef, useState } from 'react'
import { Link } from 'react-router'
import {
  useLiveValue,
  useUpdateEffect,
  afterPaint,
  classes,
  usePageLocation,
  useAppNavigate,
} from '../../reactSupport'
import cytoscape, {
  type Core,
  type NodeSingular,
  type StylesheetJson,
} from 'cytoscape'
import {
  api,
  type GraphData,
  type GraphDetail,
  type GraphEdge,
  type GraphNode,
  type Source,
  type RecordItem,
  relationLabels,
} from '../../api'
import { useAppState } from '../../state'
import Icon from '../../components/Icon'
import GraphInspector from './GraphInspector'
import RecordEditDialog from '../library/RecordEditDialog'
import { readLayout, saveLayout } from './layout'
import { focusGraph, relationshipGroups, type RelationshipGroup } from './focus'
const defaultFilters = { since: '', until: '', archived: false, kinds: ['record', 'resource', 'topic', 'wiki'] }

export default function GraphView() {
  const { graphRevision, notify } = useAppState()

  const route = usePageLocation()
  const router = useAppNavigate()
  const canvas = useRef<HTMLDivElement>(null)
  const drawer = useRef<HTMLDialogElement>(null)
  const data = useLiveValue<GraphData | null>(null)
  const [editing, setEditing] = useState<RecordItem | null>(null)
  const detail = useLiveValue<GraphDetail | null>(null)
  const selected = useLiveValue<GraphNode | null>(null)
  const selectedEdge = useLiveValue<GraphEdge | null>(null)
  const q = useLiveValue('')
  const appliedQuery = useLiveValue('')
  const composing = useRef(false)
  const focus = useLiveValue(String(route.query.focus || ''))
  const groupFocus = useRef('')
  const expandedGroups = useLiveValue<ReadonlySet<RelationshipGroup>>(new Set())
  const hops = useLiveValue<number | undefined>(undefined)
  const since = useLiveValue('')
  const until = useLiveValue('')
  const archived = useLiveValue(false)
  const kinds = useLiveValue(defaultFilters.kinds)
  const appliedFilters = useLiveValue(defaultFilters)
  const filterFields: { [K in keyof typeof defaultFilters]: { current: (typeof defaultFilters)[K] } } =
    { since, until, archived, kinds }
  const mode = useLiveValue(
    window.matchMedia('(max-width: 640px)').matches ? 'list' : 'graph',
  )
  const [wideScreen] = useState(() => window.matchMedia('(min-width: 1100px)'))
  const wide = useLiveValue(wideScreen.matches)
  const loading = useLiveValue(false)
  const error = useLiveValue('')
  const detailLoading = useLiveValue(false)
  const detailError = useLiveValue('')
  const filtersOpen = useLiveValue(false)
  const kindLabels: Record<string, string> = {
    record: '收藏事件',
    resource: '内容资源',
    topic: '主题',
    wiki: 'Wiki',
  }
  const filterCount = (filters: typeof defaultFilters) =>
    Number(!!filters.since) + Number(!!filters.until) + Number(filters.archived)
    + Number(filters.kinds.length !== defaultFilters.kinds.length)
  const graph = useRef<Core | undefined>(undefined)
  const observer = useRef<ResizeObserver | undefined>(undefined)
  const controller = useRef<AbortController | undefined>(undefined)
  const detailController = useRef<AbortController | undefined>(undefined)
  const initialLayout = useRef(false)
  const returnFocus = useRef<HTMLElement | null>(null)
  const [savedLayout] = useState(readLayout)
  const layoutTimer = useRef<ReturnType<typeof setTimeout> | undefined>(
    undefined,
  )
  function layoutKey() {
    const applied = appliedFilters.current
    return JSON.stringify([
      appliedQuery.current,
      focus.current,
      hops.current,
      applied.since,
      applied.until,
      applied.archived,
      [...applied.kinds].sort(),
      wide.current ? 'desktop' : 'compact',
    ])
  }
  function persistLayout() {
    if (graph.current && initialLayout.current && graph.current.nodes().length)
      saveLayout(savedLayout, graph.current, layoutKey())
  }
  function scheduleLayoutSave() {
    clearTimeout(layoutTimer.current)
    layoutTimer.current = setTimeout(persistLayout, 250)
  }
  async function load() {
    controller.current?.abort()
    const request = new AbortController()
    controller.current = request
    loading.current = true
    error.current = ''
    try {
      const applied = appliedFilters.current
      const params = new URLSearchParams({
        q: appliedQuery.current,
        include_archived: String(applied.archived),
        kinds: applied.kinds.join(','),
      })
      if (focus.current) params.set('focus', focus.current)
      if (hops.current) params.set('hops', String(hops.current))
      if (applied.since)
        params.set('since', new Date(applied.since + 'T00:00:00').toISOString())
      if (applied.until)
        params.set(
          'until',
          new Date(applied.until + 'T23:59:59.999').toISOString(),
        )
      const result = await api<GraphData>('/graph?' + params, {
        signal: request.signal,
      })
      if (request !== controller.current) return
      const resolvedFocus = result.focus ?? focus.current
      if (groupFocus.current !== resolvedFocus) {
        groupFocus.current = resolvedFocus
        expandedGroups.current = new Set()
      }
      data.current = result
      hops.current = result.limits.hops
      if (selected.current) {
        selected.current =
          result.nodes.find((node) => node.id === selected.current?.id) || null
        if (selected.current) void readDetail(selected.current)
        else clearSelection()
      }
      if (selectedEdge.current) {
        selectedEdge.current =
          result.edges.find((edge) => edge.id === selectedEdge.current?.id) ||
          null
        if (!selectedEdge.current) clearSelection()
      }
      await afterPaint()
      if (!request.signal.aborted) draw()
    } catch (e) {
      if (!request.signal.aborted) {
        error.current = (e as Error).message
      }
    } finally {
      if (request === controller.current) loading.current = false
    }
  }
  function graphStyle(): StylesheetJson {
    const palette = getComputedStyle(document.documentElement)
    const ink = palette.getPropertyValue('--secondary').trim(),
      accent = palette.getPropertyValue('--accent').trim()
    return [
      {
        selector: 'node',
        style: {
          label: 'data(label)',
          'font-family': palette.getPropertyValue('--font').trim(),
          'font-size': 11,
          'text-wrap': 'ellipsis',
          'text-max-width': '116px',
          'text-background-color': palette.getPropertyValue('--canvas').trim(),
          'text-background-opacity': 0.86,
          'text-background-padding': '2px',
          'text-valign': 'bottom',
          'text-margin-y': 6,
          'min-zoomed-font-size': 9,
          color: ink,
          shape: 'ellipse',
          'background-color': '#a2aab6',
          width: 'data(size)',
          height: 'data(size)',
          'border-width': 0,
        },
      },
      {
        selector: 'node[kind = "record"]',
        style: { 'background-color': '#8596b0' },
      },
      {
        selector: 'node[kind = "resource"]',
        style: { 'background-color': '#a5adba' },
      },
      {
        selector: 'node[kind = "topic"]',
        style: { 'background-color': '#6b86af' },
      },
      {
        selector: 'node[kind = "wiki"]',
        style: { 'background-color': '#727d90' },
      },
      {
        selector: 'edge',
        style: {
          width: 0.8,
          'line-color': '#b9c2cf',
          'target-arrow-color': accent,
          'target-arrow-shape': 'none',
          'curve-style': 'bezier',
          opacity: 0.7,
        },
      },
      {
        selector: 'edge[feedback = "suggested"]',
        style: { 'line-style': 'dashed' },
      },
      {
        selector: 'edge[feedback = "accepted"]',
        style: { width: 2, 'line-color': accent, opacity: 1 },
      },
      {
        selector: 'node[?focusAnchor]',
        style: { 'border-color': accent, 'border-width': 3, 'min-zoomed-font-size': 0, 'font-weight': 700 },
      },
      {
        selector: '.graph-muted',
        style: { opacity: 0.2, 'text-opacity': 0.2 },
      },
      {
        selector: 'node.graph-neighbor',
        style: {
          'background-color': '#8baaf0',
          'text-opacity': 1,
          'min-zoomed-font-size': 0,
        },
      },
      {
        selector: 'edge.graph-neighbor',
        style: { 'line-color': accent, opacity: 0.85, width: 1.1 },
      },
      {
        selector: 'node.graph-focused',
        style: {
          'background-color': accent,
          color: palette.getPropertyValue('--ink').trim(),
          'font-size': 13,
          'font-weight': 500,
          'text-opacity': 1,
          'min-zoomed-font-size': 0,
          'border-width': 3,
          'border-color': '#dce6ff',
        },
      },
      {
        selector: 'edge.graph-focused',
        style: {
          'line-color': accent,
          width: 1.5,
          opacity: 1,
          label: 'data(title)',
          'font-size': 11,
          'text-background-color': '#ffffff',
          'text-background-opacity': 1,
          'text-background-padding': '4px',
        },
      },
      {
        selector: 'edge.graph-focused[?directed]',
        style: { 'target-arrow-shape': 'triangle', 'arrow-scale': 0.65 },
      },
    ]
  }
  function highlight(hoverId?: string) {
    if (!graph.current) return
    graph.current.batch(() => {
      graph
        .current!.elements()
        .removeClass('graph-muted graph-neighbor graph-focused')
      const id = selected.current?.id || selectedEdge.current?.id || hoverId
      if (!id) return
      const current = graph.current!.getElementById(id)
      if (!current.length) return
      const neighborhood = current.isNode()
        ? current.closedNeighborhood()
        : graph
            .current!.edges()
            .filter((edge) => edge.id() === id)
            .connectedNodes()
            .union(current)
      graph.current!.elements().difference(neighborhood).addClass('graph-muted')
      neighborhood.addClass('graph-neighbor')
      current.addClass('graph-focused')
    })
  }
  function draw() {
    if (!canvas.current || !data.current) return
    const visible = focusGraph(data.current, groupFocus.current, expandedGroups.current).data
    if (!graph.current) {
      graph.current = cytoscape({
        container: canvas.current,
        elements: [],
        style: graphStyle(),
        layout: { name: 'preset' },
        minZoom: 0.15,
        maxZoom: 3,
        wheelSensitivity: 0.25,
      })
      graph.current.on('tap', 'node', (event) => {
        void pickNode(event.target.data() as GraphNode)
      })
      graph.current.on('tap', 'edge', (event) =>
        pickEdge(event.target.data() as GraphEdge),
      )
      graph.current.on('tap', (event) => {
        if (event.target === graph.current) clearSelection()
      })
      graph.current.on('mouseover', 'node', (event) =>
        highlight(event.target.id()),
      )
      graph.current.on('mouseout', 'node', () => highlight())
      graph.current.on('dragfree pan zoom', scheduleLayoutSave)
    }
    const ids = new Set(
      [...visible.nodes, ...visible.edges].map((item) => item.id),
    )
    const existing = new Set([
      ...graph.current.nodes().map((node) => node.id()),
      ...Object.keys(savedLayout.positions),
    ])
    // 只修改节点/边的集合差异；已有坐标和用户的缩放平移不会被刷新重置。
    graph.current.batch(() => {
      graph
        .current!.elements()
        .filter((item) => !ids.has(item.id()))
        .remove()
      for (const node of visible.nodes) {
        const value = { ...node, focusAnchor: node.id === groupFocus.current }
        const current = graph.current!.getElementById(node.id)
        if (current.length) current.data(value)
        else
          graph.current!.add({
            group: 'nodes',
            data: { ...value, size: 12 },
            position: savedLayout.positions[node.id],
          })
      }
      for (const edge of visible.edges) {
        const value = {
          ...edge,
          title: relationLabels[edge.label] || edge.label,
          directed: edge.kind !== 'relation' || edge.label === 'extends',
        }
        const current = graph.current!.getElementById(edge.id)
        if (current.length) current.data(value)
        else graph.current!.add({ group: 'edges', data: value })
      }
      graph.current!.nodes().forEach((node) => {
        node.data('size', 8 + Math.min(14, Math.sqrt(node.degree(false)) * 3))
      })
      const center = {
        x:
          (graph.current!.width() / 2 - graph.current!.pan().x) /
          graph.current!.zoom(),
        y:
          (graph.current!.height() / 2 - graph.current!.pan().y) /
          graph.current!.zoom(),
      }
      graph
        .current!.nodes()
        .filter((node) => !existing.has(node.id()))
        .forEach((node, index) => {
          const neighbor = node
            .neighborhood()
            .nodes()
            .filter((item) => existing.has(item.id()))
            .first()
          const anchor = neighbor.length
            ? (neighbor as NodeSingular).position()
            : center
          const angle = index * 2.39996,
            radius = 64 + Math.floor(index / 8) * 24
          node.position({
            x: anchor.x + Math.cos(angle) * radius,
            y: anchor.y + Math.sin(angle) * radius,
          })
        })
    })
    if (
      !initialLayout.current &&
      mode.current === 'graph' &&
      graph.current.nodes().length
    ) {
      if (
        graph.current
          .nodes()
          .map((node) => node.id())
          .some((id) => !!savedLayout.positions[id])
      ) {
        initialLayout.current = true
        graph.current.resize()
        const view = savedLayout.views[layoutKey()]
        // 窗口尺寸相近时精确恢复视角，换屏幕尺寸则只适应画布，节点坐标不动。
        if (
          view &&
          Math.abs(view.width - graph.current.width()) < 32 &&
          Math.abs(view.height - graph.current.height()) < 32
        ) {
          graph.current.zoom(view.zoom)
          graph.current.pan(view.pan)
        } else fitGraph()
      } else relayout()
    }
    persistLayout()
    highlight()
  }
  function relayout() {
    if (!graph.current?.nodes().length) return
    graph.current.resize()
    // CoSE过长的弹簧在小图中可能收敛到节点重叠；较短弹簧配合排斥力保留阅读间距。
    graph.current
      .layout({
        name: 'cose',
        animate: false,
        fit: false,
        randomize: true,
        padding: 48,
        nodeDimensionsIncludeLabels: false,
        nodeRepulsion: () => 11000,
        idealEdgeLength: () => 64,
        edgeElasticity: () => 100,
        componentSpacing: 100,
      })
      .run()
    initialLayout.current = true
    fitGraph()
    persistLayout()
  }
  function fitGraph() {
    if (!graph.current?.nodes().length) return
    graph.current.resize()
    graph.current.fit(undefined, 64)
    if (graph.current.zoom() > 1.35) {
      graph.current.zoom(1.35)
      graph.current.center()
    }
  }
  function zoom(factor: number) {
    if (graph.current)
      graph.current.zoom({
        level: Math.max(0.15, Math.min(3, graph.current.zoom() * factor)),
        renderedPosition: {
          x: graph.current.width() / 2,
          y: graph.current.height() / 2,
        },
      })
  }
  function rememberFocus() {
    if (drawer.current?.open) return
    returnFocus.current =
      document.activeElement instanceof HTMLElement &&
      document.activeElement !== document.body
        ? document.activeElement
        : canvas.current || null
  }
  async function syncDrawer() {
    await afterPaint()
    if (!drawer.current) return
    if (!wide.current && (selected.current || selectedEdge.current)) {
      if (!drawer.current.open) drawer.current.showModal()
    } else if (drawer.current.open) drawer.current.close()
  }
  function clearSelection() {
    detailController.current?.abort()
    selected.current = null
    selectedEdge.current = null
    detail.current = null
    detailLoading.current = false
    detailError.current = ''
    highlight()
    const wasOpen = drawer.current?.open
    drawer.current?.close()
    if (wasOpen)
      void afterPaint().then(() => {
        if (returnFocus.current?.isConnected) returnFocus.current.focus()
      })
  }
  async function readDetail(node: GraphNode) {
    detailController.current?.abort()
    const request = new AbortController()
    detailController.current = request
    detailLoading.current = true
    detailError.current = ''
    detail.current = null
    try {
      const [kind, id] = node.id.split(':')
      const result = await api<GraphDetail>(
        `/graph/nodes/${kind}/${id}?include_archived=${appliedFilters.current.archived}`,
        { signal: request.signal },
      )
      if (
        request === detailController.current &&
        selected.current?.id === node.id
      )
        detail.current = result
    } catch (e) {
      if (!request.signal.aborted && request === detailController.current)
        detailError.current = (e as Error).message
    } finally {
      if (request === detailController.current) detailLoading.current = false
    }
  }
  async function pickNode(node: GraphNode) {
    rememberFocus()
    selected.current = node
    selectedEdge.current = null
    highlight()
    void syncDrawer()
    await readDetail(node)
  }
  function pickEdge(edge: GraphEdge) {
    rememberFocus()
    detailController.current?.abort()
    selectedEdge.current = edge
    selected.current = null
    detail.current = null
    detailLoading.current = false
    detailError.current = ''
    highlight()
    void syncDrawer()
  }
  async function edgeFeedback(feedback: string) {
    const edge = selectedEdge.current
    if (!edge?.reference_id) return
    try {
      await api(
        (edge.kind === 'topic' ? '/graph/topics/' : '/relations/') +
          edge.reference_id,
        { method: 'PATCH', body: JSON.stringify({ feedback, reference_ids: edge.reference_ids }) },
      )
      await load()
    } catch (e) {
      notify((e as Error).message, true)
    }
  }
  async function openSource(id: string) {
    try {
      const source = await api<Source>('/sources/' + id)
      await router('/records/' + source.record_id + '#source-' + id)
    } catch (e) {
      notify((e as Error).message, true)
    }
  }
  function expand() {
    if (!selected.current || !data.current) return
    const next = selected.current.id
    hops.current = next === groupFocus.current
      ? Math.min((hops.current || 1) + 1, data.current.limits.max_hops)
      : 1
    focus.current = next
    void load()
  }
  function toggleRelationshipGroup(group: RelationshipGroup) {
    const expanded = new Set(expandedGroups.current)
    if (expanded.has(group)) expanded.delete(group)
    else expanded.add(group)
    expandedGroups.current = expanded
    draw()
  }
  function search() {
    const query = q.current.trim()
    if (composing.current || (loading.current && query === appliedQuery.current && !focus.current)) return
    appliedQuery.current = query
    focus.current = ''
    void load()
  }

  function clearQuery() {
    q.current = ''
    appliedQuery.current = ''
    void load()
  }

  function applyFilters() {
    // 应用后的条件与表单编辑分开，自动刷新和清除关键词只使用已应用的条件。
    appliedFilters.current = { since: since.current, until: until.current,
      archived: archived.current, kinds: kinds.current }
    focus.current = ''
    filtersOpen.current = false
    void load()
  }

  function removeFilter<K extends keyof typeof defaultFilters>(key: K) {
    filterFields[key].current = defaultFilters[key]
    appliedFilters.current = { ...appliedFilters.current, [key]: defaultFilters[key] }
    void load()
  }

  function resetFilters() {
    since.current = defaultFilters.since
    until.current = defaultFilters.until
    archived.current = defaultFilters.archived
    kinds.current = defaultFilters.kinds
    hops.current = undefined
    applyFilters()
  }
  function label(id: string) {
    return data.current?.nodes.find((node) => node.id === id)?.label || id
  }
  function screenChanged() {
    wide.current = wideScreen.matches
    void syncDrawer()
  }
  useUpdateEffect(() => {
    void (async () => {
      await afterPaint()
      graph.current?.resize()
      if (!initialLayout.current) draw()
    })()
  }, [mode.current])
  useUpdateEffect(() => {
    void (() => {
      if (data.current) void load()
    })()
  }, [graphRevision])
  useUpdateEffect(() => {
    void ((value) => {
      focus.current = String(value || '')
      void load()
    })(route.query.focus)
  }, [route.query.focus])
  useLayoutEffect(() => {
    void load()
    wideScreen.addEventListener('change', screenChanged)
    window.addEventListener('pagehide', persistLayout)
    observer.current = new ResizeObserver(() => {
      graph.current?.resize()
    })
    if (canvas.current) observer.current.observe(canvas.current)
    return () => {
      // 在 React 移除画布前保存视角，避免把脱离文档时的尺寸记入缓存。
      clearTimeout(layoutTimer.current)
      persistLayout()
      controller.current?.abort()
      detailController.current?.abort()
      observer.current?.disconnect()
      graph.current?.destroy()
      window.removeEventListener('pagehide', persistLayout)
      wideScreen.removeEventListener('change', screenChanged)
      drawer.current?.close()
    }
  }, [])
  const viewQ = q.current
  const viewLoading = loading.current
  const viewFiltersOpen = filtersOpen.current
  const viewApplied = appliedFilters.current
  const viewFilterCount = filterCount(viewApplied)
  const viewKeyword = appliedQuery.current
  const viewSince = since.current
  const viewUntil = until.current
  const viewHops = hops.current
  const viewFocusGraph = data.current ? focusGraph(data.current, groupFocus.current, expandedGroups.current) : null
  const viewData = viewFocusGraph?.data ?? null
  const anchor = viewData?.nodes.find(node => node.id === groupFocus.current)
  const viewKinds = kinds.current
  const viewArchived = archived.current
  const viewSelected = selected.current
  const viewFocus = focus.current
  const viewMode = mode.current
  const viewError = error.current
  const viewSelectedEdge = selectedEdge.current
  const viewDetail = detail.current
  const viewDetailLoading = detailLoading.current
  const viewDetailError = detailError.current
  const viewWide = wide.current
  return (
    <>
      <div className="graph-workspace">
        <header className="graph-header">
          <h1>知识图谱</h1>
          <form
            className="graph-search"
            role="search"
            onSubmit={(event) => {
              event.preventDefault()
              search()
            }}
          >
            <Icon name="search" size={16} />
            <input
              value={viewQ}
              aria-label="搜索图谱"
              placeholder="搜索内容或主题"
              onCompositionStart={() => { composing.current = true }}
              onCompositionEnd={() => { composing.current = false }}
              onChange={(event) => {
                q.current = event.currentTarget.value
              }}
            />
            <button type="submit" className="text-link">
              查找
            </button>
          </form>
          <button
            className="button small"
            aria-expanded={viewFiltersOpen}
            aria-controls="graph-filters"
            onClick={() => {
              filtersOpen.current = !filtersOpen.current
            }}
          >
            <Icon name="settings" size={16} />
            筛选{viewFilterCount ? <span>{viewFilterCount}</span> : null}
          </button>
          <button
            className="icon-button graph-refresh"
            aria-label="刷新图谱"
            disabled={viewLoading}
            onClick={() => {
              void load()
            }}
          >
            <Icon name="refresh" size={16} />
          </button>
        </header>
        {viewFiltersOpen ? (
          <form
            id="graph-filters"
            className="graph-filters"
            onSubmit={(event) => {
              event.preventDefault()
              applyFilters()
            }}
          >
            <label className="field">
              开始日期
              <input
                value={viewSince}
                type="date"
                onChange={(event) => {
                  since.current = event.currentTarget.value
                }}
              />
            </label>
            <label className="field">
              结束日期
              <input
                value={viewUntil}
                type="date"
                onChange={(event) => {
                  until.current = event.currentTarget.value
                }}
              />
            </label>
            <label className="field">
              展开层数
              <select
                value={viewHops ?? ''}
                onChange={(event) => {
                  hops.current = (
                    event.currentTarget.value === ''
                      ? null
                      : Number(event.currentTarget.value)
                  ) as typeof hops.current
                }}
              >
                {Array.from(
                  { length: viewData?.limits.max_hops || 0 },
                  (_, index) => index + 1,
                ).map((value) => (
                  <option key={value} value={value}>
                    {value} 跳
                  </option>
                ))}
              </select>
            </label>
            <fieldset>
              <legend>节点类型</legend>
              {Object.entries(kindLabels).map(([kind, title]) => (
                <label key={kind}>
                  <input
                    value={kind}
                    type="checkbox"
                    checked={viewKinds.includes(kind)}
                    disabled={
                      viewKinds.length === 1 && viewKinds.includes(String(kind))
                    }
                    onChange={(event) => {
                      kinds.current = event.currentTarget.checked
                        ? [...kinds.current, kind]
                        : kinds.current.filter((value) => value !== kind)
                    }}
                  />
                  {title}
                </label>
              ))}
            </fieldset>
            <label className="graph-archive-option">
              <input
                checked={viewArchived}
                type="checkbox"
                onChange={(event) => {
                  archived.current = event.currentTarget.checked
                }}
              />
              含归档历史
            </label>
            <button className="button small primary" disabled={viewLoading}>
              应用筛选
            </button>
          </form>
        ) : null}
        <div className="graph-context">
          <span title={anchor?.full_label || viewSelected?.full_label}>{anchor?.label || viewSelected?.label || '全部内容'}</span>
          {viewFocus ? <span className="graph-meta">局部图谱</span> : null}
          <div className="graph-view-switch">
            <button
              aria-pressed={viewMode === 'graph'}
              onClick={() => {
                mode.current = 'graph'
              }}
            >
              图形
            </button>
            <button
              aria-pressed={viewMode === 'list'}
              onClick={() => {
                mode.current = 'list'
              }}
            >
              关系列表
            </button>
          </div>
        </div>
        {viewFocusGraph && relationshipGroups.some(([group]) => viewFocusGraph.groups[group] > 0) && (
          <div className="graph-relationship-groups" role="group" aria-label="展开其他关系">
            {relationshipGroups.map(([group, title]) => viewFocusGraph.groups[group] > 0 && (
              <button key={group} type="button" aria-pressed={expandedGroups.current.has(group)}
                onClick={() => toggleRelationshipGroup(group)}>
                {title} <span>{viewFocusGraph.groups[group]}</span>
              </button>
            ))}
          </div>
        )}
        {(viewKeyword || viewFilterCount > 0) && (
          <div className="graph-active-filters" aria-label="已应用的查找条件">
            {viewKeyword && (
              <button type="button" className="text-link" aria-label="清除关键词" onClick={clearQuery}>
                「{viewKeyword}」 · 清除关键词
              </button>
            )}
            {viewApplied.since && (
              <button type="button" className="text-link" onClick={() => removeFilter('since')}>
                开始 {viewApplied.since} · 清除
              </button>
            )}
            {viewApplied.until && (
              <button type="button" className="text-link" onClick={() => removeFilter('until')}>
                结束 {viewApplied.until} · 清除
              </button>
            )}
            {viewApplied.archived && (
              <button type="button" className="text-link" onClick={() => removeFilter('archived')}>
                含归档历史 · 清除
              </button>
            )}
            {viewApplied.kinds.length !== defaultFilters.kinds.length && (
              <button type="button" className="text-link" onClick={() => removeFilter('kinds')}>
                {viewApplied.kinds.map((kind) => kindLabels[kind]).join('、')} · 清除类型筛选
              </button>
            )}
            {viewFilterCount > 0 && <button type="button" className="text-link" onClick={resetFilters}>重置筛选</button>}
          </div>
        )}
        {viewError ? (
          <div className="error-panel graph-message">
            <p role="alert">{viewError}</p>
            <button type="button" className="button small" onClick={() => void load()}>重试图谱</button>
          </div>
        ) : null}
        {viewData?.truncated ? (
          <p className="notice graph-message" role="status">
            已达到容量上限，请筛选或以节点为中心展开。每次最多{' '}
            {viewData.limits.nodes} 个节点、{viewData.limits.edges} 条关系。
          </p>
        ) : null}
        <div className="graph-explorer">
          <section
            className="graph-main"
            aria-busy={viewLoading}
            aria-label="知识关系网络"
          >
            <div
              hidden={!(viewMode === 'graph')}
              ref={canvas}
              className="graph-canvas"
              tabIndex={0}
              role="img"
              aria-label="知识关系图，可切换关系列表使用键盘浏览"
            />
            {viewMode === 'list' && !!viewData?.nodes.length ? (
              <div className="graph-list">
                <h2>节点</h2>
                {(viewData?.nodes ?? []).map((node) => (
                  <button
                    key={node.id}
                    className="graph-node-button"
                    data-node-id={node.id}
                    title={node.full_label}
                    aria-pressed={viewSelected?.id === node.id}
                    onClick={() => {
                      pickNode(node)
                    }}
                  >
                    <span className={classes('graph-kind-dot', node.kind)} />
                    <span>
                      <small>{kindLabels[node.kind]}</small>
                      {node.full_label || node.label}
                    </span>
                    <Icon name="arrow" size={14} />
                  </button>
                ))}
                {viewData?.edges.length ? <h2>关系</h2> : null}
                {(viewData?.edges ?? []).map((edge) => (
                  <button
                    key={edge.id}
                    className="graph-edge-button"
                    data-edge-id={edge.id}
                    onClick={() => {
                      pickEdge(edge)
                    }}
                  >
                    <span>{label(edge.source)}</span>
                    <small>
                      {relationLabels[edge.label] || edge.label} ·{' '}
                      {edge.feedback === 'fact'
                        ? '系统事实'
                        : edge.feedback === 'accepted'
                          ? '已认可'
                          : 'AI 建议'}
                    </small>
                    <span>{label(edge.target)}</span>
                  </button>
                ))}
              </div>
            ) : null}
            {viewLoading && !viewData?.nodes.length ? (
              <p className="graph-empty" role="status">正在读取图谱…</p>
            ) : !viewError && viewData && !viewData.nodes.length ? (
              <div className="graph-empty" role="status">
                <Icon name="branch" size={32} />
                {viewKeyword ? (
                  <>
                    <h2>没有匹配该关键词的内容</h2>
                    <p>「{viewKeyword}」没有匹配结果，可以修改或清除关键词。</p>
                  </>
                ) : viewFilterCount ? (
                  <>
                    <h2>没有符合当前筛选的内容</h2>
                    <p>可调整日期或节点类型，也可以重置筛选。</p>
                  </>
                ) : viewFocus ? (
                  <>
                    <h2>无法显示此节点的局部图谱</h2>
                    <button type="button" className="text-link" onClick={() => { focus.current = ''; void load() }}>返回全图</button>
                  </>
                ) : (
                  <>
                    <h2>还没有图谱内容</h2>
                    <p>保存内容后，来源和主题会逐步连接起来。</p>
                    <Link to="/capture" className="text-link">
                      记录内容
                      <Icon name="arrow" size={14} />
                    </Link>
                  </>
                )}
              </div>
            ) : null}
            {viewMode === 'graph' ? (
              <div className="graph-floating-footer">
                <span className="graph-line-legend">
                  <span className="graph-legend-fact">系统事实</span>
                  <span className="graph-legend-accepted">已认可</span>
                  <span className="graph-legend-suggested">AI 建议</span>
                </span>
                <div className="graph-zoom">
                  <button
                    aria-label="缩小图谱"
                    onClick={() => {
                      zoom(1 / 1.25)
                    }}
                  >
                    −
                  </button>
                  <button aria-label="适应画布" onClick={fitGraph}>
                    <Icon name="fit" size={16} />
                  </button>
                  <button
                    aria-label="放大图谱"
                    onClick={() => {
                      zoom(1.25)
                    }}
                  >
                    +
                  </button>
                </div>
              </div>
            ) : null}
          </section>
          {viewWide ? (
            <aside className="graph-detail">
              <GraphInspector
                node={viewSelected}
                edge={viewSelectedEdge}
                detail={viewDetail}
                data={viewData}
                loading={viewDetailLoading}
                error={viewDetailError}
                onClose={clearSelection}
                onExpand={expand}
                onNode={pickNode}
                onEdge={pickEdge}
                onSource={openSource}
                onFeedback={edgeFeedback}
                onEdit={setEditing}
                onRetry={() => {
                  selected.current && readDetail(selected.current)
                }}
              />
            </aside>
          ) : null}
        </div>
        <footer className="graph-statusbar">
          <span>
            {viewData?.nodes.length || 0} 个节点 · {viewData?.edges.length || 0}{' '}
            条关系{viewLoading ? <span> · 正在更新</span> : null}
          </span>
          <span className="graph-size-hint">圆点大小表示当前图中的连接数</span>
          {viewMode === 'graph' ? (
            <button className="text-link" onClick={relayout}>
              重新布局
            </button>
          ) : null}
        </footer>
        {!viewWide ? (
          <dialog
            ref={drawer}
            className="graph-drawer"
            aria-labelledby="graph-detail-title"
            onCancel={(event) => {
              event.preventDefault()
              clearSelection()
            }}
            onClick={(event) => {
              ;((event) => {
                if (event.target === drawer.current) clearSelection()
              })(event)
            }}
          >
            <GraphInspector
              node={viewSelected}
              edge={viewSelectedEdge}
              detail={viewDetail}
              data={viewData}
              loading={viewDetailLoading}
              error={viewDetailError}
              onClose={clearSelection}
              onExpand={expand}
              onNode={pickNode}
              onEdge={pickEdge}
              onSource={openSource}
              onFeedback={edgeFeedback}
              onEdit={setEditing}
              onRetry={() => {
                selected.current && readDetail(selected.current)
              }}
            />
          </dialog>
        ) : null}
      </div>
      {editing && (
        <RecordEditDialog record={editing} onDismiss={() => setEditing(null)}
          onSaved={() => { setEditing(null); void load() }} />
      )}
    </>
  )
}
