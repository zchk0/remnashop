from aiogram.enums import ButtonStyle
from aiogram_dialog import Dialog, StartMode
from aiogram_dialog.widgets.input import MessageInput
from aiogram_dialog.widgets.style import Style
from aiogram_dialog.widgets.text import Format
from magic_filter import F

from src.application.common.policy import Permission
from src.core.constants import INLINE_QUERY_INVITE, PAYMENT_PREFIX
from src.core.enums import BannerName
from src.telegram.keyboards import build_buttons_row, connect_buttons
from src.telegram.routers.dashboard.handlers import on_smart_search
from src.telegram.states import Dashboard, Earning, MainMenu, Subscription
from src.telegram.utils import require_permission
from src.telegram.widgets import Banner, I18nFormat, IgnoreUpdate
from src.telegram.widgets.kbd import (
    Button,
    CopyText,
    ListGroup,
    Row,
    Select,
    Start,
    SwitchInlineQueryChosenChatButton,
    SwitchTo,
    Url,
    WebApp,
)
from src.telegram.window import Window

from .bonus import days_getter, on_days_confirm, on_days_input
from .device_names import on_device_name_clear, on_device_name_input
from .getters import (
    device_confirm_delete_getter,
    device_details_getter,
    devices_getter,
    invite_about_getter,
    invite_getter,
    language_getter,
    menu_getter,
)
from .handlers import (
    on_device_delete_all_confirm,
    on_device_delete_confirm,
    on_device_open,
    on_get_trial,
    on_invite,
    on_language_selected,
    on_reissue_subscription_confirm,
    on_reset_referral_code,
    on_show_qr,
    on_text_button_click,
    show_reason,
)
from .trial_captcha import captcha_window

custom_buttons = (
    build_buttons_row(1, text_on_click=on_text_button_click),
    build_buttons_row(2, text_on_click=on_text_button_click),
    build_buttons_row(3, text_on_click=on_text_button_click),
)

menu = Window(
    Banner(BannerName.MENU),
    I18nFormat("msg-main-menu"),
    *connect_buttons,
    Start(
        I18nFormat("btn-connections"),
        id="select_connection",
        state=Subscription.CONNECTIONS,
        when=F["has_additional"],
    ),
    Row(
        Button(
            text=I18nFormat("btn-menu.connect-not-available"),
            id="not_available",
            on_click=show_reason,
        ),
        when=F["has_subscription"] & ~F["connectable"],
    ),
    Row(
        Button(
            text=I18nFormat("btn-menu.trial"),
            id="trial_free",
            on_click=on_get_trial,
            when=F["trial_available"] & F["trial_is_free"],
            style=Style(ButtonStyle.SUCCESS),
        ),
        Button(
            text=I18nFormat("btn-menu.trial-paid"),
            id="trial_paid",
            on_click=on_get_trial,
            when=F["trial_available"] & ~F["trial_is_free"],
            style=Style(ButtonStyle.SUCCESS),
        ),
    ),
    Row(
        SwitchTo(
            text=I18nFormat("btn-menu.devices"),
            id="devices",
            state=MainMenu.DEVICES,
            when=F["has_device_limit"],
        ),
        Start(
            text=I18nFormat("btn-menu.subscription"),
            id=f"{PAYMENT_PREFIX}subscription",
            state=Subscription.MAIN,
        ),
    ),
    Row(
        Button(
            text=I18nFormat("btn-menu.invite"),
            id="invite",
            on_click=on_invite,
            when=F["referral_enabled"],
        ),
        SwitchInlineQueryChosenChatButton(
            text=I18nFormat("btn-menu.invite"),
            query=Format(INLINE_QUERY_INVITE),
            allow_user_chats=True,
            allow_group_chats=True,
            allow_channel_chats=True,
            id="send",
            when=~F["referral_enabled"],
        ),
        Url(
            text=I18nFormat("btn-menu.support"),
            id="support",
            url=Format("{support_url}"),
        ),
    ),
    Row(
        WebApp(
            text=I18nFormat("btn-menu.web-cabinet"),
            url=Format("{web_cabinet_url}"),
        ),
        when=F["web_enabled"],
    ),
    *custom_buttons,
    Row(
        *[
            Start(
                text=Format("{earning_text}"),
                id=f"earning_{color.value if color else 'default'}",
                state=Earning.MAIN,
                when=F["earning_available"] & (F["earning_color"] == color),
                style=Style(color),
            )
            for color in (None, *ButtonStyle)
        ],
        when=F["has_subscription"],
    ),
    Row(
        Start(
            text=I18nFormat("btn-menu.dashboard"),
            id="dashboard",
            state=Dashboard.MAIN,
            mode=StartMode.RESET_STACK,
            when=require_permission(Permission.VIEW_DASHBOARD),
        ),
    ),
    MessageInput(func=on_smart_search),
    IgnoreUpdate(),
    state=MainMenu.MAIN,
    getter=menu_getter,
)

