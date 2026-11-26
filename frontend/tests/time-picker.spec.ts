import { expect, test, type Page } from '@playwright/test'

async function mockSettings(page: Page) {
  let policy = { enabled: true, start: '22:00', end: '06:00', timezone: 'Asia/Shanghai', end_policy: 'finish_batch' }
  const writes: typeof policy[] = []
  // 只测时间交互，所有 API 均为显式替身；不读取密钥、不改用户调度或测试数据库。
  await page.route('**/api/**', async route => {
    const path = new URL(route.request().url()).pathname
    let json: unknown = {}
    if (path === '/api/model-settings/schedule') {
      if (route.request().method() === 'PUT') { policy = route.request().postDataJSON(); writes.push({ ...policy }) }
      json = { policy, open_now: false, next_window_at: '2026-11-22T14:00:00Z' }
    } else if (path === '/api/model-settings') {
      json = { connections: [], models: [], bindings: {}, spaces: [], presets: [], credential_ready: true,
        active_space_id: null, defaults: { timeout_seconds: 180, max_output_tokens: 2400 } }
    } else if (path === '/api/usage') json = { used_tokens: 120, limit: 1000000, has_estimates: false, calls: [],
      daily: { day: '2026-11-22', timezone: 'Asia/Shanghai', base_limit: 1000000, approved_tokens: 0,
        actual_tokens: 120, estimated_tokens: 0, remaining_tokens: 999880, blocked: false }, periods: {}, approvals: [] }
    else if (path === '/api/overview') json = { records: 0, pages: 0, relations: 0, pending: 0 }
    else if (path === '/api/capabilities') json = { llm: false, ocr: true, asr: true, embeddings: true }
    await route.fulfill({ json })
  })
  await page.goto('/settings')
  const card = page.getByRole('region', { name: 'LLM 执行时间', exact: true })
  await expect(card.getByLabel('开始时间', { exact: true })).toHaveValue('22:00')
  return { card, writes }
}

test('时间滚轮支持鼠标滚动、点击、键盘与手输，保存刷新和窄屏正常', async ({ page }, info) => {
  const { card, writes } = await mockSettings(page)
  await card.getByRole('button', { name: '开始时间滚轮选择' }).click()
  const hours = card.getByRole('listbox', { name: '开始时间小时' })
  const minutes = card.getByRole('listbox', { name: '开始时间分钟' })
  await expect(hours.getByRole('option', { name: '22', exact: true })).toHaveAttribute('aria-selected', 'true')
  await hours.getByRole('option', { name: '23', exact: true }).click()
  await expect(card.getByLabel('开始时间', { exact: true })).toHaveValue('23:00')
  await hours.press('Home')
  await expect(card.getByLabel('开始时间', { exact: true })).toHaveValue('00:00')
  await minutes.hover()
  await page.mouse.wheel(0, 72)
  await expect.poll(async () => (await card.getByLabel('开始时间', { exact: true }).inputValue()).slice(3)).not.toBe('00')
  await minutes.press('End')
  await expect(card.getByLabel('开始时间', { exact: true })).toHaveValue('00:59')
  await minutes.press('ArrowDown')
  await expect(card.getByLabel('开始时间', { exact: true })).toHaveValue('00:59')
  await minutes.press('Escape')
  await expect(hours).not.toBeVisible()
  await card.getByLabel('开始时间', { exact: true }).fill('22：30')
  await card.getByLabel('结束时间', { exact: true }).fill('06:00')
  await expect(card.getByLabel('开始时间', { exact: true })).toHaveValue('22:30')
  await card.getByRole('button', { name: '保存执行时间', exact: true }).click()
  await expect.poll(() => writes.length).toBe(1)
  expect(writes[0]).toMatchObject({ start: '22:30', timezone: 'Asia/Shanghai' })
  expect(writes[0]).not.toHaveProperty('windows')
  await expect(card.getByRole('button', { name: '添加时段' })).toHaveCount(0)
  await expect(card.getByText(/当前后端支持单个时段/)).toBeVisible()
  await page.reload()
  await expect(card.getByLabel('开始时间', { exact: true })).toHaveValue('22:30')
  await expect(page.getByRole('region', { name: '今日额度' })).toContainText('120 / 1,000,000 Tokens')
  await card.getByRole('button', { name: '开始时间滚轮选择' }).click()
  await page.screenshot({ path: `../data/time-picker-${info.project.name}.png`, fullPage: true })
  await page.setViewportSize({ width: 320, height: 844 })
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
})

test('非法时间及相同起止不发送请求，修正后可保存，关闭时丢弃非法草稿', async ({ page }) => {
  const { card, writes } = await mockSettings(page)
  const start = card.getByLabel('开始时间', { exact: true })
  const end = card.getByLabel('结束时间', { exact: true })
  for (const bad of ['25：01', '24:00', '23:60', '-1:00', 'abc', '']) {
    await start.fill(bad)
    await end.focus()
    await expect(start).toHaveAttribute('aria-invalid', 'true')
    await expect(card.getByRole('alert')).toContainText('请输入有效时间')
    await card.getByRole('button', { name: '保存执行时间', exact: true }).click()
    expect(writes).toHaveLength(0)
  }
  await start.fill('06:00')
  await card.getByRole('button', { name: '保存执行时间', exact: true }).click()
  await expect(card.getByRole('alert')).toContainText('开始和结束时间不能相同')
  expect(writes).toHaveLength(0)
  await start.fill('00:00')
  await end.fill('23:59')
  await card.getByRole('button', { name: '保存执行时间', exact: true }).click()
  await expect.poll(() => writes.length).toBe(1)
  await end.fill('25:01')
  await card.getByLabel('按每日优惠时段运行', { exact: true }).uncheck()
  await card.getByRole('button', { name: '保存执行时间', exact: true }).click()
  await expect.poll(() => writes.length).toBe(2)
  expect(writes[1]).toMatchObject({ enabled: false, start: '00:00', end: '23:59' })
})
