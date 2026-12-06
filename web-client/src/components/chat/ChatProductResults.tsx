import { useCallback, useId, useLayoutEffect, useRef, useState } from 'react'
import { ChevronDown, ChevronLeft, ChevronRight, ChevronUp } from 'lucide-react'
import type { DecisionResult, Product } from '@/api/types'
import { ProductCard } from '@/components/product/ProductCard'
import { cn } from '@/lib/utils'

interface ChatProductResultsProps {
  products: Product[]
  decisions: DecisionResult[]
  onProductClick?: (productId: string) => void
  onAddToCart?: (product: { product_id: string }) => void
  onAskAgent?: (productId: string, title: string) => void
}

export function ChatProductResults({ products, decisions, onProductClick, onAddToCart, onAskAgent }: ChatProductResultsProps) {
  const id = useId()
  const rowRef = useRef<HTMLOListElement>(null)
  const scrollPosition = useRef(0)
  const [expanded, setExpanded] = useState(false)
  const [ends, setEnds] = useState({ start: true, end: true })

  const checkEnds = useCallback(() => {
    const row = rowRef.current
    if (!row) return
    const start = row.scrollLeft < 2
    const end = row.scrollWidth - row.clientWidth - row.scrollLeft < 2
    setEnds((previous) => previous.start === start && previous.end === end ? previous : { start, end })
  }, [])

  useLayoutEffect(() => {
    const row = rowRef.current
    if (expanded || !row) return
    row.scrollLeft = scrollPosition.current
    const resize = new ResizeObserver(checkEnds)
    resize.observe(row)
    return () => resize.disconnect()
  }, [expanded, checkEnds])

  function movePage(direction: -1 | 1) {
    const row = rowRef.current
    if (!row) return
    const reduceMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches
    row.scrollBy({ left: direction * row.clientWidth, behavior: reduceMotion ? 'auto' : 'smooth' })
  }

  const byProduct = new Map(decisions.map((decision) => [decision.product_id, decision]))
  return (
    <section aria-label="推荐商品" className="min-w-0">
      <div className="mb-2 flex items-center justify-between gap-2">
        <p className="text-xs font-medium text-ink-muted">{products.length} 款商品</p>
        <div className="flex items-center gap-1.5">
          {!expanded && (!ends.start || !ends.end) && (
            <>
              <button type="button" aria-label="上一组商品" aria-controls={id} disabled={ends.start}
                onClick={() => movePage(-1)} className="grid size-8 place-items-center rounded-md text-ink-soft hover:bg-[var(--surface-variant)] disabled:opacity-40">
                <ChevronLeft size={17} aria-hidden="true" />
              </button>
              <button type="button" aria-label="下一组商品" aria-controls={id} disabled={ends.end}
                onClick={() => movePage(1)} className="grid size-8 place-items-center rounded-md text-ink-soft hover:bg-[var(--surface-variant)] disabled:opacity-40">
                <ChevronRight size={17} aria-hidden="true" />
              </button>
            </>
          )}
          {products.length > 1 && (
            <button type="button" aria-expanded={expanded} aria-controls={id}
              onClick={() => {
                if (!expanded) scrollPosition.current = rowRef.current?.scrollLeft ?? 0
                setExpanded(!expanded)
              }}
              className="flex min-h-8 items-center gap-1 rounded-md px-2 text-xs font-medium text-brand-600 hover:bg-brand-500/10 dark:text-brand-300">
              {expanded ? <>收起 <ChevronUp size={14} aria-hidden="true" /></> : <>查看全部 <ChevronDown size={14} aria-hidden="true" /></>}
            </button>
          )}
        </div>
      </div>
      <ol id={id} ref={rowRef} onScroll={expanded ? undefined : checkEnds} aria-label={expanded ? '全部推荐商品' : '横向推荐商品'}
        className={cn('grid min-w-0 gap-2.5', expanded ? 'grid-cols-1' : [
          'auto-cols-[86%] grid-flow-col snap-x snap-mandatory overflow-x-auto overscroll-x-contain pb-2',
          'sm:auto-cols-[calc((100%_-_0.625rem)/2)] lg:auto-cols-[calc((100%_-_1.25rem)/3)]',
        ])}>
        {products.map((product, index) => (
          <li key={product.product_id} className="relative min-w-0 snap-start">
            <ProductCard
              className="h-full"
              product={product}
              decision={byProduct.get(product.product_id)}
              showDecisionMeta={expanded}
              variant={expanded ? 'chat-list' : 'chat-compact'}
              onClick={onProductClick ? () => onProductClick(product.product_id) : undefined}
              onAddToCart={onAddToCart ? () => onAddToCart({ product_id: product.product_id }) : undefined}
              onAskAgent={onAskAgent ? () => onAskAgent(product.product_id, product.title) : undefined}
            />
            {products.length > 1 && (
              <span className="pointer-events-none absolute left-1.5 top-1.5 rounded-md bg-slate-950/75 px-1.5 py-0.5 text-[10px] font-medium text-white">第 {index + 1} 款</span>
            )}
          </li>
        ))}
      </ol>
    </section>
  )
}
