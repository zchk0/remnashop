from dataclasses import replace
from typing import Any, cast

from adaptix import Retort
from aiogram_dialog import DialogManager
from aiogram_dialog.api.exceptions import UnknownIntent
from dishka import FromDishka
from dishka.integrations.aiogram_dialog import inject
from loguru import logger

from src.application.common import TranslatorRunner
from src.application.common.dao import PaymentGatewayDao, PlanDao, SettingsDao, SubscriptionDao
from src.application.dto import (
    PaymentGatewayDto,
    PlanDto,
    PlanDurationDto,
    PriceDetailsDto,
    TelegramUserDto,
)
from src.application.dto.payment_gateway import (
    PlategaGatewaySettingsDto,
    RivaraGatewaySettingsDto,
    YooKassaGatewaySettingsDto,
)
from src.application.dto.settings import ExtraSettingsDto
from src.application.services import PricingService
from src.application.services.checkout import CheckoutOption, checkout_options
from src.application.use_cases.plan.queries.match import MatchPlan, MatchPlanDto
from src.application.use_cases.user.queries.plans import GetAvailablePlans
from src.core.config import AppConfig
from src.core.enums import Currency, PaymentGatewayType, PurchaseType
from src.core.exceptions import PriceNotFoundError
from src.core.utils.i18n_helpers import (
    i18n_format_days,
    i18n_format_device_limit,
    i18n_format_expire_time,
    i18n_format_traffic_limit,
)
from src.core.utils.i18n_keys import TimeUnitKey
from src.infrastructure.payment_gateways import PlategaGateway
from src.infrastructure.services.platega_autopay import OPEN_STATUSES, PlategaAutopayService
from src.infrastructure.services.yookassa_autopay import YooKassaAutopayService
from src.telegram.states import Subscription

from .handlers import _only_one_payment_method


def _get_gateway_title(
    i18n: TranslatorRunner, gateway: PaymentGatewayDto, method_id: int | str | None = None
) -> str:
    if isinstance(gateway.settings, YooKassaGatewaySettingsDto) and method_id:
        return i18n.get("yookassa-method", method=str(method_id))
    if isinstance(gateway.settings, RivaraGatewaySettingsDto) and method_id is not None:
        method = next(
            (entry for entry in gateway.settings.payment_methods if entry.id == method_id), None
        )
        if method:
            return method.title
    if gateway.settings and gateway.settings.display_name:
        return gateway.settings.display_name

    return i18n.get("gateway-type", gateway_type=gateway.type)


def _get_payment_options(
    i18n: TranslatorRunner,
    gateway: PaymentGatewayDto,
    options: list[CheckoutOption],
) -> list[dict[str, Any]]:
    return [
        {
            "option_id": (
                f"{gateway.type.value}:{option.method.callback_id}"
                if option.method.callback_id is not None
                else gateway.type.value
            ),
            "gateway_type": gateway.type,
            "gateway_title": option.method.title
            or _get_gateway_title(i18n, gateway, option.method.id),
            "final_amount": option.pricing.final_amount,
            "original_amount": option.pricing.original_amount,
            "discount_percent": option.pricing.discount_percent,
            "is_recommended": int(option.recommended),
            "currency": gateway.currency.symbol,
        }
        for option in options
    ]


def _yookassa_autopay_option(
    gateway: PaymentGatewayDto,
    plan: PlanDto,
    days: int,
    price: PriceDetailsDto,
    checkout: ExtraSettingsDto,
    pricing_service: PricingService,
) -> dict[str, Any] | None:
    settings = gateway.settings
    if (
        isinstance(settings, YooKassaGatewaySettingsDto)
        and settings.autopay_enabled
        and not plan.is_trial
        and days > 0
        and not price.is_free
    ):
        quote = pricing_service.apply_payment_markup(
            price, gateway.currency, checkout.payment_markup_for(gateway.type, "bank_card")
        )
        return {
            "price": str(quote.final_amount),
            "days": days,
            "currency": gateway.currency.symbol,
            "currency_code": gateway.currency.value,
            "markup": quote.method_markup_amount,
            "markup_percent": str(quote.method_markup_percent),
        }
    return None


