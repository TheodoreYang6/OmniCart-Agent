"""Catalog price facts shared by the answer prompt and final rendering."""

import re
from decimal import Decimal, InvalidOperation


def catalog_amount(value) -> Decimal | None:
    try:
        amount = Decimal(str(value))
        return amount if amount.is_finite() and amount > 0 else None
    except (InvalidOperation, ValueError):
        return None


def sku_amount(product: dict, sku: dict) -> Decimal | None:
    return catalog_amount(sku.get("price")) or catalog_amount(product.get("price"))


def format_amount(amount: Decimal) -> str:
    return f"¥{amount:.2f}"


_PRICE_REF = re.compile(r"\[\[\s*价\s*[:：]\s*(\d{1,2})(?:\s*[:：]\s*(\d{1,2}))?\s*\]\]")
_PRICE_PREFIX = re.compile(r"\[\[\s*价\s*[:：]")


def resolve_price_refs(answer: str, cards: list[dict]) -> tuple[str, bool]:
    """Resolve numbered card/SKU references before any text reaches the client."""
    def replace(match: re.Match) -> str:
        card_number = int(match[1])
        if not 1 <= card_number <= len(cards):
            return match[0]
        card = cards[card_number - 1]
        skus = card.get("skus") or []
        if match[2]:
            sku_number = int(match[2])
            if not 1 <= sku_number <= len(skus) or not isinstance(skus[sku_number - 1], dict):
                return match[0]
            amount = sku_amount(card, skus[sku_number - 1])
        else:
            amount = catalog_amount(card.get("price"))
        return format_amount(amount) if amount is not None else match[0]

    resolved = _PRICE_REF.sub(replace, answer)
    return resolved, _PRICE_PREFIX.search(resolved) is None
