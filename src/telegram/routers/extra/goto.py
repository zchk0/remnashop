import re

from adaptix import Retort
from aiogram import F, Router
from aiogram.filters import CommandObject, CommandStart
from aiogram.types import CallbackQuery, Message
from aiogram_dialog import DialogManager, ShowMode, StartMode
from dishka import AsyncContainer, FromDishka
from dishka.integrations.aiogram import inject as inject_message
from dishka.integrations.aiogram_dialog import inject
from loguru import logger
from redis.asyncio import Redis

from src.application.common import Notifier
from src.application.common.dao import AdLinkDao, PaymentGatewayDao, PromocodeDao, SubscriptionDao
from src.application.dto import PlanPriceDto, TelegramUserDto
from src.application.use_cases.plan.queries.match import MatchPlan, MatchPlanDto
from src.application.use_cases.promocode.commands.activate import (
    ActivatePromocode,
    ActivatePromocodeDto,
)
from src.application.use_cases.promocode.queries.validate import (
    ValidatePromocode,
    ValidatePromocodeDto,
)
from src.application.use_cases.user.queries.plans import GetAvailablePlanByCode, GetAvailablePlans
from src.core.constants import GOTO_PREFIX, PAYMENT_PREFIX, TARGET_USER_ID
from src.core.enums import Currency, Deeplink, PromocodeRewardType, PurchaseType
from src.core.exceptions import (
    PromocodeAlreadyActivatedError,
    PromocodeError,
    PromocodeExpiredError,
    PromocodeNotAvailableError,
    PromocodeNotFoundError,
)
from src.telegram.keyboards import CALLBACK_CHANNEL_CONFIRM, CALLBACK_RULES_ACCEPT
from src.telegram.states import DashboardUser, MainMenu, Subscription, state_from_string

router = Router(name=__name__)
BUY_DEEPLINK_RE = re.compile(rf"^{Deeplink.BUY.with_underscore}(?P<plan_id>\d+)_(?P<days>\d+)$")


def _parse_buy_deeplink(args: str) -> tuple[int, int] | None:
    match = BUY_DEEPLINK_RE.fullmatch(args)
    if not match:
        return None

    return int(match.group("plan_id")), int(match.group("days"))


def _has_gateway_price(duration_prices: list[PlanPriceDto], gateway_currency: Currency) -> bool:
    return any(price.currency == gateway_currency for price in duration_prices)


@router.callback_query(F.data.startswith(GOTO_PREFIX))
async def on_goto(
    callback: CallbackQuery, dialog_manager: DialogManager, user: TelegramUserDto
) -> None:
    logger.info(f"{user.log} Try go to '{callback.data}'")
    data = callback.data.removeprefix(GOTO_PREFIX)  # type: ignore[union-attr]

    if data.startswith(PAYMENT_PREFIX):
        # TODO: Implement a transition to a specific type of payment
        # There shit with data...
        await dialog_manager.bg(
            user_id=user.telegram_id,
            chat_id=user.telegram_id,
        ).start(
            state=Subscription.MAIN,
            mode=StartMode.RESET_STACK,
            show_mode=ShowMode.DELETE_AND_SEND,
        )
        await callback.answer()
        return

    state = state_from_string(data)

    if not state:
        logger.warning(f"{user.log} Trying go to not exist state '{data}'")
        await callback.answer()
        return

    if state == DashboardUser.MAIN:
        parts = data.split(":")

        try:
            target_user_id = int(parts[2])
        except ValueError:
            logger.warning(f"{user.log} Invalid target_user_id in callback: {parts[2]}")
            await callback.answer()
            return

        await dialog_manager.bg(
            user_id=user.telegram_id,
            chat_id=user.telegram_id,
        ).start(
            state=DashboardUser.MAIN,
            data={TARGET_USER_ID: target_user_id},
            mode=StartMode.RESET_STACK,
            show_mode=ShowMode.DELETE_AND_SEND,
        )
        logger.debug(f"{user.log} Redirected to user '{target_user_id}'")
        await callback.answer()
        return

    logger.debug(f"{user.log} Redirected to '{state}'")
    await dialog_manager.bg(
        user_id=user.telegram_id,
        chat_id=user.telegram_id,
    ).start(
        state=state,
        mode=StartMode.RESET_STACK,
        show_mode=ShowMode.DELETE_AND_SEND,
    )
    await callback.answer()


