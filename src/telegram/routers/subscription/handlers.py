from decimal import Decimal
from typing import Any, Optional, TypedDict, cast

from adaptix import Retort
from aiogram.types import CallbackQuery
from aiogram_dialog import DialogManager
from aiogram_dialog.widgets.kbd import Button, Select
from dishka import FromDishka
from dishka.integrations.aiogram_dialog import inject
from loguru import logger

from src.application.common import Notifier
from src.application.common.dao import PaymentGatewayDao, PlanDao, SettingsDao, SubscriptionDao
from src.application.dto import (
    PaymentGatewayDto,
    PlanDto,
    PlanSnapshotDto,
    PriceDetailsDto,
    SubscriptionDto,
    TelegramUserDto,
)
from src.application.dto.payment_gateway import (
    PlategaGatewaySettingsDto,
    RivaraGatewaySettingsDto,
    YooKassaGatewaySettingsDto,
)
from src.application.services import PricingService
from src.application.use_cases.gateways.commands.payment import (
    CreatePayment,
    CreatePaymentDto,
    ProcessPayment,
    ProcessPaymentDto,
    SubscriptionLimitError,
)
from src.application.use_cases.plan.queries.match import MatchPlan, MatchPlanDto
from src.application.use_cases.user.queries.plans import GetAvailablePlans
from src.core.constants import PAYMENT_PREFIX, USER_KEY
from src.core.enums import Currency, PaymentGatewayType, PurchaseType, TransactionStatus
from src.core.exceptions import CheckoutPriceChangedError
from src.telegram.routers.menu.handlers import on_get_trial
from src.telegram.states import Subscription


async def on_subscription_start(start_data: Any, manager: DialogManager) -> None:
    if start_data and "free_plan" in start_data:
        manager.dialog_data.update(
            PlanDto=start_data["free_plan"],
            purchase_type=start_data["purchase_type"],
            only_single_plan=True,
        )
        return
    if not start_data or "trial_plan" not in start_data:
        return

    manager.dialog_data[PlanDto.__name__] = start_data["trial_plan"]
    manager.dialog_data["purchase_type"] = PurchaseType.NEW
    manager.dialog_data["selected_duration"] = start_data["trial_duration"]
    manager.dialog_data["only_single_plan"] = True
    manager.dialog_data["only_single_duration"] = True
    manager.dialog_data["is_free"] = False

    await manager.switch_to(Subscription.PAYMENT_METHOD)


PAYMENT_CACHE_KEY = "payment_cache"
CURRENT_DURATION_KEY = "selected_duration"
CURRENT_METHOD_KEY = "selected_payment_method"


def _only_one_payment_method(gateways: list) -> bool:
    return len(gateways) == 1 and not any(
        g.type == PaymentGatewayType.RIVARAPAY
        or (
            isinstance(g.settings, YooKassaGatewaySettingsDto)
            and bool(g.settings.enabled_methods or g.settings.autopay_enabled)
        )
        or (isinstance(g.settings, PlategaGatewaySettingsDto) and g.settings.autopay_enabled)
        for g in gateways
    )


class CachedPaymentData(TypedDict):
    payment_id: str
    payment_url: Optional[str]
    final_pricing: str


def _get_cache_key(
    duration: int,
    gateway_type: PaymentGatewayType,
    purchase_type: PurchaseType,
    payment_method: int | str | None = None,
) -> str:
    key = f"{purchase_type}:{duration}:{gateway_type.value}"
    return f"{key}:{payment_method}" if payment_method is not None else key


def _load_payment_data(dialog_manager: DialogManager) -> dict[str, CachedPaymentData]:
    if PAYMENT_CACHE_KEY not in dialog_manager.dialog_data:
        dialog_manager.dialog_data[PAYMENT_CACHE_KEY] = {}
    return cast(dict[str, CachedPaymentData], dialog_manager.dialog_data[PAYMENT_CACHE_KEY])


