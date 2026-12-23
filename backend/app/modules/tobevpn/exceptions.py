class DeviceTelegramError(Exception):
    """Telegram gave no usable answer, or no bot is configured."""


class DevicePanelError(Exception):
    """The panel refused, failed or kept silent."""
