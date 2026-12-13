from typing import Optional

from dishka import FromDishka
from dishka.integrations.fastapi import inject
from fastapi import APIRouter, Depends, HTTPException, status

from src.application.common import Remnawave, TranslatorHub, TranslatorRunner
from src.application.common.dao import (
    PaymentGatewayDao,
    SettingsDao,
    SubscriptionDao,
)
from src.application.dto import (
    PaymentGatewayDto,
    PaymentResultDto,
    PlanDto,
    PlanDurationDto,
    PlanSnapshotDto,
    PriceDetailsDto,
    UserDto,
)
from src.application.dto.payment_gateway import (
    RivaraGatewaySettingsDto,
    YooKassaGatewaySettingsDto,
)
from src.application.dto.settings import ExtraSettingsDto
from src.application.services import PricingService
from src.application.services.checkout import CheckoutOption, checkout_methods, checkout_options
from src.application.use_cases.gateways.commands.payment import (
    CreatePayment,
    CreatePaymentDto,
    ProcessPayment,
    ProcessPaymentDto,
)
from src.application.use_cases.plan.queries.match import MatchPlan, MatchPlanDto
from src.application.use_cases.promocode.commands.activate import (
    ActivatePromocode,
    ActivatePromocodeDto,
)
from src.application.use_cases.remnawave.commands.management import (
    DeleteUserAllDevices,
    DeleteUserDevice,
    DeleteUserDeviceDto,
    ReissueSubscription,
)
from src.application.use_cases.remnawave.commands.rename_device import (
    DeviceUnavailableError,
    RenameDevice,
    RenameDeviceDto,
)
from src.application.use_cases.subscription.commands.purchase import (
    ActivateTrialSubscription,
    ActivateTrialSubscriptionDto,
)
from src.application.use_cases.user.queries.plans import GetAvailablePlans, GetAvailableTrial
from src.core.enums import (
    AccessMode,
    PaymentGatewayType,
    PurchaseType,
    TransactionStatus,
)
from src.core.exceptions import (
    CheckoutPriceChangedError,
    CooldownError,
    PriceNotFoundError,
    PromocodeAlreadyActivatedError,
    PromocodeExpiredError,
    PromocodeNotAvailableError,
    PromocodeNotFoundError,
    TrialNotAvailableError,
)
from src.core.types import RemnaDeviceDto
from src.core.utils.panel_identity import subscription_ref
from src.web.schemas import (
    DeviceDeleteResponse,
    DeviceRenameRequest,
    DeviceResponse,
    DevicesDeleteAllResponse,
    DevicesResponse,
    DurationGatewayPriceResponse,
    DurationOfferResponse,
    ExtendRequest,
    GatewayOfferResponse,
    PaymentInitResponse,
    PlanOfferResponse,
    PromocodeActivateRequest,
    PromocodeActivateResponse,
    PurchaseRequest,
    ReissueResponse,
    SubscriptionInfoResponse,
    SubscriptionOffersResponse,
    TrialActivateResponse,
    TrialPurchaseRequest,
)
from src.web.schemas.subscription import CheckoutPriceResponse, GatewayPaymentMethodResponse

from ._common import CurrentUser

router = APIRouter(prefix="/subscription", tags=["Public - Subscription"])


def _to_device_response(device: RemnaDeviceDto, name: str | None = None) -> DeviceResponse:
    return DeviceResponse(
        hwid=device.hwid,
        name=name,
        created_at=getattr(device, "created_at", None),
        last_fetched_at=getattr(device, "updated_at", None),
        platform=device.platform,
        device_model=device.device_model,
        os_version=device.os_version,
        user_agent=device.user_agent,
    )


def _assert_web_gateway(gateway_type: PaymentGatewayType) -> None:
    if gateway_type.is_retired:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Gateway not found")
    if gateway_type == PaymentGatewayType.TELEGRAM_STARS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="TELEGRAM_STARS gateway is not available for web purchase",
        )