devices = Window(
    Banner(BannerName.DEVICES),
    I18nFormat("msg-menu-devices"),
    Row(
        Button(
            text=I18nFormat("btn-common.devices-empty"),
            id="devices_empty",
            when=~F["has_devices"],
        ),
    ),
    ListGroup(
        Button(text=Format("{item[label]}"), id="device_item", on_click=on_device_open),
        id="devices_list",
        item_id_getter=lambda item: item["index"],
        items="devices",
        when=F["has_devices"],
    ),
    Row(
        Start(
            text=I18nFormat("btn-devices.delete-all"),
            id="delete_all",
            state=MainMenu.DEVICE_CONFIRM_DELETE_ALL,
            when=F["has_devices"] & F["device_all_enabled"],
            style=Style(ButtonStyle.DANGER),
        ),
    ),
    Row(
        Start(
            text=I18nFormat("btn-devices.reissue"),
            id="reissue",
            state=MainMenu.DEVICE_CONFIRM_REISSUE,
            style=Style(ButtonStyle.PRIMARY),
            when=F["link_reset_enabled"],
        ),
    ),
    Row(
        SwitchTo(
            text=I18nFormat("btn-back.general"),
            id="back",
            state=MainMenu.MAIN,
        ),
    ),
    IgnoreUpdate(),
    state=MainMenu.DEVICES,
    getter=devices_getter,
)

device_details = Window(
    Banner(BannerName.DEVICES),
    I18nFormat("msg-device-details"),
    Row(
        SwitchTo(I18nFormat("btn-device-rename"), id="rename", state=MainMenu.DEVICE_RENAME),
        Button(
            I18nFormat("btn-device-clear-name"),
            id="clear_name",
            on_click=on_device_name_clear,
            when=F["has_custom_name"],
        ),
    ),
    Row(
        SwitchTo(
            I18nFormat("btn-device-delete"),
            id="delete",
            state=MainMenu.DEVICE_CONFIRM_DELETE,
            when=F["can_delete"],
            style=Style(ButtonStyle.DANGER),
        ),
    ),
    SwitchTo(I18nFormat("btn-back.general"), id="back", state=MainMenu.DEVICES),
    IgnoreUpdate(),
    state=MainMenu.DEVICE_DETAILS,
    getter=device_details_getter,
)

device_rename = Window(
    Banner(BannerName.DEVICES),
    I18nFormat("msg-device-rename"),
    MessageInput(on_device_name_input),
    SwitchTo(I18nFormat("btn-back.general"), id="back", state=MainMenu.DEVICE_DETAILS),
    IgnoreUpdate(),
    state=MainMenu.DEVICE_RENAME,
)

device_confirm_delete = Window(
    Banner(BannerName.MENU),
    I18nFormat("msg-menu-devices-confirm-delete"),
    Row(
        Button(
            text=I18nFormat("btn-devices.confirm-delete"),
            id="confirm_delete",
            on_click=on_device_delete_confirm,
            style=Style(ButtonStyle.DANGER),
        ),
        SwitchTo(
            text=I18nFormat("btn-common.cancel"),
            id="cancel",
            state=MainMenu.DEVICES,
        ),
    ),
    IgnoreUpdate(),
    state=MainMenu.DEVICE_CONFIRM_DELETE,
    getter=device_confirm_delete_getter,
)

device_confirm_delete_all = Window(
    Banner(BannerName.MENU),
    I18nFormat("msg-menu-devices-confirm-delete-all"),
    Row(
        Button(
            text=I18nFormat("btn-devices.confirm-delete"),
            id="confirm_delete_all",
            on_click=on_device_delete_all_confirm,
            style=Style(ButtonStyle.DANGER),
        ),
        SwitchTo(
            text=I18nFormat("btn-common.cancel"),
            id="cancel",
            state=MainMenu.DEVICES,
        ),
    ),
    IgnoreUpdate(),
    state=MainMenu.DEVICE_CONFIRM_DELETE_ALL,
    getter=device_confirm_delete_getter,
)


