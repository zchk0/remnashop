from typing import Annotated, Any

from pydantic import BeforeValidator, SecretStr
from pydantic_core.core_schema import FieldValidationInfo

from src.core.constants import TELEGRAM_WEBHOOK_DOMAIN_REGEX
from src.core.utils.validators import is_valid_username


def validate_not_change_me(value: Any, info: FieldValidationInfo) -> Any:
    current_value = value.get_secret_value() if isinstance(value, SecretStr) else str(value)
    env_prefix = info.config.get("env_prefix", "") if info.config else ""
    field_name = info.field_name.upper() if info.field_name else "UNKNOWN_FIELD"
    full_env_var_name = f"{env_prefix}{field_name}"

    if not current_value or current_value.strip().lower() == "change_me":
        raise ValueError(f"{full_env_var_name} must be set and not equal to 'change_me'")

    return value


def validate_username(value: Any, info: FieldValidationInfo) -> Any:
    current_value = value.get_secret_value() if isinstance(value, SecretStr) else str(value)
    env_prefix = info.config.get("env_prefix", "") if info.config else ""
    field_name = info.field_name.upper() if info.field_name else "UNKNOWN_FIELD"
    full_env_var_name = f"{env_prefix}{field_name}"

    if not is_valid_username(f"@{current_value}"):
        raise ValueError(f"{full_env_var_name} contains invalid Telegram username")

    return value


def _webhook_domain(field: object) -> str | None:
    if field is None:
        return None
    if isinstance(field, SecretStr):
        field = field.get_secret_value()
    if not isinstance(field, str):
        raise ValueError("Invalid Telegram webhook domain")
    value = field.strip()
    if not value:
        return None
    if not TELEGRAM_WEBHOOK_DOMAIN_REGEX.fullmatch(value):
        raise ValueError(
            "Telegram webhook requires a domain without scheme or path, "
            "optionally with port 80, 88, 443 or 8443"
        )
    return value


WebhookDomain = Annotated[SecretStr | None, BeforeValidator(_webhook_domain)]
