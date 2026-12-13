from aiogram.enums import ButtonStyle
from aiogram_dialog import Dialog, Window
from aiogram_dialog.widgets.input import MessageInput
from aiogram_dialog.widgets.kbd import ListGroup
from aiogram_dialog.widgets.style import Style
from aiogram_dialog.widgets.text import Format
from magic_filter import F

from src.core.constants import PAYMENT_PREFIX
from src.core.enums import BannerName, PurchaseType
from src.telegram.keyboards import back_main_menu_button, connect_buttons
from src.telegram.states import Subscription
from src.telegram.widgets import Banner, I18nFormat, IgnoreUpdate
from src.telegram.widgets.kbd import Button, Column, Group, Row, Select, SwitchTo, Url

from .autopay import (
    autopay_confirm_getter,
    autopay_getter,
    on_autopay_cancel,
    on_autopay_checkout,
    on_autopay_create,
    on_autopay_email_input,
    on_autopay_enable,
)
from .getters import (
    confirm_getter,
    connections_getter,
    duration_getter,
    getter_connect,
    payment_method_getter,
    plan_getter,
    plans_getter,
    subscription_getter,
    success_payment_getter,
)
from .handlers import (
    on_duration_select,
    on_get_subscription,
    on_payment_method_select,
    on_plan_select,
    on_renew_additional,
    on_subscription_plans,
    on_subscription_start,
)
from .promocode_handlers import getter_promocode, on_promocode_confirm, on_promocode_input
from .yookassa_autopay import (
    on_yookassa_autopay_cancel,
    on_yookassa_autopay_consent,
    yookassa_autopay_getter,
)

subscription = Window(
    Banner(BannerName.SUBSCRIPTION),
    I18nFormat("msg-subscription-main"),
    Row(
        Button(
            text=I18nFormat("btn-subscription.new"),
            id=f"{PAYMENT_PREFIX}{PurchaseType.NEW}",
            on_click=on_subscription_plans,
            when=~F["has_active_subscription"],
        ),
        Button(
            text=I18nFormat("btn-subscription.renew"),
            id=f"{PAYMENT_PREFIX}{PurchaseType.RENEW}",
            on_click=on_subscription_plans,
            when=F["can_renew"],
        ),
        Button(
            text=I18nFormat("btn-subscription.change"),
            id=f"{PAYMENT_PREFIX}{PurchaseType.CHANGE}",
            on_click=on_subscription_plans,
            when=F["has_active_subscription"],
        ),
    ),
    SwitchTo(
        I18nFormat("btn-connections"),
        id="show_connections",
        state=Subscription.CONNECTIONS,
        when=F["has_additional"],
    ),
    SwitchTo(
        I18nFormat("btn-additional"),
        id="add_subscription",
        state=Subscription.ADDITIONAL,
        when=F["can_add"],
    ),
    Row(
        SwitchTo(
            text=I18nFormat("btn-autopay-settings"),
            id="autopay_settings",
            state=Subscription.AUTOPAY,
            when=F["show_autopay_settings"],
        ),
    ),
    SwitchTo(
        I18nFormat("btn-yookassa-autopay-settings"),
        id="yookassa_autopay",
        state=Subscription.YOOKASSA_AUTOPAY,
        when=F["show_yookassa_autopay"],
    ),
    Row(
        Button(
            text=I18nFormat("btn-subscription.promocode"),
            id="goto_promocode",
            on_click=lambda c, w, m: m.switch_to(Subscription.PROMOCODE),
        ),
    ),
    *back_main_menu_button,
    IgnoreUpdate(),
    state=Subscription.MAIN,
    getter=subscription_getter,
)

plan = Window(
    Banner(BannerName.SUBSCRIPTION),
    I18nFormat("msg-subscription-plan"),
    Column(
        Select(
            text=I18nFormat("btn-subscription.plan"),
            id=f"{PAYMENT_PREFIX}select_plan",
            item_id_getter=lambda item: item,
            items="plan_id",
            type_factory=int,
            on_click=on_plan_select,
        ),
    ),
    *back_main_menu_button,
    IgnoreUpdate(),
    state=Subscription.PLAN,
    getter=plan_getter,
)


