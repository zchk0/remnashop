from dataclasses import dataclass, field, fields
from decimal import Decimal
from typing import Any, ClassVar, Literal, Optional, Union
from urllib.parse import urlsplit
from uuid import UUID

from pydantic import SecretStr

from src.core.constants import DEFAULT_FLIPPAY_PAYMENT_TIMEOUT_MINUTES
from src.core.enums import Currency, PaymentGatewayType

from .base import BaseDto, TrackableMixin


@dataclass(kw_only=True)
class PaymentResultDto:
    id: UUID
    url: Optional[str] = None
    provider_payment_id: Optional[str] = None


@dataclass(kw_only=True)
class PaymentGatewayDto(BaseDto, TrackableMixin):
    order_index: int = 0
    type: PaymentGatewayType
    currency: Currency

    is_active: bool = False
    settings: Optional["AnyGatewaySettingsDto"] = None

    def available_in(self, channel: str) -> bool:
        return not self.settings or self.settings.channel in {None, "all", channel}

    @property
    def requires_webhook(self) -> bool:
        return self.type not in {
            PaymentGatewayType.TELEGRAM_STARS,
            PaymentGatewayType.CRYPTOMUS,
            PaymentGatewayType.HELEKET,
            PaymentGatewayType.FREEKASSA,
            PaymentGatewayType.PAYMASTER,
        }


@dataclass(kw_only=True)
class GatewaySettingsDto(TrackableMixin):
    display_name: Optional[str] = None
    channel: str | None = field(default=None, metadata={"optional_setting": True})

    @property
    def is_configured(self) -> bool:
        for f in fields(self):
            if f.name in {"created_at", "updated_at", "type", "display_name"} or f.metadata.get(
                "optional_setting"
            ):
                continue
            if getattr(self, f.name) is None:
                return False
        return True

    @property
    def as_list(self) -> list[dict[str, Any]]:
        return [
            {"field": f.name, "value": getattr(self, f.name)}
            for f in fields(self)
            if f.name not in {"type", "created_at", "updated_at"} and not f.name.startswith("_")
        ]


@dataclass(kw_only=True)
class TelegramStarsGatewaySettingsDto(GatewaySettingsDto):
    type: Literal[PaymentGatewayType.TELEGRAM_STARS] = PaymentGatewayType.TELEGRAM_STARS


@dataclass(kw_only=True)
class YooKassaGatewaySettingsDto(GatewaySettingsDto):
    METHODS: ClassVar[tuple[str, ...]] = (
        "sbp",
        "bank_card",
        "sberbank",
        "tinkoff_bank",
        "alfa_pay",
        "yoo_money",
    )
    type: Literal[PaymentGatewayType.YOOKASSA] = PaymentGatewayType.YOOKASSA
    shop_id: Optional[str] = None
    api_key: Optional[SecretStr] = None
    customer: Optional[str] = None
    vat_code: Optional[int] = None
    method_order: str | None = field(default=None, metadata={"optional_setting": True})
    web_shop_id: str | None = field(default=None, metadata={"optional_setting": True})
    web_api_key: SecretStr | None = field(default=None, metadata={"optional_setting": True})
    autopay_enabled: bool = False

    @property
    def enabled_methods(self) -> tuple[str, ...]:
        if not self.method_order:
            return ()
        codes = (value.strip() for value in self.method_order.split(","))
        return tuple(dict.fromkeys(code for code in codes if code in self.METHODS))

    def shop_for(self, channel: str) -> str:
        if channel == "web" and (self.web_shop_id or self.web_api_key):
            if not self.web_shop_id or not self.web_api_key:
                raise ValueError("Both YooKassa web shop ID and key are required")
            return self.web_shop_id
        if not self.shop_id:
            raise ValueError("YooKassa main shop ID is missing")
        return self.shop_id


@dataclass(kw_only=True)
class YooMoneyGatewaySettingsDto(GatewaySettingsDto):
    type: Literal[PaymentGatewayType.YOOMONEY] = PaymentGatewayType.YOOMONEY
    wallet_id: Optional[str] = None
    secret_key: Optional[SecretStr] = None
    access_token: Optional[SecretStr] = field(default=None, metadata={"optional_setting": True})


@dataclass(kw_only=True)
class CryptomusGatewaySettingsDto(GatewaySettingsDto):
    type: Literal[PaymentGatewayType.CRYPTOMUS] = PaymentGatewayType.CRYPTOMUS
    merchant_id: Optional[str] = None
    api_key: Optional[SecretStr] = None


