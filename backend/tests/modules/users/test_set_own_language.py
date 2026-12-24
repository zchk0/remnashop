from sqlalchemy import text

from app.core.enums import Locale
from app.modules.users.dto import CreateUserDto
from app.modules.users.usecases import SetOwnLanguageUseCase


async def test_a_picked_language_is_kept_as_the_customers_choice(
    user_repository, uow, session
) -> None:
    async with uow:
        user = await user_repository.create(
            CreateUserDto(name="c", telegram_id=771001, language=Locale.EN)
        )
    assert not await user_repository.has_manual_language(user.id)

    use_case = SetOwnLanguageUseCase(user_repository, uow)
    for locale in (Locale.RU, Locale.EN):
        assert (await use_case(user, locale)).language is locale
        assert (await user_repository.find_by_id(user.id)).language is locale
        assert await user_repository.has_manual_language(user.id)


async def test_the_rest_of_the_profile_stays(user_repository, uow, session) -> None:
    async with uow:
        user = await user_repository.create(CreateUserDto(name="c", telegram_id=771002))
        await session.execute(
            text("INSERT INTO tobevpn.profile (user_id, billing_email) VALUES (:id, 'a@b.c')"),
            {"id": user.id},
        )

    await SetOwnLanguageUseCase(user_repository, uow)(user, Locale.RU)

    row = await session.execute(
        text("SELECT billing_email, is_language_manual FROM tobevpn.profile WHERE user_id=:id"),
        {"id": user.id},
    )
    assert tuple(row.one()) == ("a@b.c", True)