def _save_payment_data(dialog_manager: DialogManager, payment_data: CachedPaymentData) -> None:
    dialog_manager.dialog_data["payment_id"] = payment_data["payment_id"]
    dialog_manager.dialog_data["payment_url"] = payment_data["payment_url"]
    dialog_manager.dialog_data["final_pricing"] = payment_data["final_pricing"]


async def _create_payment_and_get_data(
    dialog_manager: DialogManager,
    plan: PlanDto,
    duration_days: int,
    gateway_type: PaymentGatewayType,
    retort: Retort,
    payment_gateway_dao: PaymentGatewayDao,
    notifier: Notifier,
    pricing_service: PricingService,
    create_payment: CreatePayment,
    expected_amount: Decimal | None = None,
    free_currency: Currency | None = None,
) -> Optional[CachedPaymentData]:
    user: TelegramUserDto = dialog_manager.middleware_data[USER_KEY]
    duration = plan.get_duration(duration_days)
    payment_gateway = (
        PaymentGatewayDto(type=gateway_type, currency=free_currency)
        if free_currency
        else await payment_gateway_dao.get_by_type(gateway_type)
    )
    purchase_type: PurchaseType = dialog_manager.dialog_data["purchase_type"]

    if not duration or not payment_gateway:
        logger.error(f"{user.log} Failed to find duration or gateway for payment creation")
        return None

    transaction_plan = PlanSnapshotDto.from_plan(plan, duration.days)
    if dialog_manager.dialog_data.get("additional"):
        transaction_plan.additional = True
        transaction_plan.renewal_id = dialog_manager.dialog_data.get("renewal_id")
        transaction_plan.panel_key = dialog_manager.dialog_data.get("panel_key")
    pricing_service = await pricing_service.prepare(user, plan, purchase_type)
    pricing = pricing_service.calculate_for_duration(
        user, duration, payment_gateway.currency, apply_discount=not plan.is_trial
    )

    method_key = {
        PaymentGatewayType.RIVARAPAY: "rivara_payment_method",
        PaymentGatewayType.YOOKASSA: "yookassa_payment_method",
    }.get(gateway_type)
    try:
        result = await create_payment(
            user,
            CreatePaymentDto(
                plan_snapshot=transaction_plan,
                pricing=pricing,
                purchase_type=purchase_type,
                gateway_type=gateway_type,
                payment_method=dialog_manager.dialog_data.get(method_key) if method_key else None,
                expected_final_amount=expected_amount,
                free_currency=free_currency,
            ),
        )

        dialog_manager.dialog_data["is_free"] = (result.pricing or pricing).is_free
        return CachedPaymentData(
            payment_id=str(result.id),
            payment_url=result.url,
            final_pricing=retort.dump(result.pricing or pricing),
        )

    except SubscriptionLimitError:
        await notifier.notify_user(user, i18n_key="ntf-subscription-limit")
        await dialog_manager.switch_to(Subscription.MAIN)
        return None
    except CheckoutPriceChangedError:
        await notifier.notify_user(user, i18n_key="ntf-subscription.checkout-price-changed")
        return None
    except Exception:
        logger.error(f"{user.log} Failed to create payment")
        await notifier.notify_user(user, i18n_key="ntf-subscription.payment-creation-failed")
        raise


async def _resolve_renew_plan(
    user: TelegramUserDto,
    dialog_manager: DialogManager,
    current_subscription: Optional[SubscriptionDto],
    plans: list[PlanDto],
    match_plan: MatchPlan,
    notifier: Notifier,
    retort: Retort,
) -> bool:
    if not current_subscription:
        return False

    matched_plan = await match_plan.system(
        MatchPlanDto(plan_snapshot=current_subscription.plan_snapshot, plans=plans)
    )
    if matched_plan:
        dialog_manager.dialog_data[PlanDto.__name__] = retort.dump(matched_plan)
        dialog_manager.dialog_data["only_single_plan"] = True
        dialog_manager.dialog_data["plan_is_modified"] = False
        await dialog_manager.switch_to(state=Subscription.DURATION)
        return True

    snapshot_id = current_subscription.plan_snapshot.id
    modified_plan = next((p for p in plans if p.id == snapshot_id), None)
    if modified_plan:
        logger.info(
            f"{user.log} Plan '{snapshot_id}' was modified, allowing renewal with updated data"
        )
        dialog_manager.dialog_data[PlanDto.__name__] = retort.dump(modified_plan)
        dialog_manager.dialog_data["only_single_plan"] = True
        dialog_manager.dialog_data["plan_is_modified"] = True
        await dialog_manager.switch_to(state=Subscription.DURATION)
        return True

    logger.warning(f"{user.log} Tried to renew, but no matching plan found")
    await notifier.notify_user(user, i18n_key="ntf-subscription.renew-plan-unavailable")
    return True