async def pending_ad_offer(
    callback: CallbackQuery, user: TelegramUserDto, dishka_container: AsyncContainer
) -> dict[str, object] | bool:
    # Only reached once all onboarding middleware has let the callback through.
    try:
        redis = await dishka_container.get(Redis)
        saved = await redis.getdel(f"pending_ad_offer:{user.id}")
        if saved:
            promo_id, code = saved.split(":", 1)
            return {
                "command": CommandObject(
                    command="start", args=Deeplink.ADVERTISING.with_underscore + code
                ),
                "expected_promo_id": int(promo_id),
            }
    except Exception:
        logger.exception("Could not resume an advertising offer after onboarding")
    return False


@router.callback_query(
    F.data.in_({CALLBACK_RULES_ACCEPT, CALLBACK_CHANNEL_CONFIRM}), pending_ad_offer
)
@router.message(
    CommandStart(
        deep_link=True,
        ignore_case=True,
        magic=F.args.startswith(Deeplink.ADVERTISING.with_underscore),
    )
)
@inject_message
async def on_ad_offer(
    message: Message | CallbackQuery,
    command: CommandObject,
    dialog_manager: DialogManager,
    user: TelegramUserDto,
    links: FromDishka[AdLinkDao],
    promos: FromDishka[PromocodeDao],
    validate: FromDishka[ValidatePromocode],
    activate: FromDishka[ActivatePromocode],
    subscriptions: FromDishka[SubscriptionDao],
    notifier: FromDishka[Notifier],
    expected_promo_id: int | None = None,
) -> None:
    code = (command.args or "").removeprefix(Deeplink.ADVERTISING.with_underscore)
    link = await links.get_by_code(code)
    if (
        link
        and link.is_active
        and link.allow_bot
        and link.promocode_id
        and expected_promo_id in (None, link.promocode_id)
    ):
        try:
            offer = await promos.get_by_id(link.promocode_id)
            if not offer or offer.yearly_reward_key or offer.deleted_at:
                raise PromocodeNotAvailableError()
            promo = await validate(user, ValidatePromocodeDto(code=offer.code, user=user))
            if promo.id != link.promocode_id:
                raise PromocodeNotAvailableError()
            if promo.is_reusable or promo.reward_type == PromocodeRewardType.SUBSCRIPTION:
                replace = (
                    promo.reward_type == PromocodeRewardType.SUBSCRIPTION
                    and await subscriptions.get_current(user.id) is not None
                )
                await dialog_manager.start(
                    Subscription.PROMOCODE,
                    mode=StartMode.RESET_STACK,
                    data={
                        "prefill_dto": {
                            "code": promo.code,
                            "reward_type": promo.reward_type.value,
                            "reward": promo.reward,
                            "reset_traffic": promo.reset_traffic,
                            "ad_code": link.code,
                            "ad_promo_id": promo.id,
                        },
                        "prefill_replace": replace,
                    },
                )
                return
            await activate(
                user,
                ActivatePromocodeDto(
                    code=promo.code,
                    user=user,
                    ad_code=link.code,
                    ad_promo_id=promo.id,
                    auto_ad=True,
                ),
            )
            await notifier.notify_user(user, i18n_key="ntf-promocode.activated")
        except PromocodeError:
            await notifier.notify_user(user, i18n_key="ntf-promocode.not-available")
        except Exception:
            logger.exception(f"Failed to apply ad link #{link.id}")
            await notifier.notify_user(user, i18n_key="ntf-promocode.activation-failed")
    await dialog_manager.start(
        MainMenu.MAIN, mode=StartMode.RESET_STACK, show_mode=ShowMode.DELETE_AND_SEND
    )


