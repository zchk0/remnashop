import uuid
from dataclasses import dataclass
from uuid import UUID

from httpx import HTTPError
from loguru import logger

from src.application.common import (
    EventPublisher,
    Interactor,
    Notifier,
    Redirect,
    TranslatorHub,
)
from src.application.common.dao import (
    PaymentGatewayDao,
    ReferralDao,
    SubscriptionDao,
    TransactionDao,
    UserDao,
)
from src.application.common.policy import Permission
from src.application.common.uow import UnitOfWork
from src.application.dto import (
    MessagePayloadDto,
    PaymentResultDto,
    PlanSnapshotDto,
    PriceDetailsDto,
    TransactionDto,
    UserDto,
)
from src.application.dto.payment_gateway import (
    CryptomusGatewaySettingsDto,
    CryptoPayGatewaySettingsDto,
    FlippayGatewaySettingsDto,
    FlippayPaymentMethodDto,
    FreeKassaGatewaySettingsDto,
    HeleketGatewaySettingsDto,
    MulenPayGatewaySettingsDto,
    PayMasterGatewaySettingsDto,
    PaymentGatewayDto,
    PlategaGatewaySettingsDto,
    RivaraGatewaySettingsDto,
    RivaraPaymentMethodDto,
    RoboKassaGatewaySettingsDto,
    TelegramStarsGatewaySettingsDto,
    UrlPayGatewaySettingsDto,
    ValutixGatewaySettingsDto,
    WataGatewaySettingsDto,
    YooKassaGatewaySettingsDto,
    YooMoneyGatewaySettingsDto,
)
from src.application.events import UserPurchaseEvent
from src.application.use_cases.gateways.queries.providers import GetPaymentGatewayInstance
from src.application.use_cases.referral.commands.rewards import (
    AssignReferralRewards,
    AssignReferralRewardsDto,
)
from src.application.use_cases.subscription.commands.purchase import (
    PurchaseSubscription,
    PurchaseSubscriptionDto,
)
from src.core.enums import (
    Currency,
    PaymentGatewayType,
    PurchaseType,
    Role,
    SystemNotificationType,
    TransactionStatus,
)
from src.core.exceptions import (
    GatewayNotConfiguredError,
    PaymentCheckUnavailableError,
    PlategaPaymentCheckUnavailableError,
    PurchaseError,
)
from src.core.utils.i18n_helpers import (
    i18n_format_days,
    i18n_format_device_limit,
    i18n_format_traffic_limit,
)
from src.core.utils.time import datetime_now
from src.infrastructure.payment_gateways import FlippayGateway, PlategaGateway, RivaraGateway
from src.infrastructure.payment_gateways.base import (
    STATUS_CHECK_GATEWAYS,
    BasePaymentGateway,
    has_payment_status_lookup,
    validate_payment_amount,
)
from src.infrastructure.payment_gateways.robokassa import RobokassaGateway
from src.infrastructure.payment_gateways.yookassa import YookassaGateway
from src.infrastructure.payment_gateways.yoomoney import YoomoneyGateway
from src.infrastructure.services.platega_autopay import PlategaAutopayService


def _rivara_customer_email(actor: UserDto) -> str:
    if actor.telegram_id is not None:
        return f"{actor.telegram_id}@telegram.org"
    email = actor.billing_email or actor.email
    if not email:
        raise ValueError("Rivara Pay requires a customer email or Telegram ID")
    return email


