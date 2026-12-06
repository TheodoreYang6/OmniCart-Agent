"""Cart payment tools reserved for explicit requests in the chat transport."""

from functools import lru_cache

from fastapi import HTTPException

from app.context.conversation_assembler import _display_product_name
from app.core.database import get_session_sync
from app.framework.tools import Tool, ToolContext, ToolRegistry, ToolResult, ToolSpec
from app.models.product import ProductModel
from app.services.cart_payment import DirectPurchase, purchase_unit_price, sku_label
from app.services.checkout_payment import chat_cart_payment, chat_payment_candidates, confirm_cart, quote_cart
from app.services.checkout_service import order_preview_card
from app.services.payment_settlement import _expired, _order, _refresh, fulfillment_status

QUOTE = "order.cart_payment_quote"
CONFIRM = "order.cart_payment_confirm"
STATUS = "order.cart_payment_status"
OPEN = "order.cart_payment_open"

_SETTLED_MESSAGES = {
    "paid": "已确认付款成功，购物订单已保存。",
    "partially_refunded": "支付宝已确认这笔订单部分退款。",
    "refunded": "支付宝已确认这笔订单全额退款。",
}


def _factory(ctx: ToolContext):
    factory = get_session_sync()
    if not factory or not ctx.user_id:
        raise HTTPException(503, "购物车支付服务暂不可用")
    if not ctx.session_id or len(ctx.session_id) > 64:
        raise HTTPException(422, "请打开当前对话后重新发起结算")
    return factory


def _route(order) -> str:
    return f"cart?payment={order.order_id}"


def _view_action(order, label="查看购物车支付") -> dict:
    return {"type": "quick_reply", "label": label, "route": _route(order)}


class CartPaymentQuote(Tool):
    spec = ToolSpec(name=QUOTE, category="order", permission="write", llm_exposed=False,
                    description="为当前购物车选中商品生成支付报价")

    async def run(self, ctx: ToolContext, cart_item_id: str = "", purchase: dict | None = None,
                  selection_id: str = "") -> ToolResult:
        try:
            async with _factory(ctx)() as session:
                direct = DirectPurchase.model_validate(purchase) if purchase else None
                if direct and not direct.sku_id:
                    product = await session.get(ProductModel, direct.product_id)
                    skus = [sku for sku in ((product.skus or []) if product else []) if sku.get("sku_id")]
                    if len(skus) > 1:
                        choices = [
                            {"sku_id": sku["sku_id"], "label": sku_label(sku),
                             "price": float(purchase_unit_price(product, sku))}
                            for sku in skus
                        ]
                        name = _display_product_name({"title": product.title, "brand": product.brand})
                        return ToolResult(
                            message="选好规格后，我帮你核对这件商品的订单。",
                            data={
                                "pending_purchase": {**direct.model_dump(), "title": name, "options": [
                                    {"id": choice["sku_id"], "label": choice["label"]} for choice in choices
                                ]},
                                "shop_card": {"kind": "sku_picker", "payload": {
                                    "product_id": direct.product_id, "title": name,
                                    "brand": product.brand, "quantity": direct.quantity,
                                    "image_url": f"/api/products/{direct.product_id}/image" if product.image_path else "",
                                    "skus": choices,
                                }},
                            },
                            actions=[{"type": "quick_reply", "sku_id": choice["sku_id"],
                                      "label": f"选购规格：{choice['label']}"} for choice in choices],
                        )
                order = await quote_cart(
                    session, ctx.user_id, [cart_item_id] if cart_item_id else [], ctx.session_id,
                    conversation_id=ctx.conversation_id or None, purchase=direct, targeted=bool(cart_item_id),
                    selection_id=selection_id,
                )
        except HTTPException as exc:
            actions = [{"type": "address_form", "label": "填写收货地址"}] if exc.detail == "请先填写收货地址" else []
            return ToolResult(ok=False, message=str(exc.detail), actions=actions)
        status = fulfillment_status(order)
        if status in _SETTLED_MESSAGES:
            return ToolResult(message=_SETTLED_MESSAGES[status], actions=[_view_action(order, "查看付款结果")])

        if "purchase" in order.report:
            return ToolResult(
                message="请核对这件商品，确认后前往支付宝。",
                data={"shop_card": {"kind": "product_payment", "payload": {
                    "order_id": order.order_id, "item": order.report["items"][0],
                    "amount_fen": order.amount_fen, "mode": order.environment,
                }}},
            )

        address = {**order.report["address"]}
        if address.get("phone"):
            address["phone"] = "****" + address["phone"][-4:]
        card, _, _, _ = order_preview_card(order.report["items"], address)
        total = f"{order.amount_fen / 100:.2f}"
        message = f"这笔订单应付 ¥{total}。请核对商品和收货地址，再前往支付宝付款。"
        if order.status == "pending" and order.conversation_id != ctx.conversation_id:
            message = f"你已有一笔待付款订单，应付 ¥{total}。请先查看这笔订单。"
        return ToolResult(message=message, data={"shop_card": card}, actions=[{
            "type": "cart_payment_review", "label": "核对并支付", "order_id": order.order_id,
        }])