plans = Window(
    Banner(BannerName.SUBSCRIPTION),
    I18nFormat("msg-subscription-plans"),
    Column(
        Select(
            text=Format("{item[name]}"),
            id=f"{PAYMENT_PREFIX}select_plan",
            item_id_getter=lambda item: item["id"],
            items="plans",
            type_factory=int,
            on_click=on_plan_select,
        ),
    ),
    Row(
        SwitchTo(
            text=I18nFormat("btn-back.general"),
            id=f"{PAYMENT_PREFIX}back",
            state=Subscription.MAIN,
        ),
    ),
    *back_main_menu_button,
    IgnoreUpdate(),
    state=Subscription.PLANS,
    getter=plans_getter,
)

duration = Window(
    Banner(BannerName.SUBSCRIPTION),
    I18nFormat("msg-subscription-duration"),
    I18nFormat("msg-plan-sale", F["sale_percent"]),
    Group(
        Select(
            text=I18nFormat(
                "btn-subscription.duration",
                period=F["item"]["period"],
                duration_discount_percent=F["item"]["duration_discount_percent"],
                final_amount=F["item"]["final_amount"],
                discount_percent=F["item"]["discount_percent"],
                original_amount=F["item"]["original_amount"],
                currency=F["item"]["currency"],
            ),
            id=f"{PAYMENT_PREFIX}select_duration",
            item_id_getter=lambda item: item["days"],
            items="durations",
            type_factory=int,
            on_click=on_duration_select,
        ),
        width=2,
    ),
    Row(
        SwitchTo(
            text=I18nFormat("btn-subscription.back-plans"),
            id=f"{PAYMENT_PREFIX}back_plans",
            state=Subscription.PLANS,
            when=~F["only_single_plan"],
        ),
    ),
    *back_main_menu_button,
    IgnoreUpdate(),
    state=Subscription.DURATION,
    getter=duration_getter,
)

payment_method = Window(
    Banner(BannerName.SUBSCRIPTION),
    I18nFormat("msg-subscription-payment-method"),
    I18nFormat("msg-plan-sale", F["sale_percent"]),
    Column(
        Select(
            text=I18nFormat(
                "btn-subscription.payment-method",
                gateway_title=F["item"]["gateway_title"],
                is_recommended=F["item"]["is_recommended"],
                final_amount=F["item"]["final_amount"],
                original_amount=F["item"]["original_amount"],
                discount_percent=F["item"]["discount_percent"],
                currency=F["item"]["currency"],
            ),
            id=f"{PAYMENT_PREFIX}select_payment_method",
            item_id_getter=lambda item: item["option_id"],
            items="payment_methods",
            type_factory=str,
            on_click=on_payment_method_select,
        ),
    ),
    Row(
        Button(
            text=Format("{autopay_method[title]} | {autopay_method[amount]}₽"),
            id="autopay_checkout",
            on_click=on_autopay_checkout,
            when=F["autopay_method"],
        ),
    ),
    SwitchTo(
        I18nFormat("btn-yookassa-autopay-settings"),
        id="yookassa_autopay",
        state=Subscription.YOOKASSA_CONSENT,
        when=F["yookassa_autopay"],
    ),
    Row(
        SwitchTo(
            text=I18nFormat("btn-subscription.back-duration"),
            id=f"{PAYMENT_PREFIX}back",
            state=Subscription.DURATION,
            when=~F["only_single_duration"],
        ),
    ),
    Row(
        SwitchTo(
            text=I18nFormat("btn-subscription.back-plans"),
            id=f"{PAYMENT_PREFIX}back_plans",
            state=Subscription.PLANS,
            when=~F["only_single_plan"],
        ),
    ),
    *back_main_menu_button,
    IgnoreUpdate(),
    state=Subscription.PAYMENT_METHOD,
    getter=payment_method_getter,
)

