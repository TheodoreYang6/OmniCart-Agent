"""Specification choices carried between turns."""

from datetime import datetime, timedelta, timezone
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, Field, ValidationError


class PendingOption(BaseModel):
    id: str
    label: str


class PendingSelection(BaseModel):
    selection_id: str = Field(default_factory=lambda: uuid4().hex)
    source: Literal["cart", "purchase"]
    product_id: str
    title: str = ""
    quantity: int = Field(ge=1, le=99)
    options: list[PendingOption] = Field(default_factory=list)
    expires_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc) + timedelta(minutes=15))

    @classmethod
    def read(cls, snapshot: dict) -> "PendingSelection | None":
        raw = snapshot.get("pending_selection")
        if not raw:
            if snapshot.get("pending_purchase"):
                raw = {"source": "purchase", **snapshot["pending_purchase"]}
            elif snapshot.get("pending_sku_product"):
                raw = {"source": "cart", "selection_id": "", "quantity": 1, **snapshot["pending_sku_product"]}
        if not raw:
            return None
        try:
            pending = cls.model_validate(raw)
        except ValidationError:
            return None
        expiry = pending.expires_at
        if expiry.tzinfo is None:
            expiry = expiry.replace(tzinfo=timezone.utc)
        return pending if expiry > datetime.now(timezone.utc) else None

    def snapshot_update(self) -> dict:
        return {"pending_selection": self.model_dump(mode="json")}


CLEAR_PENDING_SELECTION = {"pending_selection": None, "pending_sku_product": None, "pending_purchase": None}