@inject
async def on_subscription_plans(
    callback: CallbackQuery,
    widget: Button,
    dialog_manager: DialogManager,
    retort: FromDishka[Retort],
    subscription_dao: FromDishka[SubscriptionDao],
    notifier: FromDishka[Notifier],
    match_plan: FromDishka[MatchPlan],
    get_available_plans: FromDishka[GetAvailablePlans],
    settings_dao: FromDishka[SettingsDao],
) -> None:
    user: TelegramUserDto = dialog_manager.middleware_data[USER_KEY]
    if not callback.data:
        return
    additional = widget.widget_id == "confirm_additional"
    purchase_type = (
        PurchaseType.NEW if additional else PurchaseType(callback.data.removeprefix(PAYMENT_PREFIX))
    )
    current = await subscription_dao.get_current(user.id)
    dialog_manager.dialog_data.clear()
    dialog_manager.dialog_data["purchase_type"] = purchase_type

    if additional:
        limit = (await settings_dao.get()).extra.max_subscriptions
        if (
            not current
            or current.is_trial
            or 1 + len(await subscription_dao.get_additional(user.id)) >= limit
        ):
            await notifier.notify_user(user, i18n_key="ntf-subscription-limit")
            await dialog_manager.switch_to(Subscription.MAIN)
            return
        dialog_manager.dialog_data["additional"] = True
    elif purchase_type == PurchaseType.NEW and current and not current.is_trial:
        await dialog_manager.switch_to(Subscription.ADDITIONAL)
        return
    elif purchase_type == PurchaseType.RENEW:
        if current and not current.is_unlimited and not current.is_trial:
            plan = await get_available_plans.renewal(current.plan_snapshot.id)
            if plan:
                await _resolve_renew_plan(
                    user, dialog_manager, current, [plan], match_plan, notifier, retort
                )
                return
        await notifier.notify_user(user, i18n_key="ntf-subscription.renew-plan-unavailable")
        return

    plans = await get_available_plans.system(user)
    if not plans:
        await notifier.notify_user(user, i18n_key="ntf-subscription.plans-unavailable")
        return
    dialog_manager.dialog_data["only_single_plan"] = len(plans) == 1
    if len(plans) == 1:
        await on_plan_select(callback, widget, dialog_manager, plans[0].id)  # type: ignore[no-untyped-call]
        return
    await dialog_manager.switch_to(state=Subscription.PLANS)


@inject
async def on_renew_additional(
    callback: CallbackQuery,
    widget: Select,
    dialog_manager: DialogManager,
    item_id: int,
    subscription_dao: FromDishka[SubscriptionDao],
    get_available_plans: FromDishka[GetAvailablePlans],
    match_plan: FromDishka[MatchPlan],
    notifier: FromDishka[Notifier],
    retort: FromDishka[Retort],
) -> None:
    user: TelegramUserDto = dialog_manager.middleware_data[USER_KEY]
    target = next(
        (s for s in await subscription_dao.get_additional(user.id) if s.id == item_id), None
    )
    if target and not target.is_trial and not target.is_unlimited:
        plan = await get_available_plans.renewal(target.plan_snapshot.id)
        if plan:
            dialog_manager.dialog_data.clear()
            dialog_manager.dialog_data.update(
                purchase_type=PurchaseType.RENEW,
                additional=True,
                renewal_id=target.id,
                panel_key=target.plan_snapshot.panel_key,
            )
            await _resolve_renew_plan(
                user, dialog_manager, target, [plan], match_plan, notifier, retort
            )
            return
    await notifier.notify_user(user, i18n_key="ntf-subscription.renew-plan-unavailable")


