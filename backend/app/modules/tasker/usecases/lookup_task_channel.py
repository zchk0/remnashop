from app.core.actor import Actor
from app.core.db.uow import UnitOfWork
from app.core.security.permissions import Permission
from app.core.usecase import UseCase
from app.modules.settings import SettingsRepository
from app.modules.tasker.channel import lookup_channel
from app.modules.tasker.dto import LookupTaskChannelDto, TaskChannelDto


class LookupTaskChannelUseCase(UseCase[LookupTaskChannelDto, TaskChannelDto]):
    """Names the channel an admin typed and makes sure the bot can check its members."""

    required_permission = Permission.TASKER_CHANNEL_LOOKUP

    def __init__(self, settings_repository: SettingsRepository, uow: UnitOfWork) -> None:
        self._settings_repository = settings_repository
        self._uow = uow

    async def _execute(self, actor: Actor, data: LookupTaskChannelDto) -> TaskChannelDto:
        async with self._uow:
            bot = await self._settings_repository.get_bot_settings()
        return await lookup_channel(bot, data.reference)
