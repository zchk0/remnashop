from collections.abc import Sequence
from datetime import datetime, timedelta, timezone
from typing import Any, Optional, cast
from uuid import UUID

from adaptix import Retort
from adaptix.conversion import ConversionRetort
from loguru import logger
from redis.asyncio import Redis
from sqlalchemy import Select, delete, false, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from src.application.common.dao import UserDao
from src.application.dto import UserDto
from src.application.dto.earning import EarningSettingsDto
from src.core.enums import Role, SubscriptionStatus
from src.core.utils.panel_identity import PanelUserRef
from src.infrastructure.database.models import Referral, Subscription, User

from .earning import user_has_available_tasks
from .settings import get_shop_zone


class UserDaoImpl(UserDao):
    def __init__(
        self,
        session: AsyncSession,
        retort: Retort,
        conversion_retort: ConversionRetort,
        redis: Redis,
    ) -> None:
        self.session = session
        self.retort = retort
        self.conversion_retort = conversion_retort
        self.redis = redis

        self._convert_to_dto = self.conversion_retort.get_converter(User, UserDto)
        self._convert_to_dto_list = self.conversion_retort.get_converter(list[User], list[UserDto])

    @staticmethod
    def _filter_broadcast_recipients(
        stmt: Select[Any],
        excluded_telegram_ids: Optional[Sequence[int]],
        exclude_registered_older_than_days: Optional[int],
        *,
        verified_email: bool = False,
    ) -> Select[Any]:
        if verified_email:
            stmt = stmt.where(
                User.is_email_verified.is_(True),
                User.email.is_not(None),
                User.email != "",
            )
        elif excluded_telegram_ids is None and exclude_registered_older_than_days is None:
            return stmt
        else:
            stmt = stmt.where(User.telegram_id.is_not(None))

        if excluded_telegram_ids:
            exclusion = User.telegram_id.not_in(excluded_telegram_ids)
            stmt = stmt.where(
                or_(User.telegram_id.is_(None), exclusion) if verified_email else exclusion
            )
        if exclude_registered_older_than_days is not None:
            registration_cutoff = datetime.now(timezone.utc) - timedelta(
                days=exclude_registered_older_than_days
            )
            stmt = stmt.where(User.created_at >= registration_cutoff)
        return stmt

    def _filter_available_task_recipients(
        self,
        stmt: Select[Any],
        earning: EarningSettingsDto,
        excluded_telegram_ids: Sequence[int],
        exclude_registered_older_than_days: int | None,
        *,
        verified_email: bool = False,
    ) -> Select[Any]:
        if not earning.enabled:
            return stmt.where(false())
        if earning.audience == "admins":
            stmt = stmt.where(User.role.in_([role for role in Role if role.includes(Role.ADMIN)]))
        elif earning.audience == "selected":
            stmt = stmt.where(User.telegram_id.in_(earning.allowed_telegram_ids))
        elif earning.audience != "all":
            return stmt.where(false())

        stmt = stmt.where(
            User.is_blocked.is_(False),
            User.is_bot_blocked.is_(False),
            user_has_available_tasks(),
        )
        return self._filter_broadcast_recipients(
            stmt,
            excluded_telegram_ids,
            exclude_registered_older_than_days,
            verified_email=verified_email,
        )

    async def create(self, user: UserDto) -> UserDto:
        user_data = self.retort.dump(user)
        user_data.pop("id", None)
        db_user = User(**user_data)

        self.session.add(db_user)
        await self.session.flush()

        logger.debug(f"New user {user.log} created in database")
        return self._convert_to_dto(db_user)

    async def get_by_id(self, user_id: int) -> Optional[UserDto]:
        stmt = select(User).where(User.id == user_id)
        db_user = await self.session.scalar(stmt)

        if db_user:
            return self._convert_to_dto(db_user)

        logger.debug(f"User id='{user_id}' not found")
        return None

    async def lock_for_update(self, user_id: int) -> None:
        # FOR NO KEY UPDATE serializes changes to the user and their current
        # subscription while allowing foreign-key checks against the user ID.
        await self.session.execute(
            select(User.id).where(User.id == user_id).with_for_update(key_share=True)
        )

    async def get_by_telegram_id(self, telegram_id: int) -> Optional[UserDto]:
        stmt = select(User).where(User.telegram_id == telegram_id)
        db_user = await self.session.scalar(stmt)

        if db_user:
            logger.debug(f"User '{telegram_id}' found in database")
            return self._convert_to_dto(db_user)

        logger.debug(f"User '{telegram_id}' not found")
        return None

    async def get_by_remna_uuid(self, remna_uuid: PanelUserRef) -> Optional[UserDto]:
        stmt = (
            select(User)
            .join(Subscription, User.current_subscription_id == Subscription.id)
            .where(
                (
                    Subscription.panel_user_id == remna_uuid
                    if isinstance(remna_uuid, int)
                    else Subscription.user_remna_id == remna_uuid
                )
            )
        )
        db_user = await self.session.scalar(stmt)

        if db_user:
            logger.debug(f"User with remna_uuid '{remna_uuid}' found in database")
            return self._convert_to_dto(db_user)

        logger.debug(f"User with remna_uuid '{remna_uuid}' not found")
        return None

    async def get_by_email(self, email: str) -> Optional[UserDto]:
        stmt = select(User).where(User.email == email)
        db_user = await self.session.scalar(stmt)

        if db_user:
            logger.debug(f"User with email '{email}' found in database")
            return self._convert_to_dto(db_user)

        logger.debug(f"User with email '{email}' not found")
        return None

    async def get_by_telegram_ids(self, telegram_ids: list[int]) -> list[UserDto]:
        if not telegram_ids:
            return []

        stmt = select(User).where(User.telegram_id.in_(telegram_ids))
        result = await self.session.scalars(stmt)
        db_users = cast(list, result.all())

        logger.debug(f"Retrieved '{len(db_users)}' users by telegram ID list")
        return self._convert_to_dto_list(db_users)

    async def get_by_partial_name(self, query_name: str) -> list[UserDto]:
        search_pattern = f"%{query_name}%"
        stmt = select(User).where(
            or_(
                User.name.ilike(search_pattern),
                User.username.ilike(search_pattern),
            )
        )
        result = await self.session.scalars(stmt)
        db_users = cast(list, result.all())

        logger.debug(f"Found '{len(db_users)}' users matching query '{query_name}'")
        return self._convert_to_dto_list(db_users)

    async def get_by_referral_code(self, referral_code: str) -> Optional[UserDto]:
        stmt = select(User).where(User.referral_code == referral_code)
        db_user = await self.session.scalar(stmt)

        if db_user:
            logger.debug(f"User with referral code '{referral_code}' found")
            return self._convert_to_dto(db_user)

        logger.debug(f"User with referral code '{referral_code}' not found")
        return None

    async def get_all(
        self, limit: Optional[int] = None, offset: int = 0, *, after_id: int | None = None
    ) -> list[UserDto]:
        stmt = select(User).order_by(User.id).offset(offset)
        if limit:
            stmt = stmt.limit(limit)
        if after_id is not None:
            stmt = stmt.where(User.id > after_id)
        result = await self.session.scalars(stmt)
        db_users = cast(list, result.all())

        logger.debug(
            f"Retrieved '{len(db_users)}' users from database "
            f"with limit '{limit}' and offset '{offset}'"
        )
        return self._convert_to_dto_list(db_users)

    async def update(self, user: UserDto) -> Optional[UserDto]:
        if not user.changed_data:
            logger.debug(f"No changes detected for user '{user.id}', skipping update")
            return await self.get_by_id(user.id)

        stmt = update(User).where(User.id == user.id).values(**user.changed_data).returning(User)
        db_user = await self.session.scalar(stmt)

        if db_user:
            logger.debug(f"User '{user.id}' updated successfully with data '{user.changed_data}'")
            return self._convert_to_dto(db_user)

        logger.warning(f"Failed to update user '{user.id}'")
        return None

    async def delete(self, user_id: int) -> bool:
        stmt = delete(User).where(User.id == user_id).returning(User.id)
        result = await self.session.execute(stmt)
        deleted_id = result.scalar_one_or_none()

        if deleted_id:
            logger.debug(f"User id='{user_id}' deleted from database")
            return True

        logger.debug(f"User id='{user_id}' not found for deletion")
        return False

    async def exists(self, user_id: int) -> bool:
        stmt = select(select(User).where(User.id == user_id).exists())
        is_exists = await self.session.scalar(stmt) or False

        logger.debug(f"User id='{user_id}' existence status is '{is_exists}'")
        return is_exists

    async def count(self) -> int:
        stmt = select(func.count()).select_from(User)
        total = await self.session.scalar(stmt) or 0

        logger.debug(f"Total users count requested: '{total}'")
        return total

    async def get_max_id(self) -> int | None:
        return cast(int | None, await self.session.scalar(select(func.max(User.id))))

    async def filter_by_role(self, role: list[Role]) -> list[UserDto]:
        stmt = select(User)

        if isinstance(role, list):
            stmt = stmt.where(User.role.in_(role))
        else:
            stmt = stmt.where(User.role == role)

        result = await self.session.scalars(stmt)
        db_users = cast(list, result.all())

        logger.debug(f"Filtered '{len(db_users)}' users with role '{role}'")
        return self._convert_to_dto_list(db_users)

    async def set_trial_available(self, user_id: int, is_trial_available: bool) -> None:
        stmt = update(User).where(User.id == user_id).values(is_trial_available=is_trial_available)
        await self.session.execute(stmt)
        logger.debug(
            f"Trial available status for user_id '{user_id}' set to '{is_trial_available}'"
        )

    async def set_bot_blocked_status(self, user_id: int, is_bot_blocked: bool) -> None:
        stmt = update(User).where(User.id == user_id).values(is_bot_blocked=is_bot_blocked)
        await self.session.execute(stmt)
        logger.debug(f"Bot blocked status for user_id='{user_id}' set to '{is_bot_blocked}'")

    async def set_current_subscription_by_id(self, user_id: int, subscription_id: int) -> None:
        stmt = (
            update(User).where(User.id == user_id).values(current_subscription_id=subscription_id)
        )
        await self.session.execute(stmt)
        logger.debug(f"Current subscription for user_id='{user_id}' set to '{subscription_id}'")

    async def clear_current_subscription(self, user_id: int) -> None:
        stmt = update(User).where(User.id == user_id).values(current_subscription_id=None)
        await self.session.execute(stmt)
        logger.debug(f"Current subscription cleared for user_id '{user_id}'")

    async def get_blocked_users(self) -> list[UserDto]:
        stmt = select(User).where(User.is_blocked.is_(True)).order_by(User.id.desc())

        result = await self.session.execute(stmt)
        db_users = result.scalars().all()

        logger.debug(f"Retrieved '{len(db_users)}' blocked users")
        return self._convert_to_dto_list(list(db_users))

    async def get_by_ids(self, user_ids: list[int]) -> list[UserDto]:
        if not user_ids:
            return []

        stmt = select(User).where(User.id.in_(user_ids))
        result = await self.session.scalars(stmt)
        db_users = cast(list, result.all())

        logger.debug(f"Retrieved '{len(db_users)}' users by ID list")
        return self._convert_to_dto_list(db_users)

    async def get_recent_registered_users(self, limit: int = 5) -> list[UserDto]:
        stmt = select(User).order_by(User.created_at.desc(), User.id.desc()).limit(limit)

        result = await self.session.execute(stmt)
        db_users = result.scalars().all()

        logger.debug(f"Retrieved '{len(db_users)}' recently registered users")
        return self._convert_to_dto_list(list(db_users))

    async def unblock_all(self) -> None:
        stmt = (
            update(User)
            .where(User.is_blocked.is_(True))
            .values(is_blocked=False, source_block_id=None)
        )
        await self.session.execute(stmt)
        logger.debug("All users unblocked")

    async def count_blocked(self) -> int:
        stmt = select(func.count()).select_from(User).where(User.is_blocked.is_(True))
        result = await self.session.execute(stmt)
        count = result.scalar() or 0
        logger.debug(f"Retrieved '{count}' blocked users")
        return count

    async def block_from_source(self, ids: list[int], block_id: UUID) -> list[int]:
        stmt = (
            update(User)
            .where(User.telegram_id.in_(ids), User.is_blocked.is_(False), User.role == Role.USER)
            .values(is_blocked=True, source_block_id=block_id)
            .returning(User.id)
        )
        return list((await self.session.scalars(stmt)).all())

    async def lock_source_block(self, user_id: int, block_id: UUID) -> bool:
        stmt = (
            select(User.id)
            .where(
                User.id == user_id,
                User.is_blocked.is_(True),
                User.role == Role.USER,
                User.source_block_id == block_id,
            )
            .with_for_update(key_share=True)
        )
        return await self.session.scalar(stmt) is not None

    async def block_by_telegram_ids(self, telegram_ids: list[int]) -> int:
        if not telegram_ids:
            return 0
        stmt = (
            update(User)
            .where(User.telegram_id.in_(telegram_ids))
            .where(User.is_blocked.is_(False))
            .values(is_blocked=True, source_block_id=None)
            .returning(User.telegram_id)
        )
        result = await self.session.execute(stmt)
        blocked = len(result.scalars().all())
        logger.debug(f"Bulk-blocked '{blocked}' users from external blacklist")
        return blocked

    async def has_any_subscription(self, user_id: int, *, include_trial: bool = True) -> bool:
        stmt = select(func.count()).select_from(Subscription).where(Subscription.user_id == user_id)

        if not include_trial:
            stmt = stmt.where(Subscription.is_trial.is_(False))

        result = await self.session.execute(stmt)
        count = result.scalar() or 0
        return count > 0

    async def is_invited_user(self, user_id: int) -> bool:
        stmt = (
            select(func.count())
            .select_from(Referral)
            .where(Referral.referred_id == user_id, Referral.detached_at.is_(None))
        )

        result = await self.session.execute(stmt)
        count = result.scalar() or 0

        is_invited = count > 0
        logger.debug(f"Checked invite status for user_id='{user_id}', result '{is_invited}'")
        return is_invited

    async def toggle_blocked_status(self, user_id: int) -> None:
        stmt = (
            update(User)
            .where(User.id == user_id)
            .values(is_blocked=~User.is_blocked, source_block_id=None)
            .returning(User.is_blocked)
        )

        result = await self.session.execute(stmt)
        new_status = result.scalar()

        logger.debug(
            f"Toggled blocked status for user_id='{user_id}', new status is '{new_status}'"
        )

    async def count_active_non_blocked(
        self,
        excluded_telegram_ids: Optional[Sequence[int]] = None,
        exclude_registered_older_than_days: Optional[int] = None,
    ) -> int:
        stmt = (
            select(func.count())
            .select_from(User)
            .where(User.is_blocked.is_(False), User.is_bot_blocked.is_(False))
        )
        stmt = self._filter_broadcast_recipients(
            stmt, excluded_telegram_ids, exclude_registered_older_than_days
        )
        count = await self.session.scalar(stmt) or 0
        logger.debug(f"Total active non-blocked users count is '{count}'")
        return count

    async def count_with_active_subscription(
        self,
        excluded_telegram_ids: Optional[Sequence[int]] = None,
        exclude_registered_older_than_days: Optional[int] = None,
    ) -> int:
        stmt = (
            select(func.count(User.id))
            .join(Subscription, User.current_subscription_id == Subscription.id)
            .where(
                User.is_blocked.is_(False),
                User.is_bot_blocked.is_(False),
                Subscription.status == SubscriptionStatus.ACTIVE,
            )
        )
        stmt = self._filter_broadcast_recipients(
            stmt, excluded_telegram_ids, exclude_registered_older_than_days
        )
        count = await self.session.scalar(stmt) or 0
        logger.debug(f"Total users with active subscription count is '{count}'")
        return count

    async def count_with_expired_subscription(
        self,
        excluded_telegram_ids: Optional[Sequence[int]] = None,
        exclude_registered_older_than_days: Optional[int] = None,
    ) -> int:
        stmt = (
            select(func.count(User.id))
            .join(Subscription, User.current_subscription_id == Subscription.id)
            .where(
                User.is_blocked.is_(False),
                User.is_bot_blocked.is_(False),
                Subscription.status == SubscriptionStatus.EXPIRED,
            )
        )
        stmt = self._filter_broadcast_recipients(
            stmt, excluded_telegram_ids, exclude_registered_older_than_days
        )
        count = await self.session.scalar(stmt) or 0
        logger.debug(f"Total users with expired subscription count is '{count}'")
        return count

    async def count_with_trial_subscription(
        self,
        excluded_telegram_ids: Optional[Sequence[int]] = None,
        exclude_registered_older_than_days: Optional[int] = None,
    ) -> int:
        stmt = (
            select(func.count(User.id))
            .join(Subscription, User.current_subscription_id == Subscription.id)
            .where(
                User.is_blocked.is_(False),
                User.is_bot_blocked.is_(False),
                Subscription.is_trial.is_(True),
            )
        )
        stmt = self._filter_broadcast_recipients(
            stmt, excluded_telegram_ids, exclude_registered_older_than_days
        )
        count = await self.session.scalar(stmt) or 0
        logger.debug(f"Total users with trial subscription count is '{count}'")
        return count

    async def count_without_subscription(
        self,
        excluded_telegram_ids: Optional[Sequence[int]] = None,
        exclude_registered_older_than_days: Optional[int] = None,
    ) -> int:
        stmt = select(func.count(User.id)).where(
            User.is_blocked.is_(False),
            User.is_bot_blocked.is_(False),
            User.current_subscription_id.is_(None),
        )
        stmt = self._filter_broadcast_recipients(
            stmt, excluded_telegram_ids, exclude_registered_older_than_days
        )
        count = await self.session.scalar(stmt) or 0
        logger.debug(f"Total users without subscription count is '{count}'")
        return count

    async def count_with_available_tasks(
        self,
        earning: EarningSettingsDto,
        excluded_telegram_ids: Sequence[int],
        exclude_registered_older_than_days: int | None,
    ) -> int:
        stmt = self._filter_available_task_recipients(
            select(func.count(User.id)),
            earning,
            excluded_telegram_ids,
            exclude_registered_older_than_days,
        )
        return await self.session.scalar(stmt) or 0

    async def get_with_available_tasks(
        self,
        earning: EarningSettingsDto,
        excluded_telegram_ids: Sequence[int],
        exclude_registered_older_than_days: int | None,
        *,
        verified_email: bool = False,
    ) -> list[UserDto]:
        stmt = self._filter_available_task_recipients(
            select(User),
            earning,
            excluded_telegram_ids,
            exclude_registered_older_than_days,
            verified_email=verified_email,
        )
        result = await self.session.scalars(stmt)
        return self._convert_to_dto_list(list(result.all()))

    async def get_active_non_blocked(
        self,
        excluded_telegram_ids: Optional[Sequence[int]] = None,
        exclude_registered_older_than_days: Optional[int] = None,
        *,
        verified_email: bool = False,
    ) -> list[UserDto]:
        stmt = select(User).where(User.is_blocked.is_(False), User.is_bot_blocked.is_(False))
        stmt = self._filter_broadcast_recipients(
            stmt,
            excluded_telegram_ids,
            exclude_registered_older_than_days,
            verified_email=verified_email,
        )
        result = await self.session.scalars(stmt)
        db_users = cast(list, result.all())
        logger.debug(f"Retrieved '{len(db_users)}' active non-blocked users")
        return self._convert_to_dto_list(db_users)

    async def get_with_active_subscription(
        self,
        excluded_telegram_ids: Optional[Sequence[int]] = None,
        exclude_registered_older_than_days: Optional[int] = None,
        *,
        verified_email: bool = False,
    ) -> list[UserDto]:
        stmt = (
            select(User)
            .join(Subscription, User.current_subscription_id == Subscription.id)
            .where(
                User.is_blocked.is_(False),
                User.is_bot_blocked.is_(False),
                Subscription.status == SubscriptionStatus.ACTIVE,
            )
        )
        stmt = self._filter_broadcast_recipients(
            stmt,
            excluded_telegram_ids,
            exclude_registered_older_than_days,
            verified_email=verified_email,
        )
        result = await self.session.execute(stmt)
        return self._convert_to_dto_list(list(result.scalars()))

    async def get_without_subscription(
        self,
        excluded_telegram_ids: Optional[Sequence[int]] = None,
        exclude_registered_older_than_days: Optional[int] = None,
        *,
        verified_email: bool = False,
    ) -> list[UserDto]:
        stmt = select(User).where(
            User.is_blocked.is_(False),
            User.is_bot_blocked.is_(False),
            User.current_subscription_id.is_(None),
        )
        stmt = self._filter_broadcast_recipients(
            stmt,
            excluded_telegram_ids,
            exclude_registered_older_than_days,
            verified_email=verified_email,
        )
        result = await self.session.execute(stmt)
        return self._convert_to_dto_list(list(result.scalars()))

    async def get_with_expired_subscription(
        self,
        excluded_telegram_ids: Optional[Sequence[int]] = None,
        exclude_registered_older_than_days: Optional[int] = None,
        *,
        verified_email: bool = False,
    ) -> list[UserDto]:
        stmt = (
            select(User)
            .join(Subscription, User.current_subscription_id == Subscription.id)
            .where(
                User.is_blocked.is_(False),
                User.is_bot_blocked.is_(False),
                Subscription.status == SubscriptionStatus.EXPIRED,
            )
        )
        stmt = self._filter_broadcast_recipients(
            stmt,
            excluded_telegram_ids,
            exclude_registered_older_than_days,
            verified_email=verified_email,
        )
        result = await self.session.execute(stmt)
        return self._convert_to_dto_list(list(result.scalars()))

    async def get_with_trial_subscription(
        self,
        excluded_telegram_ids: Optional[Sequence[int]] = None,
        exclude_registered_older_than_days: Optional[int] = None,
        *,
        verified_email: bool = False,
    ) -> list[UserDto]:
        stmt = (
            select(User)
            .join(Subscription, User.current_subscription_id == Subscription.id)
            .where(
                User.is_blocked.is_(False),
                User.is_bot_blocked.is_(False),
                Subscription.is_trial.is_(True),
            )
        )
        stmt = self._filter_broadcast_recipients(
            stmt,
            excluded_telegram_ids,
            exclude_registered_older_than_days,
            verified_email=verified_email,
        )
        result = await self.session.execute(stmt)
        return self._convert_to_dto_list(list(result.scalars()))

    async def get_active_by_plan(
        self,
        plan_id: int,
        excluded_telegram_ids: Optional[Sequence[int]] = None,
        exclude_registered_older_than_days: Optional[int] = None,
        *,
        verified_email: bool = False,
    ) -> list[UserDto]:
        stmt = (
            select(User)
            .join(Subscription, User.current_subscription_id == Subscription.id)
            .where(
                User.is_blocked.is_(False),
                User.is_bot_blocked.is_(False),
                Subscription.status == SubscriptionStatus.ACTIVE,
                Subscription.plan_snapshot["id"].as_integer() == plan_id,
            )
        )
        stmt = self._filter_broadcast_recipients(
            stmt,
            excluded_telegram_ids,
            exclude_registered_older_than_days,
            verified_email=verified_email,
        )
        result = await self.session.execute(stmt)
        db_users = list(result.scalars().all())

        logger.debug(f"Retrieved '{len(db_users)}' active users for plan_id '{plan_id}'")
        return self._convert_to_dto_list(db_users)

    async def count_new(self, days: int) -> int:
        now = datetime.now(timezone.utc)
        if days == 0:
            since = now.astimezone(await get_shop_zone(self.session)).replace(
                hour=0, minute=0, second=0, microsecond=0
            )
        else:
            since = now - timedelta(days=days)

        stmt = select(func.count()).select_from(User).where(User.created_at >= since)
        count = await self.session.scalar(stmt) or 0
        logger.debug(f"New users count for last {days} day(s): '{count}'")
        return count

    async def count_bot_blocked(self) -> int:
        stmt = select(func.count()).select_from(User).where(User.is_bot_blocked.is_(True))
        count = await self.session.scalar(stmt) or 0
        logger.debug(f"Total bot-blocked users count is '{count}'")
        return count
