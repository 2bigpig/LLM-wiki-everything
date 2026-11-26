import { expect, test, type Page } from '@playwright/test'

async function settings(page: Page, empty = false, fail = false) {
  let calls = 0
  const days = Array.from({ length: 365 }, (_, index) => {
    const date = new Date(Date.UTC(2026, 0, 1 + index)).toISOString().slice(0, 10)
    const used = empty ? 0 : [100, 250, 400, 600, 800][index - 321] || 0
    return { date, used_tokens: used, actual_tokens: used, estimated_tokens: 0, call_count: used ? 1 : 0 }
  })
  await page.route('**/api/**', async route => {
    const path = new URL(route.request().url()).pathname
    let json: unknown = {}
    if (path === '/api/usage/activity') {
      calls++
      if (fail) { fail = false; await route.fulfill({ status: 503, json: { detail: '读取暂时失败' } }); return }
      json = { start: '2026-01-01', end: '2026-12-31', today: '2026-11-22', timezone: 'Asia/Shanghai', days,
        prior: { used_tokens: empty ? 0 : 40, actual_tokens: empty ? 0 : 30, estimated_tokens: empty ? 0 : 10, call_count: empty ? 0 : 2 } }
    } else if (path === '/api/usage') {
      json = { used_tokens: empty ? 0 : 800, limit: 100000000, calls: [], approvals: [],
        periods: Object.fromEntries(Object.entries({ day: 800, week: 2150, month: 2150, year: 2150, all: 2190 }).map(([period, amount]) =>
          [period, { used_tokens: empty ? 0 : amount, actual_tokens: empty ? 0 : amount, estimated_tokens: 0 }])),
        stages: {
          day: { analyze: { used_tokens: 500, actual_tokens: 500, estimated_tokens: 0, call_count: 1 },
            wiki: { used_tokens: 300, actual_tokens: 300, estimated_tokens: 0, call_count: 1 } },
          week: { analyze: { used_tokens: 1_500, actual_tokens: 1_500, estimated_tokens: 0, call_count: 4 } },
          month: {},
        }, daily: { day: '2026-11-22', timezone: 'Asia/Shanghai', base_limit: 100000000,
          approved_tokens: 0, remaining_tokens: 99999200, actual_tokens: empty ? 0 : 800, estimated_tokens: 0, blocked: false } }
    } else if (path === '/api/model-settings') {
      json = { connections: [], models: [], bindings: {}, spaces: [], presets: [], credential_ready: true,
        active_space_id: null, defaults: { timeout_seconds: 180, max_output_tokens: 2400 } }
    } else if (path === '/api/model-settings/schedule') {
      json = { policy: { enabled: false, start: '22:00', end: '06:00', timezone: 'Asia/Shanghai', end_policy: 'finish_batch' },
        open_now: true, next_window_at: '2026-11-22T14:00:00Z' }
    } else if (path === '/api/overview') json = { records: 0, pages: 0, relations: 0, pending: 0 }
    else if (path === '/api/capabilities') json = { llm: false, ocr: true, asr: true, embeddings: true }
    await route.fulfill({ json })
  })
  await page.goto('/settings')
  return { chart: page.getByRole('region', { name: 'Token 活动', exact: true }), calls: () => calls }
}