class CreateDefaultPaymentGateway(Interactor[None, None]):
    required_permission = None

    def __init__(self, uow: UnitOfWork, gateway_dao: PaymentGatewayDao) -> None:
        self.uow = uow
        self.gateway_dao = gateway_dao

    async def _execute(self, actor: UserDto, data: None) -> None:
        async with self.uow:
            created_any = False

            for gateway_type in PaymentGatewayType:
                if await self.gateway_dao.get_by_type(gateway_type):
                    continue

                created_any = True

                is_active = gateway_type == PaymentGatewayType.TELEGRAM_STARS

                settings_map = {
                    PaymentGatewayType.TELEGRAM_STARS: TelegramStarsGatewaySettingsDto,
                    PaymentGatewayType.YOOKASSA: YooKassaGatewaySettingsDto,
                    PaymentGatewayType.YOOMONEY: YooMoneyGatewaySettingsDto,
                    PaymentGatewayType.CRYPTOMUS: CryptomusGatewaySettingsDto,
                    PaymentGatewayType.HELEKET: HeleketGatewaySettingsDto,
                    PaymentGatewayType.CRYPTOPAY: CryptoPayGatewaySettingsDto,
                    PaymentGatewayType.FREEKASSA: FreeKassaGatewaySettingsDto,
                    PaymentGatewayType.MULENPAY: MulenPayGatewaySettingsDto,
                    PaymentGatewayType.PAYMASTER: PayMasterGatewaySettingsDto,
                    PaymentGatewayType.PLATEGA: PlategaGatewaySettingsDto,
                    PaymentGatewayType.ROBOKASSA: RoboKassaGatewaySettingsDto,
                    PaymentGatewayType.URLPAY: UrlPayGatewaySettingsDto,
                    PaymentGatewayType.VALUTIX: ValutixGatewaySettingsDto,
                    PaymentGatewayType.WATA: WataGatewaySettingsDto,
                    PaymentGatewayType.FLIPPAY: FlippayGatewaySettingsDto,
                    PaymentGatewayType.RIVARAPAY: RivaraGatewaySettingsDto,
                }
                dto_class = settings_map.get(gateway_type)
                settings = dto_class() if dto_class else None

                await self.gateway_dao.create(
                    PaymentGatewayDto(
                        type=gateway_type,
                        currency=Currency.from_gateway_type(gateway_type),
                        is_active=is_active,
                        settings=settings,
                    )
                )
                logger.info(f"Payment gateway '{gateway_type}' created")

            if created_any:
                await self._reorder_to_enum()

            await self.uow.commit()

    async def _reorder_to_enum(self) -> None:
        order = {gateway_type: i for i, gateway_type in enumerate(PaymentGatewayType, start=1)}

        for gateway in await self.gateway_dao.get_all():
            desired_index = order[gateway.type]
            if gateway.order_index != desired_index:
                gateway.order_index = desired_index
                await self.gateway_dao.update(gateway)


@dataclass(frozen=True)
class CreatePaymentDto:
    plan_snapshot: PlanSnapshotDto
    pricing: PriceDetailsDto
    purchase_type: PurchaseType
    gateway_type: PaymentGatewayType
    payment_method: int | str | None = None
    channel: str = "telegram"
    save_payment_method: bool = False


