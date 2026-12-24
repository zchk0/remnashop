from loguru import logger

from app.core.db.uow import UnitOfWork
from app.core.enums import Locale
from app.core.security.permissions import Permission
from app.core.usecase import UseCase
from app.modules.users.dto import UserDto
from app.modules.users.repository import UserRepository


class SetOwnLanguageUseCase(UseCase[Locale, UserDto, UserDto]):
    """The language a customer picked: Telegram's own no longer replaces it."""

    required_permission = Permission.PUBLIC

    def __init__(self, user_repository: UserRepository, uow: UnitOfWork) -> None:
        self._user_repository = user_repository
        self._uow = uow

    async def _execute(self, actor: UserDto, data: Locale) -> UserDto:
        async with self._uow:
            user = await self._user_repository.set_manual_language(actor.id, data)
        logger.info(f"{actor.log} Set language '{data.value}'")
        return user