def _platega_autopay_option(
    gateway: PaymentGatewayDto,
    user: TelegramUserDto,
    plan: PlanDto,
    duration: PlanDurationDto,
    checkout: ExtraSettingsDto,
    pricing_service: PricingService,
) -> dict[str, Any] | None:
    settings = gateway.settings
    if not isinstance(settings, PlategaGatewaySettingsDto) or not settings.autopay_enabled:
        return None
    if plan.is_trial:
        return None
    try:
        PlategaGateway.subscription_interval(duration.days)
        pricing = pricing_service.calculate_for_duration(
            replace(user, purchase_discount=0), duration, Currency.RUB
        )
    except (ValueError, PriceNotFoundError):
        return None
    if pricing.is_free:
        return None
    total = pricing_service.apply_payment_markup(
        pricing, Currency.RUB, checkout.payment_markup_for(gateway.type)
    )
    return {"title": settings.autopay_display_name, "amount": total.final_amount}


@inject
async def subscription_getter(
    dialog_manager: DialogManager,
    user: TelegramUserDto,
    subscription_dao: FromDishka[SubscriptionDao],
    gateway_dao: FromDishka[PaymentGatewayDao],
    settings_dao: FromDishka[SettingsDao],
    get_available_plans: FromDishka[GetAvailablePlans],
    autopay: FromDishka[PlategaAutopayService],
    yookassa_autopay: FromDishka[YooKassaAutopayService],
    **kwargs: Any,
) -> dict[str, Any]:
    current_subscription = await subscription_dao.get_current(user.id)
    has_active = bool(current_subscription and not current_subscription.is_trial)
    is_unlimited = current_subscription.is_unlimited if current_subscription else False
    additional = await subscription_dao.get_additional(user.id)
    limit = (await settings_dao.get()).extra.max_subscriptions
    renewable = bool(
        current_subscription
        and has_active
        and not is_unlimited
        and await get_available_plans.renewal(current_subscription.plan_snapshot.id)
    )
    payment = await autopay.current(user.id)
    gateway = await gateway_dao.get_by_type(PaymentGatewayType.PLATEGA)
    show_autopay_settings = bool(payment and payment.status in OPEN_STATUSES) or bool(
        gateway
        and gateway.is_active
        and isinstance(gateway.settings, PlategaGatewaySettingsDto)
        and gateway.settings.is_configured
        and gateway.settings.autopay_enabled
    )
    return {
        "has_active_subscription": has_active,
        "can_add": has_active and 1 + len(additional) < limit,
        "has_additional": bool(additional),
        "can_renew": renewable,
        "is_not_unlimited": not is_unlimited,
        "show_autopay_settings": show_autopay_settings,
        "show_yookassa_autopay": bool(await yookassa_autopay.current(user.id)),
    }


@inject
async def plan_getter(
    dialog_manager: DialogManager,
    user: TelegramUserDto,
    i18n: FromDishka[TranslatorRunner],
    plan_dao: FromDishka[PlanDao],
    subscription_dao: FromDishka[SubscriptionDao],
    match_plan: FromDishka[MatchPlan],
    **kwargs: Any,
) -> dict[str, Any]:
    plan_id: int = dialog_manager.start_data["plan_id"]  # type: ignore[call-overload, index, assignment]
    plan = await plan_dao.get_by_id(plan_id)

    if not plan:
        raise ValueError(f"Plan with id '{plan_id}' not found")

    current_subscription = await subscription_dao.get_current(user.id)

    if current_subscription:
        matched_plan = await match_plan.system(
            MatchPlanDto(plan_snapshot=current_subscription.plan_snapshot, plans=[plan])
        )

        if (
            matched_plan
            and plan.renewable
            and not current_subscription.is_unlimited
            and not current_subscription.is_trial
        ):
            purchase_type = PurchaseType.RENEW
        else:
            purchase_type = PurchaseType.CHANGE
    else:
        purchase_type = PurchaseType.NEW

    dialog_manager.dialog_data["only_single_plan"] = True
    dialog_manager.dialog_data["purchase_type"] = purchase_type

    return {
        "plan_id": [plan.id],
        "name": i18n.get(plan.name),
        "description": i18n.get(plan.description) if plan.description else False,
        "purchase_type": purchase_type,
    }


@inject
async def plans_getter(
    dialog_manager: DialogManager,
    user: TelegramUserDto,
    i18n: FromDishka[TranslatorRunner],
    get_available_plans: FromDishka[GetAvailablePlans],
    **kwargs: Any,
) -> dict[str, Any]:
    start_data = dialog_manager.start_data or {}
    if isinstance(start_data, dict) and "purchase_type" in start_data:
        dialog_manager.dialog_data.setdefault(
            "purchase_type", PurchaseType(start_data["purchase_type"])
        )
    plans = await get_available_plans.system(user)

    formatted_plans = [
        {
            "id": plan.id,
            "name": i18n.get(plan.name),
        }
        for plan in plans
    ]

    return {
        "plans": formatted_plans,
    }