class CreatePayment(Interactor[CreatePaymentDto, PaymentResultDto]):
    required_permission = Permission.PUBLIC

    def __init__(
        self,
        uow: UnitOfWork,
        payment_gateway_dao: PaymentGatewayDao,
        transaction_dao: TransactionDao,
        get_payment_gateway_instance: GetPaymentGatewayInstance,
        translator_hub: TranslatorHub,
    ) -> None:
        self.uow = uow
        self.payment_gateway_dao = payment_gateway_dao
        self.transaction_dao = transaction_dao
        self.get_payment_gateway_instance = get_payment_gateway_instance
        self.translator_hub = translator_hub

    async def _execute(self, actor: UserDto, data: CreatePaymentDto) -> PaymentResultDto:
        gateway_instance = await self.get_payment_gateway_instance.system(data.gateway_type)
        if not gateway_instance.data.available_in(data.channel):
            raise ValueError("Payment gateway is unavailable in this channel")
        if data.save_payment_method and (
            not isinstance(gateway_instance, YookassaGateway)
            or data.pricing.is_free
            or data.plan_snapshot.is_trial
            or data.plan_snapshot.duration <= 0
        ):
            raise ValueError("This purchase does not support a saved card")
        if isinstance(gateway_instance, RivaraGateway) and gateway_instance.is_test_mode:
            raise ValueError("A test Rivara Pay API key cannot be used for subscription purchases")
        i18n = self.translator_hub.get_translator_by_locale(actor.language)

        key, kw = i18n_format_days(data.plan_snapshot.duration)
        details = i18n.get(
            "payment-invoice-description",
            purchase_type=data.purchase_type,
            name=i18n.get(data.plan_snapshot.name),
            duration=i18n.get(key, **kw),
        )

        if data.pricing.is_free:
            return await self._create_free_order(actor, data, gateway_instance.data)

        flippay_method, rivara_method, yookassa_method = self._get_checkout_methods(
            gateway_instance, data.payment_method
        )
        selected_method = flippay_method or rivara_method

        transaction = TransactionDto(
            payment_id=uuid.uuid4(),
            user_id=actor.id,
            status=TransactionStatus.PENDING,
            purchase_type=data.purchase_type,
            gateway_type=gateway_instance.data.type,
            gateway_display_name=(
                selected_method.title
                if selected_method
                else (
                    gateway_instance.data.settings.display_name
                    if gateway_instance.data.settings
                    else None
                )
            ),
            payment_method=str(selected_method.id) if selected_method else yookassa_method,
            pricing=data.pricing,
            currency=gateway_instance.data.currency,
            plan_snapshot=data.plan_snapshot,
        )

        async with self.uow:
            if isinstance(gateway_instance, RobokassaGateway):
                transaction = await self.transaction_dao.create(transaction)
                if transaction.id <= 0:
                    raise ValueError("Robokassa requires a saved invoice ID")
                payment = await gateway_instance.handle_create_payment(
                    amount=data.pricing.final_amount,
                    details=details,
                    invoice_id=transaction.id,
                    order_id=transaction.payment_id,
                )
                transaction.provider_payment_id = payment.provider_payment_id
                await self.transaction_dao.update(transaction)
                await self.uow.commit()
                return payment
            if isinstance(gateway_instance, YookassaGateway):
                account = gateway_instance.settings.shop_for(data.channel)
                transaction.gateway_account = account
                payment = await gateway_instance.handle_create_payment(
                    amount=data.pricing.final_amount,
                    details=details,
                    account=account,
                    payment_method=yookassa_method,
                    save_payment_method=data.save_payment_method,
                )
            elif isinstance(gateway_instance, RivaraGateway) and rivara_method:
                payment = await gateway_instance.handle_create_payment(
                    amount=data.pricing.final_amount,
                    details=details,
                    payment_method=rivara_method.id,
                    customer_email=_rivara_customer_email(actor),
                )
            elif isinstance(gateway_instance, FlippayGateway) and flippay_method:
                payment = await gateway_instance.handle_create_payment(
                    amount=data.pricing.final_amount,
                    details=details,
                    payment_method=flippay_method.id,
                )
            else:
                payment = await gateway_instance.handle_create_payment(
                    amount=data.pricing.final_amount,
                    details=details,
                )

            transaction.payment_id = payment.id
            transaction.provider_payment_id = payment.provider_payment_id
            await self.transaction_dao.create(transaction)
            await self.uow.commit()

        logger.info(f"Created transaction '{payment.id}' for user {actor.log}")
        return payment

    @staticmethod
    def _get_checkout_methods(
        gateway_instance: BasePaymentGateway, method_id: int | str | None
    ) -> tuple[FlippayPaymentMethodDto | None, RivaraPaymentMethodDto | None, str | None]:
        flippay_method = None
        if isinstance(gateway_instance, FlippayGateway):
            if method_id is not None and type(method_id) is not int:
                raise ValueError("Invalid FlipPay payment method")
            flippay_method = gateway_instance.settings.get_payment_method(method_id)
        rivara_method = None
        if isinstance(gateway_instance, RivaraGateway):
            if method_id is not None and not isinstance(method_id, str):
                raise ValueError("Invalid Rivara Pay payment method")
            rivara_method = gateway_instance.settings.get_payment_method(method_id)
        yookassa_method = None
        if isinstance(gateway_instance, YookassaGateway) and method_id is not None:
            if method_id not in gateway_instance.settings.enabled_methods:
                raise ValueError("Select an enabled YooKassa payment method")
            yookassa_method = str(method_id)
        return flippay_method, rivara_method, yookassa_method

    async def _create_free_order(
        self, actor: UserDto, data: CreatePaymentDto, gateway: PaymentGatewayDto
    ) -> PaymentResultDto:
        async with self.uow:
            existing = await self.transaction_dao.get_recent_pending(
                user_id=actor.id,
                plan_id=data.plan_snapshot.id,
                duration_days=data.plan_snapshot.duration,
                gateway_type=gateway.type,
            )
            if existing is not None:
                logger.info(
                    f"Reusing pending transaction '{existing.payment_id}' "
                    f"for user '{actor.remna_name}'"
                )
                return PaymentResultDto(id=existing.payment_id, url=None)

            transaction = TransactionDto(
                payment_id=uuid.uuid4(),
                user_id=actor.id,
                status=TransactionStatus.PENDING,
                purchase_type=data.purchase_type,
                gateway_type=gateway.type,
                pricing=data.pricing,
                currency=gateway.currency,
                plan_snapshot=data.plan_snapshot,
            )
            await self.transaction_dao.create(transaction)
            await self.uow.commit()

        logger.info(f"Payment for user '{actor.remna_name}' not created because pricing is free")
        return PaymentResultDto(id=transaction.payment_id, url=None)


