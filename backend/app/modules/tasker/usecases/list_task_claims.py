from app.core.actor import Actor
from app.core.db.uow import UnitOfWork
from app.core.security.permissions import Permission, PermissionPolicy
from app.core.usecase import UseCase
from app.modules.tasker.claim_repository import TaskClaimRepository
from app.modules.tasker.dto import ListTaskClaimsDto, TaskClaimItemDto


class ListTaskClaimsUseCase(UseCase[ListTaskClaimsDto, tuple[list[TaskClaimItemDto], int]]):
    required_permission = Permission.TASKER_CLAIMS_VIEW

    def __init__(self, claims: TaskClaimRepository, uow: UnitOfWork) -> None:
        self._claims = claims
        self._uow = uow

    async def _execute(
        self, actor: Actor, data: ListTaskClaimsDto
    ) -> tuple[list[TaskClaimItemDto], int]:
        sees_staff = PermissionPolicy.has_permission(actor, Permission.ADMINS_MANAGE)
        async with self._uow:
            return await self._claims.list_paginated(
                data, hide_staff_from=None if sees_staff else actor.id
            )