@inject
async def on_plan_select(
    callback: CallbackQuery,
    widget: Select,
    dialog_manager: DialogManager,
    selected_plan: int,
    retort: FromDishka[Retort],
    plan_dao: FromDishka[PlanDao],
    get_available_plans: FromDishka[GetAvailablePlans],
) -> None:
    user: TelegramUserDto = dialog_manager.middleware_data[USER_KEY]
    plan = await plan_dao.get_by_id(plan_id=selected_plan)

    data = dialog_manager.start_data
    direct = isinstance(data, dict) and data.get("plan_id") == selected_plan
    if not plan or (
        not direct and selected_plan not in {p.id for p in await get_available_plans.system(user)}
    ):
        logger.error(f"{user.log} Selected plan with id '{selected_plan}', but it was not found")
        await dialog_manager.start(state=Subscription.MAIN)
        return

    if plan.is_trial:
        dialog_manager.dialog_data["trial_code"] = plan.public_code
        await on_get_trial(callback, widget, dialog_manager)  # type: ignore[no-untyped-call]
        return
    if not plan.is_active and not (
        plan.renewable and dialog_manager.dialog_data.get("purchase_type") == PurchaseType.RENEW
    ):
        await dialog_manager.switch_to(Subscription.MAIN)
        return
    logger.info(f"{user.log} Selected plan '{plan.id}'")

    dialog_manager.dialog_data[PlanDto.__name__] = retort.dump(plan)
    dialog_manager.dialog_data.pop(PAYMENT_CACHE_KEY, None)
    dialog_manager.dialog_data.pop(CURRENT_DURATION_KEY, None)
    dialog_manager.dialog_data.pop(CURRENT_METHOD_KEY, None)

    if len(plan.durations) == 1:
        logger.info(f"{user.log} Auto-selected single duration '{plan.durations[0].days}'")
        dialog_manager.dialog_data["only_single_duration"] = True
        await on_duration_select(callback, widget, dialog_manager, plan.durations[0].days)  # type:ignore[no-untyped-call]
        return

    dialog_manager.dialog_data["only_single_duration"] = False
    await dialog_manager.switch_to(state=Subscription.DURATION)