@dataclass(kw_only=True)
class HeleketGatewaySettingsDto(GatewaySettingsDto):
    type: Literal[PaymentGatewayType.HELEKET] = PaymentGatewayType.HELEKET
    merchant_id: Optional[str] = None
    api_key: Optional[SecretStr] = None
    api_url: Optional[str] = field(default=None, metadata={"optional_setting": True})

    @staticmethod
    def normalize_api_url(value: str) -> str:
        value = value.strip().rstrip("/")
        url = urlsplit(value)
        if (
            url.scheme != "https"
            or not url.hostname
            or url.username
            or url.password
            or url.query
            or url.fragment
        ):
            raise ValueError("Invalid Heleket API base URL")
        return value


@dataclass(kw_only=True)
class CryptoPayGatewaySettingsDto(GatewaySettingsDto):
    type: Literal[PaymentGatewayType.CRYPTOPAY] = PaymentGatewayType.CRYPTOPAY
    api_key: Optional[SecretStr] = None


@dataclass(kw_only=True)
class FreeKassaGatewaySettingsDto(GatewaySettingsDto):
    type: Literal[PaymentGatewayType.FREEKASSA] = PaymentGatewayType.FREEKASSA
    shop_id: Optional[int] = None
    api_key: Optional[SecretStr] = None
    secret_word_2: Optional[SecretStr] = None
    payment_system_id: Optional[int] = None
    customer_email: Optional[str] = None
    customer_ip: Optional[str] = None


@dataclass(kw_only=True)
class MulenPayGatewaySettingsDto(GatewaySettingsDto):
    type: Literal[PaymentGatewayType.MULENPAY] = PaymentGatewayType.MULENPAY
    api_key: Optional[SecretStr] = None
    secret_key: Optional[SecretStr] = None
    shop_id: Optional[int] = None
    vat_code: Optional[int] = None


@dataclass(kw_only=True)
class PayMasterGatewaySettingsDto(GatewaySettingsDto):
    type: Literal[PaymentGatewayType.PAYMASTER] = PaymentGatewayType.PAYMASTER
    merchant_id: Optional[str] = None
    api_key: Optional[SecretStr] = None


@dataclass(kw_only=True)
class PlategaGatewaySettingsDto(GatewaySettingsDto):
    type: Literal[PaymentGatewayType.PLATEGA] = PaymentGatewayType.PLATEGA
    merchant_id: Optional[str] = None
    api_key: Optional[SecretStr] = None
    payment_method: Optional[int] = None
    autopay_enabled: bool = False
    autopay_display_name: str = "🔄 СБП — автоплатёж"

    @property
    def is_configured(self) -> bool:
        return self.merchant_id is not None and self.api_key is not None


@dataclass(kw_only=True)
class RoboKassaGatewaySettingsDto(GatewaySettingsDto):
    type: Literal[PaymentGatewayType.ROBOKASSA] = PaymentGatewayType.ROBOKASSA
    merchant_login: Optional[str] = None
    password1: Optional[SecretStr] = None
    password2: Optional[SecretStr] = None


@dataclass(kw_only=True)
class UrlPayGatewaySettingsDto(GatewaySettingsDto):
    type: Literal[PaymentGatewayType.URLPAY] = PaymentGatewayType.URLPAY
    shop_id: Optional[int] = None
    api_key: Optional[SecretStr] = None
    secret_key: Optional[SecretStr] = None
    vat_code: Optional[int] = None


@dataclass(kw_only=True)
class WataGatewaySettingsDto(GatewaySettingsDto):
    type: Literal[PaymentGatewayType.WATA] = PaymentGatewayType.WATA
    api_key: Optional[SecretStr] = None


@dataclass(kw_only=True)
class ValutixGatewaySettingsDto(GatewaySettingsDto):
    type: Literal[PaymentGatewayType.VALUTIX] = PaymentGatewayType.VALUTIX
    api_key: Optional[SecretStr] = None


@dataclass(frozen=True, kw_only=True)
class FlippayPaymentMethodDto:
    id: int
    code: str
    name: str
    min_amount: Decimal = Decimal("0.01")
    display_name: Optional[str] = None
    enabled: bool = False
    available: bool = True

    @property
    def title(self) -> str:
        return self.display_name or self.name


