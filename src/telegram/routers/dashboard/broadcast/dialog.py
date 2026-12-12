from aiogram_dialog import Dialog, StartMode, Window
from aiogram_dialog.widgets.input import MessageInput
from aiogram_dialog.widgets.text import Format
from magic_filter import F

from src.application.common.policy import Permission
from src.core.enums import BannerName, BroadcastAudience, BroadcastChannel
from src.telegram.keyboards import main_menu_button
from src.telegram.states import Dashboard, DashboardBroadcast
from src.telegram.utils import require_permission
from src.telegram.widgets import Banner, I18nFormat, IgnoreUpdate
from src.telegram.widgets.kbd import (
    Button,
    Column,
    ListGroup,
    Row,
    ScrollingGroup,
    Select,
    Start,
    SwitchTo,
)

from .getters import (
    buttons_getter,
    custom_button_getter,
    excluded_users_getter,
    link_preview_getter,
    list_getter,
    plans_getter,
    repeat_getter,
    send_getter,
    view_getter,
)
from .handlers import (
    on_audience_select,
    on_broadcast_list,
    on_broadcast_select,
    on_button_select,
    on_cancel,
    on_content_input,
    on_copy_draft,
    on_custom_button_delete,
    on_custom_button_text_input,
    on_custom_button_toggle,
    on_custom_button_url_input,
    on_delete,
    on_delivery_select,
    on_edit_draft,
    on_email_subject_input,
    on_excluded_users_input,
    on_excluded_users_reset,
    on_link_preview_toggle,
    on_plan_select,
    on_preview,
    on_registration_exclusion_select,
    on_repeat,
    on_save_draft,
    on_schedule_clear,
    on_schedule_input,
    on_send,
    on_view_preview,
)
from .tobevpn import (
    open_tobevpn,
    tobevpn_audience,
    tobevpn_confirm,
    tobevpn_content,
    tobevpn_delete,
    tobevpn_plan,
    tobevpn_published,
    tobevpn_schedule,
    tobevpn_view,
)

broadcast = Window(
    Banner(BannerName.DASHBOARD),
    I18nFormat("msg-broadcast-main"),
    Row(
        Button(
            I18nFormat("btn-broadcast.list"),
            id="list",
            on_click=on_broadcast_list,
        ),
    ),
    Button(
        I18nFormat("btn-tobevpn-broadcast.open"),
        id="tobevpn",
        on_click=open_tobevpn,
        when=require_permission(Permission.BROADCAST),
    ),
    Row(
        Button(
            I18nFormat("btn-broadcast.all"),
            id=BroadcastAudience.ALL,
            on_click=on_audience_select,
        ),
        Button(
            I18nFormat("btn-broadcast.plan"),
            id=BroadcastAudience.PLAN,
            on_click=on_audience_select,
        ),
    ),
    Row(
        Button(
            I18nFormat("btn-broadcast.subscribed"),
            id=BroadcastAudience.SUBSCRIBED,
            on_click=on_audience_select,
        ),
        Button(
            I18nFormat("btn-broadcast.unsubscribed"),
            id=BroadcastAudience.UNSUBSCRIBED,
            on_click=on_audience_select,
        ),
    ),
    Row(
        Button(
            I18nFormat("btn-broadcast.expired"),
            id=BroadcastAudience.EXPIRED,
            on_click=on_audience_select,
        ),
        Button(
            I18nFormat("btn-broadcast.trial"),
            id=BroadcastAudience.TRIAL,
            on_click=on_audience_select,
        ),
    ),
    Button(
        I18nFormat("btn-broadcast.available-tasks"),
        id=BroadcastAudience.AVAILABLE_TASKS,
        on_click=on_audience_select,
    ),
    Row(
        Start(
            I18nFormat("btn-back.general"),
            id="back",
            state=Dashboard.MAIN,
            mode=StartMode.RESET_STACK,
        ),
        *main_menu_button,
    ),
    IgnoreUpdate(),
    state=DashboardBroadcast.MAIN,
)