def _assert_web_purchase_email_verified(user: UserDto) -> None:
    if user.is_email_verified:
        return

    raise HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail="Email must be verified before purchasing or extending a subscription",
    )


async def _get_available_plan_by_code(
    user: UserDto,
    plan_code: str,
    get_available_plans: GetAvailablePlans,
) -> Optional[PlanDto]:
    plans = await get_available_plans.system(user)
    return next((plan for plan in plans if plan.public_code == plan_code), None)


def _is_web_gateway_available(gateway: PaymentGatewayDto) -> bool:
    return bool(
        gateway.type != PaymentGatewayType.TELEGRAM_STARS
        and gateway.available_in("web")
        and gateway.settings
        and gateway.settings.is_configured
    )


async def _validate_gateway_for_web(
    gateway_type: PaymentGatewayType,
    payment_gateway_dao: PaymentGatewayDao,
    payment_method: Optional[str] = None,
) -> tuple[PaymentGatewayDto, int | str | None]:
    _assert_web_gateway(gateway_type)
    gateway = await payment_gateway_dao.get_by_type(gateway_type)
    if not gateway or not gateway.is_active or not gateway.available_in("web"):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Gateway '{gateway_type}' not found or inactive",
        )

    if not gateway.settings or not gateway.settings.is_configured:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Gateway '{gateway_type}' is not configured",
        )
    if isinstance(gateway.settings, RivaraGatewaySettingsDto):
        try:
            gateway.settings.get_payment_method(payment_method)
        except ValueError as error:
            raise HTTPException(status_code=400, detail=str(error)) from error
    if isinstance(gateway.settings, YooKassaGatewaySettingsDto):
        if payment_method is not None and payment_method not in gateway.settings.enabled_methods:
            raise HTTPException(status_code=400, detail="YooKassa payment method is unavailable")
        try:
            gateway.settings.shop_for("web")
        except ValueError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
    return gateway, payment_method


def _checkout_price(pricing: PriceDetailsDto) -> CheckoutPriceResponse:
    return CheckoutPriceResponse(
        final_amount=str(pricing.final_amount),
        plan_amount=str(pricing.amount_for_plan),
        markup_amount=str(pricing.method_markup_amount),
        markup_percent=str(pricing.method_markup_percent),
        plan_discount_percent=pricing.plan_discount_percent,
        credit_days=pricing.credit_days,
        change_credit=str(pricing.change_credit),
    )


def _web_payment_methods(
    gateway: PaymentGatewayDto,
    i18n: TranslatorRunner | None = None,
    options: list[CheckoutOption] | None = None,
) -> list[GatewayPaymentMethodResponse]:
    methods = (
        checkout_methods(gateway) if options is None else [option.method for option in options]
    )
    prices = {option.method.id: option for option in options or []}
    result = []
    for method in methods:
        if method.id is None:
            continue
        title = method.title or method.id
        if i18n and gateway.type == PaymentGatewayType.YOOKASSA:
            title = i18n.get("yookassa-method", method=method.id)
        option = prices.get(method.id)
        result.append(
            GatewayPaymentMethodResponse(
                id=method.id,
                title=title,
                checkout_price=_checkout_price(option.pricing) if option else None,
                is_recommended=option.recommended if option else False,
            )
        )
    return result


def _gateway_price(
    gateway: PaymentGatewayDto,
    duration: PlanDurationDto,
    user: UserDto,
    i18n: TranslatorRunner,
    checkout: ExtraSettingsDto,
    pricing_service: PricingService,
    *,
    apply_discount: bool,
) -> DurationGatewayPriceResponse | None:
    try:
        pricing = pricing_service.calculate_for_duration(
            user, duration, gateway.currency, apply_discount=apply_discount
        )
    except PriceNotFoundError:
        return None
    options = checkout_options(gateway, pricing, checkout, pricing_service)
    if not options:
        return None
    default = next((option for option in options if option.method.id is None), None)
    if default is None and len(checkout_methods(gateway)) == 1:
        default = options[0]
    return DurationGatewayPriceResponse(
        gateway_type=gateway.type,
        currency=gateway.currency.value,
        currency_symbol=gateway.currency.symbol,
        payment_methods=_web_payment_methods(gateway, i18n, options),
        original_amount=str(pricing.original_amount),
        discount_percent=pricing.discount_percent,
        final_amount=str(pricing.final_amount),
        is_free=pricing.is_free,
        is_recommended=any(option.recommended for option in options),
        default_checkout_price=_checkout_price(default.pricing) if default else None,
    )


