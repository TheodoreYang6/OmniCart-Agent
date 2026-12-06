import { useEffect, useId, useState } from 'react'
import { Check, ChevronRight } from 'lucide-react'
import type { ChatAction, SkuPickerPayload, SkuSelectionUpdate } from '@/api/types'
import { ProductImage } from '@/components/ui/ProductImage'
import { cn, formatPrice } from '@/lib/utils'

interface SkuPickerProps {
  payload: SkuPickerPayload
  selection?: SkuSelectionUpdate
  busy?: boolean
  onActionClick?: (action: ChatAction) => void
}

export function SkuPicker({ payload, selection, busy, onActionClick }: SkuPickerProps) {
  const headingId = useId()
  const expiresAt = payload.expires_at ? Date.parse(payload.expires_at) : NaN
  const [expired, setExpired] = useState(() => expiresAt <= Date.now())

  useEffect(() => {
    if (!Number.isFinite(expiresAt) || selection) return
    const timer = window.setTimeout(() => setExpired(true), Math.max(0, expiresAt - Date.now()))
    return () => window.clearTimeout(timer)
  }, [expiresAt, selection])

  const labelParts = payload.skus.map(({ label }) => label.split(' · '))
  const common = labelParts.length > 1 ? labelParts[0].filter((part) =>
    labelParts.every((parts) => parts.length > 1 && parts.includes(part)),
  ) : []
  const selectedSku = selection?.sku_id !== undefined
  const stateLabel = selectedSku ? '已选规格' : selection ? '本次选择已结束' : expired ? '规格选择已过期' : '选择规格'
  const purchase = payload.source === 'purchase'

  return (
    <section aria-labelledby={headingId} className="w-full max-w-xl rounded-2xl border border-[var(--card-border)] bg-[var(--surface)] p-3.5 sm:p-4">
      <div className="flex items-center gap-3">
        <ProductImage src={payload.image_url} productId={payload.product_id} className="h-12 w-12 shrink-0" />
        <div className="min-w-0 flex-1">
          <h3 id={headingId} className="text-sm font-semibold text-ink">{stateLabel}</h3>
          <p className="mt-0.5 line-clamp-2 text-xs leading-relaxed text-ink-soft" title={payload.title}>{payload.title}</p>
        </div>
        {payload.quantity && payload.quantity > 1 ? (
          <span className="shrink-0 text-xs tabular-nums text-ink-muted">{payload.quantity} 件</span>
        ) : null}
      </div>
      {common.length > 0 && <p className="mt-3 text-xs text-ink-muted">{common.join(' · ')}</p>}
      <div className="mt-2 grid grid-cols-1 gap-2 sm:grid-cols-3">
        {payload.skus.map((sku, index) => {
          const label = labelParts[index].filter((part) => !common.includes(part)).join(' · ') || sku.label
          const picked = selectedSku && selection.sku_id === sku.sku_id
          return (
            <button
              key={sku.sku_id}
              type="button"
              disabled={Boolean(selection) || expired || busy || !onActionClick}
              onClick={() => onActionClick?.({
                type: payload.selection_id ? 'sku_selection' : 'sku_option',
                selection_id: payload.selection_id,
                selection_option: sku.selection_option ?? `s${index + 1}`,
                product_id: payload.product_id,
                sku_id: sku.sku_id,
                quantity: payload.quantity,
                label: sku.label,
              })}
              className={cn(
                'flex min-h-12 min-w-0 items-center gap-2 rounded-lg border px-3 py-2 text-left transition sm:flex-wrap sm:gap-y-0.5',
                picked ? 'border-brand-400 bg-brand-500/10 text-ink' : 'border-[var(--field-border)] text-ink-soft enabled:hover:border-brand-400 enabled:hover:bg-brand-500/5',
                !picked && (selection || expired) && 'opacity-60',
              )}
            >
              <span className="min-w-0 grow break-words text-sm font-medium">{label}</span>
              <span className="shrink-0 text-sm font-semibold tabular-nums text-ink">
                {formatPrice(sku.price)}
                {payload.quantity && payload.quantity > 1 ? <span className="text-[10px] font-normal text-ink-muted"> / 件</span> : null}
              </span>
              {picked ? <Check size={15} className="shrink-0 text-brand-500" aria-label="已选" />
                : !selection && !expired && <ChevronRight size={14} className="shrink-0 text-ink-muted sm:hidden" aria-hidden="true" />}
            </button>
          )
        })}
      </div>
      {expired && !selection && <p className="mt-2 text-xs text-ink-muted">重新在对话中发起{purchase ? '购买' : '加购'}即可选规格。</p>}
    </section>
  )
}
