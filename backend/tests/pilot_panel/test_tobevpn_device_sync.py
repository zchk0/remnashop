import pytest

from app.core.error_codes import ErrorCode
from app.core.exceptions import NotFoundError, ValidationError
from app.modules.subscriptions.dto import LinkPanelUserDto, LookupPanelUserDto
from app.modules.subscriptions.panel_sync import scan_panel
from app.modules.users.dto import CreateUserDto
from tests.fakes.events import RecordingEventPublisher
from tests.modules.subscriptions.test_user_panel_sync import (
    OWNER,
    _candidates,
    _link,
    _lookup,
    _panel_user,
)

DEVICE_USERNAME = "app_" + "7" * 32


async def test_device_trial_is_omitted_from_panel_sync_orphans(remnawave_sdk, remnawave_store):
    remnawave_store[101] = _panel_user(101, username=DEVICE_USERNAME)
    remnawave_store[102] = _panel_user(102, username="app_102")

    listing = await scan_panel(remnawave_sdk, set(), lambda user: None)

    assert [user.id for user in listing.orphans] == [102]


async def test_device_trial_cannot_become_a_shop_candidate_or_subscription(
    session,
    subscription_repository,
    user_repository,
    plan_repository,
    remnawave_sdk,
    remnawave_store,
    uow,
):
    customer = await user_repository.create(CreateUserDto(name="c", telegram_id=93_000))
    remnawave_store[103] = _panel_user(103, username=DEVICE_USERNAME, telegramId=93_000)
    remnawave_store[104] = _panel_user(104, telegramId=93_000)

    result = await _candidates(
        subscription_repository, user_repository, plan_repository, remnawave_sdk, uow
    )(OWNER, customer.id)
    assert [row.remnawave_user_id for row in result.candidates] == [104]

    with pytest.raises(NotFoundError) as lookup_error:
        await _lookup(
            subscription_repository, user_repository, plan_repository, remnawave_sdk, uow
        )(OWNER, LookupPanelUserDto(user_id=customer.id, query="103"))
    assert lookup_error.value.code is ErrorCode.PANEL_USER_NOT_FOUND

    publisher = RecordingEventPublisher()
    with pytest.raises(ValidationError) as link_error:
        await _link(session, remnawave_sdk, publisher)(
            OWNER,
            LinkPanelUserDto(
                user_id=customer.id, remnawave_user_id=103, respect_subscription_limit=False
            ),
        )
    assert link_error.value.code is ErrorCode.PANEL_USER_DEVICE_TRIAL
    assert await subscription_repository.find_by_remnawave_user_id(103) is None
    assert publisher.events == []
