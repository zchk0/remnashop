from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from src.application.common import Interactor
from src.application.common.dao import PaymentGatewayDao, SettingsDao
from src.application.common.policy import Permission
from src.application.common.uow import UnitOfWork
from src.application.dto import UserDto
from src.application.dto.payment_gateway import YooKassaGatewaySettingsDto
from src.application.dto.settings import RecommendedPaymentDto
from src.application.services.checkout import checkout_methods
from src.core.enums import PaymentGatewayType

MAX_MARKUP_PERCENT = Decimal(500)
MARKUP_STEP = Decimal("0.01")


class SetRecommendedPayment(Interactor[RecommendedPaymentDto | None, None]):
    required_permission = Permission.REMNASHOP_GATEWAYS

    def __init__(
        self, uow: UnitOfWork, settings_dao: SettingsDao, gateway_dao: PaymentGatewayDao
    ) -> None:
        self.uow = uow
        self.settings_dao = settings_dao
        self.gateway_dao = gateway_dao

    async def _execute(self, actor: UserDto, data: RecommendedPaymentDto | None) -> None:
        async with self.uow:
            if data is not None:
                gateway = await self.gateway_dao.get_by_type(data.gateway_type)
                if (
                    data.gateway_type.is_retired
                    or not gateway
                    or not gateway.is_active
                    or (gateway.settings is not None and not gateway.settings.is_configured)
                ):
                    raise ValueError("Payment gateway is unavailable")
                if data.method_id not in {method.id for method in checkout_methods(gateway)}:
                    raise ValueError("Payment method is unavailable")
            settings = await self.settings_dao.get_fresh(for_update=True)
            settings.extra.recommended_payment = data
            if settings.changed_data:
                await self.settings_dao.update(settings)
            await self.uow.commit()


class SetPaymentMarkupsEnabled(Interactor[bool, None]):
    required_permission = Permission.REMNASHOP_GATEWAYS

    def __init__(self, uow: UnitOfWork, settings_dao: SettingsDao) -> None:
        self.uow = uow
        self.settings_dao = settings_dao

    async def _execute(self, actor: UserDto, data: bool) -> None:
        async with self.uow:
            settings = await self.settings_dao.get_fresh(for_update=True)
            settings.extra.payment_markups_enabled = data
            if settings.changed_data:
                await self.settings_dao.update(settings)
            await self.uow.commit()


def parse_gateway_markups(gateway_type: PaymentGatewayType, text: str) -> dict[str, Decimal]:
    is_yookassa = gateway_type == PaymentGatewayType.YOOKASSA
    allowed = {"default", *YooKassaGatewaySettingsDto.METHODS} if is_yookassa else {"default"}
    markups = {}
    for line in text.strip().splitlines():
        name, separator, value = line.partition("=")
        name = name.strip() if separator else "default"
        value = (value if separator else line).strip().replace(",", ".")
        key = "" if name == "default" else name
        if name not in allowed or key in markups:
            raise ValueError("Invalid or duplicate payment method")
        try:
            percent = Decimal(value)
        except InvalidOperation as error:
            raise ValueError("Invalid markup percentage") from error
        if (
            not percent.is_finite()
            or not 0 <= percent <= MAX_MARKUP_PERCENT
            or percent != percent.quantize(MARKUP_STEP)
        ):
            raise ValueError("Markup must be 0–500% with at most two decimal places")
        markups[key] = percent
    if not markups:
        raise ValueError("Enter a markup or 0 to clear")
    return {key: percent for key, percent in markups.items() if percent}


@dataclass(frozen=True)
class SetGatewayMarkupsDto:
    gateway_type: PaymentGatewayType
    text: str


class SetGatewayMarkups(Interactor[SetGatewayMarkupsDto, None]):
    required_permission = Permission.REMNASHOP_GATEWAYS

    def __init__(self, uow: UnitOfWork, settings_dao: SettingsDao) -> None:
        self.uow = uow
        self.settings_dao = settings_dao

    async def _execute(self, actor: UserDto, data: SetGatewayMarkupsDto) -> None:
        if data.gateway_type.is_retired:
            raise ValueError("Payment gateway is unavailable")
        markups = parse_gateway_markups(data.gateway_type, data.text)
        async with self.uow:
            settings = await self.settings_dao.get_fresh(for_update=True)
            all_markups = settings.extra.payment_markups.copy()
            all_markups.pop(data.gateway_type, None)
            if markups:
                all_markups[data.gateway_type] = markups
            settings.extra.payment_markups = all_markups
            if settings.changed_data:
                await self.settings_dao.update(settings)
            await self.uow.commit()
