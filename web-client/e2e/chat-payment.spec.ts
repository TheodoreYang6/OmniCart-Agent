import { expect, test } from '@playwright/test'

test('shows a priced SKU picker on the first buying reply and sends its bound option once', async ({ page }) => {
  const selectionId = 'a'.repeat(32)
  const card = { kind: 'sku_picker', payload: {
    source: 'purchase', product_id: 'cream', title: '理肤泉 B5 修复面霜', brand: '理肤泉', quantity: 2,
    selection_id: selectionId, expires_at: new Date(Date.now() + 10 * 60_000).toISOString(),
    skus: [
      { sku_id: 'small', label: '40 ml · 干性及敏感肌', price: 199, selection_option: 'b1' },
      { sku_id: 'large', label: '50 ml · 干性及敏感肌', price: 239, selection_option: 'b2' },
    ],
  } }
  const orderId = 'c'.repeat(32)
  let calls = 0
  await page.route('**/api/auth/profile', (route) => route.fulfill({ json: { user_id: 'buyer', username: 'buyer' } }))
  await page.route('**/api/recommend/stream', async (route) => {
    const request = route.request().postDataJSON()
    calls += 1
    let result: object
    if (calls === 1) {
      expect(request.message).toBe('就买这款面霜，两件')
      result = { answer: '选好规格后，我帮你核对这件商品的订单。', shop_card: card, actions: [
        { type: 'sku_selection', selection_id: selectionId, selection_option: 'b1', label: '选购规格：40 ml' },
      ] }
    } else {
      expect(request).toMatchObject({ selection_id: selectionId, selection_option: 'b1' })
      result = { answer: '请核对这件商品。', selection_update: { selection_id: selectionId, sku_id: 'small' },
        shop_card: { kind: 'product_payment', payload: { order_id: orderId, amount_fen: 39800, mode: 'sandbox',
          item: { title: card.payload.title, sku_label: '40 ml', quantity: 2, price: 199 },
        } },
      }
    }
    await route.fulfill({ contentType: 'text/event-stream', body: `event: result\ndata: ${JSON.stringify(result)}\n\nevent: done\ndata: {}\n\n` })
  })
  await page.route(`**/api/cart-payments/orders/${orderId}`, (route) => route.fulfill({ json: {
    order_id: orderId, amount_fen: 39800, mode: 'sandbox', status: 'quoted', expired: false,
    items: [{ title: card.payload.title, sku_label: '40 ml', quantity: 2, price: 199 }],
  } }))

  await page.goto('/chat')
  const input = page.getByRole('textbox', { name: '给欧米发送消息' })
  await input.fill('就买这款面霜，两件')
  await input.press('Enter')
  const picker = page.getByRole('region', { name: '选择规格' })
  await expect(picker.getByText('干性及敏感肌', { exact: true })).toHaveCount(1)
  await expect(page.getByRole('button', { name: '选购规格：40 ml' })).toHaveCount(0)
  const choice = picker.getByRole('button', { name: /40 ml.*¥199/ })
  await choice.click()
  const paidCard = page.getByRole('region', { name: '单品支付宝支付' })
  await expect(paidCard.getByText(/¥398/)).toBeVisible()
  await expect(page.getByRole('region', { name: '已选规格' }).getByRole('button', { name: /40 ml/ })).toBeDisabled()
  expect(calls).toBe(2)
})

test('opens a quote automatically and restores the paid order in the original conversation', async ({ page, baseURL }) => {
  const orderId = 'a'.repeat(32)
  const conversationId = 'CONV_payment'
  const action = { type: 'cart_payment_review', order_id: orderId, label: '核对并支付' }
  const checkout = 'https://openapi-sandbox.dl.alipaydev.com/gateway.do?method=alipay.trade.page.pay'
  const path = `/api/cart-payments/orders/${orderId}`
  const answer = '这笔订单应付 ¥438.00，请核对商品和收货地址。'
  const order = {
    order_id: orderId, conversation_id: conversationId, amount_fen: 43800, status: 'quoted',
    mode: 'sandbox', expired: false, cancel_requested: false, refunded_fen: 0, trade_no: null,
    items: [{ title: '蓝色耳机', sku_label: '蓝色', quantity: 2, price: 219 }],
    address: { name: '测试买家', province: '上海市', detail: '测试路1号' },
  }
  let confirmed = 0
  await page.route('**/api/auth/profile', (route) => route.fulfill({ json: { user_id: 'buyer', username: 'buyer' } }))
  await page.route('**/api/cart**', (route) => route.fulfill({ json: { items: [], total_price: 0, total_count: 0 } }))
  await page.route('**/api/recommend/stream', (route) => route.fulfill({
    contentType: 'text/event-stream',
    body: `event: result\ndata: ${JSON.stringify({ answer, conversation_id: conversationId, actions: [action] })}\n\nevent: done\ndata: {}\n\n`,
  }))
  await page.route(`**/api/conversations/${conversationId}/messages`, (route) => route.fulfill({ json: {
    conversation_id: conversationId, count: 1, messages: [{ role: 'assistant', content: answer, metadata: { actions: [action] } }],
  } }))
  await page.route(`**${path}`, (route) => route.fulfill({ json: { ...order, status: confirmed ? 'pending' : 'quoted' } }))
  await page.route(`**${path}/confirm`, (route) => {
    expect(route.request().postDataJSON()).toEqual({ confirmed: true })
    confirmed += 1
    return route.fulfill({ json: { ...order, status: 'pending', checkout_url: checkout } })
  })
  await page.route(`**${path}/refresh`, (route) => route.fulfill({ json: { ...order, status: 'paid', trade_no: 'e2e-paid' } }))
  await page.route(checkout, (route) => route.fulfill({
    status: 302, headers: { location: `${baseURL}/chat?payment=${orderId}&return=alipay` },
  }))

  await page.goto('/chat')
  const input = page.getByRole('textbox', { name: '给欧米发送消息' })
  await input.fill('就买刚才第二款，两件')
  await input.press('Enter')
  const dialog = page.getByRole('dialog', { name: '支付宝支付' })
  await expect(dialog.getByText('蓝色耳机')).toBeVisible()
  expect(confirmed).toBe(0)
  await dialog.getByRole('button', { name: '确认并前往支付宝' }).click()
  await expect(dialog.getByText('支付成功')).toBeVisible()
  await expect(dialog.getByText('交易号 e2e-paid')).toBeVisible()
  expect(confirmed).toBe(1)
  await page.getByRole('button', { name: '关闭', exact: true }).click()
  await expect(page.getByText(answer)).toBeVisible()
  await expect(page.getByRole('button', { name: '核对并支付' })).toBeVisible()
  await expect(dialog).toHaveCount(0)
})

