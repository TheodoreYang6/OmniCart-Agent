import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { expect, it, vi } from 'vitest'
import { cartPayments, type CartPayment } from '@/api/cartPayments'
import { CartPaymentDialog } from './CartPaymentDialog'

it('keeps a cancellation open for reconciliation and hides payment actions', async () => {
  const order: CartPayment = {
    order_id: 'a'.repeat(32), amount_fen: 72000, status: 'pending', refunded_fen: 0,
    mode: 'sandbox', expired: false, cancel_requested: true, trade_no: null, items: [], address: null,
  }
  const get = vi.spyOn(cartPayments, 'get').mockResolvedValue(order)
  const refresh = vi.spyOn(cartPayments, 'refresh').mockResolvedValue({ ...order, status: 'closed' })
  const onClose = vi.fn()
  const client = new QueryClient()
  const view = render(
    <QueryClientProvider client={client}>
      <MemoryRouter future={{ v7_startTransition: true, v7_relativeSplatPath: true }}>
        <CartPaymentDialog orderId={order.order_id} returned={false} onClose={onClose} />
      </MemoryRouter>
    </QueryClientProvider>,
  )

  try {
    expect(await screen.findByText('取消处理中')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '确认并前往支付宝' })).toBeNull()
    expect(screen.queryByRole('button', { name: '取消订单' })).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: '查询支付结果' }))
    expect(await screen.findByText('已关闭')).toBeInTheDocument()
    expect(refresh).toHaveBeenCalledWith(order.order_id)
    expect(onClose).not.toHaveBeenCalled()
  } finally {
    view.unmount()
    client.clear()
    get.mockRestore()
    refresh.mockRestore()
  }
})
