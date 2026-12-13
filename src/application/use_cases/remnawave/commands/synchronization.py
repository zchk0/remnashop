import asyncio
from collections import Counter
from collections.abc import AsyncIterator
from dataclasses import dataclass, replace
from enum import StrEnum

from loguru import logger
from remnapy.exceptions import NotFoundError
from sqlalchemy.exc import DBAPIError

from src.application.common import Cryptographer, Interactor, Remnawave
from src.application.common.dao import SettingsDao, SubscriptionDao, UserDao
from src.application.common.policy import Permission
from src.application.common.uow import UnitOfWork
from src.application.dto import PlanSnapshotDto, RemnaSubscriptionDto, SubscriptionDto, UserDto
from src.application.services.expiry import same_instant
from src.core.config import AppConfig
from src.core.constants import IMPORTED_TAG
from src.core.enums import Role, SubscriptionStatus
from src.core.types import RemnaUserDto
from src.core.utils.converters import limits_to_plan_type
from src.core.utils.panel_identity import matches_panel_user, remote_user_ref, subscription_ref
from src.core.utils.time import datetime_now


@dataclass(frozen=True)
class SyncRemnaUserDto:
    remna_user: RemnaUserDto
    creating: bool
    allow_rebind: bool = False
    match_telegram: bool = True
    blocked_telegram_ids: frozenset[int] = frozenset()


class PanelSyncOutcome(StrEnum):
    ADDED_USER = "added_users"
    ADDED_SUBSCRIPTION = "added_subscription"
    UPDATED = "updated"
    SKIPPED = "skipped"
    UNCHANGED = "unchanged"


