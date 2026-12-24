from typing import Optional
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiogram_dialog import ShowMode, StartMode

from app.core.enums import PurchaseType
from app.telegram.dialogs.context import SELECTED_SUBSCRIPTION_KEY
from app.telegram.routers.menu import section_links
from app.telegram.states import MainMenu, Purchase, Referrals, Tasks

_USER = MagicMock(id=9)


def _settings(max_active: Optional[int]) -> tuple[MagicMock, MagicMock]:
    shop = MagicMock()
    shop.system = AsyncMock(return_value=MagicMock(max_active_subscriptions=max_active))
    referral = MagicMock()
    referral.system = AsyncMock(return_value=MagicMock(enabled=False))
    return shop, referral


async def _open_buy(
    monkeypatch: pytest.MonkeyPatch, *, max_active: Optional[int], owned: int
) -> tuple[AsyncMock, AsyncMock, AsyncMock]:
    notice, opened = AsyncMock(), AsyncMock()
    monkeypatch.setattr(section_links, "answer_notice", notice)
    monkeypatch.setattr(section_links, "open_subscriptions", opened)
    runner = MagicMock()
    runner.get.side_effect = lambda key: key
    monkeypatch.setattr(section_links, "get_translator", lambda hub, user: runner)
    shop, referral = _settings(max_active)
    manager = AsyncMock()
    await section_links.on_buy_link(
        MagicMock(),
        _USER,
        manager,
        list_own_subscriptions=AsyncMock(
            return_value=[MagicMock(is_trial=False) for _ in range(owned)]
        ),
        get_shop_settings=shop,
        get_referral_settings=referral,
        i18n=MagicMock(),
    )
    return manager, notice, opened


async def test_buy_opens_the_purchase_over_the_menu(monkeypatch: pytest.MonkeyPatch) -> None:
    manager, notice, _ = await _open_buy(monkeypatch, max_active=3, owned=1)

    # the menu below is started without drawing, so only the purchase shows
    assert [call.args for call in manager.start.await_args_list] == [
        (MainMenu.MAIN,),
        (Purchase.PLAN,),
    ]
    menu, purchase = manager.start.await_args_list
    assert menu.kwargs == {"mode": StartMode.RESET_STACK, "show_mode": ShowMode.NO_UPDATE}
    assert purchase.kwargs == {
        "data": {"purchase_type": PurchaseType.NEW.value},
        "show_mode": ShowMode.DELETE_AND_SEND,
    }
    notice.assert_not_awaited()


