from loguru import logger

from src.application.common import Interactor, Redirect
from src.application.common.dao import UserDao
from src.application.common.policy import Permission, PermissionPolicy
from src.application.dto import UserDto


def can_reset_bot_menu(actor: UserDto, target: UserDto) -> bool:
    return (
        PermissionPolicy.has_permission(actor, Permission.USER_EDITOR)
        and bool(target.telegram_id)
        and not target.is_blocked
        and not target.is_bot_blocked
        and actor.id != target.id
        and actor.role > target.role
    )


class ResetBotMenuForUser(Interactor[int, None]):
    required_permission = Permission.USER_EDITOR

    def __init__(self, user_dao: UserDao, redirect: Redirect) -> None:
        self.user_dao = user_dao
        self.redirect = redirect

    async def _execute(self, actor: UserDto, target_user_id: int) -> None:
        target = await self.user_dao.get_by_id(target_user_id)
        if target is None or not target.telegram_id or not can_reset_bot_menu(actor, target):
            raise ValueError("The user's bot menu cannot be reset")
        await self.redirect.to_main_menu(target.telegram_id)
        logger.info(f"{actor.log} requested a bot menu reset for user '{target.id}'")