async def _get_purchase_type_for_plan(
    user: TelegramUserDto,
    plan: PlanDto,
    subscription_dao: SubscriptionDao,
    match_plan: MatchPlan,
) -> PurchaseType:
    current_subscription = await subscription_dao.get_current(user.id)

    if current_subscription:
        matched_plan = await match_plan.system(
            MatchPlanDto(plan_snapshot=current_subscription.plan_snapshot, plans=[plan])
        )
        if (
            matched_plan
            and plan.renewable
            and not current_subscription.is_unlimited
            and not current_subscription.is_trial
        ):
            return PurchaseType.RENEW
        return PurchaseType.CHANGE

    return PurchaseType.NEW


async def _load_plan_from_start_data(
    dialog_manager: DialogManager,
    user: TelegramUserDto,
    retort: Retort,
    plan_dao: PlanDao,
    subscription_dao: SubscriptionDao,
    match_plan: MatchPlan,
) -> PlanDto | None:
    start_data = cast(dict[str, Any], dialog_manager.start_data or {})
    raw_plan_id = start_data.get("plan_id")
    raw_duration = start_data.get("selected_duration")

    if raw_plan_id is None or raw_duration is None:
        return None

    try:
        plan_id = int(raw_plan_id)
        selected_duration = int(raw_duration)
    except (TypeError, ValueError):
        logger.warning(
            f"{user.log} Invalid purchase start data: "
            f"plan_id='{raw_plan_id}', selected_duration='{raw_duration}'"
        )
        return None

    plan = await plan_dao.get_by_id(plan_id)

    if not plan:
        logger.warning(f"{user.log} Purchase start plan '{plan_id}' not found")
        return None

    duration = plan.get_duration(selected_duration)

    if not duration:
        logger.warning(
            f"{user.log} Purchase start duration '{selected_duration}' "
            f"not found for plan '{plan_id}'"
        )
        return None

    raw_purchase_type = start_data.get("purchase_type")

    if isinstance(raw_purchase_type, PurchaseType):
        purchase_type = raw_purchase_type
    elif isinstance(raw_purchase_type, str):
        try:
            purchase_type = PurchaseType(raw_purchase_type)
        except ValueError:
            logger.warning(f"{user.log} Invalid purchase type in start data: '{raw_purchase_type}'")
            purchase_type = await _get_purchase_type_for_plan(
                user=user,
                plan=plan,
                subscription_dao=subscription_dao,
                match_plan=match_plan,
            )
    else:
        purchase_type = await _get_purchase_type_for_plan(
            user=user,
            plan=plan,
            subscription_dao=subscription_dao,
            match_plan=match_plan,
        )

    dialog_manager.dialog_data[PlanDto.__name__] = retort.dump(plan)
    dialog_manager.dialog_data["selected_duration"] = duration.days
    dialog_manager.dialog_data["purchase_type"] = purchase_type
    dialog_manager.dialog_data["only_single_plan"] = bool(start_data.get("only_single_plan", True))
    dialog_manager.dialog_data["only_single_duration"] = bool(
        start_data.get("only_single_duration", True)
    )
    return plan


