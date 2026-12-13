from dishka import FromDishka
from dishka.integrations.fastapi import inject
from fastapi import APIRouter, HTTPException, status

from src.application.common.dao import ReferralDao, SettingsDao, SubscriptionDao
from src.core.enums import SubscriptionStatus
from src.infrastructure.services.referral_days import ReferralDays
from src.web.schemas import ReferralProgramResponse, ReferralRewardLevelResponse
from src.web.schemas.referral import BonusDaysRequest

from ._common import CurrentUser

router = APIRouter(prefix="/referral", tags=["Public - Referral"])


@router.get("/program", response_model=ReferralProgramResponse)
@inject
async def get_referral_program(
    user: CurrentUser,
    settings_dao: FromDishka[SettingsDao],
    referral_dao: FromDishka[ReferralDao],
    subscription_dao: FromDishka[SubscriptionDao],
) -> ReferralProgramResponse:
    if not user.is_email_verified:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Referral program is available only for users with verified email",
        )

    current_subscription = await subscription_dao.get_current(user.id)
    if not current_subscription or current_subscription.current_status != SubscriptionStatus.ACTIVE:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Referral program is available only for users with active subscription",
        )

    settings = await settings_dao.get()

    if not settings.referral.enable:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Referral program is disabled",
        )

    invited_count = await referral_dao.get_referrals_count(user.id)
    invited_with_payment_count = await referral_dao.get_referrals_with_payment_count(user.id)

    reward_levels = [
        ReferralRewardLevelResponse(level=level.value, value=value)
        for level, value in sorted(
            settings.referral.reward.config.items(),
            key=lambda item: item[0].value,
        )
        if settings.referral.accrual_strategy.rewards_payments
        and level.value <= settings.referral.level.value
    ]

    return ReferralProgramResponse(
        enabled=settings.referral.enable,
        bank_days=settings.referral.bank_days,
        bonus_days=await referral_dao.balance(user.id),
        referral_code=user.referral_code,
        invited_count=invited_count,
        invited_with_payment_count=invited_with_payment_count,
        reward_type=settings.referral.reward.type.value,
        reward_strategy=settings.referral.reward.strategy.value,
        accrual_strategy=settings.referral.accrual_strategy.value,
        max_level=settings.referral.level.value,
        reward_levels=reward_levels,
        invitation_reward=(
            settings.referral.invitation_reward
            if settings.referral.accrual_strategy.rewards_invitation
            else None
        ),
    )


@router.get("/days")
@inject
async def bonus_targets(user: CurrentUser, service: FromDishka[ReferralDays]) -> dict:
    if not user.is_email_verified or user.is_blocked:
        raise HTTPException(403, "Verified account required")
    return {
        "bonus_days": await service.referrals.balance(user.id),
        "targets": [
            {"id": s.id, "name": s.plan_snapshot.name} for s in await service.targets(user.id)
        ],
    }


@router.post("/days")
@inject
async def redeem_days(
    body: BonusDaysRequest, user: CurrentUser, service: FromDishka[ReferralDays]
) -> dict:
    if not user.is_email_verified or user.is_blocked:
        raise HTTPException(403, "Verified account required")
    try:
        done = await service.redeem(user.id, body.subscription_id, body.days, body.request_id)
    except ValueError as exc:
        raise HTTPException(409, "Cannot redeem these days") from exc
    return {"pending": not done, "bonus_days": await service.referrals.balance(user.id)}