list = Window(
    Banner(BannerName.DASHBOARD),
    I18nFormat("msg-broadcast-list"),
    I18nFormat("ntf-broadcast.list-empty", ~F["broadcasts"]),
    ScrollingGroup(
        Select(
            text=I18nFormat(
                "{item[label]}",
                status=F["item"]["status"],
                created_at=F["item"]["created_at"],
                title=F["item"]["title"],
            ),
            id="broadcast",
            item_id_getter=lambda item: item["id"],
            items="broadcasts",
            on_click=on_broadcast_select,
        ),
        id="scroll",
        width=1,
        height=7,
        hide_on_single_page=True,
    ),
    Row(
        Start(
            I18nFormat("btn-back.general"),
            id="back",
            state=DashboardBroadcast.MAIN,
            mode=StartMode.RESET_STACK,
        ),
    ),
    IgnoreUpdate(),
    state=DashboardBroadcast.LIST,
    getter=list_getter,
)

view = Window(
    Banner(BannerName.DASHBOARD),
    I18nFormat("msg-broadcast-view"),
    I18nFormat("msg-broadcast-delivery"),
    I18nFormat("msg-broadcast-time", when=F["scheduled_at"]),
    Row(
        SwitchTo(
            I18nFormat("btn-broadcast.refresh"),
            id="refresh",
            state=DashboardBroadcast.VIEW,
            when=F["can_cancel"],
        ),
    ),
    Row(
        Button(
            I18nFormat("btn-broadcast.preview"),
            id="preview",
            on_click=on_view_preview,
        ),
    ),
    Row(
        Button(
            I18nFormat("btn-broadcast.edit-draft"),
            id="edit_draft",
            on_click=on_edit_draft,
            when=F["is_draft"],
        ),
        Button(
            I18nFormat("btn-broadcast.copy-draft"),
            id="copy_draft",
            on_click=on_copy_draft,
            when=F["can_copy"],
        ),
    ),
    Row(
        Button(
            I18nFormat("btn-broadcast.repeat"),
            id="repeat",
            on_click=on_repeat,
            when=F["can_repeat"],
        ),
    ),
    Row(
        Button(
            I18nFormat("btn-broadcast.repeat-all"),
            id="repeat_all",
            on_click=on_repeat,
            when=F["can_repeat"],
        ),
    ),
    Row(
        Button(
            I18nFormat("btn-broadcast.cancel"),
            id="cancel",
            on_click=on_cancel,
            when=F["can_cancel"],
        ),
    ),
    Row(
        Button(
            I18nFormat("btn-broadcast.delete"),
            id="delete",
            on_click=on_delete,
            when=~F["is_email"] & ~F["is_draft"] & F["can_delete"],
        ),
        Button(
            I18nFormat("btn-broadcast.remove"),
            id="remove",
            on_click=on_delete,
            when=(F["is_email"] | F["is_draft"]) & F["can_delete"],
        ),
    ),
    Row(
        SwitchTo(
            I18nFormat("btn-back.general"),
            id="back",
            state=DashboardBroadcast.LIST,
        ),
    ),
    IgnoreUpdate(),
    state=DashboardBroadcast.VIEW,
    getter=view_getter,
)

repeat = Window(
    Banner(BannerName.DASHBOARD),
    I18nFormat("msg-broadcast-repeat", when=F["is_repeat"]),
    I18nFormat("msg-broadcast-audience", when=~F["is_repeat"]),
    Row(
        Button(
            I18nFormat("btn-broadcast.all"),
            id=BroadcastAudience.ALL,
            on_click=on_audience_select,
        ),
        Button(
            I18nFormat("btn-broadcast.plan"),
            id=BroadcastAudience.PLAN,
            on_click=on_audience_select,
        ),
    ),
    Row(
        Button(
            I18nFormat("btn-broadcast.subscribed"),
            id=BroadcastAudience.SUBSCRIBED,
            on_click=on_audience_select,
        ),
        Button(
            I18nFormat("btn-broadcast.unsubscribed"),
            id=BroadcastAudience.UNSUBSCRIBED,
            on_click=on_audience_select,
        ),
    ),
    Row(
        Button(
            I18nFormat("btn-broadcast.expired"),
            id=BroadcastAudience.EXPIRED,
            on_click=on_audience_select,
        ),
        Button(
            I18nFormat("btn-broadcast.trial"),
            id=BroadcastAudience.TRIAL,
            on_click=on_audience_select,
        ),
    ),
    Button(
        I18nFormat("btn-broadcast.available-tasks"),
        id=BroadcastAudience.AVAILABLE_TASKS,
        on_click=on_audience_select,
    ),
    Row(
        SwitchTo(
            I18nFormat("btn-back.general"),
            id="back",
            state=DashboardBroadcast.VIEW,
            when=F["is_repeat"],
        ),
        SwitchTo(
            I18nFormat("btn-back.general"),
            id="back_send",
            state=DashboardBroadcast.SEND,
            when=~F["is_repeat"],
        ),
    ),
    IgnoreUpdate(),
    state=DashboardBroadcast.REPEAT,
    getter=repeat_getter,
)

