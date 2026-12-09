import { expect, test, type Page } from '@playwright/test'
import type { Core } from 'cytoscape'
import type { GraphData } from '../src/api'

test('搜索收藏后聚焦并展开建议，从关系引文回到原文', async ({ page }, info) => {
  const title = '证据验收：候选重排序 ' + info.project.name
  let focusId = ''
  for (const name of ['证据验收：旧资料', title]) {
    const response = await page.request.post('/api/records', {
      data: { title: name, content: 'Rerank 在召回后按相关性重新排序候选文档。' },
    })
    expect(response.status()).toBe(201)
    const { id } = await response.json()
    focusId = id
    await expect.poll(async () => (await (await page.request.get('/api/records/' + id)).json()).status).toBe('completed')
  }

  await page.goto('/graph')
  await page.getByRole('button', { name: '关系列表', exact: true }).click()
  await page.getByLabel('搜索图谱').fill(title)
  const searchResponse = page.waitForResponse(response => new URL(response.url()).searchParams.get('q') === title && response.ok())
  await page.getByRole('button', { name: '查找', exact: true }).click()
  await searchResponse
  await page.locator(`[data-node-id="record:${focusId}"]`).click()
  const inspector = page.getByRole('region', { name: '内容详情' })
  const graphResponse = page.waitForResponse(response => new URL(response.url()).searchParams.has('focus') && response.ok())
  await inspector.getByRole('button', { name: '以此为中心展开' }).click()
  const result: GraphData = await (await graphResponse).json()
  const relation = result.edges.find(edge => edge.kind === 'relation' && edge.feedback === 'suggested' && edge.evidence[0]?.quote)
  expect(relation).toBeDefined()
  if (!relation) throw new Error('验收收藏未生成可核对的关联')
  if (info.project.name === 'mobile') await page.keyboard.press('Escape')

  const group = page.getByRole('group', { name: '展开其他关系' }).getByRole('button', { name: /AI 建议/ })
  const relationRow = page.locator(`[data-edge-id="${relation.id}"]`)
  await expect(relationRow).toHaveCount(0)
  await group.click()
  await expect(group).toHaveAttribute('aria-pressed', 'true')
  await relationRow.click()
  await inspector.getByRole('tab', { name: '关联依据', exact: true }).click()
  await expect(inspector).toContainText(relation.evidence[0].quote || '')
  await expect(inspector).toContainText(`来源版本 v${relation.evidence[0].version}`)
  await page.screenshot({ path: `../data/graph-overhaul/evidence-${info.project.name}.png`,
    style: '.tst{visibility:hidden}' })
  await inspector.getByRole('button', { name: '核对来源', exact: true }).first().click()
  await expect(page).toHaveURL(new RegExp(`/records/[^#]+#source-${relation.evidence[0].source_id}$`))
  await expect(page.locator(`[id="source-${relation.evidence[0].source_id}"]`)).toBeVisible()
})

// 只在测试中读取Cytoscape绑定的实例，生产代码不暴露调试入口。
type GraphElement = HTMLElement & { _cyreg: { cy: Core } }

async function snapshot(page: Page) {
  await expect(page.locator('.graph-canvas canvas').first()).toBeVisible()
  return page.locator('.graph-canvas').evaluate(el => {
    const cy = (el as GraphElement)._cyreg.cy
    return { nodes: cy.nodes().map(node => ({ id: node.id(), ...node.position() })).sort((a, b) => a.id.localeCompare(b.id)),
      zoom: cy.zoom(), pan: cy.pan() }
  })
}

async function seed(page: Page, suffix: string) {
  const url = 'https://youtu.be/graph-c-' + suffix
  const saved = []
  for (const notes of ['先了解音频转写流程', '关注如何落地到个人项目']) {
    const response = await page.request.post('/api/captures', { multipart: { text: url, title: '视频内容整理 · ' + suffix, notes } })
    expect(response.status()).toBe(201); saved.push(await response.json())
  }
  const id = saved[1].id
  await expect.poll(async () => (await (await page.request.get('/api/records/' + id)).json()).preview?.thumbnail_url, { timeout: 20000 }).toBeTruthy()
  const detail = await (await page.request.get('/api/records/' + id)).json()
  return { id, url, resource: detail.inputs.find((item: { kind: string }) => item.kind === 'url').resource_id }
}