class SyncRemnaUser(Interactor[SyncRemnaUserDto, bool]):
    required_permission = Permission.USER_SYNC

    def __init__(
        self,
        uow: UnitOfWork,
        user_dao: UserDao,
        subscription_dao: SubscriptionDao,
        config: AppConfig,
        remnawave: Remnawave,
        cryptographer: Cryptographer,
    ) -> None:
        self.uow = uow
        self.user_dao = user_dao
        self.subscription_dao = subscription_dao
        self.config = config
        self.remnawave = remnawave
        self.cryptographer = cryptographer

    async def _execute(self, actor: UserDto, data: SyncRemnaUserDto) -> bool:
        return await self.sync_with_outcome(data) == PanelSyncOutcome.UPDATED

    async def sync_with_outcome(self, data: SyncRemnaUserDto) -> PanelSyncOutcome:
        for delay in (0.05, 0.1):
            try:
                return await self._sync_once(data)
            except DBAPIError as error:
                if getattr(error.orig, "sqlstate", None) != "40P01":
                    raise
                # The unit of work has rolled back. Only repeat the local sync,
                # which does not call the panel or send notifications.
                logger.warning("PostgreSQL deadlock while syncing a panel user, retrying")
                await asyncio.sleep(delay)
        return await self._sync_once(data)

    async def _sync_once(self, data: SyncRemnaUserDto) -> PanelSyncOutcome:
        remna_user = data.remna_user
        panel_ref = remote_user_ref(remna_user)
        async with self.uow:
            user = await self.user_dao.get_by_remna_uuid(panel_ref)
            numeric_id = getattr(remna_user, "id", None)
            if user is None and numeric_id and numeric_id != panel_ref:
                user = await self.user_dao.get_by_remna_uuid(numeric_id)
            if user is None:
                outcome = await self._sync_additional(remna_user)
                if outcome is not None:
                    return outcome
            if user is None and data.match_telegram and remna_user.telegram_id:
                user = await self.user_dao.get_by_telegram_id(remna_user.telegram_id)

            added_user = user is None
            if user is None:
                user = await self._create_owner(data)
            if user is None:
                return PanelSyncOutcome.SKIPPED

            subscription = await self.subscription_dao.get_current(user.id, for_update=True)
            if (
                subscription
                and not data.allow_rebind
                and not matches_panel_user(subscription, remna_user)
            ):
                logger.warning("Skipping sync for a different current panel user")
                return PanelSyncOutcome.SKIPPED
            remna_subscription = RemnaSubscriptionDto.from_remna_user(remna_user)
            if subscription is None:
                await self._import_subscription(user.id, remna_subscription)
                await self.uow.commit()
                return (
                    PanelSyncOutcome.ADDED_USER
                    if added_user
                    else PanelSyncOutcome.ADDED_SUBSCRIPTION
                )

            if not data.allow_rebind:
                remna_subscription = replace(
                    remna_subscription,
                    uuid=remna_subscription.uuid or subscription.user_remna_id,
                    panel_user_id=remna_subscription.panel_user_id or subscription.panel_user_id,
                )

            changed = await self._update_subscription(subscription, remna_subscription)
            await self.uow.commit()
            return PanelSyncOutcome.UPDATED if changed else PanelSyncOutcome.UNCHANGED

    async def _sync_additional(self, remote: RemnaUserDto) -> PanelSyncOutcome | None:
        extra = await self.subscription_dao.get_by_remna_id(remote_user_ref(remote))
        if not extra or not extra.plan_snapshot.additional:
            return None
        extra = await self.subscription_dao.lock_owned(extra.user_id, extra.id)
        if not extra:
            await self.uow.commit()
            return PanelSyncOutcome.SKIPPED
        changed = await self._update_subscription(
            extra, RemnaSubscriptionDto.from_remna_user(remote)
        )
        await self.uow.commit()
        return PanelSyncOutcome.UPDATED if changed else PanelSyncOutcome.UNCHANGED

    async def _create_owner(self, data: SyncRemnaUserDto) -> UserDto | None:
        remote = data.remna_user
        telegram_id = remote.telegram_id
        if not data.creating or not telegram_id or telegram_id <= 0:
            return None
        if telegram_id in data.blocked_telegram_ids:
            return None
        email = getattr(remote, "email", None)
        if email and await self.user_dao.get_by_email(email.strip().lower()):
            return None

        async def persist(referral_code: str) -> UserDto:
            return await self.user_dao.create(self._create_user_dto(remote, referral_code))

        return await self.uow.persist_with_unique_code(
            generate=lambda: self.cryptographer.generate_unique_code(
                self.user_dao.get_by_referral_code
            ),
            persist=persist,
            column="referral_code",
        )

    def _create_user_dto(self, data: RemnaUserDto, referral_code: str) -> UserDto:
        return UserDto(
            telegram_id=data.telegram_id,
            referral_code=referral_code,
            name=str(data.telegram_id) if data.telegram_id else str(remote_user_ref(data)),
            role=Role.USER,
            language=self.config.default_locale,
            is_trial_available=False,
        )

    async def _import_subscription(
        self,
        user_id: int,
        remna_subscription: RemnaSubscriptionDto,
    ) -> None:
        plan = PlanSnapshotDto(
            id=-1,
            name=IMPORTED_TAG,
            tag=remna_subscription.tag,
            type=limits_to_plan_type(
                remna_subscription.traffic_limit,
                remna_subscription.device_limit,
            ),
            traffic_limit=remna_subscription.traffic_limit,
            device_limit=remna_subscription.device_limit,
            duration=0,
            traffic_limit_strategy=remna_subscription.traffic_limit_strategy,
            internal_squads=remna_subscription.internal_squads,
            external_squad=remna_subscription.external_squad,
        )

        expired = remna_subscription.expire_at and remna_subscription.expire_at < datetime_now()
        status = (
            SubscriptionStatus.EXPIRED if expired else SubscriptionStatus(remna_subscription.status)
        )

        subscription = SubscriptionDto(
            user_remna_id=remna_subscription.uuid,
            panel_user_id=remna_subscription.panel_user_id,
            panel_created_at=remna_subscription.panel_created_at,
            status=status,
            traffic_limit=plan.traffic_limit,
            device_limit=plan.device_limit,
            traffic_limit_strategy=plan.traffic_limit_strategy,
            tag=plan.tag,
            internal_squads=remna_subscription.internal_squads,
            external_squad=remna_subscription.external_squad,
            expire_at=remna_subscription.expire_at,
            url=remna_subscription.url,
            plan_snapshot=plan,
        )

        await self.subscription_dao.create(subscription, user_id)

    async def _update_subscription(
        self,
        target: SubscriptionDto,
        source: RemnaSubscriptionDto,
    ) -> bool:
        if target.grace_until:
            # Grace is an overlay. A panel echo must not replace the original limits or date.
            if source.status == SubscriptionStatus.DISABLED:
                target.status = SubscriptionStatus.DISABLED
                await self.subscription_dao.update(target)
            return bool(target.changed_data)
        if same_instant(source.expire_at, target.grace_ended_at):
            return False
        if (
            target.term_started_at
            and source.expire_at < target.expire_at
            and source.status == SubscriptionStatus.EXPIRED
        ):
            # Late expiration after a successful renewal.
            current = await self.remnawave.get_user_by_uuid(subscription_ref(target))
            if not current or current.expire_at > source.expire_at:
                return False
        if source.panel_created_at is None:
            source = replace(source, panel_created_at=target.panel_created_at)
        if not same_instant(target.expire_at, source.expire_at):
            target.term_anchor_day = None
        if target.expiry_disabled_at and source.status != SubscriptionStatus.DISABLED:
            target.expiry_disabled_at = None
        subscription = self.remnawave.apply_sync(target, source)
        await self.subscription_dao.update(subscription)
        return bool(subscription.changed_data)