@inject
async def on_duration_select(
    callback: CallbackQuery,
    widget: Select,
    dialog_manager: DialogManager,
    selected_duration: int,
    retort: FromDishka[Retort],
    plan_dao: FromDishka[PlanDao],
    settings_dao: FromDishka[SettingsDao],
    payment_gateway_dao: FromDishka[PaymentGatewayDao],
    notifier: FromDishka[Notifier],
    pricing_service: FromDishka[PricingService],
    create_payment: FromDishka[CreatePayment],
) -> None:
    user: TelegramUserDto = dialog_manager.middleware_data[USER_KEY]
    logger.info(f"{user.log} Selected subscription duration '{selected_duration}' days")
    dialog_manager.dialog_data[CURRENT_DURATION_KEY] = selected_duration

    raw_plan = dialog_manager.dialog_data.get(PlanDto.__name__)

    if not raw_plan:
        logger.error("PlanDto not found in dialog data")
        await dialog_manager.start(state=Subscription.MAIN)
        return

    shown = retort.load(raw_plan, PlanDto)
    plan = await plan_dao.get_by_id(shown.id)
    renewing = dialog_manager.dialog_data["purchase_type"] == PurchaseType.RENEW
    if (
        not plan
        or not (plan.renewable if renewing else plan.is_active)
        or plan.is_trial != shown.is_trial
        or plan.get_duration(selected_duration) != shown.get_duration(selected_duration)
    ):
        await notifier.notify_user(user, i18n_key="ntf-subscription.checkout-price-changed")
        await dialog_manager.switch_to(Subscription.MAIN)
        return
    duration = plan.get_duration(selected_duration)
    if duration is None:
        logger.warning(f"{user.log} duration '{selected_duration}' missing (stale dialog data)")
        await dialog_manager.start(state=Subscription.MAIN)
        return
    settings = await settings_dao.get()
    gateways = [
        gateway
        for gateway in await payment_gateway_dao.get_active()
        if gateway.available_in("telegram")
    ]
    if not gateways and not duration.free:
        await notifier.notify_user(user, i18n_key="ntf-subscription.gateways-unavailable")
        return
    currency = settings.default_currency
    pricing_service = await pricing_service.prepare(
        user, plan, dialog_manager.dialog_data["purchase_type"]
    )
    price = pricing_service.calculate_for_duration(
        user, duration, currency, apply_discount=not plan.is_trial
    )
    shown_amount = dialog_manager.dialog_data.get("shown_prices", {}).get(
        f"{plan.id}/{selected_duration}"
    )
    if shown_amount is not None and price.final_amount != Decimal(shown_amount):
        await notifier.notify_user(user, i18n_key="ntf-subscription.checkout-price-changed")
        await dialog_manager.switch_to(Subscription.MAIN)
        return
    dialog_manager.dialog_data["is_free"] = price.is_free

    dialog_manager.dialog_data["checkout_currency"] = currency.value
    if _only_one_payment_method(gateways) or price.is_free:
        selected_payment_method = (
            PaymentGatewayType.TELEGRAM_STARS if duration.free else gateways[0].type
        )
        dialog_manager.dialog_data[CURRENT_METHOD_KEY] = selected_payment_method

        purchase_type: PurchaseType = dialog_manager.dialog_data["purchase_type"]
        cache = _load_payment_data(dialog_manager)
        cache_key = _get_cache_key(selected_duration, selected_payment_method, purchase_type)

        if cache_key in cache and not pricing_service.dynamic:
            logger.info(f"{user.log} Re-selected same duration and single gateway")
            _save_payment_data(dialog_manager, cache[cache_key])
            await dialog_manager.switch_to(state=Subscription.CONFIRM)
            return

        logger.info(f"{user.log} Auto-selected single gateway '{selected_payment_method}'")

        payment_data = await _create_payment_and_get_data(
            dialog_manager=dialog_manager,
            plan=plan,
            duration_days=selected_duration,
            gateway_type=selected_payment_method,
            retort=retort,
            payment_gateway_dao=payment_gateway_dao,
            notifier=notifier,
            pricing_service=pricing_service,
            create_payment=create_payment,
            free_currency=currency if duration.free else None,
        )

        if payment_data:
            cache[cache_key] = payment_data
            _save_payment_data(dialog_manager, payment_data)
            await dialog_manager.switch_to(state=Subscription.CONFIRM)
        return

    dialog_manager.dialog_data.pop(CURRENT_METHOD_KEY, None)
    await dialog_manager.switch_to(state=Subscription.PAYMENT_METHOD)


async def _resolve_gateway_method(
    dao: PaymentGatewayDao, gateway_type: PaymentGatewayType, method_id: str
) -> int | str | None:
    if gateway_type not in {
        PaymentGatewayType.RIVARAPAY,
        PaymentGatewayType.YOOKASSA,
    } or (gateway_type == PaymentGatewayType.YOOKASSA and not method_id):
        return None
    gateway = await dao.get_by_type(gateway_type)
    if not gateway or not gateway.is_active or not gateway.available_in("telegram"):
        raise ValueError("Payment gateway is unavailable")
    if isinstance(gateway.settings, RivaraGatewaySettingsDto):
        return gateway.settings.get_payment_method(method_id or None).id
    if isinstance(gateway.settings, YooKassaGatewaySettingsDto):
        if method_id in gateway.settings.enabled_methods:
            return method_id
    raise ValueError("Payment method is unavailable")


