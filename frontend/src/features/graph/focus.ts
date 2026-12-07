import type { GraphData, GraphEdge } from '../../api'

export const relationshipGroups = [
  ['capture', '收藏来源'],
  ['recapture', '再次收藏'],
  ['suggested', 'AI 建议'],
] as const

export type RelationshipGroup = (typeof relationshipGroups)[number][0]

function topicEvidenceKey(edge: GraphEdge) {
  return JSON.stringify([edge.target, edge.feedback, edge.evidence.map(item => item.source_id).sort()])
}

function relationshipGroup(edge: GraphEdge, focus: string, recordTopics: ReadonlySet<string>): RelationshipGroup | undefined {
  const direct = edge.source === focus || edge.target === focus
  if (edge.kind === 'capture') return direct && focus.startsWith('resource:') ? undefined : 'capture'
  if (edge.kind === 'recapture') return 'recapture'
  // 同一证据已由收藏说明时，资源层的归属可从收藏来源分组展开。
  if (edge.kind === 'topic' && edge.source.startsWith('resource:') && focus !== edge.source
      && edge.evidence.length && recordTopics.has(topicEvidenceKey(edge))) return 'capture'
  if (edge.feedback === 'suggested' && !(direct && focus.startsWith('topic:') && edge.kind === 'topic')) return 'suggested'
}

function fromFocus(focus: string, edges: GraphEdge[]) {
  const neighbors = new Map<string, string[]>()
  for (const { source, target } of edges) {
    const outgoing = neighbors.get(source)
    if (outgoing) outgoing.push(target)
    else neighbors.set(source, [target])
    const incoming = neighbors.get(target)
    if (incoming) incoming.push(source)
    else neighbors.set(target, [source])
  }
  const nodes = new Set([focus])
  for (const id of nodes) {
    for (const neighbor of neighbors.get(id) ?? []) nodes.add(neighbor)
  }
  return { nodes, edges: edges.filter(edge => nodes.has(edge.source) && nodes.has(edge.target)) }
}

export function focusGraph(data: GraphData, focus: string, expanded: ReadonlySet<RelationshipGroup>) {
  const groups = { capture: 0, recapture: 0, suggested: 0 }
  if (!focus || !data.nodes.some(node => node.id === focus)) return { data, groups }

  const recordTopics = new Set(data.edges
    .filter(edge => edge.kind === 'topic' && edge.source.startsWith('record:') && edge.evidence.length)
    .map(topicEvidenceKey))
  const visible: GraphEdge[] = []
  const grouped: Record<RelationshipGroup, GraphEdge[]> = { capture: [], recapture: [], suggested: [] }
  for (const edge of data.edges) {
    const group = relationshipGroup(edge, focus, recordTopics)
    if (group) grouped[group].push(edge)
    if (!group || expanded.has(group)) visible.push(edge)
  }
  const current = fromFocus(focus, visible)
  for (const [group] of relationshipGroups) {
    if (!grouped[group].length) continue
    // 连接路径打开后才显示后续分组，避免按钮点开却没有关系可看。
    const reachable = expanded.has(group) ? current.nodes : fromFocus(focus, [...visible, ...grouped[group]]).nodes
    groups[group] = grouped[group].filter(edge => reachable.has(edge.source) && reachable.has(edge.target)).length
  }
  return {
    data: {
      ...data,
      nodes: data.nodes.filter(node => current.nodes.has(node.id)),
      edges: current.edges,
    },
    groups,
  }
}
