import assert from 'node:assert/strict'
import { test } from 'node:test'
import { readLayout, saveLayout } from '../src/features/graph/layout.ts'

test('布局缓存忽略损坏数据，只保留有效坐标及视角', () => {
  let stored = 'broken json'
  Object.defineProperty(globalThis, 'localStorage', { configurable: true, value: {
    getItem: () => stored, setItem: (_key, value) => { stored = value },
  } })
  assert.deepEqual(readLayout(), { positions: {}, views: {} })
  stored = JSON.stringify({ positions: { 'record:valid': { x: 20, y: 30 }, 'wiki:invalid': { x: 'bad', y: 10 } },
    views: { '[valid]': { zoom: 1, pan: { x: 0, y: 0 }, width: 400, height: 600 }, '[invalid]': { zoom: 50 } } })
  const layout = readLayout()
  assert.deepEqual(Object.keys(layout.positions), ['record:valid'])
  assert.deepEqual(Object.keys(layout.views), ['[valid]'])
  delete globalThis.localStorage
})

test('缓存有界且存储被禁用时不阻断当前布局', () => {
  const layout = { positions: Object.fromEntries(Array.from({ length: 1005 }, (_, i) => ['record:' + i, { x: i, y: i }])),
    views: Object.fromEntries(Array.from({ length: 25 }, (_, i) => ['[' + i + ']', { zoom: 1, pan: { x: 0, y: 0 }, width: 400, height: 600 }])) }
  const graph = { nodes: () => [{ id: () => 'resource:keep', position: () => ({ x: 9, y: 8 }) }],
    zoom: () => 1.2, pan: () => ({ x: 3, y: 4 }), width: () => 400, height: () => 600 }
  Object.defineProperty(globalThis, 'localStorage', { configurable: true, get: () => { throw new Error('storage disabled') } })
  assert.doesNotThrow(() => saveLayout(layout, graph, '[current]'))
  assert.equal(Object.keys(layout.positions).length, 1000)
  assert.equal(Object.keys(layout.views).length, 20)
  assert.deepEqual(layout.positions['resource:keep'], { x: 9, y: 8 })
  assert.deepEqual(readLayout(), { positions: {}, views: {} })
  delete globalThis.localStorage
})