confirm = Window(
    Banner(BannerName.SUBSCRIPTION),
    I18nFormat("msg-subscription-confirm"),
    I18nFormat("msg-plan-sale", F["sale_percent"]),
    I18nFormat("msg-renew-extra", "renewal_id"),
    I18nFormat("msg-credit-days", F["credit_days"]),
    I18nFormat("msg-change-credit", F["change_credit"]),
    I18nFormat("msg-subscription-payment-markup", F["payment_markup"]),
    Row(
        Url(
            text=I18nFormat("btn-subscription.pay"),
            url=Format("{url}"),
            when=F["url"],
            style=Style(ButtonStyle.SUCCESS),
        ),
        Button(
            text=I18nFormat("btn-subscription.get"),
            id=f"{PAYMENT_PREFIX}get",
            on_click=on_get_subscription,
            when=~F["url"],
            style=Style(ButtonStyle.SUCCESS),
        ),
    ),
    Row(
        SwitchTo(
            text=I18nFormat("btn-subscription.back-payment-method"),
            id=f"{PAYMENT_PREFIX}back_payment_method",
            state=Subscription.PAYMENT_METHOD,
            when=~F["only_single_gateway"] & ~F["is_free"],
        ),
        SwitchTo(
            text=I18nFormat("btn-subscription.back-duration"),
            id=f"{PAYMENT_PREFIX}back_duration",
            state=Subscription.DURATION,
            when=F["only_single_gateway"] & ~F["only_single_duration"] | F["is_free"],
        ),
    ),
    Row(
        SwitchTo(
            text=I18nFormat("btn-subscription.back-plans"),
            id=f"{PAYMENT_PREFIX}back_plans",
            state=Subscription.PLANS,
            when=~F["only_single_plan"],
        ),
    ),
    *back_main_menu_button,
    IgnoreUpdate(),
    state=Subscription.CONFIRM,
    getter=confirm_getter,
)

success_payment = Window(
    Banner(BannerName.SUBSCRIPTION),
    I18nFormat("msg-subscription-success"),
    *connect_buttons,
    *back_main_menu_button,
    IgnoreUpdate(),
    state=Subscription.SUCCESS,
    getter=success_payment_getter,
)

success_trial = Window(
    Banner(BannerName.SUBSCRIPTION),
    I18nFormat("msg-subscription-trial"),
    *connect_buttons,
    *back_main_menu_button,
    IgnoreUpdate(),
    state=Subscription.TRIAL,
    getter=getter_connect,
)

failed = Window(
    Banner(BannerName.SUBSCRIPTION),
    I18nFormat("msg-subscription-failed"),
    *back_main_menu_button,
    IgnoreUpdate(),
    state=Subscription.FAILED,
)

promocode_window = Window(
    Banner(BannerName.PROMOCODE),
    I18nFormat("msg-promocode-input", ~F["has_promo"]),
    I18nFormat(
        "msg-promocode-confirm",
        F["has_promo"],
        promo_code=F["promo_code"],
        reward_type=F["promo_reward_type"],
        reward=F["promo_reward"],
        show_reset_warning=F["show_reset_warning"],
        will_replace_subscription=F["will_replace_subscription"],
    ),
    I18nFormat("msg-promocode-reset-traffic", F["has_promo"] & F["reset_traffic"]),
    MessageInput(on_promocode_input),
    Row(
        Button(
            text=I18nFormat("btn-subscription.promocode-confirm"),
            id="confirm_promo",
            on_click=on_promocode_confirm,
            when=F["has_promo"],
        ),
    ),
    SwitchTo(
        text=I18nFormat("btn-back.general"),
        id="back_main",
        state=Subscription.MAIN,
    ),
    state=Subscription.PROMOCODE,
    getter=getter_promocode,
)

autopay_window = Window(
    Banner(BannerName.SUBSCRIPTION),
    I18nFormat("msg-autopay-settings"),
    I18nFormat("msg-autopay-refresh-error", F["ap_error"]),
    Url(text=I18nFormat("btn-autopay-bind"), url=Format("{ap_url}"), when=F["ap_pending"]),
    Button(
        text=I18nFormat("btn-autopay-enable"),
        id="autopay_enable",
        on_click=on_autopay_enable,
        when=F["ap_can_enable"],
    ),
    Button(
        text=I18nFormat("btn-autopay-disable"),
        id="autopay_disable",
        on_click=on_autopay_cancel,
        when=F["ap_can_cancel"],
    ),
    Button(text=I18nFormat("btn-autopay-refresh"), id="autopay_refresh"),
    SwitchTo(
        text=I18nFormat("btn-autopay-email", has_email=F["ap_has_email"]),
        id="autopay_email",
        state=Subscription.AUTOPAY_EMAIL,
    ),
    SwitchTo(text=I18nFormat("btn-back.general"), id="autopay_back", state=Subscription.MAIN),
    *back_main_menu_button,
    state=Subscription.AUTOPAY,
    getter=autopay_getter,
)

autopay_confirm_window = Window(
    Banner(BannerName.SUBSCRIPTION),
    I18nFormat("msg-autopay-confirm"),
    Button(text=I18nFormat("btn-autopay-create"), id="autopay_create", on_click=on_autopay_create),
    SwitchTo(text=I18nFormat("btn-back.general"), id="autopay_back", state=Subscription.AUTOPAY),
    state=Subscription.AUTOPAY_CONFIRM,
    getter=autopay_confirm_getter,
)

