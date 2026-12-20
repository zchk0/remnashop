"""Provider-managed Platega checkout, consent and renewal."""

from datetime import datetime
from typing import Any, Optional
from uuid import UUID

from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db.base import BaseSql

OPEN = frozenset({"CREATING", "UNKNOWN", "PENDING", "ACTIVE", "PAST_DUE", "CANCELING"})


class PlategaCharge(BaseSql):
    __tablename__ = "platega_charges"
    __table_args__ = ({"schema": "tobevpn"},)

    payment_id: Mapped[UUID] = mapped_column(primary_key=True)
    mandate_id: Mapped[UUID]


class PlategaMandate(BaseSql):
    __tablename__ = "platega_mandates"
    __table_args__ = ({"schema": "tobevpn"},)

    id: Mapped[UUID] = mapped_column(primary_key=True)
    user_id: Mapped[Optional[int]]
    subscription_id: Mapped[Optional[int]]
    merchant_id: Mapped[str]
    provider_id: Mapped[Optional[UUID]]
    status: Mapped[str]
    terms: Mapped[dict[str, Any]] = mapped_column(JSONB)
    checkout_url: Mapped[Optional[str]]
    created_at: Mapped[datetime]
    accepted_at: Mapped[Optional[datetime]]
    cancelled_at: Mapped[Optional[datetime]]
    next_charge_at: Mapped[Optional[datetime]]
    first_charge_id: Mapped[Optional[UUID]]
