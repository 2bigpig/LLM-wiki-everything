import { expect, test } from '@playwright/test'

test('断网首次打开页面时保留主导航，恢复后可重试', async ({ page, context }) => {
  await page.goto('/')
  await expect(page.getByRole('heading', { name: /^内容/ })).toBeVisible()
  await context.setOffline(true)
  try {
    if ((page.viewportSize()?.width ?? 0) <= 960) {
      await page.getByRole('button', { name: '打开导航' }).click()
      await page.getByRole('navigation', { name: '手机主导航' }).getByRole('link', { name: '知识 Wiki' }).click()
      await expect(page.getByRole('button', { name: '打开导航' })).toBeVisible()
    } else {
      const nav = page.getByRole('navigation', { name: '主导航', exact: true })
      await nav.getByRole('link', { name: '知识 Wiki' }).click()
      await expect(nav).toBeVisible()
    }
    await expect(page.getByRole('heading', { name: '页面暂时无法打开' })).toBeVisible()
  } finally {
    await context.setOffline(false)
  }
  await page.getByRole('button', { name: '重试加载' }).click()
  await expect(page.getByRole('heading', { name: '知识 Wiki', exact: true })).toBeVisible()
})

test('从详情和刷新恢复收藏筛选，支持等待执行时段', async ({ page }) => {
  await page.goto('/')
  await page.getByRole('button', { name: '随手记', exact: true }).click()
  const list = page.getByLabel('收藏列表')
  await expect(list.locator('.record-card').first()).toBeVisible()
  await list.locator('.record-card').first().click()
  await page.getByRole('link', { name: '返回收藏' }).click()
  await expect(page).toHaveURL(/kind=text/)
  await expect(page.getByRole('button', { name: '随手记', exact: true })).toHaveAttribute('aria-pressed', 'true')
  await page.reload()
  await expect(page.getByRole('button', { name: '随手记', exact: true })).toHaveAttribute('aria-pressed', 'true')
  await page.getByLabel('按处理状态筛选').click()
  await page.getByRole('option', { name: '等待执行时段', exact: true }).click()
  await expect(page).toHaveURL(/status=waiting_schedule/)
  await expect(page.getByLabel('按处理状态筛选')).toHaveText('等待执行时段')
})

test('提交返回前离开录入页，保存成功不会抢走当前页面', async ({ page }) => {
  await page.goto('/capture')
  let release!: () => void
  const hold = new Promise<void>((resolve) => { release = resolve })
  let recordId = ''
  await page.route(/\/api\/captures$/, async (route) => {
    const response = await route.fetch()
    recordId = (await response.json()).id
    await hold
    await route.fulfill({ response })
  })
  try {
    await page.getByRole('textbox', { name: '内容', exact: true }).fill('跨页面保存验收')
    await page.getByRole('button', { name: '保存到知识库' }).click()
    await expect(page.getByRole('button', { name: '正在保存…' })).toBeDisabled()
    if ((page.viewportSize()?.width ?? 0) <= 960) {
      await page.getByRole('button', { name: '打开导航' }).click()
      await page.getByRole('navigation', { name: '手机主导航' }).getByRole('link', { name: '内容', exact: true }).click()
    } else {
      await page.getByRole('link', { name: 'everything首页' }).click()
    }
    await expect(page.getByRole('heading', { name: /^内容/ })).toBeVisible()
  } finally {
    release()
  }
  const receipt = page.getByRole('link', { name: '查看记录', exact: true })
  await expect(receipt).toBeVisible()
  await expect(page.getByRole('heading', { name: /^内容/ })).toBeVisible()
  expect(recordId).not.toBe('')
  await expect(receipt).toHaveAttribute('href', `/records/${recordId}`)
  await receipt.click()
  await expect(page).toHaveURL(new RegExp(`/records/${recordId}$`))
  await expect(page.getByRole('heading', { name: '跨页面保存验收', level: 1, exact: true })).toBeVisible()
})

