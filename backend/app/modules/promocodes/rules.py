from datetime import datetime
from typing import Final, Optional, TypedDict

from app.core.constants import INT32_MAX
from app.core.enums import AddOnType, PromocodeRewardType
from app.core.error_codes import ErrorCode
from app.core.exceptions import NotFoundError, ValidationError
from app.modules.promocodes.dto import PromocodeDto

_BARE_ADDON_TYPES: Final[dict[PromocodeRewardType, AddOnType]] = {
    PromocodeRewardType.TRAFFIC: AddOnType.TRAFFIC,
    PromocodeRewardType.DEVICES: AddOnType.DEVICES,
}


class BareAddOn(TypedDict, total=False):
    addon_type: str
    amount: int


def bare_addon(promo: PromocodeDto) -> BareAddOn:
    """The reward of a code carried over from the old shop, which names an amount
    instead of a catalog add-on; empty for any other."""
    addon_type = _BARE_ADDON_TYPES.get(promo.reward_type)
    if promo.reward_addon_id is not None or addon_type is None or promo.reward is None:
        return {}
    return {"addon_type": addon_type.value, "amount": promo.reward}


def _expired(promo: PromocodeDto, now: datetime) -> bool:
    # usable through the expiry instant itself
    return promo.expires_at is not None and now > promo.expires_at


def is_promocode_live(promo: PromocodeDto, now: datetime) -> bool:
    # a discount it granted lives exactly as long as the promocode does
    return promo.is_active and not _expired(promo, now)


def check_min_purchase_duration(reward_type: PromocodeRewardType, days: Optional[int]) -> None:
    if days is not None and (
        reward_type is not PromocodeRewardType.PURCHASE_DISCOUNT or not 1 <= days <= INT32_MAX
    ):
        raise ValidationError(
            "A minimum purchase duration must be positive and requires a purchase discount",
            code=ErrorCode.PROMOCODE_MIN_PURCHASE_DURATION_INVALID,
        )


def assert_usable(promo: PromocodeDto, now: datetime) -> None:
    # checked on the code as typed and again on the locked row at claim time
    if not promo.is_active:
        raise NotFoundError(
            f"Promocode '{promo.code}' not found", code=ErrorCode.PROMOCODE_NOT_FOUND
        )
    if _expired(promo, now):
        raise ValidationError(
            f"Promocode '{promo.code}' has expired", code=ErrorCode.PROMOCODE_EXPIRED
        )