test('reuses the original turn identifier after a broken chat connection', async ({ page }) => {
  const submitted: Array<{ turn_id: string; message: string }> = []
  await page.route('**/api/auth/profile', (route) => route.fulfill({ json: { user_id: 'buyer', username: 'buyer' } }))
  await page.route('**/api/cart**', (route) => route.fulfill({ json: { items: [], total_price: 0, total_count: 0 } }))
  await page.route('**/api/recommend/stream', async (route) => {
    submitted.push(route.request().postDataJSON())
    if (submitted.length === 1) {
      await route.fulfill({ contentType: 'text/event-stream', body: 'event: stage\ndata: {"text":"正在处理"}\n\n' })
      return
    }
    await route.fulfill({
      contentType: 'text/event-stream',
      body: 'event: result\ndata: {"answer":"已把蓝杯放进购物车。","products":[]}\n\nevent: done\ndata: {}\n\n',
    })
  })
  await page.goto('/chat')
  const input = page.getByRole('textbox', { name: '给欧米发送消息' })
  await input.fill('把第二款加进去')
  await input.press('Enter')
  await expect(page.getByText('已把蓝杯放进购物车。')).toBeVisible()
  expect(submitted).toHaveLength(2)
  expect(submitted[0].turn_id).toMatch(/^[a-f0-9]{32}$/)
  expect(submitted[0]).toEqual(submitted[1])
})

test('shows a one-cent single-product card inline and keeps it on Alipay return', async ({ page, baseURL }) => {
  const orderId = 'b'.repeat(32)
  const conversationId = 'CONV_trial'
  const path = '/api/cart-payments/orders/' + orderId
  const item = { product_id: 'omi-payment-trial', title: '欧米支付体验凭证', quantity: 1, price: 0.01 }
  const order = { order_id: orderId, conversation_id: conversationId, amount_fen: 1, mode: 'sandbox',
    status: 'quoted', address: {}, items: [item], direct_purchase: true, refunded_fen: 0 }
  const card = { kind: 'product_payment', payload: { order_id: orderId, item, amount_fen: 1, mode: 'sandbox' } }
  const cashier = 'https://openapi-sandbox.dl.alipaydev.com/gateway.do?method=alipay.trade.page.pay'
  let confirmed = false
  let paid = false
  await page.route('**/api/auth/profile', (route) => route.fulfill({ json: { user_id: 'buyer', username: 'buyer' } }))
  await page.route('**/api/cart**', (route) => route.fulfill({ json: { items: [], total_price: 0, total_count: 0 } }))
  await page.route('**/api/recommend/stream', (route) => route.fulfill({
    contentType: 'text/event-stream',
    body: 'event: result\ndata: ' + JSON.stringify({ answer: '请核对商品。', shop_card: card }) + '\n\nevent: done\ndata: {}\n\n',
  }))
  await page.route('**/api/conversations/' + conversationId + '/messages', (route) => route.fulfill({
    json: { conversation_id: conversationId, messages: [
      ...Array.from({ length: 24 }, (_, i) => ({ role: 'user', content: `付款前的第 ${i + 1} 条对话` })),
      { role: 'assistant', content: '请核对商品。', metadata: { shop_card: card } },
    ] },
  }))
  await page.route('**' + path, (route) => route.fulfill({
    json: { ...order, status: paid ? 'paid' : confirmed ? 'pending' : 'quoted', trade_no: paid ? 'trial-trade' : null },
  }))
  await page.route('**' + path + '/confirm', (route) => {
    confirmed = true
    return route.fulfill({ json: { ...order, status: 'pending', checkout_url: cashier } })
  })
  await page.route('**' + path + '/refresh', (route) => {
    paid = true
    return route.fulfill({ json: { ...order, status: 'paid', trade_no: 'trial-trade' } })
  })
  await page.route(cashier, (route) => route.fulfill({ status: 302, headers: {
    location: baseURL + '/chat?payment=' + orderId + '&checkout=product&return=alipay',
  } }))
  await page.goto('/chat')
  await page.getByRole('textbox', { name: '给欧米发送消息' }).fill('测试支付功能')
  await page.getByRole('textbox', { name: '给欧米发送消息' }).press('Enter')
  const inline = page.getByRole('region', { name: '单品支付宝支付' })
  await expect(inline.getByText('欧米支付体验凭证')).toBeVisible()
  await expect(inline.getByText('¥0.01')).toBeVisible()
  await expect(page.getByRole('dialog')).toHaveCount(0)
  expect(confirmed).toBe(false)
  await inline.getByRole('button', { name: '确认并前往支付宝' }).click()
  await expect(inline.getByText('支付宝交易号 trial-trade')).toBeInViewport()
  await expect(page.getByRole('dialog')).toHaveCount(0)
})
