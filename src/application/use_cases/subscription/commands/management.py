from dataclasses import dataclass
from datetime import timedelta
from typing import Optional
from uuid import UUID

from loguru import logger

from src.application.common import Interactor, Remnawave
from src.application.common.dao import SettingsDao, SubscriptionDao, UserDao
from src.application.common.policy import Permission
from src.application.common.uow import UnitOfWork
from src.application.dto import RequirementSettingsDto, SettingsDto, UserDto
from src.application.services.terms import apply_exact_extension
from src.core.enums import SubscriptionStatus
from src.core.utils.converters import gb_to_bytes
from src.core.utils.panel_identity import subscription_ref
from src.core.utils.time import datetime_now


class ToggleSubscriptionStatus(Interactor[int, SubscriptionStatus]):
    required_permission = Permission.USER_SUBSCRIPTION_EDITOR

    def __init__(
        self,
        uow: UnitOfWork,
        user_dao: UserDao,
        subscription_dao: SubscriptionDao,
        remnawave: Remnawave,
    ) -> None:
        self.uow = uow
        self.user_dao = user_dao
        self.subscription_dao = subscription_dao
        self.remnawave = remnawave

    async def _execute(self, actor: UserDto, user_id: int) -> SubscriptionStatus:
        target_user = await self.user_dao.get_by_id(user_id)
        if not target_user:
            raise ValueError(f"User '{user_id}' not found")
        subscription = await self.subscription_dao.get_current(target_user.id)

        if not subscription:
            raise ValueError(f"Subscription for user '{user_id}' not found")

        # Decide by stored status, not by computed is_active: EXPIRED (status=ACTIVE,
        # but past expire_at) must not be treated as "disabled" and toggled on.
        is_currently_enabled = subscription.status == SubscriptionStatus.ACTIVE
        is_now_active = not is_currently_enabled
        new_status = SubscriptionStatus.ACTIVE if is_now_active else SubscriptionStatus.DISABLED

        async with self.uow:
            try:
                if is_now_active:
                    await self.remnawave.enable_user(subscription_ref(subscription))
                else:
                    await self.remnawave.disable_user(subscription_ref(subscription))
            except Exception as e:
                logger.error(f"External API error for user '{user_id}' while toggling status: {e}")
                raise

            subscription.status = new_status
            subscription.disabled_by_channel_leave = False
            subscription.expiry_disabled_at = None
            await self.subscription_dao.update(subscription)
            await self.uow.commit()

        logger.info(
            f"{actor.log} Toggled subscription status to '{new_status.value}' for user '{user_id}'"
        )
        return new_status


class DeleteSubscription(Interactor[int, None]):
    required_permission = Permission.USER_SUBSCRIPTION_EDITOR

    def __init__(
        self,
        uow: UnitOfWork,
        user_dao: UserDao,
        subscription_dao: SubscriptionDao,
        remnawave: Remnawave,
    ) -> None:
        self.uow = uow
        self.user_dao = user_dao
        self.subscription_dao = subscription_dao
        self.remnawave = remnawave

    async def _execute(self, actor: UserDto, user_id: int) -> None:
        target_user = await self.user_dao.get_by_id(user_id)
        if not target_user:
            raise ValueError(f"User '{user_id}' not found")

        subscription = await self.subscription_dao.get_current(target_user.id)

        if not subscription:
            raise ValueError(f"Active subscription for user '{target_user.remna_name}' not found")

        async with self.uow:
            try:
                await self.remnawave.delete_user(subscription_ref(subscription))
            except Exception as e:
                logger.error(f"Failed to delete user {target_user.log} from remnapy: {e}")
                raise

            await self.user_dao.clear_current_subscription(target_user.id)
            await self.subscription_dao.update_status(subscription.id, SubscriptionStatus.DELETED)

            await self.uow.commit()

        logger.warning(
            f"{actor.log} Permanently deleted subscription for user '{target_user.remna_name}'"
        )


