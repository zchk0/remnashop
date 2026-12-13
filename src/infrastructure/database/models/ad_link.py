from decimal import Decimal

from sqlalchemy import CheckConstraint, ForeignKey, Numeric, String, text
from sqlalchemy.orm import Mapped, mapped_column

from src.core.enums import Currency

from .base import BaseSql
from .timestamp import TimestampMixin


class AdLink(BaseSql, TimestampMixin):
    __tablename__ = "ad_links"

    __table_args__ = (
        CheckConstraint("cost >= 0", name="ad_cost_nonnegative"),
        CheckConstraint("revenue_share_percent BETWEEN 0 AND 100", name="ad_share_range"),
    )

    cost: Mapped[Decimal] = mapped_column(Numeric(14, 2), server_default="0")
    cost_currency: Mapped[Currency] = mapped_column(server_default="RUB")
    revenue_share_percent: Mapped[Decimal] = mapped_column(Numeric(5, 2), server_default="0")
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(128), index=True)
    code: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    promocode_id: Mapped[int | None] = mapped_column(
        ForeignKey("promocodes.id", ondelete="SET NULL")
    )
    is_active: Mapped[bool] = mapped_column(default=True, server_default=text("true"))
    allow_bot: Mapped[bool] = mapped_column(default=True, server_default=text("true"))
    allow_webcabinet: Mapped[bool] = mapped_column(default=True, server_default=text("true"))