@inject
@router.message(
    CommandStart(deep_link=True, ignore_case=True),
    F.text.contains(Deeplink.BUY.with_underscore),
)
async def on_goto_buy(
    message: Message,
    command: CommandObject,
    dialog_manager: DialogManager,
    user: TelegramUserDto,
    get_available_plans: FromDishka[GetAvailablePlans],
    retort: FromDishka[Retort],
    subscription_dao: FromDishka[SubscriptionDao],
    payment_gateway_dao: FromDishka[PaymentGatewayDao],
    match_plan: FromDishka[MatchPlan],
    notifier: FromDishka[Notifier],
) -> None:
    args = command.args or ""
    parsed = _parse_buy_deeplink(args)

    if not parsed:
        logger.warning(f"{user.log} Invalid ToBeVPN buy deeplink payload '{args}'")
        await notifier.notify_user(user=user, i18n_key="ntf-common.plan-not-found")
        return

    plan_id, duration_days = parsed
    plans = await get_available_plans.system(user)
    plan = next((p for p in plans if p.id == plan_id), None)
    current_subscription = await subscription_dao.get_current(user.id)
    if (
        not plan
        and current_subscription
        and not current_subscription.is_trial
        and not current_subscription.is_unlimited
        and current_subscription.plan_snapshot.id == plan_id
    ):
        plan = await get_available_plans.renewal(plan_id)

    if not plan:
        logger.warning(f"{user.log} ToBeVPN buy plan '{plan_id}' not found or unavailable")
        await notifier.notify_user(user=user, i18n_key="ntf-common.plan-not-found")
        return

    duration = plan.get_duration(duration_days)

    if not duration:
        logger.warning(
            f"{user.log} ToBeVPN buy duration '{duration_days}' not found for plan '{plan_id}'"
        )
        await notifier.notify_user(user=user, i18n_key="ntf-common.plan-not-found")
        return

    gateways = await payment_gateway_dao.get_active()
    available_gateways = [
        gateway
        for gateway in gateways
        if gateway.available_in("telegram")
        and _has_gateway_price(duration.prices, gateway.currency)
    ]

    if not available_gateways and not duration.free:
        logger.warning(
            f"{user.log} No active payment gateways with price for "
            f"ToBeVPN plan '{plan_id}' and duration '{duration_days}'"
        )
        await notifier.notify_user(user=user, i18n_key="ntf-subscription.gateways-unavailable")
        return

    purchase_type = PurchaseType.NEW

    if current_subscription:
        matched_plan = await match_plan.system(
            MatchPlanDto(plan_snapshot=current_subscription.plan_snapshot, plans=[plan])
        )
        if (
            (matched_plan or not plan.is_active)
            and plan.renewable
            and not current_subscription.is_unlimited
            and not current_subscription.is_trial
        ):
            purchase_type = PurchaseType.RENEW
        else:
            purchase_type = PurchaseType.CHANGE

    logger.info(f"{user.log} Redirected to ToBeVPN buy plan '{plan_id}' for '{duration_days}' days")

    await dialog_manager.bg(
        user_id=user.telegram_id,
        chat_id=user.telegram_id,
    ).start(
        state=Subscription.DURATION if duration.free else Subscription.PAYMENT_METHOD,
        data={
            "plan_id": plan.id,
            **({"free_plan": retort.dump(plan)} if duration.free else {}),
            "selected_duration": duration.days,
            "purchase_type": purchase_type,
            "only_single_plan": True,
            "only_single_duration": True,
        },
        mode=StartMode.RESET_STACK,
        show_mode=ShowMode.DELETE_AND_SEND,
    )