class SyncAllUsersFromBot(Interactor[None, dict[str, int]]):
    required_permission = None

    def __init__(
        self,
        uow: UnitOfWork,
        user_dao: UserDao,
        subscription_dao: SubscriptionDao,
        remnawave: Remnawave,
        sync_remna_user: SyncRemnaUser,
    ) -> None:
        self.uow = uow
        self.user_dao = user_dao
        self.subscription_dao = subscription_dao
        self.remnawave = remnawave
        self.sync_remna_user = sync_remna_user

    async def _execute(self, actor: UserDto, data: None) -> dict[str, int]:
        total_bot_users = 0
        updated = 0
        recreated = 0
        skipped = 0
        errors = 0

        async for user in self._iter_bot_users():
            total_bot_users += 1
            try:
                subscription = await self.subscription_dao.get_current(user.id)

                if not subscription or subscription.grace_until:
                    skipped += 1
                    continue

                reference = subscription_ref(subscription)
                try:
                    updated_user = await self.remnawave.update_user_subscription(
                        uuid=reference,
                        subscription=subscription,
                    )
                except NotFoundError:
                    # Check absence only on this path. An unavailable PATCH route
                    # must not trigger creation of a second panel account.
                    if await self.remnawave.get_user_by_uuid(reference) is not None:
                        raise
                    created_user = await self.remnawave.create_user(
                        user=user,
                        subscription=subscription,
                    )
                    await self.sync_remna_user.system(
                        SyncRemnaUserDto(created_user, creating=False, allow_rebind=True)
                    )
                    recreated += 1
                else:
                    if updated_user.subscription_url != subscription.url:
                        subscription.url = updated_user.subscription_url
                        async with self.uow:
                            await self.subscription_dao.update(subscription)
                            await self.uow.commit()
                    updated += 1

            except Exception as exception:
                logger.exception(f"Error reverse-syncing bot user {user.log}: {exception}")
                errors += 1

        result = {
            "total_bot_users": total_bot_users,
            "updated": updated,
            "recreated": recreated,
            "skipped_no_subscription": skipped,
            "errors": errors,
        }

        logger.info(f"Reverse sync (bot → panel) summary: '{result}'")
        return result

    async def _iter_bot_users(self) -> AsyncIterator[UserDto]:
        until_id = await self.user_dao.get_max_id()
        if until_id is None:
            return
        limit = 500
        after_id = None

        while True:
            batch = await self.user_dao.get_all(limit=limit, after_id=after_id)
            for user in batch:
                if user.id > until_id:
                    return
                yield user
            if len(batch) < limit or batch[-1].id == until_id:
                break
            after_id = batch[-1].id


class SyncAllUsersFromPanel(Interactor[bool | None, dict[str, int]]):
    required_permission = None

    def __init__(
        self,
        remnawave: Remnawave,
        user_dao: UserDao,
        settings_dao: SettingsDao,
        sync_remna_user: SyncRemnaUser,
    ) -> None:
        self.remnawave = remnawave
        self.user_dao = user_dao
        self.settings_dao = settings_dao
        self.sync_remna_user = sync_remna_user

    async def _execute(self, actor: UserDto, data: bool | None) -> dict[str, int]:
        panel_users = await self._fetch_all_panel_users()
        total_bot_users = await self.user_dao.count()
        settings = await self.settings_dao.get_fresh()
        blocked = frozenset(settings.blacklist.blocked_ids)
        identities = Counter(user.telegram_id for user in panel_users if user.telegram_id)
        counts: Counter[PanelSyncOutcome] = Counter()
        errors = 0

        for remna_user in panel_users:
            try:
                match_telegram = (
                    remna_user.telegram_id is not None and identities[remna_user.telegram_id] == 1
                )
                outcome = await self.sync_remna_user.sync_with_outcome(
                    SyncRemnaUserDto(
                        remna_user,
                        creating=data is not False and match_telegram,
                        match_telegram=match_telegram,
                        blocked_telegram_ids=blocked,
                    )
                )
                counts[outcome] += 1
            except Exception:
                logger.exception(f"Error syncing panel user '{remna_user.uuid}'")
                errors += 1

        result = {
            "total_panel_users": len(panel_users),
            "total_bot_users": total_bot_users,
            "added_users": counts[PanelSyncOutcome.ADDED_USER],
            "added_subscription": counts[PanelSyncOutcome.ADDED_SUBSCRIPTION],
            "updated": counts[PanelSyncOutcome.UPDATED],
            "skipped": counts[PanelSyncOutcome.SKIPPED],
            "errors": errors,
        }
        logger.info(f"Sync users summary: '{result}'")
        return result

    async def _fetch_all_panel_users(self) -> list[RemnaUserDto]:
        all_users: list[RemnaUserDto] = []
        limit = 50
        offset = 0

        while True:
            batch = await self.remnawave.get_all_users(limit=limit, offset=offset)
            if not batch:
                break
            all_users.extend(batch)
            if len(batch) < limit:
                break
            offset += len(batch)

        return all_users
