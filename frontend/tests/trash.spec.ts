import { expect, test } from '@playwright/test'

test('收藏可移入回收站、恢复并经单独确认永久删除', async ({page, request}, info) => {
  const title = '回收站验收 ' + info.project.name
  const created = await request.post('/api/records', {data:{title, content:'回收站验收的测试正文。'}})
  expect(created.ok()).toBeTruthy()
  const id = (await created.json()).id
  for (const action of ['恢复收藏', '永久删除']) {
    await page.goto('/records/' + id)
    await page.getByRole('button', {name:'移入回收站', exact:true}).click()
    const dialog = page.getByRole('dialog', {name:'移入回收站'})
    await expect(dialog).toContainText('条知识关联')
    await dialog.getByRole('button', {name:'确认移入回收站'}).click()
    await page.getByRole('link', {name:'回收站', exact:true}).click()
    const item = page.getByRole('article').filter({has:page.getByRole('heading', {name:title, exact:true})})
    await item.getByRole('button', {name:action, exact:true}).click()
    if (action === '永久删除') {
      const confirmation = page.getByRole('dialog', {name:'永久删除收藏'})
      await expect(confirmation).toContainText('无法恢复')
      await confirmation.getByRole('button', {name:'确认永久删除'}).click()
    }
    await expect(item).toHaveCount(0)
  }
  expect((await request.get('/api/records/' + id)).status()).toBe(404)
})
