"""Create and confirm an authoritative cart payment quote."""

import logging
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import and_, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models.conversation import ConversationModel
from app.models.report_order import ReportOrderModel
from app.services.cart_payment import DirectPurchase, lock_buyer, snapshot_cart, snapshot_purchase
from app.services.chat_pending import CLEAR_PENDING_SELECTION, PendingSelection
from app.services.payment_settlement import _check_provider, _expired, _order, _provider, _refresh

logger = logging.getLogger(__name__)


def cart_provider():
    if settings.report_payment_mode == "production" and not settings.cart_allow_live_payment:
        raise HTTPException(503, "购物车正式收款尚未开通")
    return _provider()


async def pending_cart_payment(session: AsyncSession, user_id: str, *, lock: bool = False):
    statement = select(ReportOrderModel).where(
        ReportOrderModel.kind == "cart", ReportOrderModel.user_id == user_id,
        ReportOrderModel.environment == settings.report_payment_mode,
        ReportOrderModel.status == "pending", ReportOrderModel.cancel_requested.is_(False),
    )
    if lock:
        statement = statement.with_for_update().execution_options(populate_existing=True)
    return await session.scalar(statement)


async def pending_cart_cancellations(session: AsyncSession, user_id: str):
    statement = select(ReportOrderModel).where(
        ReportOrderModel.kind == "cart", ReportOrderModel.user_id == user_id,
        ReportOrderModel.environment == settings.report_payment_mode,
        ReportOrderModel.status == "pending", ReportOrderModel.cancel_requested.is_(True),
    ).order_by(ReportOrderModel.created_at.desc(), ReportOrderModel.order_id)
    return (await session.scalars(statement)).all()


async def _has_overlapping_cancellation(session: AsyncSession, user_id: str, snapshot: dict) -> bool:
    selected = {(item["product_id"], item.get("sku_id")) for item in snapshot["items"]}
    return any(
        (item["product_id"], item.get("sku_id")) in selected
        for order in await pending_cart_cancellations(session, user_id)
        for item in order.report["items"]
    )


_OVERLAP_MESSAGE = "部分选中商品的旧订单正在取消。请在购物车查询旧订单，或取消勾选这些商品后结算其他商品。"


async def chat_cart_payment(session: AsyncSession, user_id: str, chat_session_id: str, conversation_id: str = ""):
    if not chat_session_id or len(chat_session_id) > 64:
        raise HTTPException(422, "请在当前对话里重新发起购物车结算")
    legacy = and_(ReportOrderModel.conversation_id.is_(None), ReportOrderModel.chat_session_id == chat_session_id)
    scope = or_(ReportOrderModel.conversation_id == conversation_id, legacy) if conversation_id else legacy
    order = await session.scalar(
        select(ReportOrderModel).where(
            ReportOrderModel.kind == "cart", ReportOrderModel.user_id == user_id,
            ReportOrderModel.channel == "agent", scope,
        ).order_by(ReportOrderModel.created_at.desc(), ReportOrderModel.order_id.desc()).limit(1)
    )
    if order is None:
        raise HTTPException(409, "当前对话没有待确认的订单，请先说「用支付宝结算购物车」")
    return order


async def chat_payment_candidates(session: AsyncSession, user_id: str, chat_session_id: str, conversation_id: str):
    owned = select(ReportOrderModel).where(
        ReportOrderModel.kind == "cart", ReportOrderModel.user_id == user_id,
        ReportOrderModel.environment == settings.report_payment_mode,
    )
    legacy = and_(ReportOrderModel.conversation_id.is_(None), ReportOrderModel.chat_session_id == chat_session_id)
    scope = or_(ReportOrderModel.conversation_id == conversation_id, legacy) if conversation_id else legacy
    recent = (ReportOrderModel.created_at.desc(), ReportOrderModel.order_id.desc())
    scoped = (await session.scalars(owned.where(scope).order_by(*recent).limit(5))).all()
    if scoped:
        candidates = [order for order in scoped if order.status in {"pending", "paid", "closed"}]
        return candidates or scoped[:1]
    return (await session.scalars(owned.where(
        ReportOrderModel.status.in_(("pending", "paid", "closed")),
    ).order_by(*recent).limit(5))).all()


