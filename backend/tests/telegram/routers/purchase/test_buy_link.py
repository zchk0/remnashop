from typing import Any, Optional
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiogram.filters import CommandObject
from aiogram.types import Message
from aiogram_dialog import ShowMode, StartMode

from app.core.enums import PurchaseType, SubscriptionStatus
from app.telegram.dialogs.context import SELECTED_SUBSCRIPTION_KEY
from app.telegram.routers.purchase import buy_link
from app.telegram.routers.purchase.buy_link import BuyLinkRoute, buy_link_route
from app.telegram.routers.purchase.handlers import RETRY_DURATION_KEY, RETRY_PLAN_KEY
from app.telegram.states import BuyLink, MainMenu, Purchase
from tests.telegram.routers.purchase.test_getters import _i18n
from tests.telegram.routers.purchase.test_getters import _manager as _getter_manager
from tests.telegram.routers.purchase.test_plan_link import _subscription

_PLAN = 10


def _owned(
    id: int,
    plan_id: int = _PLAN,
    *,
    trial: bool = False,
    unlimited: bool = False,
    status: SubscriptionStatus = SubscriptionStatus.ACTIVE,
    on_hold: bool = False,
) -> Any:
    subscription = _subscription(id, plan_id, unlimited=unlimited)
    subscription.is_trial = trial
    subscription.customer_status = status
    subscription.renewal_allowed = on_hold or status is not SubscriptionStatus.DISABLED
    return subscription


def _route(purchase_type: PurchaseType, *targets: int) -> BuyLinkRoute:
    return BuyLinkRoute(purchase_type=purchase_type, targets=targets)


_EXPIRED = SubscriptionStatus.EXPIRED
_DISABLED = SubscriptionStatus.DISABLED


@pytest.mark.parametrize(
    ("owned", "current", "expected"),
    [
        pytest.param([], None, _route(PurchaseType.NEW), id="none"),
        pytest.param([_owned(1), _owned(2)], 2, _route(PurchaseType.RENEW, 2), id="current"),
        pytest.param(
            [_owned(1), _owned(2, 11)], 2, _route(PurchaseType.RENEW, 1), id="another-one"
        ),
        pytest.param(
            [_owned(1), _owned(2), _owned(3, 11)],
            3,
            _route(PurchaseType.RENEW, 1, 2),
            id="several-others",
        ),
        pytest.param([_owned(1, 11)], 1, _route(PurchaseType.CHANGE, 1), id="change-the-only-one"),
        pytest.param(
            [_owned(1, 11), _owned(2, 12)],
            1,
            _route(PurchaseType.CHANGE, 1, 2),
            id="change-one-of-several",
        ),
        pytest.param(
            [_owned(1, status=_EXPIRED)], 1, _route(PurchaseType.RENEW, 1), id="expired-renews"
        ),
        pytest.param([_owned(1, trial=True)], 1, _route(PurchaseType.NEW), id="trial"),
        pytest.param(
            [_owned(1, 11, trial=True), _owned(2)],
            1,
            _route(PurchaseType.RENEW, 2),
            id="trial-kept",
        ),
        pytest.param(
            [_owned(1, 11, unlimited=True)], 1, _route(PurchaseType.CHANGE, 1), id="unlimited"
        ),
        # checkout refuses both
        pytest.param([_owned(1, unlimited=True)], 1, None, id="unlimited-on-the-plan"),
        pytest.param([_owned(1, status=_DISABLED)], 1, None, id="disabled-by-an-admin"),
        pytest.param(
            [_owned(1, status=_DISABLED, on_hold=True)],
            1,
            _route(PurchaseType.RENEW, 1),
            id="on-a-hold-that-ends",
        ),
        pytest.param(
            [_owned(1, unlimited=True), _owned(2, 11)],
            1,
            _route(PurchaseType.CHANGE, 2),
            id="unlimited-on-the-plan-beside-another",
        ),
    ],
)
def test_where_the_link_leads(
    owned: list[Any], current: Optional[int], expected: Optional[BuyLinkRoute]
) -> None:
    assert buy_link_route(owned, current, _PLAN) == expected