class CartPaymentConfirm(Tool):
    spec = ToolSpec(name=CONFIRM, category="order", permission="order", llm_exposed=False,
                    description="在用户明确确认后打开当前对话订单的支付宝收银台")

    async def run(self, ctx: ToolContext) -> ToolResult:
        try:
            async with _factory(ctx)() as session:
                order = await chat_cart_payment(session, ctx.user_id, ctx.session_id, ctx.conversation_id)
                order, url = await confirm_cart(session, ctx.user_id, order.order_id)
        except HTTPException as exc:
            return ToolResult(ok=False, message=str(exc.detail))
        status = fulfillment_status(order)
        if status in _SETTLED_MESSAGES:
            return ToolResult(message=_SETTLED_MESSAGES[status], actions=[_view_action(order, "查看付款结果")])
        if url:
            action = {"type": "cart_payment_handoff", "label": "前往支付宝付款", "checkout_url": url}
            return ToolResult(message="已打开这笔订单的支付宝支付入口，请在支付宝完成付款。",
                              actions=[action, _view_action(order, "查看付款结果")])
        return ToolResult(message="演示订单已确认。打开购物车支付页可模拟付款。",
                          actions=[_view_action(order, "打开演示收银台")])


class CartPaymentOpen(Tool):
    spec = ToolSpec(name=OPEN, category="order", llm_exposed=False,
                    description="打开当前对话的购物车支付确认页")

    async def run(self, ctx: ToolContext, order_id: str = "") -> ToolResult:
        try:
            async with _factory(ctx)() as session:
                order = (await _order(session, order_id, ctx.user_id, kind="cart") if order_id else
                         await chat_cart_payment(session, ctx.user_id, ctx.session_id, ctx.conversation_id))
        except HTTPException as exc:
            return ToolResult(ok=False, message=str(exc.detail))
        return ToolResult(message="请在支付弹窗核对商品、地址和金额后确认。",
                          actions=[_view_action(order, "支付宝支付")])


class CartPaymentStatus(Tool):
    spec = ToolSpec(name=STATUS, category="order", llm_exposed=False, timeout_ms=12000,
                    description="读取并核验当前对话中的购物车付款结果")

    async def run(self, ctx: ToolContext, order_id: str = "") -> ToolResult:
        try:
            async with _factory(ctx)() as session:
                if order_id:
                    order = await _order(session, order_id, ctx.user_id, kind="cart")
                else:
                    candidates = await chat_payment_candidates(session, ctx.user_id, ctx.session_id, ctx.conversation_id)
                    if not candidates:
                        return ToolResult(ok=False, message="没有找到可核验的支付订单。")
                    if len(candidates) > 1:
                        return ToolResult(message="你想查询哪一笔支付？", data={"needs_selection": True}, actions=[
                            {"type": "payment_status_option", "order_id": item.order_id,
                             "label": f'{item.report["items"][0]["title"][:32]} · ¥{item.amount_fen / 100:.2f} · 尾号 {item.order_id[-6:]}'}
                            for item in candidates
                        ])
                    order = candidates[0]
                order = await _refresh(session, order.order_id, ctx.user_id, "cart")
        except HTTPException as exc:
            return ToolResult(ok=False, message=str(exc.detail))
        messages = {
            **_SETTLED_MESSAGES,
            "quoted": "购物车订单等待确认，请打开支付页核对后确认。",
            "pending": "这笔订单还在等待支付宝确认，请查看支付状态。",
            "closed": "这笔支付订单已关闭，可以重新发起购物车结算。",
        }
        message = messages[fulfillment_status(order)]
        if order.status == "pending" and order.cancel_requested:
            message = "这笔订单正在取消，等待支付宝确认。你可以打开订单查询支付结果。"
        elif order.status == "pending" and _expired(order):
            message = "这笔订单的支付链接已过期，请查询支付宝账单并核对订单状态。"
        return ToolResult(message=message, actions=[_view_action(order, "查看付款结果")])


@lru_cache(maxsize=1)
def cart_payment_tools() -> ToolRegistry:
    registry = ToolRegistry(kind="tool")
    registry.register_all([CartPaymentQuote(), CartPaymentConfirm(), CartPaymentOpen(), CartPaymentStatus()])
    return registry
