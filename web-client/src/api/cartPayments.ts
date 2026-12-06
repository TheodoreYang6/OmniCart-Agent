import { request } from './client'
import type { OrderPreviewPayload } from './types'

export interface CartPayment {
  order_id: string
  conversation_id?: string | null
  amount_fen: number
  status: 'quoted' | 'pending' | 'paid' | 'closed' | 'refunded' | 'partially_refunded'
  refunded_fen: number
  mode: 'demo' | 'sandbox' | 'production'
  expired: boolean
  cancel_requested: boolean
  trade_no: string | null
  checkout_url?: string | null
  direct_purchase?: boolean
  local_query_only?: boolean
  items: OrderPreviewPayload['items']
  address: OrderPreviewPayload['address']
}

interface CartPaymentCancellation {
  order_id: string
  amount_fen: number
  first_item_title: string
  item_count: number
}

const base = '/api/cart-payments'
const path = (id: string) => `${base}/orders/${encodeURIComponent(id)}`
const confirmed = { method: 'POST', body: { confirmed: true } }

export const cartPayments = {
  service: () => request<{ enabled: boolean; mode: CartPayment['mode'] | 'disabled'; can_view_orders: boolean }>(`${base}/service`),
  active: () => request<CartPayment | null>(`${base}/active`),
  cancellations: () => request<CartPaymentCancellation[]>(`${base}/cancellations`),
  quote: (item_ids: string[]) => request<CartPayment>(`${base}/orders`, { method: 'POST', body: { item_ids } }),
  get: (id: string) => request<CartPayment>(path(id)),
  confirm: (id: string) => request<CartPayment>(`${path(id)}/confirm`, confirmed),
  refresh: (id: string) => request<CartPayment>(`${path(id)}/refresh`, { method: 'POST' }),
  requote: (id: string) => request<CartPayment>(`${path(id)}/requote`, { method: 'POST' }),
  cancel: (id: string) => request<CartPayment>(`${path(id)}/cancel`, confirmed),
  demoPay: (id: string) => request<CartPayment>(`${path(id)}/demo-pay`, confirmed),
}

export function alipayCheckoutUrl(value?: string | null): string | null {
  if (!value) return null
  try {
    const url = new URL(value)
    if (
      (url.origin === 'https://openapi.alipay.com' || url.origin === 'https://openapi-sandbox.dl.alipaydev.com')
      && url.pathname === '/gateway.do' && !url.username && !url.password
    ) return value
  } catch {
    return null
  }
  return null
}
