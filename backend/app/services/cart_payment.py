"""Price and fulfill a cart snapshot within the payment transaction."""

from datetime import datetime, timezone
from decimal import Decimal
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from app.models.address import AddressModel
from app.models.cart_item import CartItemModel
from app.models.order import OrderModel
from app.models.product import ProductModel
from app.models.report_order import ReportOrderModel
from app.models.user import UserModel
from app.services.checkout_service import enrich_order_items

PAYMENT_TRIAL_PRODUCT_ID = "omi-payment-trial"


async def lock_buyer(session: AsyncSession, user_id: str) -> None:
    await session.scalar(select(UserModel.user_id).where(UserModel.user_id == user_id).with_for_update())


class DirectPurchase(BaseModel):
    model_config = ConfigDict(extra="forbid")

    product_id: str = Field(min_length=1, max_length=64)
    sku_id: str | None = Field(None, min_length=1, max_length=128)
    quantity: int = Field(1, strict=True, ge=1, le=99)


def sku_label(sku: dict) -> str:
    return " · ".join(str(value) for value in (sku.get("properties") or {}).values()) or sku["sku_id"]


def purchase_unit_price(product: ProductModel, sku: dict | None) -> Decimal:
    sku_price = Decimal(str(sku.get("price") or 0)) if sku else Decimal(0)
    price = (sku_price if sku_price > 0 else Decimal(str(product.base_price))).quantize(Decimal("0.01"))
    if price <= 0:
        raise HTTPException(409, "商品价格无效，请重新选择")
    return price


async def _snapshot(session: AsyncSession, user_id: str, items: list[dict], versions: dict, total: Decimal):
    address = await session.scalar(
        select(AddressModel).where(AddressModel.user_id == user_id)
        .order_by(AddressModel.is_default.desc(), AddressModel.created_at, AddressModel.address_id).limit(1)
    )
    if address is None:
        raise HTTPException(422, "请先填写收货地址")
    if total > Decimal("100000000"):
        raise HTTPException(422, "订单金额超出收银台上限")
    return {
        "items": enrich_order_items(items), "item_versions": versions,
        "address": {
            field: getattr(address, field)
            for field in ("address_id", "name", "phone", "province", "city", "district", "detail")
        },
    }, int(total * 100)


async def snapshot_purchase(session: AsyncSession, user_id: str, purchase: DirectPurchase) -> tuple[dict, int]:
    product = await session.get(ProductModel, purchase.product_id, populate_existing=True)
    if product is None:
        raise HTTPException(409, "商品已不可用，请重新选择")
    skus = [sku for sku in (product.skus or []) if sku.get("sku_id")]
    sku = next((sku for sku in skus if sku["sku_id"] == purchase.sku_id), None)
    if purchase.sku_id is None and len(skus) == 1:
        sku = skus[0]
    if sku is None and (purchase.sku_id is not None or skus):
        raise HTTPException(409, "请先选择有效的商品规格")
    price = purchase_unit_price(product, sku)
    resolved = purchase.model_copy(update={"sku_id": sku["sku_id"] if sku else None})
    items = [{
        "product_id": product.product_id, "sku_id": resolved.sku_id, "sku_label": sku_label(sku) if sku else "",
        "title": product.title, "brand": product.brand, "price": float(price), "quantity": purchase.quantity,
    }]
    if product.product_id == PAYMENT_TRIAL_PRODUCT_ID:
        if purchase.quantity != 1 or price != Decimal("0.01"):
            raise HTTPException(409, "支付体验凭证为单件 ¥0.01，请重新报价")
        snapshot, amount = {"items": enrich_order_items(items), "item_versions": {}, "address": {}}, 1
    else:
        snapshot, amount = await _snapshot(session, user_id, items, {}, price * purchase.quantity)
    snapshot["purchase"] = resolved.model_dump()
    return snapshot, amount


async def snapshot_cart(session: AsyncSession, user_id: str, item_ids: list[str], *, targeted: bool = False) -> tuple[dict, int]:
    statement = (
        select(CartItemModel, ProductModel)
        .outerjoin(ProductModel, ProductModel.product_id == CartItemModel.product_id)
        .where(CartItemModel.user_id == user_id)
        .order_by(CartItemModel.cart_item_id)
    )
    if item_ids:
        statement = statement.where(CartItemModel.cart_item_id.in_(item_ids))
    if not targeted or not item_ids:
        statement = statement.where(CartItemModel.selected.is_(True))
    rows = (await session.execute(statement)).all()
    if not rows or (item_ids and len(rows) != len(set(item_ids))):
        raise HTTPException(409, "请重新选择要结算的商品")

    total = Decimal(0)
    items = []
    item_versions = {}
    for item, product in rows:
        if product is None or item.quantity < 1:
            raise HTTPException(409, "购物车商品已变更，请重新选择")
        sku = None
        if item.sku_id:
            sku = next((entry for entry in (product.skus or []) if entry.get("sku_id") == item.sku_id), None)
            if sku is None:
                raise HTTPException(409, "商品规格已变更，请重新选择")
        price = purchase_unit_price(product, sku)
        total += price * item.quantity
        items.append({
            "cart_item_id": item.cart_item_id, "product_id": product.product_id, "sku_id": item.sku_id,
            "sku_label": item.sku_label, "title": product.title, "brand": product.brand,
            "price": float(price), "quantity": item.quantity, "image_url": item.image_url,
        })
        item_versions[item.cart_item_id] = item.updated_at.isoformat() if item.updated_at else None
    snapshot, amount = await _snapshot(session, user_id, items, item_versions, total)
    if targeted:
        snapshot["targeted"] = True
    return snapshot, amount


async def fulfill_cart(session: AsyncSession, payment: ReportOrderModel) -> None:
    """Create the paid order and remove only the unchanged rows that were paid for."""
    snapshot = payment.report
    session.add(OrderModel(
        order_id=payment.order_id, user_id=payment.user_id, items=snapshot["items"],
        shipping_address=snapshot["address"], total_price=payment.amount_fen / 100,
        status="paid", created_at=payment.paid_at or datetime.now(timezone.utc),
    ))
    for cart_id, version in snapshot["item_versions"].items():
        previous = datetime.fromisoformat(version) if version else None
        await session.execute(delete(CartItemModel).where(
            CartItemModel.user_id == payment.user_id, CartItemModel.cart_item_id == cart_id,
            CartItemModel.updated_at == previous,
        ))
