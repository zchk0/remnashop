from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Final, Optional

from aiogram import F, Router
from aiogram.enums import ParseMode
from aiogram.filters import CommandObject, CommandStart
from aiogram.types import CallbackQuery, Message
from aiogram_dialog import Dialog, DialogManager, ShowMode, StartMode, Window
from aiogram_dialog.widgets.kbd import Button, ListGroup, Start
from aiogram_dialog.widgets.media import DynamicMedia
from aiogram_dialog.widgets.text import Format
from dishka import FromDishka
from dishka.integrations.aiogram_dialog import inject
from fluentogram import TranslatorHub

from app.core.constants import BUY_LINK_START_PREFIX, USER_KEY
from app.core.enums import PurchaseType, SubscriptionStatus
from app.modules.subscriptions import ListOwnSubscriptionsUseCase, SubscriptionDto
from app.modules.tobevpn import GetCurrentSubscriptionUseCase
from app.modules.users import UserDto
from app.telegram.banners import with_window_banner
from app.telegram.dialogs.context import SELECTED_SUBSCRIPTION_KEY
from app.telegram.dialogs.rendering import LabelIcon, label_with_icon, render_window_text
from app.telegram.i18n import format_expiry, get_translator
from app.telegram.notice import answer_notice
from app.telegram.routers.menu.section_links import open_over_menu
from app.telegram.routers.purchase.handlers import RETRY_DURATION_KEY, RETRY_PLAN_KEY
from app.telegram.states import BuyLink, MainMenu, Purchase

# the picker belongs to "My subscriptions", whose banner it borrows
_BANNER_WINDOW: Final[str] = "subscriptions.list"
_TARGETS_KEY: Final[str] = "link_targets"

router = Router(name=__name__)


@dataclass(frozen=True, kw_only=True)
class BuyLinkRoute:
    purchase_type: PurchaseType
    # none for a new purchase; several: the customer picks one
    targets: tuple[int, ...] = ()


def buy_link_route(
    owned: Sequence[SubscriptionDto], current_id: Optional[int], plan_id: int
) -> Optional[BuyLinkRoute]:
    """None when no subscription of the customer can move to the plan."""
    paid = [s for s in owned if not s.is_trial]
    if not paid:
        # a new purchase replaces a trial and keeps its connection link
        return BuyLinkRoute(purchase_type=PurchaseType.NEW)
    payable = [s for s in paid if s.customer_status is not SubscriptionStatus.DISABLED]
    renewable = [
        s.id
        for s in paid
        if s.renewal_allowed and s.plan_snapshot.plan_id == plan_id and not s.is_unlimited
    ]
    if current_id in renewable:
        return BuyLinkRoute(purchase_type=PurchaseType.RENEW, targets=(current_id,))
    if renewable:
        return BuyLinkRoute(purchase_type=PurchaseType.RENEW, targets=tuple(renewable))
    changeable = tuple(s.id for s in payable if s.plan_snapshot.plan_id != plan_id)
    if not changeable:
        return None
    return BuyLinkRoute(purchase_type=PurchaseType.CHANGE, targets=changeable)


@router.message(
    CommandStart(
        deep_link=True, magic=F.args.regexp(rf"^{BUY_LINK_START_PREFIX}[0-9]{{1,9}}_[0-9]{{1,9}}$")
    )
)
async def on_buy_plan_link(
    message: Message,
    command: CommandObject,
    user: UserDto,
    dialog_manager: DialogManager,
    list_own_subscriptions: FromDishka[ListOwnSubscriptionsUseCase],
    get_current_subscription: FromDishka[GetCurrentSubscriptionUseCase],
    i18n: FromDishka[TranslatorHub],
) -> None:
    plan_id, days = (
        int(part) for part in (command.args or "").removeprefix(BUY_LINK_START_PREFIX).split("_")
    )
    route = buy_link_route(
        await list_own_subscriptions(user), await get_current_subscription(user), plan_id
    )
    if route is None:
        await answer_notice(
            message, get_translator(i18n, user).get("ntf-purchase.plan-unavailable")
        )
        await dialog_manager.start(
            MainMenu.MAIN, mode=StartMode.RESET_STACK, show_mode=ShowMode.DELETE_AND_SEND
        )
        return
    data: dict[str, Any] = {
        "purchase_type": route.purchase_type.value,
        RETRY_PLAN_KEY: plan_id,
        RETRY_DURATION_KEY: days,
    }
    if len(route.targets) > 1:
        await open_over_menu(
            dialog_manager, BuyLink.TARGET, {**data, _TARGETS_KEY: list(route.targets)}
        )
        return
    if route.targets:
        data[SELECTED_SUBSCRIPTION_KEY] = route.targets[0]
    await open_over_menu(dialog_manager, Purchase.PLAN, data)


async def on_target_selected(
    callback: CallbackQuery, widget: Button, dialog_manager: DialogManager
) -> None:
    start: dict[str, Any] = dialog_manager.start_data  # type: ignore[assignment]
    await dialog_manager.start(
        Purchase.PLAN,
        data={
            "purchase_type": start["purchase_type"],
            RETRY_PLAN_KEY: start[RETRY_PLAN_KEY],
            RETRY_DURATION_KEY: start[RETRY_DURATION_KEY],
            SELECTED_SUBSCRIPTION_KEY: int(dialog_manager.item_id),  # type: ignore[attr-defined]
        },
    )


@inject
async def target_getter(
    dialog_manager: DialogManager,
    list_own_subscriptions: FromDishka[ListOwnSubscriptionsUseCase],
    i18n: FromDishka[TranslatorHub],
    **kwargs: Any,
) -> dict[str, Any]:
    user: UserDto = dialog_manager.middleware_data[USER_KEY]
    runner = get_translator(i18n, user)
    start: dict[str, Any] = dialog_manager.start_data  # type: ignore[assignment]
    renewing = start["purchase_type"] == PurchaseType.RENEW.value
    targets = [s for s in await list_own_subscriptions(user) if s.id in start[_TARGETS_KEY]]
    return {
        "window_text": render_window_text(
            runner, "msg-purchase-link-target", purchase_type=start["purchase_type"]
        )
        if targets
        else render_window_text(runner, "msg-window-gone"),
        "subscriptions": [
            {
                "id": s.id,
                "label": label_with_icon(
                    runner,
                    "btn-purchase.link-renew" if renewing else "btn-purchase.link-change",
                    subscription=(
                        f"{s.plan_snapshot.display_name(user.language)} — "
                        f"{format_expiry(runner, s.expire_at)}"
                    ),
                ),
            }
            for s in targets
        ],
        "menu_text": label_with_icon(runner, "btn-purchase.menu"),
    }


dialog = Dialog(
    Window(
        DynamicMedia("banner", when="banner"),
        Format("{window_text}"),
        ListGroup(
            Button(
                text=Format("{item[label]}"),
                id="target",
                on_click=on_target_selected,
                style=LabelIcon("item", "label"),
            ),
            id="targets",
            item_id_getter=lambda item: item["id"],
            items="subscriptions",
        ),
        Start(
            Format("{menu_text}"),
            style=LabelIcon("menu_text"),
            id="menu",
            state=MainMenu.MAIN,
            mode=StartMode.RESET_STACK,
        ),
        parse_mode=ParseMode.HTML,
        state=BuyLink.TARGET,
        getter=with_window_banner(_BANNER_WINDOW, target_getter),
    ),
)
