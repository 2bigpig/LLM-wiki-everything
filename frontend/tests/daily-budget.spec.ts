import { expect, test } from '@playwright/test'

test('日预算警报、累计统计及人工追加审批可用，重复点击只批准一次', async ({ page, request }, info) => {
  expect((await request.post('/api/test-only/budget-reset')).ok()).toBeTruthy()
  // 独立浏览器后端注入离线模型；用大于测试日额度的输出预留真实触发预算拦截。
  const connection = await (await request.post('/api/model-settings/connections', { data: {
    name: '日预算验收', provider: 'custom', protocol: 'openai', base_url: 'http://127.0.0.1:9991/v1', api_key: '',
  } })).json()
  const model = await (await request.post('/api/model-settings/models', { data: {
    connection_id: connection.id, name: '预算验收模型', model: 'budget-fixture', max_output_tokens: 200000,
  } })).json()
  await request.put('/api/model-settings/bindings', { data: { bindings: { default: model.id } } })
  const failed = await (await request.post(`/api/model-settings/models/${model.id}/test`, { data: { kind: 'json' } })).json()
  expect(failed.succeeded).toBe(false)
  expect(failed.detail).toContain('今日 Token 额度不足')
  await page.goto('/settings')
  const region = page.getByRole('region', { name: 'Token 额度与统计' })
  await expect(region.getByRole('alert')).toContainText('需要人工处理')
  await expect(page.getByRole('link', { name: '处理今日额度' })).toBeVisible()
  for (const label of ['今日', '本周', '本月', '本年', '累计']) await expect(region.locator('dt', { hasText: label })).toBeVisible()
  await page.locator('.advanced-settings > summary').click()
  await expect(page.getByRole('heading', { name: '用途分配', exact: true })).toHaveCount(0)
  await region.getByRole('button', { name: '审批当天追加额度' }).click()
  await region.getByLabel('追加 Tokens', { exact: true }).fill('200000')
  const reason = `浏览器人工审批-${info.project.name}-${Date.now()}`
  await region.getByLabel('审批原因', { exact: true }).fill(reason)
  await expect(region.getByRole('button', { name: '确认批准', exact: true })).toBeDisabled()
  await region.getByRole('checkbox').check()
  await region.getByRole('button', { name: '确认批准', exact: true }).dblclick()
  await expect(region.getByRole('alert')).toHaveCount(0)
  const saved = await (await request.get('/api/usage')).json()
  expect(saved.approvals.filter((item: { reason: string }) => item.reason === reason)).toHaveLength(1)
  await region.getByText('审批记录', { exact: true }).click()
  await expect(region).toContainText(reason)
  await page.reload()
  await expect(region).toContainText('今日已批追加')
  await expect(page.getByRole('link', { name: '处理今日额度' })).toHaveCount(0)
  const resumed = await (await request.post(`/api/model-settings/models/${model.id}/test`, { data: { kind: 'json' } })).json()
  expect(resumed.succeeded).toBe(true)
  await page.setViewportSize({ width: 320, height: 844 })
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
  await page.screenshot({ path: `../data/daily-budget-${info.project.name}.png`, fullPage: true })
})