@inject
async def duration_getter(
    dialog_manager: DialogManager,
    user: TelegramUserDto,
    retort: FromDishka[Retort],
    i18n: FromDishka[TranslatorRunner],
    settings_dao: FromDishka[SettingsDao],
    pricing_service: FromDishka[PricingService],
    **kwargs: Any,
) -> dict[str, Any]:
    raw_plan = dialog_manager.dialog_data.get(PlanDto.__name__)

    if not raw_plan:
        raise UnknownIntent("PlanDto not found in subscription dialog data")

    plan = retort.load(raw_plan, PlanDto)
    settings = await settings_dao.get()
    currency = settings.default_currency
    pricing_service = await pricing_service.prepare(
        user, plan, dialog_manager.dialog_data.get("purchase_type", PurchaseType.NEW)
    )
    only_single_plan = dialog_manager.dialog_data.get("only_single_plan", False)
    dialog_manager.dialog_data["is_free"] = False
    durations = []
    shown_prices = {}
    for duration in plan.durations:
        key, kw = i18n_format_days(duration.days)
        if key == TimeUnitKey.MONTH:
            key = "btn-subscription.duration-month"
        price = pricing_service.calculate_for_duration(
            user, duration, currency, apply_discount=not plan.is_trial
        )
        shown_prices[f"{plan.id}/{duration.days}"] = str(price.final_amount)
        durations.append(
            {
                "days": duration.days,
                "period": i18n.get(key, **kw),
                "final_amount": price.final_amount,
                "discount_percent": price.discount_percent,
                "duration_discount_percent": pricing_service.get_duration_discount(
                    plan, duration, currency, applied_discount_percent=price.discount_percent
                ),
                "original_amount": price.original_amount,
                "currency": currency.symbol,
            }
        )

    dialog_manager.dialog_data["shown_prices"] = shown_prices
    plan_is_modified = 1 if dialog_manager.dialog_data.get("plan_is_modified", False) else 0

    return {
        "sale_percent": pricing_service.context.sale if pricing_service.context else 0,
        "plan": i18n.get(plan.name),
        "description": i18n.get(plan.description) if plan.description else False,
        "type": plan.type,
        "devices": i18n_format_device_limit(plan.device_limit),
        "traffic": i18n_format_traffic_limit(plan.traffic_limit),
        "durations": durations,
        "period": 0,
        "final_amount": 0,
        "currency": "",
        "only_single_plan": only_single_plan,
        "discount_percent": pricing_service.get_effective_discount(user),
        "is_personal_discount": pricing_service.is_largest_discount_personal(user),
        "plan_is_modified": plan_is_modified,
    }


@inject
async def payment_method_getter(
    dialog_manager: DialogManager,
    user: TelegramUserDto,
    retort: FromDishka[Retort],
    i18n: FromDishka[TranslatorRunner],
    plan_dao: FromDishka[PlanDao],
    subscription_dao: FromDishka[SubscriptionDao],
    payment_gateway_dao: FromDishka[PaymentGatewayDao],
    settings_dao: FromDishka[SettingsDao],
    match_plan: FromDishka[MatchPlan],
    pricing_service: FromDishka[PricingService],
    **kwargs: Any,
) -> dict[str, Any]:
    raw_plan = dialog_manager.dialog_data.get(PlanDto.__name__)

    if not raw_plan:
        plan = await _load_plan_from_start_data(
            dialog_manager=dialog_manager,
            user=user,
            retort=retort,
            plan_dao=plan_dao,
            subscription_dao=subscription_dao,
            match_plan=match_plan,
        )

        if not plan:
            logger.error("PlanDto not found in dialog data")
            await dialog_manager.start(state=Subscription.MAIN)
            return {}
    else:
        plan = retort.load(raw_plan, PlanDto)

    gateways = [
        gateway
        for gateway in await payment_gateway_dao.get_active()
        if gateway.available_in("telegram")
    ]
    selected_duration = dialog_manager.dialog_data["selected_duration"]
    only_single_duration = dialog_manager.dialog_data.get("only_single_duration", False)
    duration = plan.get_duration(selected_duration)

    if not duration:
        raise ValueError(f"Duration '{selected_duration}' not found in plan '{plan.name}'")

    pricing_service = await pricing_service.prepare(
        user, plan, dialog_manager.dialog_data.get("purchase_type", PurchaseType.NEW)
    )
    payment_methods: list[dict[str, Any]] = []
    checkout = (await settings_dao.get_fresh()).extra
    autopay_method = None
    yookassa_autopay = None
    for gateway in gateways:
        try:
            price = pricing_service.calculate_for_duration(
                user, duration, gateway.currency, apply_discount=not plan.is_trial
            )
        except PriceNotFoundError:
            logger.debug(
                f"{user.log} Skipping gateway '{gateway.type}' for plan '{plan.id}' "
                f"duration '{duration.days}': no price for '{gateway.currency}'"
            )
            continue

        payment_methods.extend(
            _get_payment_options(
                i18n, gateway, checkout_options(gateway, price, checkout, pricing_service)
            )
        )
        if dialog_manager.dialog_data.get("additional") or pricing_service.transient:
            continue
        yookassa_autopay = yookassa_autopay or _yookassa_autopay_option(
            gateway, plan, duration.days, price, checkout, pricing_service
        )
        autopay_method = autopay_method or _platega_autopay_option(
            gateway, user, plan, duration, checkout, pricing_service
        )

    dialog_manager.dialog_data["yookassa_autopay_quote"] = [
        (yookassa_autopay or {}).get(key)
        for key in ("price", "days", "currency_code", "markup_percent")
    ]
    payment_methods.sort(key=lambda method: not method["is_recommended"])
    dialog_manager.dialog_data["checkout_amounts"] = {
        method["option_id"]: str(method["final_amount"]) for method in payment_methods
    }
    if not payment_methods:
        logger.warning(
            f"{user.log} No payment methods available for plan '{plan.id}' "
            f"duration '{duration.days}'"
        )
        await dialog_manager.start(state=Subscription.MAIN)
        return {}

    key, kw = i18n_format_days(duration.days)

    plan_is_modified = 1 if dialog_manager.dialog_data.get("plan_is_modified", False) else 0

    return {
        "sale_percent": pricing_service.context.sale if pricing_service.context else 0,
        "plan": i18n.get(plan.name),
        "description": i18n.get(plan.description) if plan.description else False,
        "type": plan.type,
        "devices": i18n_format_device_limit(plan.device_limit),
        "traffic": i18n_format_traffic_limit(plan.traffic_limit),
        "period": i18n.get(key, **kw),
        "payment_methods": payment_methods,
        "autopay_method": autopay_method,
        "yookassa_autopay": yookassa_autopay,
        "final_amount": 0,
        "currency": "",
        "only_single_duration": only_single_duration,
        "discount_percent": 0 if plan.is_trial else pricing_service.get_effective_discount(user),
        "is_personal_discount": (
            False if plan.is_trial else pricing_service.is_largest_discount_personal(user)
        ),
        "plan_is_modified": plan_is_modified,
    }