class CreateTestPayment(Interactor[PaymentGatewayType, PaymentResultDto]):
    required_permission = Permission.REMNASHOP_GATEWAYS

    def __init__(
        self,
        uow: UnitOfWork,
        payment_gateway_dao: PaymentGatewayDao,
        transaction_dao: TransactionDao,
        get_payment_gateway_instance: GetPaymentGatewayInstance,
        translator_hub: TranslatorHub,
    ) -> None:
        self.uow = uow
        self.payment_gateway_dao = payment_gateway_dao
        self.transaction_dao = transaction_dao
        self.get_payment_gateway_instance = get_payment_gateway_instance
        self.translator_hub = translator_hub

    async def _execute(self, actor: UserDto, gateway_type: PaymentGatewayType) -> PaymentResultDto:
        gateway_instance = await self.get_payment_gateway_instance.system(gateway_type)
        i18n = self.translator_hub.get_translator_by_locale(actor.language)

        test_pricing = PriceDetailsDto.test()
        test_plan_snapshot = PlanSnapshotDto.test()

        flippay_method = None
        rivara_method = None
        if isinstance(gateway_instance, RivaraGateway):
            rivara_methods = gateway_instance.settings.enabled_methods
            if not rivara_methods:
                raise ValueError("No enabled Rivara Pay payment methods")
            rivara_method = rivara_methods[0]
            payment = await gateway_instance.handle_create_payment(
                amount=test_pricing.final_amount,
                details=i18n.get("test-payment"),
                payment_method=rivara_method.id,
                customer_email=_rivara_customer_email(actor),
            )
        elif isinstance(gateway_instance, FlippayGateway):
            methods = gateway_instance.settings.enabled_methods
            if not methods:
                raise ValueError("No enabled FlipPay payment methods")
            flippay_method = methods[0]
            test_pricing.original_amount = max(test_pricing.final_amount, flippay_method.min_amount)
            test_pricing.final_amount = test_pricing.original_amount
            payment = await gateway_instance.handle_create_payment(
                amount=test_pricing.final_amount,
                details=i18n.get("test-payment"),
                payment_method=flippay_method.id,
            )
        else:
            payment = await gateway_instance.handle_create_payment(
                amount=test_pricing.final_amount,
                details=i18n.get("test-payment"),
            )

        selected_method = flippay_method or rivara_method
        async with self.uow:
            transaction = TransactionDto(
                payment_id=payment.id,
                provider_payment_id=payment.provider_payment_id,
                user_id=actor.id,
                status=TransactionStatus.PENDING,
                is_test=True,
                purchase_type=PurchaseType.NEW,
                gateway_type=gateway_instance.data.type,
                gateway_display_name=(
                    selected_method.title
                    if selected_method
                    else (
                        gateway_instance.data.settings.display_name
                        if gateway_instance.data.settings
                        else None
                    )
                ),
                payment_method=str(selected_method.id) if selected_method else None,
                pricing=test_pricing,
                currency=gateway_instance.data.currency,
                plan_snapshot=test_plan_snapshot,
            )
            await self.transaction_dao.create(transaction)
            await self.uow.commit()

        logger.info(f"Created test transaction '{payment.id}' for user {actor.log}")
        return payment


@dataclass(frozen=True)
class ProcessPaymentDto:
    payment_id: UUID
    new_transaction_status: TransactionStatus
    gateway_type: PaymentGatewayType
    recover_canceled: bool = False
    callback_payment_id: str | None = None
    callback_amount: str | None = None
    confirmed_method: str | None = None
    status_checked: bool = False
    issued_by: int | None = None
    issue_reason: str | None = None