test('服务端已写入、响应未返回时刷新可找回保存回执', async ({ page }) => {
  await page.goto('/capture')
  let accepted!: (id: string) => void
  let release!: () => void
  const wrote = new Promise<string>((resolve) => { accepted = resolve })
  const hold = new Promise<void>((resolve) => { release = resolve })
  await page.route(/\/api\/captures$/, async (route) => {
    const response = await route.fetch()
    accepted((await response.json()).id)
    await hold
    await route.fulfill({ response }).catch(() => {})
  })
  try {
    await page.getByRole('textbox', { name: '内容', exact: true }).fill('刷新恢复保存回执验收')
    await page.getByRole('button', { name: '保存到知识库' }).click()
    const id = await wrote
    await page.reload()
    await expect(page.getByRole('link', { name: '查看记录', exact: true })).toHaveAttribute('href', '/records/' + id)
    await expect(page.getByRole('textbox', { name: '内容', exact: true })).toHaveValue('')
  } finally {
    release()
  }
})

test('空附件立即提示，仍可录入正文；离线保存保留原稿', async ({ page, context }) => {
  await page.goto('/capture')
  const body = page.getByRole('textbox', { name: '内容', exact: true })
  await page.getByLabel('选择上传文件').setInputFiles({ name: 'empty.txt', mimeType: 'text/plain', buffer: Buffer.alloc(0) })
  await expect(page.getByText('「empty.txt」是空文件，未添加。')).toBeVisible()
  await expect(page.getByRole('button', { name: '保存到知识库' })).toBeDisabled()
  await body.fill('离线恢复草稿验收')
  await context.setOffline(true)
  try {
    await page.getByRole('button', { name: '保存到知识库' }).click()
    await expect(page.getByText('当前处于离线状态，网络恢复后可重试。').first()).toBeVisible()
    await expect(body).toHaveValue('离线恢复草稿验收')
  } finally {
    await context.setOffline(false)
  }
  await page.getByRole('button', { name: '用原草稿重试' }).click()
  await expect(page.getByRole('heading', { name: '离线恢复草稿验收', exact: true })).toBeVisible()
})

test('图谱按 Enter 执行查询，零匹配可清除关键词', async ({ page }) => {
  await page.goto('/graph')
  const field = page.getByRole('textbox', { name: '搜索图谱' })
  await field.fill('zz-确定不存在的图谱词-123456')
  await field.press('Enter')
  await expect(page.getByRole('heading', { name: '没有匹配该关键词的内容' })).toBeVisible()
  await expect(page.locator('.graph-empty').getByRole('link', { name: '记录内容' })).toHaveCount(0)
  await page.getByRole('button', { name: '清除关键词' }).click()
  await expect(field).toBeEmpty()
  await expect(page.locator('.graph-statusbar')).toContainText(/[1-9]\d* 个节点/)
})

test('窄屏查看任务时无需横滑即可操作', async ({ page }) => {
  await page.route('**/api/runs', (route) => route.fulfill({ json: { items: [{
    id: 'responsive-fixture', record_id: 'fixture', record_title: '移动端整理验收',
    version: 1, status: 'waiting_schedule', stage: 'analyze', attempts: 0,
    created_at: '2026-12-01T03:00:00Z', updated_at: '2026-12-01T03:00:00Z',
  }] } }))
  for (const width of [320, 390, 768]) {
    await page.setViewportSize({ width, height: 844 })
    await page.goto('/tasks')
    const row = page.getByRole('row').filter({ hasText: '移动端整理验收' })
    await expect(row.getByText('等待执行时段')).toBeInViewport()
    await expect(row.getByRole('button', { name: '停止', exact: true })).toBeInViewport({ ratio: 1 })
    await row.getByText('查看整理步骤和版本').click()
    await expect(row.locator('details').getByText(/原件 v1/)).toBeVisible()
  }
})
