import assert from 'node:assert/strict'
import test from 'node:test'
import { focusGraph } from '../src/features/graph/focus.ts'

test('主题焦点折叠同证据的资源线，展开后仍保留收藏和资源两种归属', () => {
  const nodes = ['record:r', 'resource:s', 'topic:t', 'wiki:w']
    .map(id => ({ id, kind: id.split(':', 1)[0], label: id, href: '' }))
  const evidence = [{ source_id: 'source', record_id: 'r', version: 1 }]
  const edge = (id, source, target, kind, feedback, sources = evidence) => ({
    id, source, target, kind, feedback, evidence: sources, label: kind, explanation: '', reference_id: null,
  })
  const data = { nodes, limits: { nodes: 10, edges: 10, hops: 2, max_hops: 3 }, truncated: false, edges: [
    edge('record-topic', 'record:r', 'topic:t', 'topic', 'suggested'),
    edge('resource-topic', 'resource:s', 'topic:t', 'topic', 'suggested'),
    edge('capture', 'record:r', 'resource:s', 'capture', 'fact', []),
    edge('wiki', 'record:r', 'wiki:w', 'citation', 'fact'),
  ] }

  const focused = focusGraph(data, 'topic:t', new Set())
  assert.deepEqual(focused.data.edges.map(edge => edge.id), ['record-topic', 'wiki'])
  assert.equal(focused.groups.capture, 2)
  assert.ok(!focused.data.nodes.some(node => node.id === 'resource:s'))

  const expanded = focusGraph(data, 'topic:t', new Set(['capture']))
  assert.deepEqual(expanded.data.nodes, nodes)
  assert.deepEqual(expanded.data.edges, data.edges)
})

test('分组只计入本次展开可达的关系', () => {
  const nodes = ['record:r', 'resource:s', 'topic:t'].map(id => ({ id }))
  const data = { nodes, edges: [
    { id: 'capture', source: 'record:r', target: 'resource:s', kind: 'capture', feedback: 'fact', evidence: [] },
    { id: 'suggestion', source: 'resource:s', target: 'topic:t', kind: 'topic', feedback: 'suggested', evidence: [] },
  ] }
  const initial = focusGraph(data, 'record:r', new Set())
  assert.deepEqual(initial.groups, { capture: 1, recapture: 0, suggested: 0 })
  assert.deepEqual(initial.data.edges, [])

  const withResource = focusGraph(data, 'record:r', new Set(['capture']))
  assert.equal(withResource.groups.suggested, 1)
  assert.deepEqual(withResource.data.edges.map(edge => edge.id), ['capture'])

  const expanded = focusGraph(data, 'record:r', new Set(['capture', 'suggested']))
  assert.deepEqual(expanded.data.edges, data.edges)
})
