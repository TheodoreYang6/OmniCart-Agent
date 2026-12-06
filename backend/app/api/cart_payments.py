"""Authenticated web entry points for cart quotes and payment status."""

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field, model_validator
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.report_payments import ConfirmRequest, OrderId, _session, _user
from app.core.config import settings
from app.core.identity import Actor
from app.models.report_order import ReportOrderModel
from app.models.conversation import ConversationModel
from app.services.cart_payment import DirectPurchase
from app.services.checkout_payment import (
    cart_provider, confirm_cart, pending_cart_cancellations, pending_cart_payment, quote_cart,
)
from app.services.payment_settlement import _demo_pay, _expired, _order, _refresh, fulfillment_status

router = APIRouter(prefix="/api/cart-payments", tags=["cart payments"])


class CartQuoteRequest(BaseModel):
    item_ids: list[str] = Field(default_factory=list, max_length=100)
    purchase: DirectPurchase | None = None

    @model_validator(mode="after")
    def validate_selection(self):
        if self.purchase is not None and "item_ids" in self.model_fields_set:
            raise ValueError("purchase 和 item_ids 只能填写一个")
        return self


def _view(order: ReportOrderModel) -> dict:
    refunded = order.refunded_fen or 0
    return {
        "order_id": order.order_id, "amount_fen": order.amount_fen, "status": fulfillment_status(order), "refunded_fen": refunded,
        "mode": order.environment, "expired": _expired(order),
        "cancel_requested": order.cancel_requested, "conversation_id": order.conversation_id,
        "items": order.report["items"], "address": order.report["address"],
        "direct_purchase": "purchase" in order.report,
        "local_query_only": order.environment == "production" and settings.alipay_local_query_only,
        "trade_no": order.trade_no if order.status == "paid" else None,
    }


@router.get("/service")
async def service(response: Response):
    response.headers["Cache-Control"] = "no-store"
    try:
        cart_provider()
        enabled = settings.use_postgres
    except HTTPException:
        enabled = False
    return {"enabled": enabled, "mode": settings.report_payment_mode, "can_view_orders": settings.use_postgres}


@router.get("/active")
async def active(response: Response, actor: Actor = Depends(_user), session: AsyncSession = Depends(_session)):
    response.headers["Cache-Control"] = "private, no-store"
    order = await pending_cart_payment(session, actor.user_id)
    if order is None or order.cancel_requested or (
        order.environment == "demo" and (settings.report_payment_mode != "demo" or _expired(order))
    ):
        return None
    return _view(order)


@router.get("/cancellations")
async def cancellations(response: Response, actor: Actor = Depends(_user), session: AsyncSession = Depends(_session)):
    response.headers["Cache-Control"] = "private, no-store"
    return [
        {
            "order_id": order.order_id, "amount_fen": order.amount_fen,
            "first_item_title": order.report["items"][0]["title"], "item_count": len(order.report["items"]),
        }
        for order in await pending_cart_cancellations(session, actor.user_id)
    ]


@router.post("/orders", status_code=201)
async def quote(req: CartQuoteRequest, response: Response, actor: Actor = Depends(_user),
                session: AsyncSession = Depends(_session)):
    response.headers["Cache-Control"] = "private, no-store"
    return _view(await quote_cart(session, actor.user_id, req.item_ids, purchase=req.purchase))


@router.get("/orders/{order_id}")
async def status(order_id: OrderId, response: Response, actor: Actor = Depends(_user),
                 session: AsyncSession = Depends(_session)):
    response.headers["Cache-Control"] = "private, no-store"
    return _view(await _order(session, order_id, actor.user_id, kind="cart"))


@router.post("/orders/{order_id}/confirm")
async def confirm(order_id: OrderId, _: ConfirmRequest, response: Response, actor: Actor = Depends(_user),
                  session: AsyncSession = Depends(_session)):
    response.headers["Cache-Control"] = "private, no-store"
    order, checkout_url = await confirm_cart(session, actor.user_id, order_id)
    return {**_view(order), "checkout_url": checkout_url}


@router.post("/orders/{order_id}/refresh")
async def refresh(order_id: OrderId, response: Response, actor: Actor = Depends(_user),
                  session: AsyncSession = Depends(_session)):
    response.headers["Cache-Control"] = "private, no-store"
    return _view(await _refresh(session, order_id, actor.user_id, "cart"))


@router.post("/orders/{order_id}/requote")
async def requote(order_id: OrderId, response: Response, actor: Actor = Depends(_user),
                  session: AsyncSession = Depends(_session)):
    response.headers["Cache-Control"] = "private, no-store"
    order = await _order(session, order_id, actor.user_id, kind="cart")
    if order.status == "pending" and order.environment == "demo" and _expired(order):
        order = await _refresh(session, order_id, actor.user_id, "cart")
    if "purchase" not in order.report or order.status not in {"quoted", "closed"}:
        raise HTTPException(409, "请先核对原单状态，再重新报价")
    if order.status == "closed" and order.environment != "demo":
        order = await _refresh(session, order_id, actor.user_id, "cart")
        if order.status != "closed":
            return _view(order)
    conversation = await session.get(ConversationModel, order.conversation_id) if order.conversation_id else None
    return _view(await quote_cart(
        session, actor.user_id, [], order.chat_session_id,
        conversation_id=conversation.conversation_id if conversation and conversation.user_id == actor.user_id else None,
        purchase=DirectPurchase.model_validate(order.report["purchase"]),
    ))


@router.post("/orders/{order_id}/cancel")
async def cancel(order_id: OrderId, _: ConfirmRequest, response: Response, actor: Actor = Depends(_user),
                 session: AsyncSession = Depends(_session)):
    response.headers["Cache-Control"] = "private, no-store"
    return _view(await _refresh(session, order_id, actor.user_id, "cart", cancel=True))


@router.post("/orders/{order_id}/demo-pay")
async def demo_pay(order_id: OrderId, _: ConfirmRequest, request: Request, response: Response,
                   actor: Actor = Depends(_user), session: AsyncSession = Depends(_session)):
    response.headers["Cache-Control"] = "private, no-store"
    return _view(await _demo_pay(session, request, order_id, actor.user_id, "cart"))