def _web_base_price(
    pricing_service: PricingService,
    user: UserDto,
    duration: PlanDurationDto,
    gateway: PaymentGatewayDto,
    *,
    apply_discount: bool,
) -> PriceDetailsDto:
    try:
        return pricing_service.calculate_for_duration(
            user, duration, gateway.currency, apply_discount=apply_discount
        )
    except PriceNotFoundError as error:
        raise HTTPException(
            status_code=400, detail="Price for this gateway is unavailable"
        ) from error


async def _create_web_payment(
    create_payment: CreatePayment, user: UserDto, data: CreatePaymentDto
) -> PaymentResultDto:
    try:
        return await create_payment(user, data)
    except CheckoutPriceChangedError as error:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "CHECKOUT_PRICE_CHANGED",
                "message": "Refresh the payment options and confirm the final amount",
            },
        ) from error


@router.get("/current", response_model=Optional[SubscriptionInfoResponse])
@inject
async def get_current_subscription(
    user: CurrentUser,
    subscription_dao: FromDishka[SubscriptionDao],
    remnawave: FromDishka[Remnawave],
) -> Optional[SubscriptionInfoResponse]:
    current_subscription = await subscription_dao.get_current(user.id)

    if not current_subscription:
        return None

    remna_user = await remnawave.get_user_by_uuid(subscription_ref(current_subscription))

    return SubscriptionInfoResponse(
        user_remna_id=str(current_subscription.user_remna_id)
        if current_subscription.user_remna_id
        else None,
        panel_user_id=current_subscription.panel_user_id,
        status=current_subscription.current_status.value,
        is_trial=current_subscription.is_trial,
        traffic_limit=current_subscription.traffic_limit,
        device_limit=current_subscription.device_limit,
        traffic_limit_strategy=current_subscription.traffic_limit_strategy.value,
        expire_at=current_subscription.access_until,
        url=current_subscription.url,
        plan_name=current_subscription.plan_snapshot.name,
        plan_duration_days=current_subscription.plan_snapshot.duration,
        used_traffic_bytes=remna_user.used_traffic_bytes if remna_user else None,
        lifetime_used_traffic_bytes=remna_user.lifetime_used_traffic_bytes if remna_user else None,
        online_at=remna_user.online_at if remna_user else None,
    )


@router.get("/devices", response_model=DevicesResponse)
@inject
async def get_subscription_devices(
    user: CurrentUser,
    subscription_dao: FromDishka[SubscriptionDao],
    remnawave: FromDishka[Remnawave],
) -> DevicesResponse:
    current_subscription = await subscription_dao.get_current(user.id)
    if not current_subscription:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Subscription not found")

    devices = await remnawave.get_devices(subscription_ref(current_subscription))
    names = await subscription_dao.get_device_names(current_subscription.id)
    return DevicesResponse(
        devices=[_to_device_response(device, names.get(device.hwid)) for device in devices],
        current_count=len(devices),
        max_count=current_subscription.device_limit,
    )


@router.patch("/devices/{hwid}", status_code=status.HTTP_204_NO_CONTENT)
@inject
async def rename_subscription_device(
    hwid: str,
    body: DeviceRenameRequest,
    user: CurrentUser,
    rename_device: FromDishka[RenameDevice],
) -> None:
    try:
        await rename_device(user, RenameDeviceDto(hwid=hwid, name=body.name))
    except DeviceUnavailableError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error


