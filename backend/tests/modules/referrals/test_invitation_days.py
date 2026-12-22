import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db.uow import UnitOfWork
from app.core.enums import ReferralRewardType
from app.core.ports import EventPublisher
from app.modules.referrals.dto import AttachReferralOnRegistrationDto, UpdateReferralSettingsDto
from app.modules.referrals.repository import ReferralRepository
from app.modules.referrals.usecases import AttachReferralOnRegistrationUseCase
from app.modules.users.dto import CreateUserDto, UserDto
from app.modules.users.repository import UserRepository


@pytest.fixture
async def imported_policy(session: AsyncSession, referral_repository: ReferralRepository) -> None:
    # what migration/import-data.sql leaves in a shop moved from the fork
    for statement in (
        "CREATE SCHEMA IF NOT EXISTS fork_import",
        "CREATE TABLE fork_import.invited_users (user_id bigint PRIMARY KEY)",
        """CREATE VIEW fork_import.invitation_policy AS
           SELECT 3 AS days, 'referrer_id'::text AS beneficiary, enabled AS auto_issue
             FROM public.referral_settings WHERE id = 1""",
    ):
        await session.execute(text(statement))
    await referral_repository.update_settings(UpdateReferralSettingsDto(enabled=True))


@pytest.fixture
def register(
    referral_repository: ReferralRepository,
    user_repository: UserRepository,
    uow: UnitOfWork,
    event_publisher: EventPublisher,
):
    attach = AttachReferralOnRegistrationUseCase(
        referral_repository, user_repository, uow, event_publisher
    )

    async def _register(newcomer: UserDto, referrer: UserDto) -> None:
        await attach.system(
            AttachReferralOnRegistrationDto(
                user_id=newcomer.id, referral_code=referrer.referral_code or ""
            )
        )

    return _register


@pytest.fixture
async def people(user_repository: UserRepository, uow: UnitOfWork) -> list[UserDto]:
    async with uow:
        return [
            await user_repository.create(CreateUserDto(name=f"u{number}", telegram_id=number))
            for number in (4301, 4302, 4303)
        ]


async def _bonus(user_repository: UserRepository, user: UserDto) -> int:
    found = await user_repository.find_by_id(user.id)
    assert found is not None
    return found.bonus_days


@pytest.mark.usefixtures("imported_policy")
async def test_an_invitation_credits_the_referrer_once(
    register, people, user_repository, referral_repository
) -> None:
    referrer, newcomer, another = people

    await register(newcomer, referrer)
    await register(newcomer, referrer)

    assert await _bonus(user_repository, referrer) == 3
    assert await _bonus(user_repository, newcomer) == 0
    (reward,) = await referral_repository.list_rewards_by_referrer(referrer.id)
    assert (reward.type, reward.amount) == (ReferralRewardType.EXTRA_DAYS, 3)

    await register(another, referrer)
    assert await _bonus(user_repository, referrer) == 6


@pytest.mark.usefixtures("imported_policy")
async def test_a_relinked_customer_earns_nobody_a_second_bonus(
    register, people, user_repository, referral_repository
) -> None:
    referrer, newcomer, another = people
    await register(newcomer, referrer)
    edge = await referral_repository.find_by_referred_id(newcomer.id)
    assert edge is not None
    await referral_repository.delete_referral(edge.id)

    await register(newcomer, another)

    assert await referral_repository.has_referrer(newcomer.id)
    assert await _bonus(user_repository, another) == 0
    assert await _bonus(user_repository, referrer) == 3


@pytest.mark.usefixtures("imported_policy")
async def test_a_disabled_program_uses_the_invitation_up(
    register, people, user_repository, referral_repository
) -> None:
    referrer, newcomer, _ = people
    await referral_repository.update_settings(UpdateReferralSettingsDto(enabled=False))
    await register(newcomer, referrer)
    edge = await referral_repository.find_by_referred_id(newcomer.id)
    assert edge is not None
    await referral_repository.delete_referral(edge.id)
    await referral_repository.update_settings(UpdateReferralSettingsDto(enabled=True))

    await register(newcomer, referrer)

    assert await _bonus(user_repository, referrer) == 0