@dataclass(frozen=True)
class UpdateTrafficLimitDto:
    user_id: int
    traffic_limit: int


class UpdateTrafficLimit(Interactor[UpdateTrafficLimitDto, None]):
    required_permission = Permission.USER_SUBSCRIPTION_EDITOR

    def __init__(
        self,
        uow: UnitOfWork,
        user_dao: UserDao,
        subscription_dao: SubscriptionDao,
        remnawave: Remnawave,
    ) -> None:
        self.uow = uow
        self.user_dao = user_dao
        self.subscription_dao = subscription_dao
        self.remnawave = remnawave

    async def _execute(self, actor: UserDto, data: UpdateTrafficLimitDto) -> None:
        async with self.uow:
            target_user = await self.user_dao.get_by_id(data.user_id)
            if not target_user:
                raise ValueError(f"User '{data.user_id}' not found")

            subscription = await self.subscription_dao.get_current(target_user.id)
            if not subscription:
                raise ValueError(f"Subscription for '{target_user.remna_name}' not found")

            subscription.traffic_limit = data.traffic_limit
            await self.subscription_dao.update(subscription)
            await self.remnawave.update_user_traffic_limit(
                subscription_ref(subscription),
                gb_to_bytes(data.traffic_limit),
            )

            await self.uow.commit()

        logger.info(
            f"{actor.log} Changed traffic limit to '{data.traffic_limit}' for user '{data.user_id}'"
        )


@dataclass(frozen=True)
class UpdateDeviceLimitDto:
    user_id: int
    device_limit: int


class UpdateDeviceLimit(Interactor[UpdateDeviceLimitDto, None]):
    required_permission = Permission.USER_SUBSCRIPTION_EDITOR

    def __init__(
        self,
        uow: UnitOfWork,
        user_dao: UserDao,
        subscription_dao: SubscriptionDao,
        remnawave: Remnawave,
    ) -> None:
        self.uow = uow
        self.user_dao = user_dao
        self.subscription_dao = subscription_dao
        self.remnawave = remnawave

    async def _execute(self, actor: UserDto, data: UpdateDeviceLimitDto) -> None:
        async with self.uow:
            target_user = await self.user_dao.get_by_id(data.user_id)
            if not target_user:
                raise ValueError(f"User '{data.user_id}' not found")

            subscription = await self.subscription_dao.get_current(target_user.id)
            if not subscription:
                raise ValueError(f"Subscription for '{target_user.remna_name}' not found")

            subscription.device_limit = data.device_limit
            await self.subscription_dao.update(subscription)
            await self.remnawave.update_user_device_limit(
                subscription_ref(subscription),
                data.device_limit,
            )
            await self.uow.commit()

        logger.info(
            f"{actor.log} Changed device limit to '{data.device_limit}' for user '{data.user_id}'"
        )


@dataclass(frozen=True)
class ToggleInternalSquadDto:
    user_id: int
    squad_id: UUID


class ToggleInternalSquad(Interactor[ToggleInternalSquadDto, None]):
    required_permission = Permission.USER_SUBSCRIPTION_EDITOR

    def __init__(
        self,
        uow: UnitOfWork,
        user_dao: UserDao,
        subscription_dao: SubscriptionDao,
        remnawave: Remnawave,
    ) -> None:
        self.uow = uow
        self.user_dao = user_dao
        self.subscription_dao = subscription_dao
        self.remnawave = remnawave

    async def _execute(self, actor: UserDto, data: ToggleInternalSquadDto) -> None:
        async with self.uow:
            target_user = await self.user_dao.get_by_id(data.user_id)
            if not target_user:
                raise ValueError(f"User '{data.user_id}' not found")
            subscription = await self.subscription_dao.get_current(target_user.id)
            if not subscription:
                raise ValueError(f"Subscription for '{target_user.remna_name}' not found")

            squads = list(subscription.internal_squads)
            if data.squad_id in squads:
                squads.remove(data.squad_id)
                action = "Unset"
            else:
                squads.append(data.squad_id)
                action = "Set"

            subscription.internal_squads = squads
            await self.subscription_dao.update(subscription)
            await self.remnawave.update_user_internal_squads(
                subscription_ref(subscription),
                squads,
            )
            await self.uow.commit()

        logger.info(
            f"{actor.log} {action} internal squad '{data.squad_id}' for user '{data.user_id}'"
        )


