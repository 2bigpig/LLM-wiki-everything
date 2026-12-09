import { expect, test, type Page } from '@playwright/test'

async function navigate(page: Page, label: string) {
  const menu = page.getByRole('button', { name: '打开导航', exact: true })
  if (await menu.isVisible()) await menu.click()
  await page.getByRole('link', { name: label, exact: true }).click()
}

test('保存短文、追溯来源、维护个人 Wiki，并找回旧内容', async ({ page }) => {
  const errors: string[] = []
  const deferred: string[] = []
  page.on('pageerror', error => errors.push(error.message))
  page.on('request', request => {
    const path = new URL(request.url()).pathname
    if (/^\/api\/wiki\/[^/]+\/(revisions|related)(\/|$)/.test(path)) deferred.push(path)
  })
  await page.goto('/')
  await expect(page.getByRole('heading', { name: /^内容/ })).toBeVisible()
  await page.goto('/capture')
  const dialog = page.locator('.capture-form')
  await expect(dialog).toBeVisible()
  await dialog.getByText('更多选项', { exact: true }).click()
  await dialog.getByLabel('标题').fill('Rerank 浏览器验收记录')
  await dialog.getByLabel('内容', { exact: true }).fill('Rerank 在检索后对候选结果重新排序。保留面试复盘中的具体问题。')
  await dialog.getByRole('button', { name: '保存到知识库' }).click()
  await expect(page).toHaveURL(/\/records\//)
  await expect(page.getByRole('heading', { name: 'Rerank 浏览器验收记录' })).toBeVisible()
  await expect(page.getByRole('heading', { name: '内容概览' })).toBeVisible({ timeout: 15000 })
  await page.getByRole('button', { name: '查看来源', exact: true }).first().click()
  await expect(page.locator('.source-card').first()).toContainText('Rerank 在检索后')
  await navigate(page, '知识 Wiki')
  await page.getByRole('link', { name: '全部条目', exact: true }).click()
  await page.getByRole('link', { name: 'Rerank', exact: true }).click()
  await expect(page.getByRole('heading', { name: 'Rerank', exact: true })).toBeVisible()
  const citation = page.getByRole('button', { name: /^查看引用 \d+：Rerank 浏览器验收记录$/ }).first()
  await citation.click()
  await expect(page.getByRole('region', { name: '原文对照' })).toContainText('Rerank 在检索后')
  expect(deferred).toEqual([])
  await page.screenshot({ path: `../data/playwright-results/wiki-reader-${test.info().project.name}.png` })
  await page.getByRole('button', { name: '关闭原文' }).press('Escape')
  await expect(citation).toBeFocused()
  await page.keyboard.press('Enter')
  await page.getByRole('link', { name: '查看原始收藏' }).click()
  await expect(page).toHaveURL(/\/records\/[^#]+#source-/)
  await page.goBack()
  await expect(citation).toBeFocused()
  const graph = page.getByRole('link', { name: '在知识图谱中查看', exact: true })
  const wikiId = new URL(page.url()).pathname.split('/').at(-1)
  await graph.click()
  await expect(page.getByRole('heading', { name: '知识图谱', exact: true })).toBeVisible()
  expect(new URL(page.url()).searchParams.get('focus')).toBe(`wiki:${wikiId}`)
  await page.goBack()
  await expect(graph).toBeFocused()
  const related = page.getByRole('link', { name: '重排序评估', exact: true })
  await page.getByText('相关条目', { exact: true }).click()
  await expect(page.locator('.wiki-related li').filter({ has: related })).toContainText('共享来源')
  await related.click()
  await expect(page.getByRole('heading', { name: '重排序评估', exact: true })).toBeVisible()
  const article = page.getByRole('article')
  await expect(article.getByRole('heading', { level: 2 }).first()).toHaveText('导读')
  await expect(article.getByText('重排序发生在检索之后。下面会介绍如何评估它对排序的影响。', { exact: true })).toBeVisible()
  await expect(article.getByRole('heading', { name: '导读', exact: true })).toHaveCount(1)
  await page.goBack()
  await expect(related).toBeFocused()
  await expect(related).toBeInViewport()
  if (test.info().project.name === 'mobile') {
    const originalViewport = page.viewportSize()!
    await page.setViewportSize({ width: 320, height: originalViewport.height })
    await citation.click()
    await expect(page.getByRole('region', { name: '原文对照' })).toContainText('Rerank 在检索后')
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(320)
    await page.getByRole('button', { name: '关闭原文' }).click()
    await expect(citation).toBeFocused()
    await page.setViewportSize(originalViewport)
  }
  await page.getByRole('button', { name: '编辑', exact: true }).click()
  await page.getByLabel('个人笔记 Markdown').fill('这是我自己的理解，不应被自动整理覆盖。')
  await page.getByRole('button', { name: '保存笔记', exact: true }).click()
  await expect(page.locator('.personal-section')).toContainText('这是我自己的理解')
  expect(deferred.every(path => path.endsWith('/related'))).toBe(true)
  await page.getByRole('link', { name: '历史', exact: true }).press('Enter')
  await expect(page.getByText('页面更新历史', { exact: true })).toBeFocused()
  await page.getByRole('button', { name: /v1 · 自动整理/ }).click()
  await expect(page.getByRole('heading', { name: '查看历史 · 第 1 版' })).toBeVisible()
  await page.getByRole('button', { name: '预览恢复影响' }).click()
  await expect(page.getByRole('heading', { name: '正文变化' })).toBeVisible()
  await page.getByRole('button', { name: '确认恢复', exact: true }).click()
  await expect(page.getByRole('dialog', { name: '查看历史版本' })).toHaveCount(0)
  await expect(page.locator('.personal-section')).toContainText('这是我自己的理解')
  await expect(page.getByRole('button', { name: /恢复历史/ }).first()).toBeVisible()
  await page.getByLabel('搜索知识库').fill('Rerank')
  await page.getByLabel('搜索知识库').press('Enter')
  await expect(page.locator('.search-result').first()).toContainText('Rerank')
  await expect(page.locator('body')).not.toContainText('无法连接服务')
  expect(errors).toEqual([])
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBeTruthy()
  await page.screenshot({ path: `../data/playwright-results/search-${test.info().project.name}.png`, fullPage: true })

  const project = test.info().project.name
  const linkedTitle = `候选重排序案例 ${project}`
  await page.goto('/capture')
  await dialog.getByLabel('内容', { exact: true }).fill(`Rerank 关联验收 ${project} ${wikiId}。`)
  await dialog.getByRole('button', { name: '保存到知识库' }).click()
  await expect(page.getByRole('heading', { name: '内容概览' })).toBeVisible({ timeout: 15000 })
  await page.goto(`/wiki/${wikiId}`)
  await page.getByText('相关条目', { exact: true }).click()
  const relatedEntries = page.locator('.wiki-related')
  const incoming = relatedEntries.getByRole('listitem').filter({ hasText: linkedTitle })
  await expect(incoming).toContainText('链接到本文')
  await incoming.getByRole('link', { name: linkedTitle, exact: true }).click()
  await expect(page.getByRole('heading', { level: 1, name: linkedTitle })).toBeVisible()
  await page.getByText('相关条目', { exact: true }).click()
  const outgoingEntry = relatedEntries.getByRole('listitem').filter({
    has: page.getByRole('link', { name: 'Rerank', exact: true }),
  })
  await expect(outgoingEntry).toContainText('本文链接')
  const outgoing = outgoingEntry.getByRole('link', { name: 'Rerank', exact: true })
  await outgoing.click()
  await expect(page.getByRole('heading', { level: 1, name: 'Rerank' })).toBeVisible()
  await page.goBack()
  await expect(outgoing).toBeFocused()
  await expect(outgoing).toBeInViewport()
})

test('来源中的 HTML 与图片不能执行，设置和任务页面可访问', async ({ page }) => {
  await page.goto('/')
  await page.goto('/capture')
  const dialog = page.locator('.capture-form')
  await dialog.getByText('更多选项', { exact: true }).click()
  await dialog.getByLabel('标题').fill('Rerank HTML 渲染边界测试')
  await dialog.getByLabel('内容', { exact: true }).fill('<img src=x onerror="window.__renderProbe=1">\n![外部图片](https://remote-image.invalid/image.png)\nRerank 原文。')
  await dialog.getByRole('button', { name: '保存到知识库' }).click()
  await expect(page.getByRole('heading', { name: '内容概览' })).toBeVisible({ timeout: 15000 })
  await expect(page.locator('.analysis-point')).toContainText('Rerank 原文')
  expect(await page.locator('.analysis-point img').count()).toBe(0)
  expect(await page.evaluate(() => '__renderProbe' in window)).toBeFalsy()
  await navigate(page, '设置与用量')
  await expect(page.getByRole('heading', { name: '模型用量', exact: true })).toBeVisible()
  await navigate(page, '整理进度')
  await expect(page.getByRole('table')).toBeVisible()
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBeTruthy()
})

test('通过别名打开主题、编排导读，并从入口返回到原链接', async ({ page }) => {
  await page.goto('/capture')
  const capture = page.locator('.capture-form')
  await capture.getByLabel('内容', { exact: true }).fill('Rerank 主题编排的来源记录。')
  await capture.getByRole('button', { name: '保存到知识库' }).click()
  await expect(page.getByRole('heading', { name: '内容概览' })).toBeVisible({ timeout: 15000 })

  await page.goto('/wiki?view=all')
  const article = page.getByRole('link', { name: 'Rerank', exact: true })
  await expect(article).toBeVisible()
  const articlePath = (await article.getAttribute('href'))!
  const articleId = articlePath.split('/').at(-1)!
  await article.click()
  await page.getByRole('button', { name: '管理主题', exact: true }).click()
  const memberships = page.getByRole('dialog', { name: '管理 Wiki 主题' })
  const membership = memberships.getByRole('listitem').filter({ hasText: 'Rerank' })
  await expect(membership).toContainText('自动归属')
  await membership.getByRole('button', { name: '排除此主题' }).click()
  await expect(membership).toContainText('已排除')
  await memberships.getByLabel('选择要加入的主题').selectOption({ label: 'Rerank' })
  await memberships.getByRole('button', { name: '加入主题' }).click()
  await expect(membership).toContainText('手动归属')
  await membership.getByRole('button', { name: '恢复自动归属' }).click()
  await expect(membership).toContainText('自动归属')

  const reset = await page.request.patch('/api/wiki/topics/rerank', {
    data: { intro: null, landing_page_id: null, questions: [] },
  })
  await expect(reset).toBeOK()
  await page.goto('/wiki/topics/rerank')
  await expect(page.getByRole('heading', { level: 1, name: 'Rerank' })).toBeVisible()
  await page.getByRole('button', { name: '编排主题' }).click()
  const editor = page.getByRole('dialog', { name: '编排 Wiki 主题' })
  await editor.getByRole('textbox', { name: '主题导读', exact: true }).fill('从候选结果开始了解重排序。')
  await editor.getByLabel('导读入口页').selectOption(articleId)
  await editor.getByRole('button', { name: '添加问题' }).click()
  await editor.getByRole('textbox', { name: '问题', exact: true }).fill('重排序从哪里开始？')
  await editor.getByLabel('相关条目').selectOption(articleId)
  await editor.getByRole('button', { name: '保存主题编排' }).click()
  await expect(page.getByText('从候选结果开始了解重排序。')).toBeVisible()
  await expect(page.getByRole('link', { name: /重排序从哪里开始/ })).toBeVisible()

  let releaseList: () => void = () => {}
  const delayedList = new Promise<void>(resolve => { releaseList = resolve })
  await page.route('**/api/wiki?*', async route => {
    if (new URL(route.request().url()).searchParams.get('topic') === 'rerank') await delayedList
    await route.continue().catch(() => {})
  })
  try {
    await page.reload()
    const landing = page.getByRole('link', { name: '阅读「Rerank」' })
    await expect(page.getByText('正在查找 Wiki…')).toBeVisible()
    await landing.click()
    await expect(page).toHaveURL(articlePath)
    await page.goBack()
    await expect(landing).toBeFocused()
  } finally {
    releaseList()
  }
})

test('从主题返回首页时恢复深处的链接和滚动位置', async ({ page }) => {
  const items = Array.from({ length: 64 }, (_, index) => ({
    id: `topic-${index}`, name: `测试主题 ${index + 1}`, aliases: [], page_count: 1, unclassified: false,
    intro: null, excerpt: '用于覆盖滚动位置的主题摘要。',
  }))
  const target = items.at(-1)!
  await page.route('**/api/wiki/topics', route => route.fulfill({ json: {
    items, readable_page_count: items.length,
    unclassified: { ...target, id: 'unclassified', page_count: 0, unclassified: true },
  } }))
  await page.route(`**/api/wiki/topics/${target.id}`, route => route.fulfill({ json: {
    ...target, landing_page_id: null, questions: [], entry_titles: {}, curation: null,
  } }))
  await page.route('**/api/wiki?*', route => route.fulfill({ json: { items: [], total: 0, next_cursor: null } }))
  await page.goto('/wiki')
  const link = page.getByRole('link', { name: /测试主题 64/ })
  await link.scrollIntoViewIfNeeded()
  const top = await page.evaluate(() => scrollY)
  expect(top).toBeGreaterThan(0)
  await link.click()
  await expect(page.getByRole('heading', { level: 1, name: target.name })).toBeVisible()
  await page.goBack()
  await expect(link).toBeFocused()
  await expect(link).toBeInViewport()
  await expect.poll(() => page.evaluate(() => scrollY)).toBe(top)
})

test('正文证据可重试，来源归档后撤下引用，笔记冲突保留草稿', async ({ page, context }, info) => {
  const title = `Rerank 引用验收 ${info.project.name}`
  const original = 'Rerank 证据原文用于核对当前收藏。'
  await page.goto('/capture')
  const capture = page.locator('.capture-form')
  await capture.getByText('更多选项', { exact: true }).click()
  await capture.getByLabel('标题').fill(title)
  await capture.getByLabel('内容', { exact: true }).fill(original)
  await capture.getByRole('button', { name: '保存到知识库' }).click()
  await expect(page.getByRole('heading', { name: '内容概览' })).toBeVisible({ timeout: 15000 })
  const recordId = new URL(page.url()).pathname.split('/').at(-1)
  await page.goto('/wiki?q=Rerank')
  const result = page.getByRole('link', { name: 'Rerank', exact: true })
  await result.click()
  await expect(page.getByRole('heading', { level: 1, name: 'Rerank' })).toBeVisible()
  await page.goBack()
  await expect(result).toBeFocused()
  await expect(page.getByRole('searchbox', { name: '搜索 Wiki' })).toHaveValue('Rerank')
  await result.click()

  await page.getByRole('button', { name: '编辑', exact: true }).click()
  const draft = page.getByLabel('个人笔记 Markdown')
  await draft.fill('第一个标签页的草稿。')
  const second = await context.newPage()
  try {
    await second.goto(page.url())
    await second.getByRole('button', { name: '编辑', exact: true }).click()
    await second.getByLabel('个人笔记 Markdown').fill('第二个标签页先提交。')
    await second.getByRole('button', { name: '保存笔记', exact: true }).click()
    await expect(second.locator('.personal-section')).toContainText('第二个标签页先提交。')
  } finally {
    await second.close()
  }
  await page.getByRole('button', { name: '保存笔记', exact: true }).click()
  await expect(page.getByRole('alert').filter({ hasText: '草稿仍在编辑框里' })).toBeVisible()
  await expect(draft).toHaveValue('第一个标签页的草稿。')
  await page.getByText('查看当前已保存的笔记', { exact: true }).click()
  await expect(page.getByText('第二个标签页先提交。', { exact: true })).toBeVisible()
  await page.getByRole('button', { name: '保留草稿，使用最新版本' }).click()
  await page.getByRole('button', { name: '保存笔记', exact: true }).click()
  await expect(page.locator('.personal-section')).toContainText('第一个标签页的草稿。')

  await page.route('**/api/wiki/*/citations/*', route => route.fulfill({
    status: 503, json: { detail: '证据读取暂时失败。' },
  }), { times: 1 })
  const citation = page.getByRole('button', { name: new RegExp(`查看引用 \\d+：${title}$`) }).first()
  await citation.click()
  const evidence = page.getByRole('region', { name: '原文对照' })
  await expect(evidence).toContainText('证据读取暂时失败。')
  await evidence.getByRole('button', { name: '重试', exact: true }).click()
  await expect(evidence).toContainText(original)
  await evidence.getByRole('button', { name: '关闭原文' }).click()
  const archived = await page.request.post(`/api/records/${recordId}/archive?archived=true`)
  await expect(archived).toBeOK()
  const withdrawn = page.waitForResponse(response => response.url().includes('/citations/') && response.status() === 404)
  await citation.click()
  await withdrawn
  await expect(evidence.getByRole('status')).toHaveText(/失效|不可用|撤下/)
  await expect(evidence.getByRole('button', { name: '重试', exact: true })).toHaveCount(0)
  await expect(citation).toHaveCount(0)
})

test('点击原文引用后在 500 毫秒内可读', async ({ page }, info) => {
  test.setTimeout(60_000)
  const title = `原文响应测速 ${info.project.name}`
  const original = `${title}。`
  const capture = await page.request.post('/api/captures', { multipart: { title, text: original } })
  await expect(capture).toBeOK()
  const { id } = await capture.json()
  await expect.poll(async () => (await (await page.request.get(`/api/records/${id}`)).json()).status,
    { timeout: 15_000 }).toBe('completed')
  await page.goto(`/wiki?${new URLSearchParams({ q: title })}`)
  await page.getByRole('link', { name: title, exact: true }).click()
  const citation = page.getByRole('button', { name: `查看引用 1：${title}`, exact: true })
  await expect(citation).toBeVisible()
  const evidence = page.getByRole('region', { name: '原文对照' })
  const samples: number[] = []
  for (let index = 0; index < 36; index++) {
    await citation.evaluate(button => {
      performance.clearMarks('wiki-citation-click')
      performance.clearMarks('wiki-citation-visible')
      button.addEventListener('click', () => {
        performance.mark('wiki-citation-click')
        const observer = new MutationObserver(() => {
          const quote = document.querySelector('.wiki-evidence-content blockquote')
          if (!quote?.getBoundingClientRect().height) return
          observer.disconnect()
          requestAnimationFrame(() => requestAnimationFrame(() => performance.mark('wiki-citation-visible')))
        })
        observer.observe(document.body, { childList: true, subtree: true })
      }, { once: true })
    })
    await citation.click()
    await expect(evidence.locator('blockquote')).toHaveText(original)
    await page.waitForFunction(() => performance.getEntriesByName('wiki-citation-visible').length === 1)
    const elapsed = await page.evaluate(() => performance.getEntriesByName('wiki-citation-visible')[0].startTime
      - performance.getEntriesByName('wiki-citation-click')[0].startTime)
    if (index >= 4) samples.push(elapsed)
    await evidence.getByRole('button', { name: '关闭原文' }).click()
    await expect(evidence).toHaveCount(0)
  }
  samples.sort((a, b) => a - b)
  const p95 = samples[Math.ceil(samples.length * .95) - 1]
  console.log(JSON.stringify({ project: info.project.name, samples: samples.length, minMs: samples[0], p95Ms: p95, maxMs: samples.at(-1) }))
  expect(p95).toBeLessThanOrEqual(500)

  await citation.click()
  await expect(evidence.locator('blockquote')).toHaveText(original)
  await expect(await page.request.post(`/api/records/${id}/archive?archived=true`)).toBeOK()
  await page.bringToFront()
  await page.evaluate(() => document.dispatchEvent(new Event('visibilitychange')))
  await expect(evidence.getByRole('status')).toHaveText('该来源已从当前正文撤下。')
  await expect(evidence.locator('blockquote')).toHaveCount(0)
  await expect(evidence.getByRole('link', { name: '查看原始收藏' })).toHaveCount(0)
  await evidence.getByRole('button', { name: '关闭原文' }).click()
  await expect(page.locator('.wiki-reading-start')).toBeFocused()
})

test('搜索框随路由同步，切换查询时忽略迟到结果', async ({ page }) => {
  let releaseFirst: () => void = () => {}
  const delayed = new Promise<void>(resolve => { releaseFirst = resolve })
  await page.route('**/api/search?*', async route => {
    const q = new URL(route.request().url()).searchParams.get('q')!
    if (q === '先提交') await delayed
    await route.fulfill({ json: { semantic: false, items: [{
      id: q, record_id: q, record_title: q, text: q + ' 的证据', locator: {},
    }] } }).catch(() => {})
  })
  await page.goto('/search?q=' + encodeURIComponent('先提交'))
  const global = page.getByRole('textbox', { name: '搜索知识库' })
  const results = page.getByRole('textbox', { name: '搜索资料' })
  await expect(global).toHaveValue('先提交')
  await results.fill('后提交')
  await results.press('Enter')
  await expect(global).toHaveValue('后提交')
  await expect(page.locator('.search-result')).toContainText('后提交 的证据')
  releaseFirst()
  await expect(page.locator('.search-result')).toContainText('后提交 的证据')
  await page.goBack()
  await expect(global).toHaveValue('先提交')
  await expect(results).toHaveValue('先提交')
  await expect(page.locator('.search-result')).toContainText('先提交 的证据')
  await page.goForward()
  await expect(global).toHaveValue('后提交')
  await expect(results).toHaveValue('后提交')
})