@inject
async def confirm_getter(
    dialog_manager: DialogManager,
    user: TelegramUserDto,
    retort: FromDishka[Retort],
    i18n: FromDishka[TranslatorRunner],
    payment_gateway_dao: FromDishka[PaymentGatewayDao],
    pricing_service: FromDishka[PricingService],
    **kwargs: Any,
) -> dict[str, Any]:
    raw_plan = dialog_manager.dialog_data.get(PlanDto.__name__)

    if not raw_plan:
        raise UnknownIntent("PlanDto not found in subscription dialog data")

    plan = retort.load(raw_plan, PlanDto)
    selected_duration = dialog_manager.dialog_data["selected_duration"]
    only_single_duration = dialog_manager.dialog_data.get("only_single_duration", False)
    only_single_plan = dialog_manager.dialog_data.get("only_single_plan", False)
    is_free = dialog_manager.dialog_data.get("is_free", False)
    selected_payment_method = dialog_manager.dialog_data["selected_payment_method"]
    purchase_type = dialog_manager.dialog_data["purchase_type"]
    if PaymentGatewayType(selected_payment_method).is_retired:
        raise UnknownIntent("Payment gateway has been retired")
    payment_gateway = (
        PaymentGatewayDto(
            type=PaymentGatewayType(selected_payment_method),
            currency=Currency(dialog_manager.dialog_data["checkout_currency"]),
        )
        if is_free and any(d.days == selected_duration and d.free for d in plan.durations)
        else await payment_gateway_dao.get_by_type(selected_payment_method)
    )
    duration = plan.get_duration(selected_duration)

    if not duration:
        raise ValueError(f"Duration '{selected_duration}' not found in plan '{plan.name}'")

    if not payment_gateway:
        raise ValueError(f"Not found PaymentGateway by selected type '{selected_payment_method}'")

    result_url = dialog_manager.dialog_data["payment_url"]
    pricing_data = dialog_manager.dialog_data["final_pricing"]
    pricing = retort.load(pricing_data, PriceDetailsDto)

    key, kw = i18n_format_days(duration.days)
    gateways = [
        gateway
        for gateway in await payment_gateway_dao.get_active()
        if gateway.available_in("telegram")
    ]

    plan_is_modified = 1 if dialog_manager.dialog_data.get("plan_is_modified", False) else 0

    return {
        "purchase_type": purchase_type,
        "plan": i18n.get(plan.name),
        "description": i18n.get(plan.description) if plan.description else False,
        "type": plan.type,
        "devices": i18n_format_device_limit(plan.device_limit),
        "traffic": i18n_format_traffic_limit(plan.traffic_limit),
        "period": i18n.get(key, **kw),
        "payment_method": selected_payment_method,
        "renewal_id": dialog_manager.dialog_data.get("renewal_id"),
        "payment_method_title": i18n.get("msg-free-order")
        if is_free
        else _get_gateway_title(
            i18n,
            payment_gateway,
            dialog_manager.dialog_data.get(
                "rivara_payment_method"
                if payment_gateway.type == PaymentGatewayType.RIVARAPAY
                else "yookassa_payment_method"
            ),
        ),
        "final_amount": pricing.final_amount,
        "payment_markup": pricing.method_markup_amount,
        "sale_percent": pricing.plan_discount_percent,
        "credit_days": pricing.credit_days,
        "change_credit": pricing.change_credit,
        "discount_percent": pricing.discount_percent,
        "original_amount": pricing.original_amount,
        "is_personal_discount": pricing_service.is_largest_discount_personal(user),
        "currency": payment_gateway.currency.symbol,
        "url": result_url,
        "only_single_gateway": _only_one_payment_method(gateways),
        "only_single_duration": only_single_duration,
        "only_single_plan": only_single_plan,
        "is_free": is_free,
        "plan_is_modified": plan_is_modified,
    }