@dataclass(frozen=True)
class ToggleExternalSquadDto:
    user_id: int
    squad_id: UUID


class ToggleExternalSquad(Interactor[ToggleExternalSquadDto, None]):
    required_permission = Permission.USER_SUBSCRIPTION_EDITOR

    def __init__(
        self,
        uow: UnitOfWork,
        user_dao: UserDao,
        subscription_dao: SubscriptionDao,
        remnawave: Remnawave,
    ) -> None:
        self.uow = uow
        self.user_dao = user_dao
        self.subscription_dao = subscription_dao
        self.remnawave = remnawave

    async def _execute(self, actor: UserDto, data: ToggleExternalSquadDto) -> None:
        async with self.uow:
            target_user = await self.user_dao.get_by_id(data.user_id)
            if not target_user:
                raise ValueError(f"User '{data.user_id}' not found")
            subscription = await self.subscription_dao.get_current(target_user.id)
            if not subscription:
                raise ValueError(f"Subscription for '{target_user.remna_name}' not found")

            if data.squad_id == subscription.external_squad:
                new_squad = None
                action = "Unset"
            else:
                new_squad = data.squad_id
                action = "Set"

            subscription.external_squad = new_squad
            await self.subscription_dao.update(subscription)
            await self.remnawave.update_user_external_squad(
                subscription_ref(subscription),
                new_squad,
            )
            await self.uow.commit()

        logger.info(
            f"{actor.log} {action} external squad '{data.squad_id}' for user '{data.user_id}'"
        )


@dataclass(frozen=True)
class AddSubscriptionDurationDto:
    user_id: int
    days: int


class AddSubscriptionDuration(Interactor[AddSubscriptionDurationDto, None]):
    required_permission = Permission.USER_SUBSCRIPTION_EDITOR

    def __init__(
        self,
        uow: UnitOfWork,
        user_dao: UserDao,
        subscription_dao: SubscriptionDao,
        remnawave: Remnawave,
    ) -> None:
        self.uow = uow
        self.user_dao = user_dao
        self.subscription_dao = subscription_dao
        self.remnawave = remnawave

    async def _execute(self, actor: UserDto, data: AddSubscriptionDurationDto) -> None:
        async with self.uow:
            target_user = await self.user_dao.get_by_id(data.user_id)
            subscription = await self.subscription_dao.get_current(data.user_id)

            if not target_user or not subscription:
                raise ValueError(f"Subscription data for user_id '{data.user_id}' not found")

            start = (
                max(subscription.expire_at, datetime_now())
                if data.days > 0
                else subscription.expire_at
            )
            new_expire = start + timedelta(days=data.days)

            if new_expire < datetime_now():
                raise ValueError(f"{actor.log} Invalid expire time for '{target_user.remna_name}'")

            await apply_exact_extension(self.remnawave, subscription, new_expire)
            await self.subscription_dao.update(subscription)

            await self.uow.commit()

        logger.info(
            f"{actor.log} {'Added' if data.days > 0 else 'Subtracted'} '{abs(data.days)}' "
            f"days to subscription for '{target_user.remna_name}'"
        )


@dataclass(frozen=True)
class ChannelMemberEventDto:
    telegram_id: int
    chat_id: int
    chat_username: Optional[str] = None


