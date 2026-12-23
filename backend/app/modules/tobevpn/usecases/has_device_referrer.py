from app.core.db.uow import UnitOfWork
from app.modules.referrals import ReferralRepository
from app.modules.tobevpn.dto import DeviceReferrerDto
from app.modules.users import UserRepository


class HasDeviceReferrerUseCase:
    """Whether this very referrer is assigned already: the apps repeat the request."""

    def __init__(
        self, users: UserRepository, referrals: ReferralRepository, uow: UnitOfWork
    ) -> None:
        self._users = users
        self._referrals = referrals
        self._uow = uow

    async def execute(self, data: DeviceReferrerDto) -> bool:
        async with self._uow:
            user = await self._users.find_by_telegram_id(data.telegram_id)
            referrer = await self._users.find_by_telegram_id(data.referrer_telegram_id)
            if user is None or referrer is None:
                return False
            edge = await self._referrals.find_by_referred_id(user.id)
        return edge is not None and edge.referrer_id == referrer.id