@router.delete("/devices/{hwid}", response_model=DeviceDeleteResponse)
@inject
async def delete_subscription_device(
    hwid: str,
    user: CurrentUser,
    delete_user_device: FromDishka[DeleteUserDevice],
) -> DeviceDeleteResponse:
    deleted = await delete_user_device(
        user,
        DeleteUserDeviceDto(user_id=user.id, hwid=hwid),
    )
    return DeviceDeleteResponse(deleted=deleted)


@router.delete("/devices", response_model=DevicesDeleteAllResponse)
@inject
async def delete_all_subscription_devices(
    user: CurrentUser,
    delete_all_devices: FromDishka[DeleteUserAllDevices],
) -> DevicesDeleteAllResponse:
    try:
        await delete_all_devices(user)
    except CooldownError as e:
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail=str(e)) from e
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(e)) from e
    return DevicesDeleteAllResponse(success=True)


@router.post("/reissue", response_model=ReissueResponse)
@inject
async def reissue_current_subscription(
    user: CurrentUser,
    reissue_subscription: FromDishka[ReissueSubscription],
) -> ReissueResponse:
    try:
        await reissue_subscription(user)
    except CooldownError as e:
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail=str(e)) from e
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(e)) from e
    return ReissueResponse(success=True)


@router.post("/promocode", response_model=PromocodeActivateResponse)
@inject
async def activate_promocode_web(
    body: PromocodeActivateRequest,
    user: CurrentUser,
    activate_promocode: FromDishka[ActivatePromocode],
) -> PromocodeActivateResponse:
    _assert_web_purchase_email_verified(user)
    try:
        promo = await activate_promocode(user, ActivatePromocodeDto(code=body.code, user=user))
    except PromocodeNotFoundError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e)) from e
    except (
        PromocodeExpiredError,
        PromocodeAlreadyActivatedError,
        PromocodeNotAvailableError,
    ) as e:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(e)) from e
    return PromocodeActivateResponse(success=True, reward_type=promo.reward_type.value)


@router.post("/trial", response_model=TrialActivateResponse)
@inject
async def activate_trial_web(
    user: CurrentUser,
    translator_hub: FromDishka[TranslatorHub],
    settings_dao: FromDishka[SettingsDao],
    payment_gateway_dao: FromDishka[PaymentGatewayDao],
    pricing_service: FromDishka[PricingService],
    get_available_trial: FromDishka[GetAvailableTrial],
    activate_trial: FromDishka[ActivateTrialSubscription],
) -> TrialActivateResponse:
    _assert_web_purchase_email_verified(user)

    plan = await get_available_trial.system(user)
    if not plan or not plan.durations:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Trial is not available")

    pricing_service = await pricing_service.prepare(user, plan, PurchaseType.NEW)
    duration = plan.durations[0]
    settings = await settings_dao.get()

    # Free trial: activate immediately, no payment required.
    if duration.get_price(settings.default_currency) == 0:
        plan_snapshot = PlanSnapshotDto.from_plan(plan, duration.days)
        try:
            await activate_trial.system(ActivateTrialSubscriptionDto(user=user, plan=plan_snapshot))
        except TrialNotAvailableError as e:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(e)) from e
        return TrialActivateResponse(
            is_free=True,
            activated=True,
            duration_days=duration.days,
        )

    # Paid trial: report the available gateways and their prices. The actual
    # payment is created via POST /trial/purchase once the user picks a gateway.
    i18n = translator_hub.get_translator_by_locale(user.language)
    checkout = (await settings_dao.get_fresh()).extra
    gateways = [
        offer
        for gateway in await payment_gateway_dao.get_active()
        if _is_web_gateway_available(gateway)
        if (
            offer := _gateway_price(
                gateway, duration, user, i18n, checkout, pricing_service, apply_discount=False
            )
        )
        is not None
    ]
    gateways.sort(key=lambda offer: not offer.is_recommended)

    return TrialActivateResponse(
        is_free=False,
        activated=False,
        duration_days=duration.days,
        gateways=gateways,
    )