class DisableTrialSubscription(Interactor[ChannelMemberEventDto, Optional[UserDto]]):
    required_permission = None

    def __init__(
        self,
        uow: UnitOfWork,
        settings_dao: SettingsDao,
        user_dao: UserDao,
        subscription_dao: SubscriptionDao,
        remnawave: Remnawave,
    ) -> None:
        self.uow = uow
        self.settings_dao = settings_dao
        self.user_dao = user_dao
        self.subscription_dao = subscription_dao
        self.remnawave = remnawave

    async def _execute(self, actor: UserDto, data: ChannelMemberEventDto) -> Optional[UserDto]:
        settings = await self.settings_dao.get()

        if not self._guard_targets_channel(settings, data):
            return None

        user = await self.user_dao.get_by_telegram_id(data.telegram_id)
        if not user:
            return None

        if await self.apply(user.id, revoke=settings.extra.revoke_trial_on_channel_leave):
            return user
        return None

    async def on_bot_block(self, user_id: int) -> None:
        if (await self.settings_dao.get()).extra.revoke_trial_on_bot_block:
            await self.apply(user_id, revoke=True)

    async def apply(self, user_id: int, *, revoke: bool) -> bool:
        async with self.uow:
            sub = await self.subscription_dao.get_current(user_id, for_update=True)
            if (
                not sub
                or not sub.is_trial
                or sub.free_trial is not True
                or not (sub.is_active or (revoke and sub.disabled_by_channel_leave))
            ):
                await self.uow.commit()
                return False
            ref = subscription_ref(sub)
            if sub.status != SubscriptionStatus.DISABLED:
                await self.remnawave.disable_user(ref)
            await self.remnawave.drop_connections(ref)
            sub.status = SubscriptionStatus.DISABLED
            sub.disabled_by_channel_leave = not revoke
            if revoke:
                # A revocation is irreversible on rejoin. Keep the profile for a paid upgrade.
                sub.expire_at = datetime_now()
                sub.free_trial = False
            await self.subscription_dao.update(sub)
            await self.uow.commit()
        return True

    @staticmethod
    def _guard_targets_channel(settings: SettingsDto, data: ChannelMemberEventDto) -> bool:
        req = settings.requirements
        return (
            settings.extra.trial_channel_guard
            and req.channel_required
            and DisableTrialSubscription._is_our_channel(req, data)
        )

    @staticmethod
    def _is_our_channel(req: RequirementSettingsDto, data: ChannelMemberEventDto) -> bool:
        channel_link = req.channel_link.get_secret_value()
        if req.channel_has_username:
            username = channel_link.lstrip("@")
            return data.chat_username == username
        if req.channel_id:
            return data.chat_id == req.channel_id
        return False


class EnableTrialSubscription(Interactor[ChannelMemberEventDto, Optional[UserDto]]):
    required_permission = None

    def __init__(
        self,
        uow: UnitOfWork,
        settings_dao: SettingsDao,
        user_dao: UserDao,
        subscription_dao: SubscriptionDao,
        remnawave: Remnawave,
    ) -> None:
        self.uow = uow
        self.settings_dao = settings_dao
        self.user_dao = user_dao
        self.subscription_dao = subscription_dao
        self.remnawave = remnawave

    async def _execute(self, actor: UserDto, data: ChannelMemberEventDto) -> Optional[UserDto]:
        settings = await self.settings_dao.get()

        if not DisableTrialSubscription._guard_targets_channel(settings, data):
            return None

        user = await self.user_dao.get_by_telegram_id(data.telegram_id)
        if not user:
            return None

        async with self.uow:
            subscription = await self.subscription_dao.get_current(user.id, for_update=True)
            if (
                not subscription
                or not subscription.is_trial
                or subscription.free_trial is False
                or not subscription.disabled_by_channel_leave
                or subscription.status != SubscriptionStatus.DISABLED
                or datetime_now() >= subscription.expire_at
            ):
                await self.uow.commit()
                return None
            await self.remnawave.enable_user(subscription_ref(subscription))
            subscription.status = SubscriptionStatus.ACTIVE
            subscription.disabled_by_channel_leave = False
            await self.subscription_dao.update(subscription)
            await self.uow.commit()
        return user