@inject
@router.message(CommandStart(deep_link=True, ignore_case=True), F.text.contains(Deeplink.PLAN))
async def on_goto_plan(
    message: Message,
    command: CommandObject,
    dialog_manager: DialogManager,
    user: TelegramUserDto,
    get_available_plan_by_code: FromDishka[GetAvailablePlanByCode],
    notifier: FromDishka[Notifier],
) -> None:
    args = command.args or ""
    public_code = args.removeprefix(Deeplink.PLAN.with_underscore)
    plan = await get_available_plan_by_code(user, public_code)

    # TODO: Handle brootforce of plan codes

    if not plan:
        logger.warning(f"{user.log} Plan with code '{public_code}' not found or not available")
        await notifier.notify_user(user=user, i18n_key="ntf-common.plan-not-found")
        return

    logger.info(f"{user.log} Redirected to plan '{public_code}'")

    await dialog_manager.bg(
        user_id=user.telegram_id,
        chat_id=user.telegram_id,
    ).start(
        state=Subscription.PLAN,
        data={"plan_id": plan.id},
        mode=StartMode.RESET_STACK,
        show_mode=ShowMode.DELETE_AND_SEND,
    )


@router.message(CommandStart(deep_link=True, ignore_case=True), F.text.contains(Deeplink.INVITE))
async def on_goto_invite(
    message: Message,
    command: CommandObject,
    user: TelegramUserDto,
    dialog_manager: DialogManager,
) -> None:
    if command.args == Deeplink.INVITE:
        logger.info(f"{user.log} Redirected to invite menu")
        await dialog_manager.start(
            state=MainMenu.INVITE,
            mode=StartMode.RESET_STACK,
            show_mode=ShowMode.DELETE_AND_SEND,
        )


@inject
@router.message(
    CommandStart(deep_link=True, ignore_case=True),
    F.text.contains(Deeplink.PROMOCODE),
)
async def on_goto_promocode(
    message: Message,
    command: CommandObject,
    dialog_manager: DialogManager,
    user: TelegramUserDto,
    validate_promocode: FromDishka[ValidatePromocode],
    subscription_dao: FromDishka[SubscriptionDao],
    notifier: FromDishka[Notifier],
) -> None:
    args = command.args or ""
    prefix = Deeplink.PROMOCODE.with_underscore
    code = args.removeprefix(prefix).strip().upper() if args.startswith(prefix) else ""

    if not code:
        # Bare `promo` deeplink: open the manual-input dialog.
        logger.info(f"{user.log} Deeplink promocode without code, opening input")
        await dialog_manager.bg(
            user_id=user.telegram_id,
            chat_id=user.telegram_id,
        ).start(
            state=Subscription.PROMOCODE,
            mode=StartMode.RESET_STACK,
            show_mode=ShowMode.DELETE_AND_SEND,
        )
        return

    try:
        promo = await validate_promocode(user, ValidatePromocodeDto(code=code, user=user))
    except PromocodeAlreadyActivatedError:
        await notifier.notify_user(user=user, i18n_key="ntf-promocode.already-activated")
        return
    except PromocodeExpiredError:
        await notifier.notify_user(user=user, i18n_key="ntf-promocode.expired")
        return
    except (PromocodeNotFoundError, PromocodeNotAvailableError):
        await notifier.notify_user(user=user, i18n_key="ntf-promocode.not-found")
        return

    will_replace = False
    if promo.reward_type == PromocodeRewardType.SUBSCRIPTION:
        current = await subscription_dao.get_current(user.id)
        will_replace = current is not None

    logger.info(f"{user.log} Deeplink promocode '{code}' validated, redirecting")

    await dialog_manager.bg(
        user_id=user.telegram_id,
        chat_id=user.telegram_id,
    ).start(
        state=Subscription.PROMOCODE,
        data={
            "prefill_dto": {
                "code": promo.code,
                "reward_type": promo.reward_type.value,
                "reward": promo.reward,
                "reset_traffic": promo.reset_traffic,
            },
            "prefill_replace": will_replace,
        },
        mode=StartMode.RESET_STACK,
        show_mode=ShowMode.DELETE_AND_SEND,
    )