@inject
async def check_web_payments(user: CurrentUser, settings: FromDishka[SettingsDao]) -> None:
    if user.is_privileged:
        return
    access = (await settings.get_fresh()).access
    if not access.payments_allowed or access.mode == AccessMode.RESTRICTED:
        raise HTTPException(403, detail="Payments are disabled")


@router.post(
    "/trial/purchase",
    response_model=PaymentInitResponse,
    dependencies=[Depends(check_web_payments)],
)
@inject
async def purchase_trial_web(
    body: TrialPurchaseRequest,
    user: CurrentUser,
    settings_dao: FromDishka[SettingsDao],
    payment_gateway_dao: FromDishka[PaymentGatewayDao],
    pricing_service: FromDishka[PricingService],
    get_available_trial: FromDishka[GetAvailableTrial],
    create_payment: FromDishka[CreatePayment],
    process_payment: FromDishka[ProcessPayment],
) -> PaymentInitResponse:
    _assert_web_purchase_email_verified(user)
    gateway, method_id = await _validate_gateway_for_web(
        body.gateway_type, payment_gateway_dao, body.payment_method
    )

    plan = await get_available_trial.system(user)
    if not plan or not plan.durations:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Trial is not available")

    pricing_service = await pricing_service.prepare(user, plan, PurchaseType.NEW)
    duration = plan.durations[0]
    settings = await settings_dao.get()
    if duration.get_price(settings.default_currency) == 0:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Trial is free, use POST /subscription/trial to activate it",
        )

    pricing = _web_base_price(pricing_service, user, duration, gateway, apply_discount=False)
    plan_snapshot = PlanSnapshotDto.from_plan(plan, duration.days)
    payment = await _create_web_payment(
        create_payment,
        user,
        CreatePaymentDto(
            plan_snapshot=plan_snapshot,
            pricing=pricing,
            purchase_type=PurchaseType.NEW,
            gateway_type=body.gateway_type,
            payment_method=method_id,
            channel="web",
            expected_final_amount=body.expected_final_amount,
        ),
    )

    pricing = payment.pricing or pricing
    tx_status = TransactionStatus.PENDING
    if pricing.is_free:
        await process_payment.system(
            ProcessPaymentDto(
                payment_id=payment.id,
                new_transaction_status=TransactionStatus.COMPLETED,
                gateway_type=body.gateway_type,
            ),
        )
        tx_status = TransactionStatus.COMPLETED

    return PaymentInitResponse(
        payment_id=str(payment.id),
        payment_url=payment.url,
        purchase_type=PurchaseType.NEW.value,
        status=tx_status.value,
        is_free=pricing.is_free,
        final_amount=str(pricing.final_amount),
        currency=gateway.currency.symbol,
    )


@router.post(
    "/purchase", response_model=PaymentInitResponse, dependencies=[Depends(check_web_payments)]
)
@inject
async def purchase_subscription(
    body: PurchaseRequest,
    user: CurrentUser,
    subscription_dao: FromDishka[SubscriptionDao],
    payment_gateway_dao: FromDishka[PaymentGatewayDao],
    pricing_service: FromDishka[PricingService],
    get_available_plans: FromDishka[GetAvailablePlans],
    create_payment: FromDishka[CreatePayment],
    process_payment: FromDishka[ProcessPayment],
) -> PaymentInitResponse:
    _assert_web_purchase_email_verified(user)
    gateway, method_id = await _validate_gateway_for_web(
        body.gateway_type, payment_gateway_dao, body.payment_method
    )

    plan = await _get_available_plan_by_code(user, body.plan_code, get_available_plans)
    if not plan:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Plan not found")

    duration = plan.get_duration(body.duration_days)
    if not duration:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Plan duration not found",
        )

    current_subscription = await subscription_dao.get_current(user.id)
    purchase_type = PurchaseType.CHANGE if current_subscription else PurchaseType.NEW
    plan_snapshot = PlanSnapshotDto.from_plan(plan, duration.days)
    pricing_service = await pricing_service.prepare(user, plan, purchase_type)
    pricing = _web_base_price(
        pricing_service, user, duration, gateway, apply_discount=not plan.is_trial
    )

    payment = await _create_web_payment(
        create_payment,
        user,
        CreatePaymentDto(
            plan_snapshot=plan_snapshot,
            pricing=pricing,
            purchase_type=purchase_type,
            gateway_type=body.gateway_type,
            payment_method=method_id,
            channel="web",
            expected_final_amount=body.expected_final_amount,
        ),
    )

    pricing = payment.pricing or pricing
    tx_status = TransactionStatus.PENDING
    if pricing.is_free:
        await process_payment.system(
            ProcessPaymentDto(
                payment_id=payment.id,
                new_transaction_status=TransactionStatus.COMPLETED,
                gateway_type=body.gateway_type,
            ),
        )
        tx_status = TransactionStatus.COMPLETED

    return PaymentInitResponse(
        payment_id=str(payment.id),
        payment_url=payment.url,
        purchase_type=purchase_type.value,
        status=tx_status.value,
        is_free=pricing.is_free,
        final_amount=str(pricing.final_amount),
        currency=gateway.currency.symbol,
    )