plan = Window(
    Banner(BannerName.DASHBOARD),
    I18nFormat("msg-broadcast-plan-select"),
    Column(
        Select(
            text=I18nFormat(
                "btn-broadcast.plan-title",
                name=F["item"]["name"],
                is_active=F["item"]["is_active"],
            ),
            id="plans_list",
            item_id_getter=lambda item: item["id"],
            items="plans",
            type_factory=int,
            on_click=on_plan_select,
        ),
    ),
    Row(
        SwitchTo(
            I18nFormat("btn-back.general"),
            id="back_repeat",
            state=DashboardBroadcast.REPEAT,
            when=F["is_repeat"],
        ),
        Start(
            I18nFormat("btn-back.general"),
            id="back",
            state=DashboardBroadcast.MAIN,
            mode=StartMode.RESET_STACK,
            when=~F["is_repeat"],
        ),
    ),
    IgnoreUpdate(),
    state=DashboardBroadcast.PLAN,
    getter=plans_getter,
)

link_preview_toggle = Button(
    I18nFormat("btn-broadcast.link-preview", enabled=F["link_preview_enabled"]),
    id="link_preview",
    on_click=on_link_preview_toggle,
    when=F["can_preview_links"],
)

send = Window(
    Banner(BannerName.DASHBOARD),
    I18nFormat("msg-broadcast-send", when=~F["is_channel"]),
    I18nFormat("msg-broadcast-channel-post", when=F["is_channel"]),
    I18nFormat("msg-broadcast-delivery"),
    I18nFormat("msg-broadcast-time", when=F["scheduled_at"]),
    I18nFormat("msg-broadcast-subject", when=F["is_email"]),
    Row(
        SwitchTo(
            I18nFormat("btn-broadcast.delivery"),
            id="delivery",
            state=DashboardBroadcast.DELIVERY,
            when=~F["is_repeat"],
        ),
        SwitchTo(
            I18nFormat("btn-broadcast.schedule"),
            id="schedule",
            state=DashboardBroadcast.SCHEDULE,
        ),
    ),
    SwitchTo(
        I18nFormat("btn-broadcast.email-subject"),
        id="subject",
        state=DashboardBroadcast.EMAIL_SUBJECT,
        when=F["is_email"],
    ),
    SwitchTo(
        I18nFormat("btn-broadcast.audience"),
        id="audience",
        state=DashboardBroadcast.REPEAT,
        when=F["is_draft"] & ~F["is_channel"],
    ),
    Row(
        SwitchTo(
            I18nFormat("btn-broadcast.content"),
            id="content",
            state=DashboardBroadcast.CONTENT,
            when=~F["is_repeat"],
        ),
    ),
    Row(
        SwitchTo(
            I18nFormat(
                "btn-broadcast.excluded-users",
                count=F["excluded_users_count"],
                registration_days=F["registration_exclusion_days"],
            ),
            id="excluded_users",
            state=DashboardBroadcast.EXCLUDED_USERS,
            when=~F["is_channel"],
        ),
    ),
    link_preview_toggle,
    Row(
        Button(
            I18nFormat("btn-broadcast.preview"),
            id="preview",
            on_click=on_preview,
        ),
    ),
    Row(
        Button(
            I18nFormat("btn-broadcast.save-draft"),
            id="save_draft",
            on_click=on_save_draft,
            when=~F["is_repeat"],
        ),
    ),
    Row(
        Button(
            I18nFormat("btn-broadcast.confirm"),
            id="confirm",
            on_click=on_send,
            when=~F["scheduled_at"],
        ),
        Button(
            I18nFormat("btn-broadcast.schedule-confirm"),
            id="confirm_scheduled",
            on_click=on_send,
            when=F["scheduled_at"],
        ),
    ),
    Row(
        SwitchTo(
            I18nFormat("btn-back.general"),
            id="back_repeat",
            state=DashboardBroadcast.REPEAT,
            when=F["is_repeat"],
        ),
        Start(
            I18nFormat("btn-back.general"),
            id="back",
            state=DashboardBroadcast.MAIN,
            mode=StartMode.RESET_STACK,
            when=~F["is_repeat"] & ~F["is_draft"],
        ),
        SwitchTo(
            I18nFormat("btn-back.general"),
            id="back_draft",
            state=DashboardBroadcast.VIEW,
            when=F["is_draft"],
        ),
    ),
    IgnoreUpdate(),
    state=DashboardBroadcast.SEND,
    getter=[send_getter, link_preview_getter],
)

