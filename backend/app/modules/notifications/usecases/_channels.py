from app.modules.notifications.dto import (
    NotificationChannelsDto,
    effective_matrix,
    own_event_channels,
)
from app.modules.notifications.repository import NotificationRepository
from app.modules.users import UserDto


async def to_channels_dto(
    user: UserDto, repository: NotificationRepository
) -> NotificationChannelsDto:
    return NotificationChannelsDto(
        channels=effective_matrix(user),
        event_channels=own_event_channels(user),
        chat_only_groups=[
            chat.group for chat in await repository.list_chats() if not chat.also_personal
        ],
        is_push_configured=await repository.is_push_configured(),
        telegram_available=user.telegram_id is not None,
    )