test('C版真实资源封面、收藏历史与手机抽屉', async ({ page }, info) => {
  const errors: string[] = []; page.on('pageerror', error => errors.push(error.message))
  const record = await seed(page, info.project.name)
  if (info.project.name === 'desktop') await page.setViewportSize({ width: 1440, height: 900 })
  await page.goto('/graph')
  await page.getByRole('button', { name: '关系列表', exact: true }).click()
  const resource = page.locator(`[data-node-id="resource:${record.resource}"]`)
  await expect(resource).not.toContainText(record.url)
  await resource.click()
  const inspector = page.getByRole('region', { name: '内容详情' })
  await expect(inspector.locator('.graph-media img')).toBeVisible()
  expect(await inspector.locator('img').evaluate((img: HTMLImageElement) => img.complete && img.naturalWidth > 0)).toBeTruthy()
  await expect(inspector.locator('.capture-timeline li')).toHaveCount(2)
  await expect(inspector).toContainText('同一资源有 2 次收藏记录')
  await expect(inspector.getByRole('link', { name: '打开原视频', exact: true })).toHaveAttribute('href', record.url)
  await expect(inspector.locator('video, iframe')).toHaveCount(0)
  await inspector.getByRole('tab', { name: '关联依据', exact: true }).click()
  await expect(inspector.locator('.graph-evidence-row').first()).toBeVisible()
  await inspector.getByRole('tab', { name: '收藏历史' }).click()
  if (info.project.name === 'mobile') {
    await expect(page.locator('.graph-drawer')).toBeVisible()
    await page.keyboard.press('Escape')
    await expect(page.locator('.graph-drawer')).not.toBeVisible()
    await expect(resource).toBeFocused()
    await page.getByRole('button', { name: '图形', exact: true }).click()
    await page.locator('.graph-canvas').evaluate((el, id) => (el as GraphElement)._cyreg.cy.getElementById('resource:' + id).emit('tap'), record.resource)
  } else {
    await page.getByRole('button', { name: '图形', exact: true }).click()
  }
  await expect(inspector.locator('.graph-media img')).toBeVisible()
  await page.screenshot({ path: `../data/graph-ui/after-${info.project.name}.png`, fullPage: true, style: '.tst { visibility: hidden }' })
  expect(errors).toEqual([])
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBeTruthy()
})