@router.post(
    "/extend", response_model=PaymentInitResponse, dependencies=[Depends(check_web_payments)]
)
@inject
async def extend_subscription(
    body: ExtendRequest,
    user: CurrentUser,
    subscription_dao: FromDishka[SubscriptionDao],
    payment_gateway_dao: FromDishka[PaymentGatewayDao],
    pricing_service: FromDishka[PricingService],
    get_available_plans: FromDishka[GetAvailablePlans],
    match_plan: FromDishka[MatchPlan],
    create_payment: FromDishka[CreatePayment],
    process_payment: FromDishka[ProcessPayment],
) -> PaymentInitResponse:
    _assert_web_purchase_email_verified(user)
    gateway, method_id = await _validate_gateway_for_web(
        body.gateway_type, payment_gateway_dao, body.payment_method
    )

    current_subscription = await subscription_dao.get_current(user.id)
    if not current_subscription:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Subscription not found")

    candidate = await get_available_plans.renewal(current_subscription.plan_snapshot.id)
    matched_plan = (
        await match_plan.system(
            MatchPlanDto(plan_snapshot=current_subscription.plan_snapshot, plans=[candidate])
        )
        if candidate
        else None
    )
    if not matched_plan or current_subscription.is_trial or current_subscription.is_unlimited:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Matching plan for renewal is not available",
        )

    duration = matched_plan.get_duration(body.duration_days)
    if not duration:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Plan duration not found",
        )

    pricing_service = await pricing_service.prepare(user, matched_plan, PurchaseType.RENEW)
    pricing = _web_base_price(
        pricing_service, user, duration, gateway, apply_discount=not matched_plan.is_trial
    )
    plan_snapshot = PlanSnapshotDto.from_plan(matched_plan, duration.days)
    payment = await _create_web_payment(
        create_payment,
        user,
        CreatePaymentDto(
            plan_snapshot=plan_snapshot,
            pricing=pricing,
            purchase_type=PurchaseType.RENEW,
            gateway_type=body.gateway_type,
            payment_method=method_id,
            channel="web",
            expected_final_amount=body.expected_final_amount,
        ),
    )

    pricing = payment.pricing or pricing
    tx_status = TransactionStatus.PENDING
    if pricing.is_free:
        await process_payment.system(
            ProcessPaymentDto(
                payment_id=payment.id,
                new_transaction_status=TransactionStatus.COMPLETED,
                gateway_type=body.gateway_type,
            ),
        )
        tx_status = TransactionStatus.COMPLETED

    return PaymentInitResponse(
        payment_id=str(payment.id),
        payment_url=payment.url,
        purchase_type=PurchaseType.RENEW.value,
        status=tx_status.value,
        is_free=pricing.is_free,
        final_amount=str(pricing.final_amount),
        currency=gateway.currency.symbol,
    )