@dataclass(kw_only=True)
class FlippayGatewaySettingsDto(GatewaySettingsDto):
    type: Literal[PaymentGatewayType.FLIPPAY] = PaymentGatewayType.FLIPPAY
    api_key: Optional[SecretStr] = None
    api_secret: Optional[SecretStr] = None
    webhook_secret: Optional[SecretStr] = None
    payment_method: Optional[int] = 100
    payment_timeout_minutes: int = DEFAULT_FLIPPAY_PAYMENT_TIMEOUT_MINUTES
    methods: Optional[list[FlippayPaymentMethodDto]] = None

    @property
    def payment_methods(self) -> list[FlippayPaymentMethodDto]:
        if self.methods is not None:
            return self.methods
        # Preserve the previously configured single method until the admin refreshes the list.
        if type(self.payment_method) is not int or self.payment_method <= 0:
            return []
        code, name = {
            100: ("sbp", "СБП"),
            101: ("card", "Карты МИР"),
            103: ("crypto", "Криптовалюта"),
        }.get(self.payment_method, (f"method_{self.payment_method}", "FlipPay"))
        return [
            FlippayPaymentMethodDto(
                id=self.payment_method,
                code=code,
                name=name,
                display_name=self.display_name,
                enabled=True,
            )
        ]

    @property
    def enabled_methods(self) -> list[FlippayPaymentMethodDto]:
        return [method for method in self.payment_methods if method.enabled and method.available]

    def get_payment_method(self, method_id: Optional[int] = None) -> FlippayPaymentMethodDto:
        methods = self.enabled_methods
        if method_id is None and len(methods) == 1:
            return methods[0]
        for method in methods:
            if method.id == method_id:
                return method
        raise ValueError("Select an enabled FlipPay payment method")

    @property
    def is_configured(self) -> bool:
        return all(
            value is not None and bool(value.get_secret_value().strip())
            for value in (self.api_key, self.api_secret, self.webhook_secret)
        ) and (
            self.methods is not None
            or (type(self.payment_method) is int and self.payment_method > 0)
        )


@dataclass(frozen=True, kw_only=True)
class RivaraPaymentMethodDto:
    id: str
    name: str
    display_name: Optional[str] = None
    enabled: bool = False

    @property
    def title(self) -> str:
        return self.display_name or self.name

    @property
    def callback_id(self) -> str:
        # Leave room for aiogram-dialog's intent prefix within Telegram's 64-byte limit.
        return {"CARD_RU": "RU", "CARD_INTERNATIONAL": "INT"}.get(self.id, self.id)


@dataclass(kw_only=True)
class RivaraGatewaySettingsDto(GatewaySettingsDto):
    type: Literal[PaymentGatewayType.RIVARAPAY] = PaymentGatewayType.RIVARAPAY
    api_key: Optional[SecretStr] = None
    webhook_secret: Optional[SecretStr] = None
    methods: Optional[list[RivaraPaymentMethodDto]] = None

    @property
    def payment_methods(self) -> list[RivaraPaymentMethodDto]:
        saved = {method.id: method for method in self.methods or []}
        return [
            saved.get(
                code,
                RivaraPaymentMethodDto(
                    id=code, name=name, enabled=code == "ALL" and self.methods is None
                ),
            )
            for code, name in (
                ("ALL", "Rivara Pay — все способы"),
                ("SBP", "СБП"),
                ("CARD_RU", "Карты РФ"),
                ("CARD_INTERNATIONAL", "Международные карты"),
                ("CRYPTO", "Криптовалюта"),
            )
        ]

    @property
    def enabled_methods(self) -> list[RivaraPaymentMethodDto]:
        return [method for method in self.payment_methods if method.enabled]

    def get_payment_method(self, method_id: str | None = None) -> RivaraPaymentMethodDto:
        methods = self.enabled_methods
        if method_id is None and len(methods) == 1:
            return methods[0]
        for method in methods:
            if method_id in {method.id, method.callback_id}:
                return method
        raise ValueError("Select an enabled Rivara Pay payment method")

    @property
    def is_configured(self) -> bool:
        return all(
            value is not None and bool(value.get_secret_value().strip())
            for value in (self.api_key, self.webhook_secret)
        )


AnyGatewaySettingsDto = Union[
    TelegramStarsGatewaySettingsDto,
    YooKassaGatewaySettingsDto,
    YooMoneyGatewaySettingsDto,
    CryptomusGatewaySettingsDto,
    HeleketGatewaySettingsDto,
    CryptoPayGatewaySettingsDto,
    FreeKassaGatewaySettingsDto,
    MulenPayGatewaySettingsDto,
    PayMasterGatewaySettingsDto,
    PlategaGatewaySettingsDto,
    RoboKassaGatewaySettingsDto,
    UrlPayGatewaySettingsDto,
    WataGatewaySettingsDto,
    ValutixGatewaySettingsDto,
    FlippayGatewaySettingsDto,
    RivaraGatewaySettingsDto,
]