autopay_email_window = Window(
    Banner(BannerName.SUBSCRIPTION),
    I18nFormat("msg-autopay-email"),
    MessageInput(on_autopay_email_input),
    SwitchTo(text=I18nFormat("btn-back.general"), id="autopay_back", state=Subscription.AUTOPAY),
    state=Subscription.AUTOPAY_EMAIL,
)

yookassa_consent_window = Window(
    I18nFormat(
        "msg-yookassa-autopay-consent",
        when=F["yookassa_autopay"],
        price=F["yookassa_autopay"]["price"],
        currency=F["yookassa_autopay"]["currency"],
        days=F["yookassa_autopay"]["days"],
        markup=F["yookassa_autopay"]["markup"],
    ),
    I18nFormat("ntf-yookassa-autopay-unavailable", when=~F["yookassa_autopay"]),
    Button(
        I18nFormat("btn-yookassa-autopay-consent"),
        id="confirm_yookassa_autopay",
        on_click=on_yookassa_autopay_consent,
        when=F["yookassa_autopay"],
    ),
    SwitchTo(I18nFormat("btn-back.general"), id="back", state=Subscription.PAYMENT_METHOD),
    IgnoreUpdate(),
    state=Subscription.YOOKASSA_CONSENT,
    getter=payment_method_getter,
)

yookassa_autopay_window = Window(
    I18nFormat("msg-yookassa-autopay-status", when=F["yookassa_autopay_active"]),
    I18nFormat("ntf-yookassa-autopay-disabled", when=~F["yookassa_autopay_active"]),
    Url(
        I18nFormat("btn-subscription.pay"),
        url=Format("{yookassa_autopay_checkout}"),
        when=F["yookassa_autopay_checkout"],
    ),
    Button(
        I18nFormat("btn-yookassa-autopay-cancel"),
        id="cancel_yookassa_autopay",
        on_click=on_yookassa_autopay_cancel,
        when=F["yookassa_autopay_active"],
    ),
    SwitchTo(I18nFormat("btn-back.general"), id="back", state=Subscription.MAIN),
    IgnoreUpdate(),
    state=Subscription.YOOKASSA_AUTOPAY,
    getter=yookassa_autopay_getter,
)

additional_window = Window(
    I18nFormat("msg-additional", F["can_add"]),
    I18nFormat("msg-limit-reached", ~F["can_add"]),
    I18nFormat("msg-offer-renew", F["can_renew"] & ~F["has_additional"]),
    Button(
        I18nFormat("btn-subscription.renew"),
        id=f"{PAYMENT_PREFIX}{PurchaseType.RENEW}",
        on_click=on_subscription_plans,
        when=F["can_renew"],
    ),
    Button(
        I18nFormat("btn-additional"),
        id="confirm_additional",
        on_click=on_subscription_plans,
        when=F["can_add"],
    ),
    Button(
        I18nFormat("btn-subscription.change"),
        id=f"{PAYMENT_PREFIX}{PurchaseType.CHANGE}",
        on_click=on_subscription_plans,
    ),
    SwitchTo(I18nFormat("btn-back.general"), id="back", state=Subscription.MAIN),
    state=Subscription.ADDITIONAL,
    getter=subscription_getter,
)

connections_window = Window(
    I18nFormat("msg-connections"),
    I18nFormat("msg-no-connections", "no_links"),
    ListGroup(
        Url(text=Format("🚀 {item[title]}"), url=Format("{item[url]}")),
        id="connection_links",
        items="links",
        item_id_getter=lambda item: item["id"],
    ),
    Column(
        Select(
            I18nFormat("btn-renew-extra", title=F["item"]["title"]),
            id="renew_extra",
            items="renewals",
            item_id_getter=lambda item: item["id"],
            type_factory=int,
            on_click=on_renew_additional,
        )
    ),
    SwitchTo(I18nFormat("btn-back.general"), id="back", state=Subscription.MAIN),
    *back_main_menu_button,
    state=Subscription.CONNECTIONS,
    getter=connections_getter,
)

router = Dialog(
    subscription,
    additional_window,
    connections_window,
    autopay_window,
    autopay_confirm_window,
    autopay_email_window,
    yookassa_consent_window,
    yookassa_autopay_window,
    promocode_window,
    plan,
    plans,
    duration,
    payment_method,
    confirm,
    success_payment,
    success_trial,
    failed,
    on_start=on_subscription_start,
)