class ProcessPayment(Interactor[ProcessPaymentDto, bool]):
    required_permission = None

    def __init__(
        self,
        uow: UnitOfWork,
        user_dao: UserDao,
        transaction_dao: TransactionDao,
        subscription_dao: SubscriptionDao,
        referral_dao: ReferralDao,
        event_publisher: EventPublisher,
        notifier: Notifier,
        redirect: Redirect,
        assign_referral_rewards: AssignReferralRewards,
        purchase_subscription: PurchaseSubscription,
        autopay: PlategaAutopayService,
        get_payment_gateway_instance: GetPaymentGatewayInstance,
    ) -> None:
        self.uow = uow
        self.user_dao = user_dao
        self.transaction_dao = transaction_dao
        self.subscription_dao = subscription_dao
        self.referral_dao = referral_dao
        self.event_publisher = event_publisher
        self.notifier = notifier
        self.redirect = redirect
        self.assign_referral_rewards = assign_referral_rewards
        self.purchase_subscription = purchase_subscription
        self.autopay = autopay
        self.get_payment_gateway_instance = get_payment_gateway_instance

    async def _execute(self, actor: UserDto, data: ProcessPaymentDto) -> bool:  # noqa: C901
        """Return whether this call handled a successful purchase."""
        payment_id = data.payment_id
        new_status = data.new_transaction_status

        async with self.uow:
            transaction = await self.transaction_dao.get_by_payment_id(payment_id)

            if not transaction:
                logger.critical(f"Transaction not found for '{payment_id}'")
                return False

            if transaction.gateway_type != data.gateway_type:
                logger.error(
                    f"Gateway mismatch for transaction '{payment_id}': "
                    f"expected '{transaction.gateway_type}', got '{data.gateway_type}'"
                )
                return False

            user = await self.user_dao.get_by_id(transaction.user_id)

            if not user:
                logger.critical(f"User not found for transaction '{payment_id}'")
                return False

            verified_method = data.confirmed_method
            supports_lookup = (
                transaction.gateway_type in STATUS_CHECK_GATEWAYS
                and not transaction.pricing.is_free
            )
            needs_provider_check = supports_lookup and (
                new_status == TransactionStatus.COMPLETED
                or (
                    new_status in {TransactionStatus.CANCELED, TransactionStatus.FAILED}
                    and transaction.status == TransactionStatus.PENDING
                )
            )
            was_manually_issued = (
                transaction.status == TransactionStatus.COMPLETED
                and transaction.issued_by is not None
                and transaction.paid_after_issue_at is None
                and data.issued_by is None
            )
            if (
                new_status == TransactionStatus.COMPLETED
                and not was_manually_issued
                and transaction.status
                in {
                    TransactionStatus.COMPLETED,
                    TransactionStatus.REFUNDED,
                }
            ):
                return False
            if needs_provider_check and not data.status_checked and data.issued_by is None:
                verified_method, confirmed = await self._confirm_provider_payment(transaction, data)
                if not confirmed:
                    return False
            if (
                new_status == TransactionStatus.COMPLETED
                and transaction.gateway_type == PaymentGatewayType.YOOMONEY
                and not transaction.pricing.is_free
                and data.issued_by is None
            ):
                await self._verify_yoomoney_payment(transaction, data)

            if new_status == TransactionStatus.CANCELED:
                updated = await self.transaction_dao.transition_status(
                    payment_id,
                    TransactionStatus.CANCELED,
                    (TransactionStatus.PENDING,),
                )
                if not updated:
                    logger.warning(
                        f"Cancel transition did not match for '{payment_id}', "
                        f"user '{user.remna_name}' — already transitioned"
                    )
                    return False
                await self.uow.commit()
                logger.info(f"Payment canceled '{payment_id}' for user {user.log}")
                return False

            elif new_status == TransactionStatus.FAILED:
                updated = await self.transaction_dao.transition_status(
                    payment_id,
                    TransactionStatus.FAILED,
                    (TransactionStatus.PENDING,),
                )
                if not updated:
                    logger.warning(
                        f"Failed transition did not match for '{payment_id}', "
                        f"user '{user.remna_name}' — already transitioned"
                    )
                    return False
                await self.uow.commit()
                logger.info(f"Payment failed '{payment_id}' for user {user.log}")
                return False

            elif new_status == TransactionStatus.COMPLETED:
                allowed_current: tuple[TransactionStatus, ...] = (
                    TransactionStatus.PENDING,
                    TransactionStatus.FAILED,
                )
                if transaction.is_platega_one_time_payment:
                    # The manual recheck and expiry sweep already verified this order.
                    if (
                        data.issued_by is None
                        and not data.recover_canceled
                        and not await self._confirm_platega_payment(transaction)
                    ):
                        return False
                    allowed_current += (TransactionStatus.CANCELED,)
                elif transaction.gateway_type == PaymentGatewayType.PLATEGA and (
                    transaction.payment_method == "6"
                ):
                    logger.warning(f"Recurring Platega charge '{payment_id}' requires its own flow")
                    return False
                elif (
                    supports_lookup
                    or data.gateway_type
                    in {
                        PaymentGatewayType.RIVARAPAY,
                        PaymentGatewayType.YOOMONEY,
                        PaymentGatewayType.TELEGRAM_STARS,
                    }
                    or (data.recover_canceled and data.gateway_type == PaymentGatewayType.FLIPPAY)
                ):
                    allowed_current += (TransactionStatus.CANCELED,)
                if data.issued_by is not None:
                    allowed_current = (TransactionStatus.PENDING, TransactionStatus.CANCELED)
                if was_manually_issued:
                    await self.transaction_dao.record_payment_after_issue(
                        payment_id, data.callback_payment_id
                    )
                    await self.uow.commit()
                    return False
                updated = await self.transaction_dao.transition_status(
                    payment_id,
                    TransactionStatus.COMPLETED,
                    allowed_current,
                )
                if not updated:
                    if data.issued_by is None:
                        current = await self.transaction_dao.get_by_payment_id(payment_id)
                        if current and current.issued_by is not None:
                            await self.transaction_dao.record_payment_after_issue(
                                payment_id, data.callback_payment_id
                            )
                            await self.uow.commit()
                    logger.warning(
                        f"Completed transition did not match for '{payment_id}', "
                        f"user '{user.remna_name}' — already transitioned"
                    )
                    return False
                if verified_method is not None:
                    transaction.payment_method = verified_method
                if data.issued_by is not None:
                    transaction.issued_by = data.issued_by
                    transaction.issue_reason = data.issue_reason
                    transaction.issued_at = datetime_now()
                callback_ref = (
                    (
                        supports_lookup
                        or transaction.gateway_type == PaymentGatewayType.TELEGRAM_STARS
                    )
                    and data.callback_payment_id
                    and not transaction.provider_payment_id
                )
                if callback_ref:
                    transaction.provider_payment_id = data.callback_payment_id
                if verified_method is not None or data.issued_by is not None or callback_ref:
                    await self.transaction_dao.update(transaction)
                await self.uow.commit()

            elif new_status == TransactionStatus.REFUNDED:
                if (
                    transaction.gateway_type == PaymentGatewayType.YOOKASSA
                    and not data.status_checked
                    and transaction.status == TransactionStatus.COMPLETED
                ):
                    if not data.callback_payment_id:
                        return False
                    await self._verify_yookassa_refund(transaction, data.callback_payment_id)
                updated = await self.transaction_dao.transition_status(
                    payment_id,
                    TransactionStatus.REFUNDED,
                    (TransactionStatus.COMPLETED,),
                )
                if not updated:
                    logger.warning(
                        f"Refund transition did not match for '{payment_id}', "
                        f"user '{user.remna_name}' — not in COMPLETED"
                    )
                    return False
                await self.uow.commit()
                logger.warning(f"Payment refunded '{payment_id}' for user {user.log}")
                if transaction.is_test:
                    return False
                await self.notifier.notify_admins(
                    MessagePayloadDto(
                        i18n_key="event-payment.refunded",
                        i18n_kwargs={
                            "payment_id": str(payment_id),
                            "gateway_type": transaction.gateway_type,
                            "final_amount": transaction.pricing.final_amount,
                            "original_amount": transaction.pricing.original_amount,
                            "discount_percent": transaction.pricing.discount_percent,
                            "currency": transaction.currency.symbol,
                            "telegram_id": user.telegram_id or 0,
                            "username": user.username or 0,
                            "name": user.name,
                            "email": user.email,
                        },
                    )
                )
                # Subscription revocation is a separate task (out of scope here)
                return False

            else:
                logger.warning(
                    f"Received unhandled transaction status '{new_status}' "
                    f"for payment '{payment_id}', user '{user.remna_name}'"
                )
                return False

        # UoW closed cleanly; purchase_subscription will open its own UoW
        await self._handle_success(user, transaction)
        logger.info(f"Payment succeeded '{payment_id}' for user {user.log}")
        return True

    async def _confirm_provider_payment(
        self, transaction: TransactionDto, data: ProcessPaymentDto
    ) -> tuple[str | None, bool]:
        if not has_payment_status_lookup(transaction, data.callback_payment_id):
            logger.warning(f"Cannot check provider order '{transaction.payment_id}' without its ID")
            return None, False
        if transaction.gateway_type == PaymentGatewayType.ROBOKASSA and data.callback_amount:
            validate_payment_amount(transaction, data.callback_amount, "RUB")
        try:
            gateway = await self.get_payment_gateway_instance.for_webhook(transaction.gateway_type)
            await self.uow.commit()
            check = await gateway.check_payment(transaction, data.callback_payment_id)
        except (HTTPError, GatewayNotConfiguredError) as error:
            raise PaymentCheckUnavailableError(
                f"Could not check {transaction.gateway_type} order '{transaction.payment_id}'"
            ) from error
        if data.new_transaction_status == TransactionStatus.COMPLETED and check.status in {
            None,
            TransactionStatus.PENDING,
        }:
            raise PaymentCheckUnavailableError(
                f"Payment '{transaction.payment_id}' is awaiting provider confirmation"
            )
        return check.method, check.status == data.new_transaction_status

    async def _verify_yoomoney_payment(
        self, transaction: TransactionDto, data: ProcessPaymentDto
    ) -> None:
        try:
            gateway = await self.get_payment_gateway_instance.for_webhook(
                PaymentGatewayType.YOOMONEY
            )
            if not isinstance(gateway, YoomoneyGateway):
                raise GatewayNotConfiguredError("YooMoney is not configured")
            await self.uow.commit()
            await gateway.verify_payment(
                transaction, data.callback_payment_id, data.callback_amount
            )
        except (HTTPError, GatewayNotConfiguredError) as error:
            raise PaymentCheckUnavailableError("Could not check the YooMoney operation") from error

    async def _verify_yookassa_refund(self, transaction: TransactionDto, refund_id: str) -> None:
        try:
            gateway = await self.get_payment_gateway_instance.for_webhook(
                PaymentGatewayType.YOOKASSA
            )
            if not isinstance(gateway, YookassaGateway):
                raise GatewayNotConfiguredError("YooKassa is not configured")
            await self.uow.commit()
            status = await gateway.verify_refund(transaction, refund_id)
        except (HTTPError, GatewayNotConfiguredError) as error:
            raise PaymentCheckUnavailableError("Could not check the YooKassa refund") from error
        if status != "succeeded":
            raise PaymentCheckUnavailableError("YooKassa has not confirmed the refund")

    async def _confirm_platega_payment(self, transaction: TransactionDto) -> bool:
        try:
            gateway = await self.get_payment_gateway_instance.for_webhook(
                PaymentGatewayType.PLATEGA
            )
            if not isinstance(gateway, PlategaGateway):
                raise GatewayNotConfiguredError("Platega is not configured")
            await self.uow.commit()
            status = await gateway.get_payment_status(transaction)
        except (HTTPError, GatewayNotConfiguredError) as error:
            raise PlategaPaymentCheckUnavailableError(
                f"Could not check Platega payment '{transaction.payment_id}'"
            ) from error
        if status == "PENDING":
            raise PlategaPaymentCheckUnavailableError(
                f"Platega payment '{transaction.payment_id}' is still pending"
            )
        if status != "CONFIRMED":
            logger.info(
                f"Platega payment '{transaction.payment_id}' has provider status '{status}'"
            )
        return status == "CONFIRMED"

    async def _handle_success(self, user: UserDto, transaction: TransactionDto) -> None:
        if transaction.is_test:
            await self.notifier.notify_user(user, i18n_key="ntf-gateway.test-payment-confirmed")
            return

        subscription = await self.subscription_dao.get_current(user.id)
        old_plan = subscription.plan_snapshot if subscription else None

        event = UserPurchaseEvent(
            user_id=user.id,
            telegram_id=user.telegram_id,
            name=user.name,
            email=user.email,
            username=user.username,
            #
            purchase_type=transaction.purchase_type,
            is_trial_plan=transaction.plan_snapshot.is_trial,
            payment_id=transaction.payment_id,
            gateway_type=transaction.gateway_type,
            final_amount=transaction.pricing.final_amount,
            discount_percent=transaction.pricing.discount_percent,
            original_amount=transaction.pricing.original_amount,
            currency=transaction.currency.symbol,
            #
            plan_name=(transaction.plan_snapshot.name, {}),
            plan_type=transaction.plan_snapshot.type,
            plan_traffic_limit=i18n_format_traffic_limit(transaction.plan_snapshot.traffic_limit),
            plan_device_limit=i18n_format_device_limit(transaction.plan_snapshot.device_limit),
            plan_duration=i18n_format_days(transaction.plan_snapshot.duration),
            #
            previous_plan_name=(old_plan.name, {}) if old_plan else "N/A",
            previous_plan_type={
                "key": "plan-type",
                "plan_type": old_plan.type if old_plan else "N/A",
            },
            previous_plan_traffic_limit=i18n_format_traffic_limit(old_plan.traffic_limit)
            if old_plan
            else "N/A",
            previous_plan_device_limit=i18n_format_device_limit(old_plan.device_limit)
            if old_plan
            else "N/A",
            previous_plan_duration=i18n_format_days(old_plan.duration) if old_plan else "N/A",
        )

        try:
            if transaction.purchase_type in {PurchaseType.NEW, PurchaseType.CHANGE}:
                await self.autopay.cancel_for_user(user.id)
            await self.purchase_subscription.system(
                PurchaseSubscriptionDto(user, transaction, subscription)
            )
        except Exception as e:
            logger.exception(
                f"Failed to process purchase for user '{user.remna_name}', "
                f"transaction '{transaction.payment_id}'"
            )
            async with self.uow:  # fresh UoW, no nesting
                await self.transaction_dao.update_status(
                    transaction.payment_id, TransactionStatus.FAILED
                )
                await self.uow.commit()
            await self.notifier.notify_system(
                MessagePayloadDto(
                    i18n_key="event-payment.purchase-failed",
                    i18n_kwargs={
                        "payment_id": str(transaction.payment_id),
                        "gateway_type": transaction.gateway_type,
                        "final_amount": transaction.pricing.final_amount,
                        "original_amount": transaction.pricing.original_amount,
                        "discount_percent": transaction.pricing.discount_percent,
                        "currency": transaction.currency.symbol,
                        "telegram_id": user.telegram_id or 0,
                        "username": user.username or 0,
                        "name": user.name,
                        "email": user.email,
                    },
                ),
                roles=[Role.OWNER, Role.DEV],
                notification_type=SystemNotificationType.SYSTEM,
            )
            if user.telegram_id is not None:
                await self.redirect.to_failed_payment(user.telegram_id)
            raise PurchaseError(e)

        if transaction.gateway_type == PaymentGatewayType.YOOKASSA:
            await self._record_fulfillment(transaction.payment_id)

        if transaction.issued_by is None:
            await self.event_publisher.publish(event)

        if not transaction.pricing.is_free and transaction.issued_by is None:
            # The purchase is already COMPLETED and committed. Referral rewards are
            # best-effort: their failure must not break the successful purchase nor
            # leave the transaction in a non-terminal state for retry. Isolate it.
            try:
                await self.assign_referral_rewards.system(
                    AssignReferralRewardsDto(user, transaction)
                )
            except Exception:
                logger.exception(
                    f"Referral reward assignment failed for user '{user.remna_name}', "
                    f"transaction '{transaction.payment_id}' — purchase succeeded"
                )
                await self.notifier.notify_admins(
                    MessagePayloadDto(
                        i18n_key="event-payment.referral-failed",
                        i18n_kwargs={
                            "payment_id": str(transaction.payment_id),
                            "gateway_type": transaction.gateway_type,
                            "final_amount": transaction.pricing.final_amount,
                            "original_amount": transaction.pricing.original_amount,
                            "discount_percent": transaction.pricing.discount_percent,
                            "currency": transaction.currency.symbol,
                            "telegram_id": user.telegram_id or 0,
                            "username": user.username or 0,
                            "name": user.name,
                            "email": user.email,
                        },
                    )
                )

        if user.telegram_id is not None:
            await self.redirect.to_success_payment(user.telegram_id, transaction.purchase_type)

    async def _record_fulfillment(self, payment_id: UUID) -> None:
        async with self.uow:
            # Reload to avoid applying changes staged by another payment transition.
            fulfilled = await self.transaction_dao.get_by_payment_id(payment_id)
            if fulfilled:
                fulfilled.fulfilled_at = datetime_now()
                await self.transaction_dao.update(fulfilled)
            await self.uow.commit()
