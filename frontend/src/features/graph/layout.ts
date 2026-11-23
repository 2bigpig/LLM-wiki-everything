import type { Core } from 'cytoscape'

type Point = { x: number; y: number }
type Viewport = { zoom: number; pan: Point; width: number; height: number }
export interface GraphLayout { positions: Record<string, Point>; views: Record<string, Viewport> }
const key = 'everything.graph.layout.v1'
const coordinate = (value: unknown): value is number => typeof value === 'number' && Number.isFinite(value) && Math.abs(value) < 1e7
const point = (value: unknown): value is Point => !!value && typeof value === 'object'
  && coordinate((value as Point).x) && coordinate((value as Point).y)

/** 仅保存节点ID、坐标与视角；不写入资料正文、封面地址或密钥。损坏缓存直接忽略。 */
export function readLayout(): GraphLayout {
  const result: GraphLayout = { positions: {}, views: {} }
  try {
    const raw = localStorage.getItem(key)
    if (!raw || raw.length > 1_000_000) return result
    const value = JSON.parse(raw)
    for (const [id, position] of Object.entries(value?.positions || {}).slice(-1000)) {
      if (/^(record|resource|topic|wiki):[a-z0-9-]+$/i.test(id) && point(position)) result.positions[id] = position
    }
    for (const [id, view] of Object.entries(value?.views || {}).slice(-20)) {
      const item = view as Viewport
      if (id.startsWith('[') && point(item?.pan) && coordinate(item?.zoom) && item.zoom >= 0.15 && item.zoom <= 3
          && coordinate(item.width) && coordinate(item.height)) result.views[id] = item
    }
  } catch { /* 浏览器禁用存储或缓存无效时，当前页面仍可正常操作。 */ }
  return result
}

/** 有界保留最近浏览的布局，查询过滤不会清空其他视图中节点的历史坐标。 */
export function saveLayout(layout: GraphLayout, graph: Core, viewKey: string) {
  graph.nodes().forEach(node => {
    delete layout.positions[node.id()]
    layout.positions[node.id()] = { ...node.position() }
  })
  layout.positions = Object.fromEntries(Object.entries(layout.positions).slice(-1000))
  delete layout.views[viewKey]
  layout.views[viewKey] = { zoom: graph.zoom(), pan: { ...graph.pan() }, width: graph.width(), height: graph.height() }
  layout.views = Object.fromEntries(Object.entries(layout.views).slice(-20))
  try { localStorage.setItem(key, JSON.stringify(layout)) }
  catch { /* 隐私模式或空间不足不阻断图谱；本次组件内仍保留布局。 */ }
}