def copy_invites(position: str) -> tuple[Row, Row]:
    return (
        Row(
            CopyText(text=I18nFormat("btn-invite.copy"), copy_text=Format("{referral_url}")),
            when=(F["ref_bot"] == position) & F["referral_url"],
        ),
        Row(
            CopyText(
                text=I18nFormat("btn-invite.copy-web"), copy_text=Format("{cabinet_referral_url}")
            ),
            when=(F["ref_web"] == position) & F["cabinet_referral_url"],
        ),
    )


invite = Window(
    Banner(BannerName.REFERRAL),
    I18nFormat("msg-menu-invite"),
    *copy_invites("top"),
    SwitchTo(
        I18nFormat("btn-redeem-days"),
        id="bonus",
        state=MainMenu.BONUS_DAYS,
        when=F["bank_days"] | (F["bonus_days"] > 0),
    ),
    Row(
        SwitchTo(
            text=I18nFormat("btn-invite.about"),
            id="about",
            state=MainMenu.INVITE_ABOUT,
        ),
    ),
    *copy_invites("middle"),
    Row(
        Button(
            text=I18nFormat("btn-invite.qr"),
            id="qr",
            on_click=on_show_qr,
        ),
        SwitchInlineQueryChosenChatButton(
            text=I18nFormat("btn-invite.send"),
            query=Format(INLINE_QUERY_INVITE),
            allow_user_chats=True,
            allow_group_chats=True,
            allow_channel_chats=True,
            id="send",
        ),
    ),
    Url(
        text=I18nFormat("btn-invite.withdraw-points"),
        id="withdraw_points",
        url=Format("{withdraw}"),
        when=F["withdraw"],
    ),
    Row(
        Button(
            text=I18nFormat("btn-invite.reset-referral"),
            id="reset_referral",
            on_click=on_reset_referral_code,
            when=F["referral_reset_enabled"],
        ),
    ),
    *copy_invites("bottom"),
    Row(
        SwitchTo(
            text=I18nFormat("btn-back.general"),
            id="back",
            state=MainMenu.MAIN,
        ),
    ),
    IgnoreUpdate(),
    state=MainMenu.INVITE,
    getter=invite_getter,
)

invite_about = Window(
    Banner(BannerName.REFERRAL),
    I18nFormat("msg-menu-invite-about"),
    Row(
        SwitchTo(
            text=I18nFormat("btn-back.general"),
            id="back",
            state=MainMenu.INVITE,
        ),
    ),
    IgnoreUpdate(),
    state=MainMenu.INVITE_ABOUT,
    getter=invite_about_getter,
)


device_confirm_reissue = Window(
    Banner(BannerName.MENU),
    I18nFormat("msg-menu-devices-confirm-reissue"),
    Row(
        Button(
            text=I18nFormat("btn-devices.confirm-reissue"),
            id="confirm_reissue",
            on_click=on_reissue_subscription_confirm,
            style=Style(ButtonStyle.DANGER),
        ),
        SwitchTo(
            text=I18nFormat("btn-devices.cancel-reissue"),
            id="cancel_reissue",
            state=MainMenu.DEVICES,
        ),
    ),
    IgnoreUpdate(),
    state=MainMenu.DEVICE_CONFIRM_REISSUE,
    getter=device_confirm_delete_getter,
)

language = Window(
    Format("{language_prompt}"),
    Select(
        Format("{item[label]}"),
        id="language",
        item_id_getter=lambda item: item["locale"],
        items="languages",
        on_click=on_language_selected,  # type: ignore[arg-type]
    ),
    Row(
        SwitchTo(
            text=Format("{language_back}"),
            id="language_back",
            state=MainMenu.MAIN,
        ),
    ),
    IgnoreUpdate(),
    state=MainMenu.LANGUAGE,
    getter=language_getter,
)

bonus_days = Window(
    I18nFormat("msg-redeem-days"),
    I18nFormat("msg-days-preview", F["days_ready"]),
    Button(
        I18nFormat("btn-days-confirm"),
        id="days_confirm",
        on_click=on_days_confirm,
        when=F["days_ready"],
    ),
    SwitchTo(I18nFormat("btn-back.general"), id="back", state=MainMenu.INVITE),
    MessageInput(func=on_days_input),
    IgnoreUpdate(),
    state=MainMenu.BONUS_DAYS,
    getter=days_getter,
)

router = Dialog(
    menu,
    bonus_days,
    captcha_window,
    language,
    devices,
    device_details,
    device_rename,
    device_confirm_delete,
    device_confirm_delete_all,
    device_confirm_reissue,
    invite,
    invite_about,
)