async def quote_cart(
    session: AsyncSession, user_id: str, item_ids: list[str], chat_session_id: str | None = None, *,
    conversation_id: str | None = None, purchase: DirectPurchase | None = None, targeted: bool = False,
    selection_id: str = "",
):
    provider = cart_provider()
    await lock_buyer(session, user_id)
    if conversation_id and not await session.scalar(select(ConversationModel.conversation_id).where(
        ConversationModel.conversation_id == conversation_id, ConversationModel.user_id == user_id,
    )):
        raise HTTPException(404, "对话不存在，请在当前对话重新发起结算")

    async def lock_selection():
        if not selection_id:
            return None
        conversation = await session.scalar(select(ConversationModel).where(
            ConversationModel.conversation_id == conversation_id, ConversationModel.user_id == user_id,
        ).with_for_update().execution_options(populate_existing=True))
        selection = PendingSelection.read(conversation.context_snapshot or {}) if conversation else None
        if (not selection or not purchase or selection.source != "purchase"
                or selection.selection_id != selection_id or selection.product_id != purchase.product_id
                or selection.quantity != purchase.quantity or purchase.sku_id not in {sku.id for sku in selection.options}):
            raise HTTPException(409, "这张规格卡已失效，请重新发起购买")
        return conversation

    selection_conversation = await lock_selection()

    async def finish_quote(order):
        if selection_conversation:
            selection_conversation.context_snapshot = {
                **selection_conversation.context_snapshot, **CLEAR_PENDING_SELECTION,
            }
        await session.commit()
        return order

    async def snapshot_selection():
        if purchase is not None:
            return await snapshot_purchase(session, user_id, purchase)
        return await snapshot_cart(session, user_id, item_ids, targeted=targeted)

    pending = await pending_cart_payment(session, user_id, lock=True)
    if provider is not None:
        await session.execute(update(ReportOrderModel).where(
            ReportOrderModel.kind == "cart", ReportOrderModel.user_id == user_id,
            ReportOrderModel.environment == "demo", ReportOrderModel.status == "pending",
        ).values(status="closed"))
    snapshot, amount = await snapshot_selection()
    if pending and _expired(pending):
        # Release database locks before calling Alipay. An inconclusive check
        # must leave the old order pending and continue blocking new payments.
        order_id = pending.order_id
        await session.commit()
        pending = await _refresh(session, order_id, user_id, "cart")
        if pending.status == "paid" and _same_purchase(pending.report, snapshot):
            return pending

        # Another checkout may have started while the gateway was being queried.
        await session.commit()
        await lock_buyer(session, user_id)
        selection_conversation = await lock_selection()
        pending = await pending_cart_payment(session, user_id, lock=True)
        snapshot, amount = await snapshot_selection()
    if await _has_overlapping_cancellation(session, user_id, snapshot):
        raise HTTPException(409, _OVERLAP_MESSAGE)
    if pending:
        _check_provider(pending, provider)
        if not _same_purchase(pending.report, snapshot) or pending.amount_fen != amount:
            previous = f"¥{pending.amount_fen / 100:,.2f}"
            current = f"¥{amount / 100:,.2f}"
            raise HTTPException(
                409, f"已有一笔待付款订单（{previous}），与本次选择（{current}）不同。"
                "请先查看旧订单，待订单完成或关闭后再结算当前商品。",
            )
        return await finish_quote(pending)
    now = datetime.now(timezone.utc)
    app_id, seller_id = (provider.app_id, provider.seller_id) if provider else ("", "")
    if conversation_id:
        previous_quote = await session.scalar(select(ReportOrderModel).where(
            ReportOrderModel.user_id == user_id, ReportOrderModel.conversation_id == conversation_id,
            ReportOrderModel.kind == "cart", ReportOrderModel.status == "quoted",
            ReportOrderModel.environment == settings.report_payment_mode, ReportOrderModel.expires_at > now,
            ReportOrderModel.app_id == app_id, ReportOrderModel.seller_id == seller_id,
        ).order_by(ReportOrderModel.created_at.desc(), ReportOrderModel.order_id.desc()).limit(1))
        if previous_quote and previous_quote.report == snapshot and previous_quote.amount_fen == amount:
            return await finish_quote(previous_quote)
    order = ReportOrderModel(
        order_id=uuid4().hex, user_id=user_id, kind="cart", chat_session_id=chat_session_id,
        conversation_id=conversation_id,
        channel="agent" if chat_session_id else "web", environment=settings.report_payment_mode,
        amount_fen=amount, app_id=app_id, seller_id=seller_id,
        status="quoted", report=snapshot, created_at=now, expires_at=now + timedelta(minutes=30),
    )
    session.add(order)
    await finish_quote(order)
    logger.info("Cart payment quoted: %s (%s)", order.order_id, order.environment)
    return order


def _same_purchase(previous: dict, current: dict) -> bool:
    return all(previous.get(field) == current.get(field) for field in ("items", "address", "item_versions", "purchase"))


async def confirm_cart(session: AsyncSession, user_id: str, order_id: str) -> tuple[ReportOrderModel, str | None]:
    await lock_buyer(session, user_id)
    order = await _order(session, order_id, user_id, lock=True, kind="cart")
    if order.status == "paid":
        return order, None
    if order.cancel_requested:
        raise HTTPException(409, "这笔订单已申请取消，请返回购物车重新结算")
    provider = cart_provider()
    _check_provider(order, provider)
    if order.status == "closed" or _expired(order):
        raise HTTPException(409, "报价已过期。若已付款，请先查询这笔订单")
    newly_confirmed = order.status == "quoted"
    if newly_confirmed:
        other = await pending_cart_payment(session, user_id, lock=True)
        if other is not None:
            raise HTTPException(409, "已有一笔待支付订单，请先到购物车查看并处理")
        if await _has_overlapping_cancellation(session, user_id, order.report):
            raise HTTPException(409, _OVERLAP_MESSAGE)
        if "purchase" in order.report:
            live, amount = await snapshot_purchase(session, user_id, DirectPurchase.model_validate(order.report["purchase"]))
        else:
            live, amount = await snapshot_cart(
                session, user_id, list(order.report["item_versions"]), targeted=order.report.get("targeted", False),
            )
        if live != order.report or amount != order.amount_fen:
            raise HTTPException(409, "购物车商品、价格或地址已变更，请重新报价")
        order.status = "pending"

    checkout_url = provider.checkout_url(order) if provider else None
    await session.commit()
    if newly_confirmed:
        logger.info("Cart payment confirmed: %s (%s)", order.order_id, order.environment)
    return order, checkout_url
