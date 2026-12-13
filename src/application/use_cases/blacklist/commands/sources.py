from dataclasses import dataclass
from typing import Optional
from uuid import UUID, uuid4

from loguru import logger

from src.application.common import Interactor
from src.application.common.dao import SettingsDao, SubscriptionDao, UserDao
from src.application.common.delivery import Outbox
from src.application.common.policy import Permission
from src.application.common.uow import UnitOfWork
from src.application.dto import BlacklistSourceDto, UserDto
from src.application.use_cases.blacklist.queries.fetch import FetchBlacklistIds
from src.core.enums import BlacklistSubscriptionAction, SubscriptionStatus
from src.core.exceptions import BlacklistSourceAlreadyExistsError
from src.core.utils.panel_identity import subscription_ref


@dataclass(frozen=True)
class AddBlacklistSourceDto:
    url: str
    name: Optional[str] = None


class AddBlacklistSource(Interactor[AddBlacklistSourceDto, BlacklistSourceDto]):
    required_permission = Permission.BLACKLIST

    def __init__(self, uow: UnitOfWork, settings_dao: SettingsDao) -> None:
        self.uow = uow
        self.settings_dao = settings_dao

    async def _execute(self, actor: UserDto, data: AddBlacklistSourceDto) -> BlacklistSourceDto:
        settings = await self.settings_dao.get_fresh(for_update=True)
        sources = settings.blacklist.sources

        if any(s.url == data.url for s in sources):
            raise BlacklistSourceAlreadyExistsError(
                f"Blacklist source with URL '{data.url}' already exists"
            )

        new_id = max((s.id for s in sources), default=0) + 1
        source = BlacklistSourceDto(id=new_id, url=data.url, name=data.name)
        settings.blacklist.sources = [*sources, source]

        async with self.uow:
            await self.settings_dao.update(settings)
            await self.uow.commit()

        logger.info(f"{actor.log} Added blacklist source '{data.url}' (id={new_id})")
        return source


class RemoveBlacklistSource(Interactor[int, bool]):
    required_permission = Permission.BLACKLIST

    def __init__(self, uow: UnitOfWork, settings_dao: SettingsDao) -> None:
        self.uow = uow
        self.settings_dao = settings_dao

    async def _execute(self, actor: UserDto, source_id: int) -> bool:
        settings = await self.settings_dao.get_fresh(for_update=True)
        sources = settings.blacklist.sources
        new_sources = [s for s in sources if s.id != source_id]

        if len(new_sources) == len(sources):
            return False

        settings.blacklist.sources = new_sources
        async with self.uow:
            await self.settings_dao.update(settings)
            await self.uow.commit()

        logger.info(f"{actor.log} Removed blacklist source '{source_id}'")
        return True


@dataclass(frozen=True)
class SyncResult:
    sources_synced: int
    blocked_users: int
    blocked_ids: int
    already_blocked: int


class SetBlacklistAction(Interactor[BlacklistSubscriptionAction, None]):
    required_permission = Permission.BLACKLIST

    def __init__(self, uow: UnitOfWork, settings_dao: SettingsDao) -> None:
        self.uow = uow
        self.settings_dao = settings_dao

    async def _execute(self, actor: UserDto, data: BlacklistSubscriptionAction) -> None:
        async with self.uow:
            settings = await self.settings_dao.get_fresh(for_update=True)
            settings.blacklist.subscription_action = data
            await self.settings_dao.update(settings)
            await self.uow.commit()
        logger.info(f"{actor.log} Changed blacklist subscription action to {data.value}")


class SyncBlacklistSources(Interactor[None, SyncResult]):
    required_permission = Permission.BLACKLIST

    def __init__(
        self,
        uow: UnitOfWork,
        user_dao: UserDao,
        settings_dao: SettingsDao,
        fetch_blacklist_ids: FetchBlacklistIds,
        subscriptions: SubscriptionDao,
        outbox: Outbox,
    ) -> None:
        self.uow = uow
        self.user_dao = user_dao
        self.settings_dao = settings_dao
        self.fetch_blacklist_ids = fetch_blacklist_ids
        self.subscriptions = subscriptions
        self.outbox = outbox

    async def _stage(
        self, user_id: int, block_id: UUID, action: BlacklistSubscriptionAction
    ) -> None:
        main = await self.subscriptions.get_current(user_id)
        additional = await self.subscriptions.get_additional(user_id)
        profiles = {sub.id: sub for sub in additional}
        if main:
            profiles[main.id] = main
        for sub in profiles.values():
            if sub.status == SubscriptionStatus.DELETED:
                continue
            await self.outbox.stage(
                "blacklist",
                uuid4(),
                user_id,
                {
                    "block_id": str(block_id),
                    "action": action.value,
                    "subscription_id": sub.id,
                    "reference": str(subscription_ref(sub)),
                },
            )

    async def _execute(self, actor: UserDto, data: None) -> SyncResult:
        settings = await self.settings_dao.get_fresh()
        active_sources = settings.blacklist.sources

        if not active_sources:
            return SyncResult(sources_synced=0, blocked_users=0, blocked_ids=0, already_blocked=0)

        total_blocked_users = 0
        total_blocked_ids = 0
        total_already_blocked = 0
        synced = 0

        for source in active_sources:
            ids = await self.fetch_blacklist_ids.system(source.url)

            if not ids:
                logger.info(f"{actor.log} Synced blacklist source '{source.url}': 0 IDs fetched")
                synced += 1
                continue

            ids = sorted({tid for tid in ids if 0 < tid < 2**63})
            async with self.uow:
                current = await self.settings_dao.get_fresh(for_update=True)
                rules = current.blacklist
                if source not in rules.sources:
                    await self.uow.commit()
                    continue
                action = rules.subscription_action
                existing_set = set(rules.blocked_ids)
                new_unknown: list[int] = []
                block_id = uuid4()
                blocked = 0
                for index in range(0, len(ids), 5000):
                    batch = ids[index : index + 5000]
                    users = await self.user_dao.get_by_telegram_ids(batch)
                    known = {u.telegram_id for u in users}
                    total_already_blocked += sum(u.is_blocked for u in users)
                    unknown = [tid for tid in batch if tid not in known]
                    total_already_blocked += sum(tid in existing_set for tid in unknown)
                    new_unknown.extend(tid for tid in unknown if tid not in existing_set)
                    newly_blocked = await self.user_dao.block_from_source(batch, block_id)
                    blocked += len(newly_blocked)
                    if action != BlacklistSubscriptionAction.NONE:
                        for user_id in newly_blocked:
                            await self._stage(user_id, block_id, action)
                if new_unknown:
                    rules.blocked_ids = [*rules.blocked_ids, *new_unknown]
                    await self.settings_dao.update(current)
                await self.uow.commit()
            if blocked and action != BlacklistSubscriptionAction.NONE:
                await self.outbox.wake()

            total_blocked_users += blocked
            total_blocked_ids += len(new_unknown)
            logger.info(
                f"{actor.log} Synced blacklist source '{source.url}': "
                f"{len(ids)} IDs fetched, {blocked} users blocked, "
                f"{len(new_unknown)} added to blocked_ids"
            )
            synced += 1

        logger.warning(
            f"{actor.log} Blacklist sync complete: {synced} sources, "
            f"{total_blocked_users} users blocked, {total_blocked_ids} IDs added"
        )
        return SyncResult(
            sources_synced=synced,
            blocked_users=total_blocked_users,
            blocked_ids=total_blocked_ids,
            already_blocked=total_already_blocked,
        )