async def test_buy_at_the_cap_opens_the_subscriptions_instead(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager, notice, opened = await _open_buy(monkeypatch, max_active=1, owned=1)

    manager.start.assert_not_awaited()
    opened.assert_awaited_once()
    assert notice.await_args is not None
    assert notice.await_args.args[1] == "ntf-purchase.limit-reached"


async def test_sub_opens_what_my_subscriptions_opens(monkeypatch: pytest.MonkeyPatch) -> None:
    opened = AsyncMock()
    monkeypatch.setattr(section_links, "open_subscriptions", opened)
    owned = [MagicMock()]
    manager = AsyncMock()

    await section_links.on_subscription_link(
        MagicMock(), _USER, manager, list_own_subscriptions=AsyncMock(return_value=owned)
    )

    opened.assert_awaited_once_with(manager, owned)
    assert manager.show_mode is ShowMode.DELETE_AND_SEND


@pytest.mark.parametrize(
    ("max_active", "device_limit", "opens_devices"),
    [(1, 3, True), (1, 0, False), (3, 3, False)],
    ids=["menu-has-devices", "unlimited-devices", "several-subscriptions"],
)
async def test_devices_open_only_where_the_menu_shows_them(
    max_active: int, device_limit: int, opens_devices: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    opened_subscriptions, opened_devices = AsyncMock(), AsyncMock()
    monkeypatch.setattr(section_links, "open_subscriptions", opened_subscriptions)
    monkeypatch.setattr(section_links, "open_devices", opened_devices)
    active = [MagicMock(effective_device_limit=device_limit)]
    shop, _ = _settings(max_active)

    await section_links.on_devices_link(
        MagicMock(),
        _USER,
        AsyncMock(),
        list_own_active_subscriptions=AsyncMock(return_value=active),
        list_own_subscriptions=AsyncMock(return_value=active),
        get_shop_settings=shop,
    )

    assert opened_devices.await_count == int(opens_devices)
    assert opened_subscriptions.await_count == int(not opens_devices)


@pytest.mark.parametrize(
    ("payload", "handler"),
    [
        ("buy", "on_buy_link"),
        ("sub", "on_subscription_link"),
        ("devices", "on_devices_link"),
        ("renew", "on_renew_link"),
        ("referrals", "on_referrals_link"),
        ("promocode", "on_promocode_input_link"),
        ("terms", "on_legal_link"),
        ("tasks", "on_tasks_link"),
    ],
)
def test_each_section_answers_its_own_payload_only(payload: str, handler: str) -> None:
    observer = section_links.router.message
    filters = {h.callback.__name__: h.filters for h in observer.handlers}
    assert handler in filters
    # the magic filter compares the whole payload: "buy" is not "buyer"
    magic = filters[handler][0].callback.magic
    assert magic.resolve(MagicMock(args=payload))
    assert not magic.resolve(MagicMock(args=payload + "x"))


async def _open_renew(
    monkeypatch: pytest.MonkeyPatch, owned: list[MagicMock]
) -> tuple[AsyncMock, AsyncMock, AsyncMock]:
    opened, bought = AsyncMock(), AsyncMock()
    monkeypatch.setattr(section_links, "open_subscriptions", opened)
    monkeypatch.setattr(section_links, "on_buy_link", bought)
    shop, referral = _settings(3)
    manager = AsyncMock()
    await section_links.on_renew_link(
        MagicMock(),
        _USER,
        manager,
        list_own_subscriptions=AsyncMock(return_value=owned),
        get_shop_settings=shop,
        get_referral_settings=referral,
        i18n=MagicMock(),
    )
    return manager, opened, bought


async def test_renew_opens_the_renewal_of_the_only_paid_subscription(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owned = [MagicMock(id=4, is_trial=False, is_unlimited=False), MagicMock(id=5, is_trial=True)]
    manager, opened, bought = await _open_renew(monkeypatch, owned)

    purchase = manager.start.await_args_list[-1]
    assert purchase.args == (Purchase.PLAN,)
    assert purchase.kwargs["data"] == {
        "purchase_type": PurchaseType.RENEW.value,
        SELECTED_SUBSCRIPTION_KEY: 4,
    }
    opened.assert_not_awaited()
    bought.assert_not_awaited()


async def test_renew_with_several_paid_subscriptions_opens_the_list(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owned = [
        MagicMock(id=4, is_trial=False, is_unlimited=False),
        MagicMock(id=5, is_trial=False, is_unlimited=False),
    ]
    manager, opened, bought = await _open_renew(monkeypatch, owned)

    opened.assert_awaited_once_with(manager, owned)
    manager.start.assert_not_awaited()
    bought.assert_not_awaited()


async def test_renew_skips_an_unlimited_subscription(monkeypatch: pytest.MonkeyPatch) -> None:
    owned = [
        MagicMock(id=4, is_trial=False, is_unlimited=True),
        MagicMock(id=5, is_trial=False, is_unlimited=False),
    ]
    manager, _, _ = await _open_renew(monkeypatch, owned)

    assert manager.start.await_args_list[-1].kwargs["data"][SELECTED_SUBSCRIPTION_KEY] == 5


async def test_renew_without_a_paid_subscription_opens_the_purchase(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, opened, bought = await _open_renew(monkeypatch, [MagicMock(is_trial=True)])

    bought.assert_awaited_once()
    opened.assert_not_awaited()


@pytest.mark.parametrize(("enabled", "state"), [(True, Referrals.MAIN), (False, MainMenu.MAIN)])
async def test_referrals_open_only_while_the_program_is_on(enabled: bool, state: object) -> None:
    shop, referral = _settings(3)
    referral.system = AsyncMock(return_value=MagicMock(enabled=enabled))
    manager = AsyncMock()

    await section_links.on_referrals_link(
        MagicMock(),
        _USER,
        manager,
        list_own_subscriptions=AsyncMock(return_value=[]),
        get_shop_settings=shop,
        get_referral_settings=referral,
    )

    assert manager.start.await_args_list[-1].args == (state,)


@pytest.mark.parametrize(("sent", "opens_menu"), [(True, False), (False, True)])
async def test_terms_fall_back_to_the_menu_without_documents(
    sent: bool, opens_menu: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(section_links, "send_legal_list", AsyncMock(return_value=sent))
    manager = AsyncMock()

    await section_links.on_legal_link(
        MagicMock(),
        _USER,
        manager,
        list_visible_legal_documents=MagicMock(),
        i18n=MagicMock(),
        redis=MagicMock(),
    )

    assert manager.start.await_count == int(opens_menu)


@pytest.mark.parametrize(("allowed", "state"), [(True, Tasks.LIST), (False, MainMenu.MAIN)])
async def test_tasks_open_only_for_customers_they_are_on_for(allowed: bool, state: object) -> None:
    manager = AsyncMock()

    await section_links.on_tasks_link(
        MagicMock(),
        _USER,
        manager,
        list_available_tasks=AsyncMock(return_value=MagicMock(is_allowed=allowed)),
    )

    assert manager.start.await_args_list[-1].args == (state,)
