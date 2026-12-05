import { expect, test } from '@playwright/test'
import type { GraphData, RecordDetail, Run } from '../src/api'

test('Bencho 选择器支持键盘关闭、选择和减少动态效果', async ({
  page,
}, info) => {
  await page.emulateMedia({ reducedMotion: 'reduce' })
  await page.setViewportSize({
    width: info.project.name === 'desktop' ? 1440 : 390,
    height: info.project.name === 'desktop' ? 900 : 844,
  })
  await page.goto('/')
  const picker = page.getByRole('combobox', { name: '按处理状态筛选' })
  await expect(picker).toHaveText('全部状态')
  await picker.focus()
  await picker.press('ArrowDown')
  await expect(
    page.getByRole('listbox', { name: '按处理状态筛选' }),
  ).toBeVisible()
  await picker.press('Escape')
  await expect(picker).toBeFocused()
  await expect(picker).toHaveAttribute('aria-expanded', 'false')
  await picker.press('ArrowDown')
  await picker.press('ArrowDown')
  const filtered = page.waitForResponse(
    (response) =>
      new URL(response.url()).searchParams.get('status') === 'completed',
  )
  await picker.press('Enter')
  expect((await filtered).ok()).toBeTruthy()
  await expect(picker).toHaveText('整理完成')
  await expect(picker).toBeFocused()
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= innerWidth,
    ),
  ).toBeTruthy()
})

test('Bencho 进度跟随后端状态，停止与重试使用任务 ID', async ({ page }) => {
  const now = new Date().toISOString()
  const run: Run = {
    id: 'bencho-run',
    record_id: 'bencho-record',
    record_title: '校验进度与任务操作',
    version: 1,
    status: 'running',
    stage: 'analyze',
    attempts: 1,
    error: null,
    created_at: now,
    updated_at: now,
  }
  const actions: string[] = []
  await page.route('**/api/runs', (route) =>
    route.fulfill({ json: { items: [run] } }),
  )
  await page.route('**/api/runs/bencho-run/cancel', (route) => {
    actions.push(route.request().method() + ' cancel')
    run.status = 'cancelled'
    return route.fulfill({ json: run })
  })
  await page.route('**/api/runs/bencho-run/retry', (route) => {
    actions.push(route.request().method() + ' retry')
    expect(route.request().postDataJSON()).toEqual({ updated_at: now })
    run.status = 'queued'
    run.stage = 'queued'
    return route.fulfill({ json: run })
  })
  await page.goto('/tasks')
  const row = page.getByRole('row', { name: /校验进度与任务操作/ })
  await expect(row.locator('[aria-current="step"]')).toHaveText('分析总结')
  page.once('dialog', (dialog) => dialog.accept())
  await row.getByRole('button', { name: '停止', exact: true }).click()
  await expect(row.getByText('已停止', { exact: true })).toBeVisible()
  await row.getByRole('button', { name: '重试', exact: true }).click()
  await expect(row.getByText('等待整理', { exact: true })).toBeVisible()
  expect(actions).toEqual(['POST cancel', 'POST retry'])
})

test('模型请求结果未确认时，核对后才可以重新分析', async ({ page, request }) => {
  const response = await request.post('/api/records', {
    data: { title: '未确认的模型请求', content: '测试重新分析前的确认。' },
  })
  expect(response.status()).toBe(201)
  const { id } = await response.json()
  const path = '/api/records/' + id
  const detail = (await (await request.get(path)).json()) as RecordDetail
  const run: Run = {
    ...detail.runs[0],
    record_title: detail.title,
    status: 'failed',
    stage: 'analyze',
    error: '上次模型请求结果未确认。核对厂商用量后，可使用重新分析再次发起。',
    error_code: 'model_request_uncertain',
  }

  await page.route('**/api/runs', (route) =>
    route.fulfill({ json: { items: [run] } }),
  )
  await page.route('**' + path, (route) =>
    route.fulfill({ json: { ...detail, status: 'failed', analyses: [], runs: [run] } }),
  )
  const actions: string[] = []
  await page.route('**' + path + '/*', (route) => {
    if (route.request().method() !== 'POST') return route.fallback()
    actions.push(new URL(route.request().url()).pathname)
    return route.fulfill({ json: { ...run, status: 'queued' } })
  })

  await page.goto('/tasks')
  const row = page.getByRole('row', { name: /未确认的模型请求/ })
  await expect(row.getByRole('button', { name: '重试', exact: true })).toHaveCount(0)
  await row.getByRole('link', { name: '查看并重新分析' }).click()
  await expect(page).toHaveURL('/records/' + id)
  await expect(page.getByRole('button', { name: '继续处理', exact: true })).toHaveCount(0)
  const button = page.getByRole('button', { name: '重新分析', exact: true }).first()
  page.once('dialog', (dialog) => {
    expect(dialog.message()).toContain('可能产生费用')
    return dialog.dismiss()
  })
  await button.click()
  expect(actions).toEqual([])
  page.once('dialog', (dialog) => dialog.accept())
  await button.click()
  await expect.poll(() => actions).toEqual([path + '/reanalyze'])
})

test('图谱认可关系后可打开原文，浏览器前进和后退保留旧链接', async ({
  page,
  request,
}, info) => {
  const titles = ['迁移验收 · 召回', '迁移验收 · 重排序'].map(
    (title) => title + ' ' + info.project.name,
  )
  const ids: string[] = []
  for (const title of titles) {
    const response = await request.post('/api/records', {
      data: { title, content: 'Rerank 用于候选重排序，' + title },
    })
    expect(response.status()).toBe(201)
    const id = (await response.json()).id as string
    ids.push(id)
    await expect
      .poll(
        async () =>
          (
            (await (
              await request.get('/api/records/' + id)
            ).json()) as RecordDetail
          ).status,
      )
      .toBe('completed')
  }
  const url = '/graph?focus=record:' + ids[1] + '&hops=2'
  const graph = (await (await request.get('/api' + url)).json()) as GraphData
  const edge = graph.edges.find(
    (item) =>
      item.kind === 'relation' &&
      [item.source, item.target].includes('record:' + ids[1]),
  )
  expect(edge?.reference_id).toBeTruthy()
  const labels = [edge!.source, edge!.target].map(
    (id) => graph.nodes.find((node) => node.id === id)!.label,
  )
  await page.goto(url)
  await page.getByRole('button', { name: '关系列表', exact: true }).click()
  await page
    .locator('.graph-edge-button')
    .filter({ hasText: labels[0] })
    .filter({ hasText: labels[1] })
    .filter({ hasText: '同一主题' })
    .click()
  const detail = page.getByRole('region', { name: '内容详情' })
  const acknowledgement = page.waitForResponse(
    (response) =>
      response.url().endsWith('/relations/' + edge!.reference_id) &&
      response.request().method() === 'PATCH',
  )
  await detail.getByRole('button', { name: '认可关系', exact: true }).click()
  expect((await acknowledgement).ok()).toBeTruthy()
  await expect(detail.locator('.graph-relation-state')).toHaveText('已认可')
  await detail
    .getByRole('button', { name: '核对来源', exact: true })
    .first()
    .click()
  const sourceUrl = /\/records\/[^#]+#source-/
  await expect(page).toHaveURL(sourceUrl)
  await expect(page.locator('.source-card.highlighted')).toBeVisible()
  await page.goBack()
  await expect(
    page.getByRole('heading', { name: '知识图谱', exact: true }),
  ).toBeVisible()
  await page.goForward()
  await expect(page).toHaveURL(sourceUrl)
})