@inject
async def getter_connect(
    dialog_manager: DialogManager,
    config: AppConfig,
    user: TelegramUserDto,
    subscription_dao: FromDishka[SubscriptionDao],
    settings_dao: FromDishka[SettingsDao],
    **kwargs: Any,
) -> dict[str, Any]:
    current_subscription = await subscription_dao.get_current(user.id)

    if not current_subscription:
        raise ValueError(f"User '{user.telegram_id}' has no active subscription after purchase")

    settings = await settings_dao.get()

    return {
        "is_mini_app": config.bot.is_mini_app,
        "is_mini_app_reserve": config.bot.is_mini_app and settings.extra.mini_app_reserve,
        "connection_url": config.bot.mini_app_url or current_subscription.url,
        "subscription_url": current_subscription.url,
        "has_subscription_url": bool(current_subscription.url),
        "connectable": True,
    }


@inject
async def success_payment_getter(
    dialog_manager: DialogManager,
    config: AppConfig,
    user: TelegramUserDto,
    subscription_dao: FromDishka[SubscriptionDao],
    settings_dao: FromDishka[SettingsDao],
    i18n: FromDishka[TranslatorRunner],
    **kwargs: Any,
) -> dict[str, Any]:
    start_data = cast(dict[str, Any], dialog_manager.start_data)
    purchase_type: PurchaseType = start_data["purchase_type"]
    subscription = await subscription_dao.get_current(user.id)

    if not subscription:
        raise ValueError(f"User '{user.telegram_id}' has no active subscription after purchase")

    settings = await settings_dao.get()

    return {
        "purchase_type": purchase_type,
        "plan_name": i18n.get(subscription.plan_snapshot.name),
        "traffic_limit": i18n_format_traffic_limit(subscription.traffic_limit),
        "device_limit": i18n_format_device_limit(subscription.device_limit),
        "expire_time": i18n_format_expire_time(subscription.expire_at),
        "next_reset_at": 0,
        "added_duration": i18n_format_days(subscription.plan_snapshot.duration),
        "is_mini_app": config.bot.is_mini_app,
        "is_mini_app_reserve": config.bot.is_mini_app and settings.extra.mini_app_reserve,
        "connection_url": config.bot.mini_app_url or subscription.url,
        "subscription_url": subscription.url,
        "has_subscription_url": bool(subscription.url),
        "connectable": True,
    }


@inject
async def connections_getter(
    dialog_manager: DialogManager,
    user: TelegramUserDto,
    i18n: FromDishka[TranslatorRunner],
    subscription_dao: FromDishka[SubscriptionDao],
    get_available_plans: FromDishka[GetAvailablePlans],
    **kwargs: Any,
) -> dict[str, Any]:
    primary = await subscription_dao.get_current(user.id)
    additional = await subscription_dao.get_additional(user.id)
    links = []
    renewals = []
    for sub in ([primary] if primary else []) + additional:
        title = f"{i18n.get(sub.plan_snapshot.name)} · #{sub.id}"
        if primary and sub.id == primary.id:
            title = f"⭐ {title}"
        if sub.is_active and sub.url:
            links.append({"id": sub.id, "title": title, "url": sub.url})
        if (
            sub.plan_snapshot.additional
            and not sub.is_unlimited
            and not sub.is_trial
            and await get_available_plans.renewal(sub.plan_snapshot.id)
        ):
            renewals.append({"id": sub.id, "title": title})
    return {"links": links, "renewals": renewals, "no_links": not links}
