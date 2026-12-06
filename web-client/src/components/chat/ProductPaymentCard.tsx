import { useEffect, useRef, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { ArrowUpRight } from 'lucide-react'
import { alipayCheckoutUrl, cartPayments } from '@/api/cartPayments'
import type { ProductPaymentPayload } from '@/api/types'
import { ProductImage } from '@/components/ui/ProductImage'
import { formatPrice } from '@/lib/utils'
import { useAuthStore } from '@/store/authStore'

const labels = {
  quoted: '待确认', pending: '待付款', paid: '支付成功', closed: '已关闭',
  refunded: '已退款', partially_refunded: '部分退款',
}

export function ProductPaymentCard({ initial }: { initial: ProductPaymentPayload }) {
  const userId = useAuthStore((state) => state.userId)
  const [orderId, setOrderId] = useState(initial.order_id)
  const [launchError, setLaunchError] = useState('')
  const popup = useRef<Window | null>(null)
  const queryClient = useQueryClient()
  const key = ['cart-payment', userId, orderId]
  const query = useQuery({
    queryKey: key, queryFn: () => cartPayments.get(orderId), enabled: Boolean(userId), retry: false,
    refetchInterval: (current) => current.state.data?.status === 'pending' ? 5000 : false,
  })
  const order = query.data
  const operation = useMutation({
    mutationFn: (method: 'confirm' | 'refresh' | 'requote' | 'demoPay' | 'cancel') => cartPayments[method](orderId),
    onSuccess: (data, method) => {
      if (useAuthStore.getState().userId !== userId) {
        popup.current?.close()
        popup.current = null
        return
      }
      queryClient.setQueryData(['cart-payment', userId, data.order_id], data)
      void queryClient.invalidateQueries({ queryKey: ['active-cart-payment', userId] })
      if (method === 'requote') setOrderId(data.order_id)
      if (method !== 'confirm') return
      const url = alipayCheckoutUrl(data.checkout_url)
      const target = popup.current
      popup.current = null
      if (url) {
        if (target && !target.closed) target.location.replace(url)
        else if (order?.local_query_only) setLaunchError('浏览器拦截了付款窗口。允许弹窗后再试。')
        else window.location.assign(url)
      } else {
        target?.close()
      }
    },
    onError: () => {
      popup.current?.close()
      popup.current = null
    },
  })
  const { mutate, isPending } = operation
  useEffect(() => {
    if (!order?.local_query_only || order.status !== 'pending' || isPending) return
    const refresh = () => mutate('refresh')
    window.addEventListener('focus', refresh)
    return () => window.removeEventListener('focus', refresh)
  }, [isPending, mutate, order?.local_query_only, order?.status])
  const confirm = () => {
    setLaunchError('')
    if (order?.local_query_only) {
      const tab = window.open('about:blank', '_blank')
      if (!tab) {
        setLaunchError('请允许此页打开付款窗口，再点一次。')
        return
      }
      tab.opener = null
      popup.current = tab
    }
    operation.mutate('confirm')
  }
  const item = order?.items[0] ?? initial.item
  const address = order?.address
  const mode = order?.mode ?? initial.mode
  const review = order && !order.expired && !order.cancel_requested
    && (order.status === 'quoted' || (order.status === 'pending' && mode !== 'demo'))
  const requote = order && (order.status === 'closed' || (order.status === 'quoted' && (order.expired || operation.isError)))
  const status = order?.cancel_requested && order.status === 'pending' ? '取消处理中' : order && labels[order.status]
  const buttonClass = 'btn-outline focus-ring disabled:opacity-50'
  const error = launchError || operation.error?.message || query.error?.message

  return (
    <section aria-label="单品支付宝支付" className="max-w-lg overflow-hidden rounded-2xl border border-[var(--line)] bg-[var(--surface)]">
      <div className="flex items-start gap-3 px-4 py-3">
        <ProductImage src={item.image_url} productId={item.product_id} alt="" className="h-12 w-12 shrink-0 rounded-lg" />
        <div className="min-w-0 flex-1">
          <h4 className="text-sm font-medium text-ink">{item.title}</h4>
          <p className="mt-1 text-xs text-ink-muted">{[item.sku_label, String(item.quantity) + ' 件'].filter(Boolean).join(' · ')}</p>
        </div>
      </div>
      <div className="border-t border-[var(--line)] px-4 py-3">
        <div className="flex flex-wrap items-baseline justify-between gap-2">
          <p className="text-sm text-ink-muted">
            {order?.status === 'paid' ? '实付 ' : '应付 '}
            <strong className="text-lg font-semibold tabular-nums text-price">
              {formatPrice((order?.amount_fen ?? initial.amount_fen) / 100, 2)}
            </strong>
          </p>
          <p role="status" className="text-xs font-medium text-ink-soft">{status ?? (query.isFetching ? '正在核对订单…' : '')}</p>
        </div>
        {mode !== 'production' && <p className="text-xs text-ink-muted">{mode === 'sandbox' ? '支付宝沙箱 · 无实际扣款' : '本地演示 · 无实际扣款'}</p>}
        {order && <p className="mt-1 text-xs text-ink-muted">{address?.detail
          ? [address.province, address.city, address.district, address.detail].filter(Boolean).join(' ')
          : '数字凭证 · 无需收货地址'}</p>}
        {order?.trade_no && <p className="mt-1 break-all text-xs text-ink-soft">支付宝交易号 {order.trade_no}</p>}
        {error && <p role="alert" className="mt-2 text-xs text-ink-soft">{error}</p>}
        {order && (
          <div className="mt-3 flex flex-wrap gap-2 text-xs">
            {review && <button type="button" className="btn-primary focus-ring disabled:opacity-50"
              disabled={operation.isPending} onClick={confirm}>
              {mode === 'demo' ? '确认演示支付' : <>确认并前往支付宝 <ArrowUpRight size={13} aria-hidden="true" /></>}
            </button>}
            {order.status === 'pending' && mode === 'demo' && <button type="button" className={buttonClass}
              disabled={operation.isPending} onClick={() => operation.mutate('demoPay')}>模拟付款</button>}
            {order.status === 'pending' && mode !== 'demo' && <button type="button" className={buttonClass}
              disabled={operation.isPending} onClick={() => operation.mutate('refresh')}>查询支付结果</button>}
            {requote && <button type="button" className={buttonClass}
              disabled={operation.isPending} onClick={() => operation.mutate('requote')}>重新报价</button>}
            {(order.status === 'quoted' || order.status === 'pending') && !order.cancel_requested &&
              <button type="button" className={buttonClass}
                disabled={operation.isPending} onClick={() => operation.mutate('cancel')}>取消订单</button>}
          </div>
        )}
      </div>
    </section>
  )
}
