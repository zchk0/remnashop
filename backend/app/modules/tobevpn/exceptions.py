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
