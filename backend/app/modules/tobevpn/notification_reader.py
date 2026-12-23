from app.modules.tobevpn.dto import DeviceSessionDto, NotificationReaderDto
from app.modules.tobevpn.exceptions import DeviceUserBlockedError
from app.modules.users import UserRepository


class NotificationReaders:
    """Whose feed a device shows. Call inside the caller's transaction."""

    def __init__(self, users: UserRepository) -> None:
        self._users = users

    async def resolve(self, session: DeviceSessionDto) -> NotificationReaderDto:
        if session.telegram_id is not None:
            user = await self._users.find_by_telegram_id(session.telegram_id)
            if user is not None and user.deleted_at is None:
                if user.is_blocked:
                    raise DeviceUserBlockedError
                return NotificationReaderDto(key=f"u:{user.id}", user_id=user.id, is_guest=False)
        # a bound device whose customer is gone reads as itself, but isn't a guest
        return NotificationReaderDto(
            key=f"s:{session.session_id}", user_id=None, is_guest=session.telegram_id is None
        )
