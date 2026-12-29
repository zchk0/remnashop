from typing import Optional

from app.core.error_codes import ErrorCode
from app.modules.tobevpn.dto import DeviceSignInOutcome, DeviceTrialRefusal, ReferrerRefusal


class DeviceTelegramError(Exception):
    """Telegram gave no usable answer, or no bot is configured."""


class DevicePanelError(Exception):
    """The panel refused, failed or kept silent."""


class DeviceProfileMissingError(Exception):
    """The panel knows no user with this Telegram id."""


class DeviceLimitReachedError(Exception):
    def __init__(self, limit: int) -> None:
        super().__init__(f"Device limit reached. Maximum is {limit}.")
        self.limit = limit


class DeviceNotLinkedError(Exception):
    """The device doesn't belong to the account the request acts for."""


class DeviceLinkedElsewhereError(Exception):
    """The device belongs to another account."""


class RefreshTokenInvalidError(Exception):
    """Unknown, expired, revoked or already used."""


class DeviceTrialRefusedError(Exception):
    def __init__(self, reason: DeviceTrialRefusal) -> None:
        super().__init__(reason)
        self.reason = reason


class PanelUserMismatchError(Exception):
    """The request names another panel user than the session's."""

    def __init__(self, field: str) -> None:
        super().__init__(field)
        self.field = field


class DeviceEmailNotSavedError(Exception):
    """The panel didn't take the address; the message is what the apps show."""


class ReferrerRefusedError(Exception):
    def __init__(self, reason: ReferrerRefusal) -> None:
        super().__init__(reason)
        self.reason = reason


class DeviceUserBlockedError(Exception):
    """The customer behind the device is blocked."""


class AndroidSessionRequiredError(Exception):
    """Only the Android app receives pushes."""


class InvalidPushTokenError(Exception):
    """Not something Firebase could have issued."""


class PushTokenConflictError(Exception):
    """Another device registered the same token at the same moment."""


class DeviceSessionChangedError(Exception):
    """The session was replaced or revoked while its request was running."""


class PromocodeRefusedError(Exception):
    """The code doesn't exist, isn't for this customer or can't help them; it isn't spent."""

    def __init__(self, code: Optional[ErrorCode] = None) -> None:
        self.code = code


class PromocodePendingError(Exception):
    """The activation isn't confirmed yet; the same request asks about it again."""


class ActivationRequestConflictError(Exception):
    """The request id belongs to another activation."""


class StatsYearOutOfRangeError(Exception):
    """No statistics exist for the requested year."""

    def __init__(self, first_year: int, last_year: int) -> None:
        super().__init__(f"year must be between {first_year} and {last_year}")


class SignInTokenTakenError(Exception):
    """The token was opened by another session."""


class SignInUsedError(Exception):
    """Another confirmation of the same sign-in came first."""


class DeviceTrialUnavailableError(Exception):
    """A newcomer can't sign in: there is no trial to connect with."""

    def __init__(self, outcome: DeviceSignInOutcome) -> None:
        super().__init__(outcome)
        self.outcome = outcome


class PairingCodeNotFoundError(Exception):
    """No TV shows this code."""


class PairingCodeUsedError(Exception):
    """The TV is paired already."""


class PairingCodeExpiredError(Exception):
    """The TV has to show a new code."""