async def _open(owned: list[Any], current: Optional[int] = None) -> tuple[AsyncMock, MagicMock]:
    manager, message = AsyncMock(), MagicMock(answer=AsyncMock())
    await buy_link.on_buy_plan_link(
        message,
        CommandObject(command="start", args="buy_10_30"),
        MagicMock(),
        manager,
        list_own_subscriptions=AsyncMock(return_value=owned),
        get_current_subscription=AsyncMock(return_value=current),
        i18n=_i18n(),
    )
    return manager, message


async def test_a_link_opens_the_payment_over_the_menu() -> None:
    manager, _ = await _open([_owned(1), _owned(2)], current=2)

    menu, purchase = manager.start.await_args_list
    assert menu.args == (MainMenu.MAIN,)
    assert menu.kwargs == {"mode": StartMode.RESET_STACK, "show_mode": ShowMode.NO_UPDATE}
    assert purchase.args == (Purchase.PLAN,)
    assert purchase.kwargs["data"] == {
        "purchase_type": "RENEW",
        SELECTED_SUBSCRIPTION_KEY: 2,
        RETRY_PLAN_KEY: 10,
        RETRY_DURATION_KEY: 30,
    }


async def test_a_new_purchase_has_no_target() -> None:
    manager, _ = await _open([])

    assert manager.start.await_args.kwargs["data"] == {
        "purchase_type": "NEW",
        RETRY_PLAN_KEY: 10,
        RETRY_DURATION_KEY: 30,
    }


async def test_nothing_to_move_to_the_plan_is_said_aloud() -> None:
    manager, message = await _open([_owned(1, unlimited=True)], current=1)

    message.answer.assert_awaited_once_with("ntf-purchase.plan-unavailable")
    manager.start.assert_awaited_once_with(
        MainMenu.MAIN, mode=StartMode.RESET_STACK, show_mode=ShowMode.DELETE_AND_SEND
    )


async def test_the_picked_subscription_goes_to_payment() -> None:
    manager, _ = await _open([_owned(1, 11), _owned(2, 12), _owned(3, 13, trial=True)])
    start = manager.start.await_args
    assert start.args == (BuyLink.TARGET,)

    picker = _getter_manager({})
    picker.start_data = start.kwargs["data"]
    shown = await buy_link.target_getter.__dishka_orig_func__(
        picker,
        list_own_subscriptions=AsyncMock(return_value=[_owned(1, 11), _owned(2, 12), _owned(4)]),
        i18n=_i18n(),
    )
    assert [item["id"] for item in shown["subscriptions"]] == [1, 2]
    assert "btn-purchase.link-change" in shown["subscriptions"][0]["label"].text

    picker.item_id = "2"
    picker.start = AsyncMock()
    await buy_link.on_target_selected(MagicMock(), MagicMock(), picker)

    # stacked on the picker, so "Back" returns to it
    picker.start.assert_awaited_once_with(
        Purchase.PLAN,
        data={
            "purchase_type": "CHANGE",
            RETRY_PLAN_KEY: 10,
            RETRY_DURATION_KEY: 30,
            SELECTED_SUBSCRIPTION_KEY: 2,
        },
    )


@pytest.mark.parametrize(
    ("payload", "taken"),
    [
        ("buy_10_30", True),
        ("buy_10_0", True),
        ("buy", False),
        ("buy_10", False),
        ("buy_x_30", False),
    ],
)
async def test_which_payloads_are_links(payload: str, taken: bool) -> None:
    [handler] = buy_link.router.message.handlers
    message = MagicMock(spec=Message, text=f"/start {payload}", caption=None)
    found, _ = await handler.check(message, bot=AsyncMock())

    assert found is taken
