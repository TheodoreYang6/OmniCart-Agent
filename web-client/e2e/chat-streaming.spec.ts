import { expect, test } from '@playwright/test'

test('shows checking and streams the answer before mounting product cards', async ({ page }) => {
  await page.addInitScript(() => {
    const fetchPage = window.fetch.bind(window)
    window.fetch = (input, init) => {
      const url = input instanceof Request ? input.url : String(input)
      if (new URL(url, window.location.href).pathname !== '/api/recommend/stream') {
        return fetchPage(input, init)
      }
      const encoder = new TextEncoder()
      const body = new ReadableStream<Uint8Array>({
        start(controller) {
          controller.enqueue(encoder.encode('event: stage\ndata: {"stage":"checking","text":"欧米正在检查商品和价格"}\n\n'))
          function sendFrame(event: Event) {
            const frame: string = (event as CustomEvent<string>).detail
            controller.enqueue(encoder.encode(frame))
            if (frame.startsWith('event: done\n')) {
              window.removeEventListener('omi-test-stream-frame', sendFrame)
              controller.close()
            }
          }
          window.addEventListener('omi-test-stream-frame', sendFrame)
        },
      })
      return Promise.resolve(new Response(body, { headers: { 'Content-Type': 'text/event-stream' } }))
    }
  })

  const send = (event: string, data: object) => page.evaluate((frame) => {
    window.dispatchEvent(new CustomEvent('omi-test-stream-frame', { detail: frame }))
  }, `event: ${event}\ndata: ${JSON.stringify(data)}\n\n`)

  await page.goto('/chat')
  const input = page.getByRole('textbox', { name: '给欧米发送消息' })
  await input.fill('帮我挑一款耳机')
  await input.press('Enter')
  const waiting = page.getByRole('status').filter({ hasText: '欧米正在检查商品和价格' })
  await expect(waiting).toBeVisible()
  await expect(waiting.locator('svg')).toBeVisible()

  const products = Array.from({ length: 6 }, (_, index) => ({
    product_id: `p${index + 1}`, title: `轻便通勤耳机 ${index + 1}`, brand: '示例品牌', price: 199 + index,
  }))
  const ending = '通勤时可以优先考虑佩戴舒适度。'
  const beginning = '我先按佩戴和价格帮你挑了一款。'
  const card = page.getByText(products[0].title, { exact: true })

  await send('token', { text: beginning })
  await expect(page.getByText(beginning, { exact: true })).toBeVisible()
  await expect(waiting).toHaveCount(0)
  await expect(card).toHaveCount(0)
  await send('token', { text: ending })
  await send('recommendations', { primary_products: products.slice(0, 3) })
  await expect(page.getByText(beginning + ending, { exact: true })).toBeVisible()
  await expect(card).toHaveCount(0)

  await send('result', { answer: beginning + ending, products })
  await send('done', { finish_reason: 'stop' })
  await expect(card).toBeVisible()

  const row = page.getByRole('list', { name: '横向推荐商品' })
  const widths = await row.evaluate((element) => {
    const bounds = element.getBoundingClientRect()
    const cards = Array.from(element.children, (child) => child.getBoundingClientRect())
    return {
      fullyVisible: cards.filter((card) => card.right <= bounds.right + 1).length,
      topOffsets: Array.from(new Set(cards.map((card) => card.top))),
    }
  })
  const viewport = page.viewportSize()!.width
  expect(widths.fullyVisible).toBe(viewport >= 1024 ? 3 : viewport >= 640 ? 2 : 1)
  expect(widths.topOffsets).toHaveLength(1)
  await page.getByRole('button', { name: '下一组商品' }).click()
  await expect.poll(() => row.evaluate((element) => element.scrollLeft)).toBeGreaterThan(20)
  await page.getByRole('button', { name: '查看全部' }).click()
  const expanded = page.getByRole('list', { name: '全部推荐商品' })
  await expect(expanded.getByRole('listitem')).toHaveCount(products.length)
  expect(await expanded.evaluate((element) => new Set(Array.from(element.children, (child) => child.getBoundingClientRect().top)).size)).toBe(products.length)
  await expect(expanded.getByRole('listitem').nth(1)).toContainText(products[1].title)
  await page.getByRole('button', { name: '收起' }).click()
  await expect.poll(() => row.evaluate((element) => element.scrollLeft)).toBeGreaterThan(20)
})