delivery = Window(
    Banner(BannerName.DASHBOARD),
    I18nFormat("msg-broadcast-delivery-select"),
    Column(
        Button(
            I18nFormat("btn-broadcast.delivery-telegram"),
            id=BroadcastChannel.TELEGRAM,
            on_click=on_delivery_select,
        ),
        Button(
            I18nFormat("btn-broadcast.delivery-channel"),
            id=BroadcastChannel.CHANNEL,
            on_click=on_delivery_select,
        ),
        Button(
            I18nFormat("btn-broadcast.delivery-email"),
            id=BroadcastChannel.EMAIL,
            on_click=on_delivery_select,
        ),
    ),
    SwitchTo(I18nFormat("btn-back.general"), id="back", state=DashboardBroadcast.SEND),
    IgnoreUpdate(),
    state=DashboardBroadcast.DELIVERY,
)

schedule = Window(
    Banner(BannerName.DASHBOARD),
    I18nFormat("msg-broadcast-schedule"),
    I18nFormat("msg-broadcast-time", when=F["scheduled_at"]),
    Button(
        I18nFormat("btn-broadcast.send-now"),
        id="send_now",
        on_click=on_schedule_clear,
        when=F["scheduled_at"],
    ),
    SwitchTo(I18nFormat("btn-back.general"), id="back", state=DashboardBroadcast.SEND),
    MessageInput(on_schedule_input),
    IgnoreUpdate(),
    state=DashboardBroadcast.SCHEDULE,
    getter=send_getter,
)

email_subject = Window(
    Banner(BannerName.DASHBOARD),
    I18nFormat("msg-broadcast-subject-input"),
    I18nFormat("msg-broadcast-subject"),
    SwitchTo(I18nFormat("btn-back.general"), id="back", state=DashboardBroadcast.SEND),
    MessageInput(on_email_subject_input),
    IgnoreUpdate(),
    state=DashboardBroadcast.EMAIL_SUBJECT,
    getter=send_getter,
)

content = Window(
    Banner(BannerName.DASHBOARD),
    I18nFormat("msg-broadcast-content"),
    Row(
        SwitchTo(
            I18nFormat("btn-broadcast.buttons"),
            id="buttons",
            state=DashboardBroadcast.BUTTONS,
        ),
    ),
    Row(
        SwitchTo(
            I18nFormat("btn-back.general"),
            id="back",
            state=DashboardBroadcast.SEND,
        ),
    ),
    MessageInput(func=on_content_input),
    IgnoreUpdate(),
    state=DashboardBroadcast.CONTENT,
)

buttons = Window(
    Banner(BannerName.DASHBOARD),
    I18nFormat("msg-broadcast-buttons"),
    ListGroup(
        Row(
            Button(
                text=I18nFormat("{item[text]}"),
                id="preview_button",
            ),
            Button(
                text=I18nFormat("btn-broadcast.button-choice", selected=F["item"]["selected"]),
                id="select_button",
                on_click=on_button_select,
            ),
        ),
        id="button_list",
        item_id_getter=lambda item: item["id"],
        items="buttons",
    ),
    Row(
        SwitchTo(
            Format("{custom_button_label}"),
            id="custom_button",
            state=DashboardBroadcast.CUSTOM_BUTTON,
        ),
        Button(
            I18nFormat(
                "btn-broadcast.button-choice",
                selected=F["custom_button_enabled"],
            ),
            id="custom_button_toggle",
            on_click=on_custom_button_toggle,
        ),
    ),
    Row(
        SwitchTo(
            I18nFormat("btn-back.general"),
            id="back",
            state=DashboardBroadcast.CONTENT,
        ),
    ),
    IgnoreUpdate(),
    state=DashboardBroadcast.BUTTONS,
    getter=buttons_getter,
)

