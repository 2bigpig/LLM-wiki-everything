import { expect, test } from '@playwright/test'

test('混合页面逐部分显示、单独重试与已有证据复用', async ({ page, request }, info) => {
  const response = await request.post('/api/captures', { multipart: {
    text: 'https://example.com/mixed-parts-fixture-' + info.project.name,
    title: '复合读取验收 ' + info.project.name,
  } })
  const saved = await response.json()
  await page.goto('/records/' + saved.id)
  await expect(page.getByRole('heading', { name: '内容概览', exact: true })).toBeVisible({ timeout: 15000 })
  await expect(page.locator('.content-parts')).toContainText('网页正文')
  await expect(page.locator('.content-parts')).toContainText('等待浏览器处理')
  await expect(page.getByText('以下整理仅覆盖成功读取的部分。', { exact: false })).toBeVisible()
  await page.locator('.source-inputs').screenshot({ path: `../data/content-parts-before-${info.project.name}.png` })
  const before = await (await request.get('/api/records/' + saved.id)).json()
  await page.getByRole('button', { name: '重试音轨 1', exact: true }).click()
  await expect(page.locator('.content-parts').getByText('等待浏览器处理', { exact: true })).toHaveCount(0, { timeout: 15000 })
  await expect(page.locator('.content-parts').getByText('转写完成', { exact: true })).toHaveCount(1)
  const after = await (await request.get('/api/records/' + saved.id)).json()
  expect(after.content_version).toBe(2)
  expect(after.coverage.status).toBe('complete')
  expect(after.sources.some((s: { method: string }) => s.method === 'asr')).toBeTruthy()
  for (const source of before.sources) {
    const historical = await (await request.get('/api/sources/' + source.id)).json()
    expect(historical.stale).toBe(false)
  }
  if (info.project.name === 'mobile') await page.setViewportSize({ width: 320, height: 844 })
  if ((await page.locator('.source-inputs').getAttribute('open')) === null) await page.locator('.source-inputs > summary').click()
  await page.locator('.source-inputs').screenshot({ path: `../data/content-parts-after-${info.project.name}.png` })
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBeTruthy()
  await page.screenshot({ path: `../data/content-parts-${info.project.name}.png`, fullPage: true })
})

test('设置页直接检查 Ego Lite，无需共享口令', async ({ page }, info) => {
  await page.goto('/settings')
  const section = page.locator('.browser-connection')
  await expect(section.getByRole('heading', { name: '已登录网页读取' })).toBeVisible()
  const status = section.getByRole('status')
  await expect(status).toHaveText('已连接')
  const checked = section.locator('time')
  await expect(checked).toHaveAttribute('datetime', /T/)
  const previous = await checked.getAttribute('datetime')
  await page.reload()
  await expect(status).toHaveText('已连接')
  await expect(checked).toHaveAttribute('datetime', previous!)
  await section.getByText('如何连接 Ego Lite', { exact: true }).click()
  await expect(section.getByText('打开 Ego Lite 并完成首次设置', { exact: false })).toBeVisible()
  await expect(section).not.toContainText('remote-debugging')
  await section.getByRole('button', { name: '检查 Ego Lite 连接' }).click()
  await expect(status).toHaveText('已连接')
  await expect(status).toHaveCSS('background-color', 'rgb(234, 247, 237)')
  const failedAt = new Date().toISOString()
  await page.route('**/api/capture-browser/check', route =>
    route.fulfill({ json: { provider: 'ego', enabled: true, status: 'disconnected',
      checked_at: failedAt, message: '浏览器未启动' } }))
  await section.getByRole('button', { name: '检查 Ego Lite 连接' }).click()
  await expect(status).toHaveText('未连接')
  await expect(checked).toHaveAttribute('datetime', failedAt)
  await expect(status).toHaveCSS('background-color', 'rgb(252, 236, 236)')
  await expect(page.getByText('解锁配置', { exact: true })).toHaveCount(0)
  if (info.project.name === 'mobile') await page.setViewportSize({ width: 320, height: 844 })
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBeTruthy()
})