test('图谱增量刷新保留位置视角、邻居高亮与缩放标签', async ({ page }, info) => {
  const record = await seed(page, 'positions-' + info.project.name)
  await page.goto('/graph?focus=resource:' + record.resource)
  await page.getByRole('button', { name: '图形', exact: true }).click()
  await expect(page.locator('.graph-canvas canvas').first()).toBeVisible()
  await expect.poll(() => page.locator('.graph-canvas').evaluate(el => (el as GraphElement)._cyreg.cy.nodes().length)).toBeGreaterThan(0)
  const geometry = await page.locator('.graph-canvas').evaluate(el => (el as GraphElement)._cyreg.cy.nodes().map(node => node.position()))
  const distances = geometry.flatMap((a, i) => geometry.slice(i + 1).map(b => Math.hypot(a.x - b.x, a.y - b.y)))
  expect(Math.min(...distances), JSON.stringify(geometry)).toBeGreaterThan(40)
  const before = await page.locator('.graph-canvas').evaluate(el => {
    const cy = (el as GraphElement)._cyreg.cy
    cy.zoom(1.1); cy.pan({ x: 33, y: 44 })
    return { positions: cy.nodes().map(n => ({ id: n.id(), ...n.position() })), zoom: cy.zoom(), pan: cy.pan() }
  })
  const response = page.waitForResponse(r => r.url().includes('/api/graph?'))
  await page.getByRole('button', { name: '刷新图谱', exact: true }).click(); await response
  await expect(page.getByRole('button', { name: '刷新图谱', exact: true })).toBeEnabled()
  const after = await page.locator('.graph-canvas').evaluate(el => {
    const cy = (el as GraphElement)._cyreg.cy
    return { positions: cy.nodes().map(n => ({ id: n.id(), ...n.position() })), zoom: cy.zoom(), pan: cy.pan() }
  })
  expect(after).toEqual(before)
  // 返回一个新增邻居，确认增量更新既补入节点也保持旧节点坐标。
  await page.route('**/api/graph?*', async route => {
    const response = await route.fetch(), result = await response.json()
    result.nodes.push({ id: 'topic:incremental', kind: 'topic', label: '新增邻居', href: '' })
    result.edges.push({ id: 'incremental-edge', source: 'resource:' + record.resource, target: 'topic:incremental', kind: 'topic', label: '主题归属', feedback: 'fact', evidence: [], reference_id: null, explanation: '验收增量邻居' })
    await route.fulfill({ response, json: result })
  })
  const expanded = page.waitForResponse(r => r.url().includes('/api/graph?'))
  await page.getByRole('button', { name: '刷新图谱', exact: true }).click(); await expanded
  await expect.poll(() => page.locator('.graph-canvas').evaluate(el => (el as GraphElement)._cyreg.cy.getElementById('topic:incremental').length)).toBe(1)
  const retained = await page.locator('.graph-canvas').evaluate(el => (el as GraphElement)._cyreg.cy.nodes().filter(n => n.id() !== 'topic:incremental').map(n => ({ id: n.id(), ...n.position() })))
  expect(retained).toEqual(before.positions)
  const styles = await page.locator('.graph-canvas').evaluate((el, id) => {
    const cy = (el as GraphElement)._cyreg.cy, node = cy.getElementById('resource:' + id)
    node.emit('mouseover')
    const focused = node.hasClass('graph-focused'), neighbors = cy.$('.graph-neighbor').length
    node.emit('mouseout')
    const cleared = cy.$('.graph-focused').length === 0
    cy.zoom(0.2)
    const ordinary = cy.nodes().filter(item => item.id() !== node.id()).first()
    return { focused, neighbors, cleared, shape: node.style('shape'),
      anchorThreshold: node.style('min-zoomed-font-size'), ordinaryThreshold: ordinary.style('min-zoomed-font-size') }
  }, record.resource)
  expect(styles).toMatchObject({ focused: true, cleared: true, shape: 'ellipse' })
  expect(styles.neighbors).toBeGreaterThan(1)
  expect(Number.parseFloat(styles.anchorThreshold)).toBe(0)
  expect(Number.parseFloat(styles.ordinaryThreshold)).toBeGreaterThan(0)
})

test('详情旧响应隔离、失败重试与320px布局', async ({ page }, info) => {
  const record = await seed(page, 'failure-' + info.project.name)
  await page.goto('/graph?focus=resource:' + record.resource)
  await page.getByRole('button', { name: '关系列表', exact: true }).click()
  let fail = true
  await page.route('**/api/graph/nodes/resource/*', async route => {
    if (fail) await route.fulfill({ status: 503, json: { detail: '内容详情暂时不可用' } })
    else await route.continue()
  })
  const resource = page.locator(`[data-node-id="resource:${record.resource}"]`)
  await resource.click()
  await expect(page.getByRole('alert')).toContainText('内容详情暂时不可用')
  fail = false
  await page.getByRole('button', { name: '重新读取', exact: true }).click()
  await expect(page.locator('.graph-media img')).toBeVisible()
  await page.getByRole('button', { name: '关闭详情', exact: true }).click()
  await page.unroute('**/api/graph/nodes/resource/*')
  // 模拟旧资源响应晚到：用户切换到收藏节点后，旧结果不能覆盖新详情。
  let started!: () => void, release!: () => void
  const pending = new Promise<void>(resolve => { started = resolve })
  const released = new Promise<void>(resolve => { release = resolve })
  await page.route('**/api/graph/nodes/resource/*', async route => {
    const response = await route.fetch(); started(); await released
    await route.fulfill({ response }).catch(() => {})
  })
  await resource.click(); await pending
  if (await page.locator('.graph-drawer').isVisible()) await page.keyboard.press('Escape')
  await page.locator('.graph-node-button').filter({ hasText: '视频内容整理' }).first().click()
  await expect(page.locator('.graph-inspector')).toContainText('收藏摘要')
  release()
  await expect(page.locator('.graph-inspector-heading')).toContainText('收藏事件')
  await page.getByRole('button', { name: '关闭详情', exact: true }).click()
  await page.unroute('**/api/graph/nodes/resource/*')
  await page.setViewportSize({ width: 320, height: 844 })
  await resource.click()
  await expect(page.locator('.graph-drawer')).toBeVisible()
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBeTruthy()
  await page.screenshot({ path: `../data/graph-ui/after-320-${info.project.name}.png`, fullPage: true })
  await page.keyboard.press('Escape')
  await page.getByRole('button', { name: '筛选', exact: true }).click()
  await expect(page.getByLabel('开始日期', { exact: true })).toBeVisible()
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBeTruthy()
})