custom_button = Window(
    Banner(BannerName.DASHBOARD),
    I18nFormat("msg-broadcast-custom-button"),
    Row(
        SwitchTo(
            I18nFormat("btn-broadcast.custom-button-text"),
            id="custom_button_text",
            state=DashboardBroadcast.CUSTOM_BUTTON_TEXT,
        ),
    ),
    Row(
        SwitchTo(
            I18nFormat("btn-broadcast.custom-button-url"),
            id="custom_button_url",
            state=DashboardBroadcast.CUSTOM_BUTTON_URL,
        ),
    ),
    link_preview_toggle,
    Row(
        Button(
            I18nFormat("btn-broadcast.custom-button-delete"),
            id="custom_button_delete",
            on_click=on_custom_button_delete,
            when=F["has_custom_button"],
        ),
    ),
    Row(
        SwitchTo(
            I18nFormat("btn-back.general"),
            id="back",
            state=DashboardBroadcast.BUTTONS,
        ),
    ),
    IgnoreUpdate(),
    state=DashboardBroadcast.CUSTOM_BUTTON,
    getter=[custom_button_getter, link_preview_getter],
)

custom_button_text = Window(
    Banner(BannerName.DASHBOARD),
    I18nFormat("msg-broadcast-custom-button-text"),
    Row(
        SwitchTo(
            I18nFormat("btn-back.general"),
            id="back",
            state=DashboardBroadcast.CUSTOM_BUTTON,
        ),
    ),
    MessageInput(func=on_custom_button_text_input),
    IgnoreUpdate(),
    state=DashboardBroadcast.CUSTOM_BUTTON_TEXT,
)

custom_button_url = Window(
    Banner(BannerName.DASHBOARD),
    I18nFormat("msg-broadcast-custom-button-url"),
    Row(
        SwitchTo(
            I18nFormat("btn-back.general"),
            id="back",
            state=DashboardBroadcast.CUSTOM_BUTTON,
        ),
    ),
    MessageInput(func=on_custom_button_url_input),
    IgnoreUpdate(),
    state=DashboardBroadcast.CUSTOM_BUTTON_URL,
)

excluded_users = Window(
    Banner(BannerName.DASHBOARD),
    I18nFormat("msg-broadcast-excluded-users"),
    Column(
        Select(
            text=I18nFormat(
                "btn-broadcast.registration-exclusion",
                selected=F["item"]["selected"],
                days=F["item"]["days"],
            ),
            id="registration_exclusion",
            item_id_getter=lambda item: item["days"],
            items="registration_exclusion_periods",
            type_factory=int,
            on_click=on_registration_exclusion_select,
        ),
    ),
    Row(
        Button(
            I18nFormat("btn-broadcast.excluded-users-reset"),
            id="excluded_users_reset",
            on_click=on_excluded_users_reset,
            when=F["has_excluded_users"],
        ),
    ),
    Row(
        SwitchTo(
            I18nFormat("btn-back.general"),
            id="back",
            state=DashboardBroadcast.SEND,
        ),
    ),
    MessageInput(func=on_excluded_users_input),
    IgnoreUpdate(),
    state=DashboardBroadcast.EXCLUDED_USERS,
    getter=excluded_users_getter,
)

router = Dialog(
    broadcast,
    list,
    view,
    repeat,
    plan,
    send,
    delivery,
    schedule,
    email_subject,
    content,
    buttons,
    custom_button,
    custom_button_text,
    custom_button_url,
    excluded_users,
    tobevpn_audience,
    tobevpn_plan,
    tobevpn_content,
    tobevpn_confirm,
    tobevpn_schedule,
    tobevpn_published,
    tobevpn_view,
    tobevpn_delete,
)
