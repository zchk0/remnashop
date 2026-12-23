class DeviceTelegramError(Exception):
    """Telegram gave no usable answer, or no bot is configured."""


class DevicePanelError(Exception):
    """The panel refused, failed or kept silent."""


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


class PromocodePendingError(Exception):
    """The activation isn't confirmed yet; the same request asks about it again."""


class ActivationRequestConflictError(Exception):
    """The request id belongs to another activation."""


class StatsYearOutOfRangeError(Exception):
    """No statistics exist for the requested year."""

    def __init__(self, first_year: int, last_year: int) -> None:
        super().__init__(f"year must be between {first_year} and {last_year}")
