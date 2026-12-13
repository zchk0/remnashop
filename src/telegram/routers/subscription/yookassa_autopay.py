from uuid import UUID

from adaptix import Retort
from aiogram.types import CallbackQuery
from aiogram_dialog import DialogManager
from aiogram_dialog.widgets.kbd import Button
from dishka import FromDishka
from dishka.integrations.aiogram_dialog import inject
from httpx import HTTPError

from src.application.common import Notifier
from src.application.common.dao import PaymentGatewayDao, SettingsDao, TransactionDao
from src.application.dto import PaymentResultDto, PlanDto, PlanSnapshotDto, TelegramUserDto
from src.application.dto.payment_gateway import YooKassaGatewaySettingsDto
from src.application.services import PricingService
from src.application.use_cases.gateways.commands.payment import CreatePayment, CreatePaymentDto
from src.core.constants import USER_KEY
from src.core.enums import PaymentGatewayType, PurchaseType
from src.core.exceptions import CheckoutPriceChangedError, GatewayNotConfiguredError
from src.infrastructure.services.yookassa_autopay import YooKassaAutopayService
from src.telegram.states import Subscription


@inject
async def on_yookassa_autopay_consent(
    callback: CallbackQuery,
    widget: Button,
    manager: DialogManager,
    retort: FromDishka[Retort],
    gateway_dao: FromDishka[PaymentGatewayDao],
    settings_dao: FromDishka[SettingsDao],
    pricing: FromDishka[PricingService],
    create_payment: FromDishka[CreatePayment],
    autopay: FromDishka[YooKassaAutopayService],
    notifier: FromDishka[Notifier],
) -> None:
    if manager.dialog_data.get("additional"):
        return
    user: TelegramUserDto = manager.middleware_data[USER_KEY]
    gateway_type = PaymentGatewayType.YOOKASSA
    gateway = await gateway_dao.get_by_type(gateway_type)
    if (
        not gateway
        or not isinstance(gateway.settings, YooKassaGatewaySettingsDto)
        or (not gateway.is_active or not gateway.settings.autopay_enabled)
    ):
        await notifier.notify_user(user, i18n_key="ntf-yookassa-autopay-unavailable")
        return
    raw_plan = manager.dialog_data.get(PlanDto.__name__)
    quote = manager.dialog_data.get("yookassa_autopay_quote")
    if not raw_plan or not quote:
        await manager.switch_to(Subscription.PAYMENT_METHOD)
        return
    plan = retort.load(raw_plan, PlanDto)
    days = manager.dialog_data["selected_duration"]
    duration = plan.get_duration(days)
    if plan.is_trial or duration is None or days <= 0:
        return
    snapshot = PlanSnapshotDto.from_plan(plan, days)
    pricing = await pricing.prepare(user, plan, PurchaseType(manager.dialog_data["purchase_type"]))
    price = pricing.calculate_for_duration(user, duration, gateway.currency)
    settings = (await settings_dao.get_fresh()).extra
    final_price = pricing.apply_payment_markup(
        price, gateway.currency, settings.payment_markup_for(gateway_type, "bank_card")
    )
    confirmed_quote = (
        str(final_price.final_amount),
        days,
        gateway.currency.value,
        str(final_price.method_markup_percent),
    )
    if price.is_free or confirmed_quote != tuple(quote):
        await notifier.notify_user(user, i18n_key="ntf-yookassa-autopay-unavailable")
        await manager.switch_to(Subscription.PAYMENT_METHOD)
        return
    purchase_type = PurchaseType(manager.dialog_data["purchase_type"])

    async def create_checkout() -> PaymentResultDto:
        return await create_payment(
            user,
            CreatePaymentDto(
                plan_snapshot=snapshot,
                pricing=price,
                purchase_type=purchase_type,
                gateway_type=gateway_type,
                save_payment_method=True,
                expected_final_amount=final_price.final_amount,
            ),
        )

    await callback.answer()
    try:
        result = await autopay.enroll(user.id, create_checkout)
    except CheckoutPriceChangedError:
        await notifier.notify_user(user, i18n_key="ntf-subscription.checkout-price-changed")
        await manager.switch_to(Subscription.PAYMENT_METHOD)
        return
    except (ValueError, HTTPError, GatewayNotConfiguredError):
        await notifier.notify_user(user, i18n_key="ntf-yookassa-autopay-unavailable")
        return
    manager.dialog_data.update(
        selected_payment_method=gateway_type,
        yookassa_payment_method="bank_card",
        only_single_payment_method=False,
        payment_id=str(result.id),
        payment_url=result.url,
        final_pricing=retort.dump(result.pricing or final_price),
    )
    await manager.switch_to(Subscription.CONFIRM)


@inject
async def yookassa_autopay_getter(
    dialog_manager: DialogManager,
    user: TelegramUserDto,
    autopay: FromDishka[YooKassaAutopayService],
    transaction_dao: FromDishka[TransactionDao],
    **kwargs: object,
) -> dict[str, object]:
    mandate = await autopay.current(user.id)
    if not mandate:
        return {"yookassa_autopay_active": False}
    dialog_manager.dialog_data["yookassa_mandate"] = str(mandate.seed_payment_id)
    order = await transaction_dao.get_by_payment_id(mandate.seed_payment_id)
    if not order:
        return {"yookassa_autopay_active": False}
    active = bool(mandate.encrypted_method)
    return {
        "yookassa_autopay_active": True,
        "yookassa_autopay_card_saved": int(active),
        "yookassa_autopay_price": order.pricing.final_amount,
        "yookassa_autopay_currency": order.currency.symbol,
        "yookassa_autopay_days": order.plan_snapshot.duration,
        "yookassa_autopay_checkout": None if active else mandate.payment_url,
    }


@inject
async def on_yookassa_autopay_cancel(
    callback: CallbackQuery,
    widget: Button,
    manager: DialogManager,
    autopay: FromDishka[YooKassaAutopayService],
    notifier: FromDishka[Notifier],
) -> None:
    user: TelegramUserDto = manager.middleware_data[USER_KEY]
    seed_payment_id = manager.dialog_data.get("yookassa_mandate")
    if seed_payment_id:
        await autopay.cancel(user.id, UUID(seed_payment_id))
        await notifier.notify_user(user, i18n_key="ntf-yookassa-autopay-disabled")
    await manager.switch_to(Subscription.MAIN)
