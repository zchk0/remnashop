from pydantic import BaseModel, Field, field_validator

from app.core.constants import LOGIN_PATTERN
from app.core.security import PASSWORD_MIN_LENGTH, PASSWORD_PATTERN


class BootstrapRequest(BaseModel):
    login: str = Field(min_length=3, max_length=64)
    password: str

    @field_validator("login")
    @classmethod
    def validate_login(cls, value: str) -> str:
        if not LOGIN_PATTERN.fullmatch(value):
            raise ValueError(
                "Login may only contain Latin letters, digits, dots, underscores, and hyphens"
            )
        return value

    @field_validator("password")
    @classmethod
    def validate_password(cls, value: str) -> str:
        if not PASSWORD_PATTERN.match(value):
            raise ValueError(
                f"Password must be at least {PASSWORD_MIN_LENGTH} characters long and contain "
                "an uppercase letter, a lowercase letter, and a digit"
            )
        return value