@inject
async def on_payment_method_select(
    callback: CallbackQuery,
    widget: Select,
    dialog_manager: DialogManager,
    selected_payment_method: str,
    retort: FromDishka[Retort],
    payment_gateway_dao: FromDishka[PaymentGatewayDao],
    notifier: FromDishka[Notifier],
    pricing_service: FromDishka[PricingService],
    create_payment: FromDishka[CreatePayment],
) -> None:
    user: TelegramUserDto = dialog_manager.middleware_data[USER_KEY]
    logger.info(f"{user.log} Selected payment method '{selected_payment_method}'")

    gateway_name, _, method_id = selected_payment_method.partition(":")
    selected_gateway = PaymentGatewayType(gateway_name)
    if selected_gateway.is_retired:
        await notifier.notify_user(user, i18n_key="ntf-subscription.gateways-unavailable")
        await dialog_manager.switch_to(state=Subscription.PAYMENT_METHOD)
        return
    try:
        method = await _resolve_gateway_method(payment_gateway_dao, selected_gateway, method_id)
    except ValueError:
        key = {
            PaymentGatewayType.RIVARAPAY: "ntf-rivara-method-unavailable",
        }.get(selected_gateway, "ntf-subscription.payment-creation-failed")
        await notifier.notify_user(user, i18n_key=key)
        await dialog_manager.switch_to(state=Subscription.PAYMENT_METHOD)
        return

    selected_duration = dialog_manager.dialog_data[CURRENT_DURATION_KEY]
    dialog_manager.dialog_data[CURRENT_METHOD_KEY] = selected_gateway
    dialog_manager.dialog_data["rivara_payment_method"] = (
        method if selected_gateway == PaymentGatewayType.RIVARAPAY else None
    )
    dialog_manager.dialog_data["yookassa_payment_method"] = (
        method if selected_gateway == PaymentGatewayType.YOOKASSA else None
    )
    purchase_type: PurchaseType = dialog_manager.dialog_data["purchase_type"]
    cache = _load_payment_data(dialog_manager)
    cache_key = _get_cache_key(selected_duration, selected_gateway, purchase_type, method)
    shown_amount = dialog_manager.dialog_data.get("checkout_amounts", {}).get(
        selected_payment_method
    )
    expected = Decimal(shown_amount) if shown_amount is not None else None
    cached = cache.get(cache_key)

    if cached and (
        expected is None
        or retort.load(cached["final_pricing"], PriceDetailsDto).final_amount == expected
    ):
        logger.info(f"{user.log} Re-selected same method and duration")
        _save_payment_data(dialog_manager, cached)
        await dialog_manager.switch_to(state=Subscription.CONFIRM)
        return

    logger.info(f"{user.log} New combination. Creating new payment")

    raw_plan = dialog_manager.dialog_data.get(PlanDto.__name__)

    if not raw_plan:
        logger.error("PlanDto not found in dialog data")
        await dialog_manager.start(state=Subscription.MAIN)
        return

    plan = retort.load(raw_plan, PlanDto)

    payment_data = await _create_payment_and_get_data(
        dialog_manager=dialog_manager,
        plan=plan,
        duration_days=selected_duration,
        gateway_type=selected_gateway,
        retort=retort,
        payment_gateway_dao=payment_gateway_dao,
        notifier=notifier,
        pricing_service=pricing_service,
        create_payment=create_payment,
        expected_amount=expected,
    )

    if payment_data:
        cache[cache_key] = payment_data
        _save_payment_data(dialog_manager, payment_data)
        await dialog_manager.switch_to(state=Subscription.CONFIRM)
    else:
        await dialog_manager.switch_to(state=Subscription.PAYMENT_METHOD)


@inject
async def on_get_subscription(
    callback: CallbackQuery,
    widget: Button,
    dialog_manager: DialogManager,
    process_payment: FromDishka[ProcessPayment],
) -> None:
    user: TelegramUserDto = dialog_manager.middleware_data[USER_KEY]
    if not dialog_manager.dialog_data.get("is_free"):
        return
    payment_id = dialog_manager.dialog_data["payment_id"]
    gateway_type: PaymentGatewayType = dialog_manager.dialog_data[CURRENT_METHOD_KEY]
    logger.info(f"{user.log} Getted free subscription '{payment_id}'")
    await process_payment.system(
        ProcessPaymentDto(
            payment_id=payment_id,
            new_transaction_status=TransactionStatus.COMPLETED,
            free_user_id=user.id,
            gateway_type=gateway_type,
        ),
    )