test('F5与页面返回恢复节点位置、拖动结果及视角', async ({ page }, info) => {
  await seed(page, 'persistent-' + info.project.name)
  await page.goto('/graph')
  await page.getByRole('button', { name: '图形', exact: true }).click()
  await expect(page.locator('.graph-canvas canvas').first()).toBeVisible()
  await expect.poll(() => page.locator('.graph-canvas').evaluate(el => (el as GraphElement)._cyreg.cy.nodes().length)).toBeGreaterThan(0)
  await page.locator('.graph-canvas').evaluate(el => {
    const cy = (el as GraphElement)._cyreg.cy, node = cy.nodes().first()
    node.position({ x: node.position('x') + 70, y: node.position('y') + 55 }); node.emit('dragfree')
    cy.zoom(1.07); cy.pan({ x: 67, y: 43 })
    window.addEventListener('pagehide', () => {
      const { views } = JSON.parse(localStorage.getItem('everything.graph.layout.v1') || '{}')
      sessionStorage.setItem('graph-reload-diagnostic', JSON.stringify({
        views, width: cy.width(), height: cy.height(), zoom: cy.zoom(), pan: cy.pan(),
      }))
    }, { once: true })
  })
  const before = await snapshot(page)
  await page.reload()
  await page.getByRole('button', { name: '图形', exact: true }).click()
  const stored = await page.evaluate(() => sessionStorage.getItem('graph-reload-diagnostic'))
  await expect.poll(() => snapshot(page), { message: `刷新前画布与已保存视角: ${stored}` }).toEqual(before)
  // 通过真实导航覆盖图谱组件的卸载和重新挂载。
  for (const name of ['内容', '知识图谱']) {
    const menu = page.getByRole('button', { name: '打开导航', exact: true })
    if (await menu.isVisible()) await menu.click()
    await page.getByRole('link', { name, exact: true }).click()
  }
  await page.getByRole('button', { name: '图形', exact: true }).click()
  await expect.poll(() => snapshot(page)).toEqual(before)
  const cache = await page.evaluate(() => JSON.parse(localStorage.getItem('everything.graph.layout.v1') || '{}'))
  expect(Object.keys(cache).sort()).toEqual(['positions', 'views'])
})

test('资料新增归档自动同步，无变化时不重复读取图谱', async ({ page }, info) => {
  await seed(page, 'automatic-' + info.project.name)
  await page.clock.install()
  const requests: string[] = []
  page.on('request', request => { if (new URL(request.url()).pathname === '/api/graph') requests.push(request.url()) })
  await page.goto('/graph')
  await page.getByRole('button', { name: '图形', exact: true }).click()
  await expect(page.locator('.graph-canvas canvas').first()).toBeVisible()
  await expect.poll(() => page.locator('.graph-canvas').evaluate(el => (el as GraphElement)._cyreg.cy.nodes().length)).toBeGreaterThan(0)
  async function checkStatus() {
    const response = page.waitForResponse(r => new URL(r.url()).pathname === '/api/overview')
    await page.clock.runFor(6500); await response
    await expect(page.locator('.graph-main')).toHaveAttribute('aria-busy', 'false')
  }
  await checkStatus()
  const count = requests.length, before = await snapshot(page)
  await checkStatus()
  expect(requests).toHaveLength(count)
  const response = await page.request.post('/api/captures', { multipart: { text: 'Rerank 自动同步 ' + info.project.name } })
  const added = await response.json()
  await expect.poll(async () => (await (await page.request.get('/api/records/' + added.id)).json()).status, { timeout: 15000 }).toBe('completed')
  const refresh = page.waitForResponse(r => new URL(r.url()).pathname === '/api/graph' && r.ok())
  await checkStatus()
  const received = await (await refresh).json() as GraphData
  await expect.poll(() => page.locator('.graph-canvas').evaluate((el, id) => (el as GraphElement)._cyreg.cy.getElementById('record:' + id).length, added.id)).toBe(1)
  const expanded = await snapshot(page)
  const returnedIds = new Set(received.nodes.map(node => node.id))
  expect(expanded.nodes.map(node => node.id).sort()).toEqual([...returnedIds].sort())
  // 最近收藏的起点数量有上限。挤出查询范围的节点会移除，仍在图中的节点保留坐标。
  const retained = before.nodes.filter(node => returnedIds.has(node.id))
  expect(retained.length).toBeGreaterThan(0)
  for (const node of retained) expect(expanded.nodes.find(item => item.id === node.id)).toEqual(node)
  expect(expanded.pan).toEqual(before.pan); expect(expanded.zoom).toBe(before.zoom)
  await page.request.post('/api/records/' + added.id + '/archive')
  await checkStatus()
  await expect.poll(() => page.locator('.graph-canvas').evaluate((el, id) => (el as GraphElement)._cyreg.cy.getElementById('record:' + id).length, added.id)).toBe(0)
  expect((await snapshot(page)).pan).toEqual(before.pan)
})

