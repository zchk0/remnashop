from app.core.db.uow import UnitOfWork
from app.modules.referrals import (
    AttachReferralOnRegistrationDto,
    AttachReferralOnRegistrationUseCase,
    ReferralRepository,
    closes_cycle,
)
from app.modules.tobevpn.dto import DeviceReferrerDto, ReferrerRefusal
from app.modules.tobevpn.exceptions import ReferrerRefusedError
from app.modules.users import UserDto, UserRepository


class AssignDeviceReferrerUseCase:
    """The shop's own invitation, rewards included, for a customer who came through an app."""

    def __init__(
        self,
        users: UserRepository,
        referrals: ReferralRepository,
        attach_referral_on_registration_use_case: AttachReferralOnRegistrationUseCase,
        uow: UnitOfWork,
    ) -> None:
        self._users = users
        self._referrals = referrals
        self._attach_referral_on_registration_use_case = attach_referral_on_registration_use_case
        self._uow = uow

    async def execute(self, data: DeviceReferrerDto) -> None:
        async with self._uow:
            user, referrer = await self._parties(data)
        if referrer.referral_code is None:
            raise ReferrerRefusedError(ReferrerRefusal.NOT_ASSIGNED)
        await self._attach_referral_on_registration_use_case.system(
            AttachReferralOnRegistrationDto(user_id=user.id, referral_code=referrer.referral_code)
        )
        # it skips silently: a blocked referrer, or a link made a moment earlier
        async with self._uow:
            edge = await self._referrals.find_by_referred_id(user.id)
        if edge is None or edge.referrer_id != referrer.id:
            raise ReferrerRefusedError(ReferrerRefusal.NOT_ASSIGNED)

    async def _parties(self, data: DeviceReferrerDto) -> tuple[UserDto, UserDto]:
        user = await self._users.find_by_telegram_id(data.telegram_id)
        if user is None or user.deleted_at is not None:
            raise ReferrerRefusedError(ReferrerRefusal.USER_NOT_FOUND)
        referrer = await self._users.find_by_telegram_id(data.referrer_telegram_id)
        if referrer is None or referrer.deleted_at is not None:
            raise ReferrerRefusedError(ReferrerRefusal.REFERRER_NOT_FOUND)
        if referrer.id == user.id:
            raise ReferrerRefusedError(ReferrerRefusal.SELF)
        if await self._referrals.has_referrer(user.id):
            raise ReferrerRefusedError(ReferrerRefusal.ALREADY_ASSIGNED)
        if not (await self._referrals.get_settings()).enabled:
            raise ReferrerRefusedError(ReferrerRefusal.PROGRAM_DISABLED)
        if await closes_cycle(self._referrals, referrer.id, user.id):
            raise ReferrerRefusedError(ReferrerRefusal.CYCLE)
        return user, referrer
