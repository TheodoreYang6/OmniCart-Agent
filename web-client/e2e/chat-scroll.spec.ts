import { expect, test } from '@playwright/test'

test('opens and re-enters conversations at the latest message', async ({ page }) => {
  const now = new Date().toISOString()
  const conversations = [
    { conversation_id: 'conv-long', title: '跑鞋对话', count: 36 },
    { conversation_id: 'conv-short', title: '面霜对话', count: 24 },
  ]
  await page.route('**/api/auth/profile', (route) => route.fulfill({ json: { user_id: 'buyer', username: 'buyer' } }))
  await page.route('**/api/cart**', (route) => route.fulfill({ json: { items: [], total_price: 0, total_count: 0 } }))
  await page.route('**/api/conversations?*', (route) => route.fulfill({ json: {
    conversations: conversations.map((conversation) => ({ ...conversation, updated_at: now })),
  } }))
  for (const { conversation_id, title, count } of conversations) {
    await page.route(`**/api/conversations/${conversation_id}/messages`, (route) => route.fulfill({ json: {
      conversation_id, count, messages: Array.from({ length: count }, (_, index) => ({
        message_id: `${conversation_id}-${index}`,
        role: index % 2 ? 'assistant' : 'user',
        content: index === count - 1 ? `${title}最新消息` : `${title}第 ${index + 1} 条记录`,
      })),
    } }))
  }

  const viewport = page.getByRole('region', { name: '对话消息' })
  const gapFromBottom = () => viewport.evaluate((el) => el.scrollHeight - el.clientHeight - el.scrollTop)
  const readEarlierMessages = async () => {
    await viewport.evaluate((el) => { el.scrollTop = 20 })
    await expect.poll(gapFromBottom).toBeGreaterThan(400)
  }
  const openHistory = async (title: string) => {
    await page.getByRole('button', { name: '历史对话', exact: true }).click()
    await page.getByRole('dialog', { name: '历史对话' }).getByText(title, { exact: true }).click()
    await expect(viewport.getByText(`${title}最新消息`)).toBeInViewport()
    await expect.poll(gapFromBottom).toBeLessThan(2)
  }

  await page.goto('/chat')
  await openHistory('跑鞋对话')
  await readEarlierMessages()
  await openHistory('面霜对话')
  await readEarlierMessages()
  await openHistory('面霜对话')
  await readEarlierMessages()

  await page.getByRole('link', { name: '商品', exact: true }).click()
  await expect(page.getByPlaceholder('搜索商品、品牌…')).toBeVisible()
  await page.goBack()
  await page.waitForURL('**/chat')
  await expect(viewport.getByText('面霜对话最新消息')).toBeInViewport()
  await expect.poll(gapFromBottom).toBeLessThan(2)
})