test('从图谱编辑收藏，清理分享文字后保留链接并更新当前节点', async ({ page, request }, info) => {
  const oldTitle = '带脏前缀的收藏-' + info.project.name
  const url = 'https://v.douyin.com/edit-' + info.project.name + '/'

  const raw = '2.00 teo:/ :3pm 05/20 i@C.Ul 从零开始搭建量化策略 # 股票 复制此链接，打开Dou音搜索，直接观看。 ' + url
  const created = await request.post('/api/captures', { multipart: { text: raw, title: oldTitle } })
  expect(created.ok()).toBeTruthy()
  const record = await created.json()
  await page.goto('/graph?focus=record:' + record.id)
  await page.getByRole('button', { name: '关系列表', exact: true }).click()
  await page.locator('.graph-node-button').filter({ hasText: oldTitle }).click()
  await page.getByRole('button', { name: '编辑收藏', exact: true }).click()
  const dialog = page.getByRole('dialog', { name: '编辑原始记录' })
  await dialog.getByRole('button', { name: '清理分享文字' }).click()
  await expect(dialog.getByLabel('标题', { exact: true })).toHaveValue('从零开始搭建量化策略')
  await expect(dialog.getByLabel('原文', { exact: true })).toHaveValue(url)
  await dialog.getByRole('button', { name: '保存', exact: true }).click()
  await expect(dialog).not.toBeVisible()
  await expect(page.locator('.graph-node-button').filter({ hasText: '从零开始搭建量化策略' })).toBeVisible()
  const updated = await (await request.get('/api/records/' + record.id)).json()
  expect(updated.version).toBe(2)
  expect(updated.content_version).toBe(1)
  expect(updated.knowledge_update_required).toBe(false)
  expect(updated.url).toBe(url)
})


test('收藏正文保存后等待手动更新，标题和私人备注独立保存', async ({ page, request }, info) => {
  const title = '增量编辑-' + info.project.name
  const created = await request.post('/api/records', {
    data: { title, content: 'Rerank 为候选结果重新排序。' },
  })
  const record = await created.json()
  const path = '/api/records/' + record.id
  const detail = async () => (await request.get(path)).json()
  await expect.poll(async () => (await detail()).status).toBe('completed')
  await page.goto('/records/' + record.id)
  const edit = async () => {
    await page.getByRole('button', { name: '编辑记录', exact: true }).click()
    return page.getByRole('dialog', { name: '编辑原始记录' })
  }
  let dialog = await edit()
  await dialog.getByLabel('标题', { exact: true }).fill(title + '已改名')
  await dialog.getByLabel('私人备注', { exact: true }).fill('仅我查看')
  await dialog.getByRole('button', { name: '保存', exact: true }).click()
  await expect(page.getByRole('heading', { name: title + '已改名' })).toBeVisible()
  expect((await detail()).runs).toHaveLength(1)
  dialog = await edit()
  await dialog.getByLabel('原文', { exact: true }).fill('Rerank 依据相关性更新排序。')
  await dialog.getByRole('button', { name: '保存', exact: true }).click()
  await expect(page.getByText('知识待更新 · 正文')).toBeVisible()
  expect((await detail()).runs).toHaveLength(1)
  await page.getByRole('button', { name: '更新相关知识', exact: true }).click()
  await expect.poll(async () => (await detail()).status).toBe('completed')
  expect((await detail()).runs).toHaveLength(2)
})
