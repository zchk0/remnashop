from sqlalchemy import ForeignKey, String, text
from sqlalchemy.orm import Mapped, mapped_column

from .base import BaseSql
from .timestamp import TimestampMixin


class AdLink(BaseSql, TimestampMixin):
    __tablename__ = "ad_links"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(128), index=True)
    code: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    promocode_id: Mapped[int | None] = mapped_column(
        ForeignKey("promocodes.id", ondelete="SET NULL")
    )
    is_active: Mapped[bool] = mapped_column(default=True, server_default=text("true"))
    allow_bot: Mapped[bool] = mapped_column(default=True, server_default=text("true"))
    allow_webcabinet: Mapped[bool] = mapped_column(default=True, server_default=text("true"))