@router.get("/offers", response_model=SubscriptionOffersResponse)
@inject
async def get_subscription_offers(
    user: CurrentUser,
    translator_hub: FromDishka[TranslatorHub],
    subscription_dao: FromDishka[SubscriptionDao],
    settings_dao: FromDishka[SettingsDao],
    payment_gateway_dao: FromDishka[PaymentGatewayDao],
    pricing_service: FromDishka[PricingService],
    get_available_plans: FromDishka[GetAvailablePlans],
    match_plan: FromDishka[MatchPlan],
) -> SubscriptionOffersResponse:
    i18n = translator_hub.get_translator_by_locale(user.language)
    checkout = (await settings_dao.get_fresh()).extra
    web_gateways = [
        gateway
        for gateway in await payment_gateway_dao.get_active()
        if _is_web_gateway_available(gateway)
    ]

    available_plans = await get_available_plans.system(user)
    current_subscription = await subscription_dao.get_current(user.id)

    matched_plan: Optional[PlanDto] = None
    if (
        current_subscription
        and not current_subscription.is_trial
        and not current_subscription.is_unlimited
    ):
        candidate = await get_available_plans.renewal(current_subscription.plan_snapshot.id)
        matched_plan = await match_plan.system(
            MatchPlanDto(
                plan_snapshot=current_subscription.plan_snapshot,
                plans=[candidate] if candidate else [],
            )
        )

    if matched_plan and all(plan.id != matched_plan.id for plan in available_plans):
        available_plans = [*available_plans, matched_plan]

    plan_offers: list[PlanOfferResponse] = []
    for plan in available_plans:
        if not plan.public_code:
            continue

        kind = (
            PurchaseType.RENEW
            if matched_plan
            and matched_plan.id == plan.id
            and current_subscription
            and not current_subscription.is_unlimited
            else PurchaseType.CHANGE
            if current_subscription
            else PurchaseType.NEW
        )
        scoped = await pricing_service.prepare(user, plan, kind)
        duration_offers: list[DurationOfferResponse] = []
        for duration in plan.durations:
            prices = [
                offer
                for gateway in web_gateways
                if (
                    offer := _gateway_price(
                        gateway,
                        duration,
                        user,
                        i18n,
                        checkout,
                        scoped,
                        apply_discount=not plan.is_trial,
                    )
                )
                is not None
            ]
            prices.sort(key=lambda offer: not offer.is_recommended)

            duration_offers.append(DurationOfferResponse(days=duration.days, prices=prices))

        is_renew_candidate = (
            current_subscription is not None
            and matched_plan is not None
            and matched_plan.id == plan.id
            and not current_subscription.is_unlimited
        )
        recommended_purchase_type = (
            PurchaseType.RENEW.value
            if is_renew_candidate
            else (PurchaseType.CHANGE.value if current_subscription else PurchaseType.NEW.value)
        )

        plan_offers.append(
            PlanOfferResponse(
                id=plan.id,
                public_code=plan.public_code,
                name=plan.name,
                description=plan.description,
                traffic_limit=plan.traffic_limit,
                device_limit=plan.device_limit,
                type=plan.type.value,
                recommended_purchase_type=recommended_purchase_type,
                durations=duration_offers,
            )
        )

    recommended_gateway = next(
        (
            offer.gateway_type
            for plan in plan_offers
            for duration in plan.durations
            for offer in duration.prices
            if offer.is_recommended
        ),
        None,
    )
    gateway_offers = [
        GatewayOfferResponse(
            gateway_type=gateway.type,
            currency=gateway.currency.value,
            currency_symbol=gateway.currency.symbol,
            payment_methods=_web_payment_methods(gateway, i18n),
            is_recommended=gateway.type == recommended_gateway,
        )
        for gateway in web_gateways
    ]
    gateway_offers.sort(key=lambda offer: not offer.is_recommended)

    return SubscriptionOffersResponse(
        gateways=gateway_offers,
        plans=plan_offers,
        has_current_subscription=bool(current_subscription),
        current_subscription_status=(
            current_subscription.current_status.value if current_subscription else None
        ),
    )