test('活动按日、周、月和累计切换，阶段卡片与柱状图显示真实用量', async ({ page }, info) => {
  const { chart, calls } = await settings(page)
  await expect(chart.locator('.activity-cell')).toHaveCount(371)
  await expect(chart.locator('.activity-months span')).toHaveText(Array.from({ length: 12 }, (_, index) => `${index + 1}月`))
  await expect(chart.locator('.activity-cell.future').last()).toBeDisabled()
  await expect(chart.locator('.activity-cell.future').last()).not.toBeVisible()
  const today = chart.getByRole('button', { name: /^2026\/11\/22 · 800 Tokens/ })
  await expect(today).toHaveAttribute('data-level', '4')
  await today.hover()
  await expect(chart.locator('.activity-detail')).toContainText('800 Tokens')
  await today.focus()
  await today.press('Home')
  await expect(chart.locator('.activity-detail')).toContainText('2026/01/01 · 0 Tokens')
  await page.getByRole('button', { name: '刷新用量', exact: true }).click()
  await expect.poll(calls).toBe(2)
  await expect(chart.locator('.activity-detail')).toContainText('2026/01/01 · 0 Tokens')
  const first = chart.getByRole('button', { name: /^2026\/01\/01 · 0 Tokens/ })
  await first.focus()
  await first.press('End')
  await expect(today).toBeFocused()
  await chart.getByRole('button', { name: '每周', exact: true }).click()
  await expect(chart.getByRole('group', { name: '每周 Token 用量柱状图' }).locator('.chart-bar')).toHaveCount(12)
  await expect(chart.locator('.activity-detail')).toContainText('2026/11/16–2026/11/22 · 2,150 Tokens')
  await chart.getByRole('button', { name: '较早周' }).click()
  await expect(chart.getByRole('button', { name: '较近周' })).toBeEnabled()
  await chart.getByRole('button', { name: '每月', exact: true }).click()
  await expect(chart.locator('.chart-label')).toHaveText(Array.from({ length: 12 }, (_, index) => index + 1 + '月'))
  await expect(chart.getByRole('button', { name: '12月（未来月份）' })).toBeDisabled()
  await expect(chart.locator('.activity-detail')).toContainText('2026年11月 · 2,150 Tokens')
  const stages = page.getByRole('region', { name: /^阶段用量/ })
  await expect(stages.locator('dl > div').filter({ hasText: '分析总结' })).toContainText('500')
  await stages.getByLabel('阶段用量统计范围').selectOption('week')
  await expect(stages.locator('dl > div').filter({ hasText: '分析总结' })).toContainText('1,500')
  await page.evaluate(() => window.scrollTo(0, 0))
  await expect.poll(() => page.evaluate(() => scrollY)).toBe(0)
  await page.screenshot({ path: '../data/plans/settings-dashboard/settings-' + info.project.name + '.png', fullPage: true })
  await page.setViewportSize({ width: 320, height: 844 })
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
  await chart.getByRole('button', { name: '累计', exact: true }).click()
  await expect(chart.locator('.activity-detail')).toContainText('截至 2026/11/22 · 累计 2,190 Tokens')
  expect(calls()).toBe(2)
  await chart.getByRole('button', { name: '每日', exact: true }).click()
  await expect(chart.getByRole('button', { name: '每日', exact: true })).toHaveAttribute('aria-pressed', 'true')
  await expect(chart.locator('.activity-scroll')).toHaveJSProperty('scrollLeft', 0)
  await chart.screenshot({ path: `../data/token-activity-${info.project.name}.png` })
  await page.setViewportSize({ width: 320, height: 844 })
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
  expect(await chart.locator('.activity-scroll').evaluate(e => e.scrollWidth > e.clientWidth)).toBe(true)
  await chart.scrollIntoViewIfNeeded()
  await chart.locator('.activity-scroll').evaluate(e => { e.scrollLeft = e.scrollWidth })
  expect(await chart.locator('.activity-scroll').evaluate(e => e.scrollLeft)).toBeGreaterThan(0)
  await expect(today).toBeInViewport()
})

test('无调用保持灰色零值，不制造彩色活动', async ({ page }) => {
  const { chart } = await settings(page, true)
  await expect(chart).toContainText('暂无 Token 用量')
  await expect(chart.locator('.activity-cell:not([data-level="0"])')).toHaveCount(0)
  await chart.getByRole('button', { name: '累计', exact: true }).click()
  await expect(chart.locator('.activity-detail')).toContainText('累计 0 Tokens')
})

test('活动接口失败可单独重试，不影响今日额度与审批入口', async ({ page }) => {
  const { chart } = await settings(page, true, true)
  await expect(chart).toContainText('Token 活动暂未读取')
  await expect(page.getByRole('button', { name: '审批当天追加额度' })).toBeVisible()
  await chart.getByRole('button', { name: '重试', exact: true }).click()
  await expect(chart).toContainText('暂无 Token 用量')
})
