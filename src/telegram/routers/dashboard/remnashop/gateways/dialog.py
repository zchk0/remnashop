from aiogram.enums import ContentType
from aiogram_dialog import Dialog, StartMode, Window
from aiogram_dialog.widgets.input import MessageInput
from aiogram_dialog.widgets.text import Format
from magic_filter import F

from src.core.enums import BannerName, Currency
from src.telegram.keyboards import main_menu_button
from src.telegram.states import DashboardRemnashop, RemnashopGateways
from src.telegram.widgets import Banner, I18nFormat, IgnoreUpdate
from src.telegram.widgets.kbd import (
    Button,
    Column,
    CopyText,
    Group,
    ListGroup,
    Row,
    ScrollingGroup,
    Select,
    Start,
    SwitchTo,
)

from .checkout import (
    gateway_markups_getter,
    on_gateway_markups_input,
    on_payment_markups_toggle,
    on_recommendation_clear,
    on_recommended_method_select,
    recommendation_getter,
)
from .getters import (
    currency_getter,
    field_getter,
    gateway_getter,
    gateways_getter,
    placement_getter,
)
from .handlers import (
    on_active_toggle,
    on_autopay_toggle,
    on_default_currency_select,
    on_field_input,
    on_field_reset,
    on_field_select,
    on_gateway_move,
    on_gateway_select,
    on_gateway_test,
)
from .rivara_methods import (
    on_rivara_method_name_input,
    on_rivara_method_name_reset,
    on_rivara_method_select,
    on_rivara_method_toggle,
    rivara_methods_getter,
)

gateways = Window(
    Banner(BannerName.DASHBOARD),
    I18nFormat("msg-gateways-main"),
    ScrollingGroup(
        ListGroup(
            Row(
                Button(
                    text=I18nFormat("btn-gateway.title", gateway_type=F["item"]["gateway_type"]),
                    id="select_gateway",
                    on_click=on_gateway_select,
                ),
                Button(
                    text=I18nFormat("btn-gateway.test"),
                    id="test_gateway",
                    on_click=on_gateway_test,
                ),
                Button(
                    text=I18nFormat("btn-gateway.active-toggle", is_active=F["item"]["is_active"]),
                    id="active_toggle",
                    on_click=on_active_toggle,
                ),
            ),
            id="gateways_list",
            item_id_getter=lambda item: item["id"],
            items="gateways",
        ),
        id="scroll",
        width=3,
        height=7,
        hide_on_single_page=True,
    ),
    Row(
        SwitchTo(
            text=I18nFormat("btn-gateway.placement"),
            id="placement",
            state=RemnashopGateways.PLACEMENT,
        ),
    ),
    SwitchTo(
        I18nFormat("btn-gateway-recommended"),
        id="recommended",
        state=RemnashopGateways.RECOMMENDED,
    ),
    Button(
        I18nFormat("btn-gateway-markups-toggle", enabled=F["payment_markups_enabled"]),
        id="toggle_markups",
        on_click=on_payment_markups_toggle,
    ),
    Row(
        SwitchTo(
            text=I18nFormat("btn-gateway.default-currency"),
            id="default_currency",
            state=RemnashopGateways.CURRENCY,
        ),
    ),
    Row(
        Start(
            text=I18nFormat("btn-back.general"),
            id="back",
            state=DashboardRemnashop.MAIN,
            mode=StartMode.RESET_STACK,
        ),
        *main_menu_button,
    ),
    IgnoreUpdate(),
    state=RemnashopGateways.MAIN,
    getter=gateways_getter,
)

gateway_settings = Window(
    Banner(BannerName.DASHBOARD),
    I18nFormat("msg-gateways-settings", gateway_type=F["gateway_type"]),
    I18nFormat("msg-gateways-autopay-note", F["has_autopay"]),
    SwitchTo(I18nFormat("btn-gateway-markups"), id="markups", state=RemnashopGateways.MARKUPS),
    SwitchTo(
        text=I18nFormat("btn-rivara-methods"),
        id="rivara_methods",
        state=RemnashopGateways.RIVARA_METHODS,
        when=F["is_rivara"],
    ),
    Row(
        Button(
            text=I18nFormat("btn-gateway-autopay-toggle", enabled=F["autopay_enabled"]),
            id="autopay_toggle",
            on_click=on_autopay_toggle,
            when=F["has_autopay"],
        ),
    ),
    Row(
        Select(
            text=I18nFormat("btn-gateway.display-name"),
            id="display_name_setting",
            item_id_getter=lambda item: item["field"],
            items="display_name_field",
            type_factory=str,
            on_click=on_field_select,
        ),
    ),
    Group(
        Select(
            text=I18nFormat(
                "btn-gateway.setting",
                field=F["item"]["field"].upper(),
            ),
            id="setting",
            item_id_getter=lambda item: item["field"],
            items="settings",
            type_factory=str,
            on_click=on_field_select,
        ),
        width=2,
    ),
    Row(
        CopyText(
            text=I18nFormat("btn-gateway.webhook-copy"),
            copy_text=Format("{webhook}"),
        ),
        when=F["requires_webhook"],
    ),
    Row(
        SwitchTo(
            text=I18nFormat("btn-back.general"),
            id="back",
            state=RemnashopGateways.MAIN,
        ),
    ),
    IgnoreUpdate(),
    state=RemnashopGateways.SETTINGS,
    getter=gateway_getter,
)

gateway_field = Window(
    Banner(BannerName.DASHBOARD),
    I18nFormat("msg-gateways-field", gateway_type=F["gateway_type"]),
    Row(
        Button(
            text=I18nFormat("btn-gateway.field-reset"),
            id="field_reset",
            on_click=on_field_reset,
            when=~F["is_empty"],
        ),
    ),
    Row(
        SwitchTo(
            text=I18nFormat("btn-back.general"),
            id="back",
            state=RemnashopGateways.SETTINGS,
        ),
    ),
    MessageInput(func=on_field_input),
    IgnoreUpdate(),
    state=RemnashopGateways.FIELD,
    getter=field_getter,
)

default_currency = Window(
    Banner(BannerName.DASHBOARD),
    I18nFormat("msg-gateways-default-currency"),
    Column(
        Select(
            text=I18nFormat(
                "btn-gateway.default-currency-choice",
                symbol=F["item"]["symbol"],
                currency=F["item"]["currency"],
                enabled=F["item"]["enabled"],
            ),
            id="currency",
            item_id_getter=lambda item: item["currency"],
            items="currency_list",
            type_factory=Currency,
            on_click=on_default_currency_select,
        ),
    ),
    Row(
        SwitchTo(
            text=I18nFormat("btn-back.general"),
            id="back",
            state=RemnashopGateways.MAIN,
        ),
    ),
    IgnoreUpdate(),
    state=RemnashopGateways.CURRENCY,
    getter=currency_getter,
)

placement = Window(
    Banner(BannerName.DASHBOARD),
    I18nFormat("msg-gateways-placement"),
    ListGroup(
        Row(
            Button(
                text=I18nFormat("btn-gateway.title", gateway_type=F["item"]["gateway_type"]),
                id="gateway",
            ),
            Button(
                text=Format("🔼"),
                id="move",
                on_click=on_gateway_move,
            ),
        ),
        id="gateways_list",
        item_id_getter=lambda item: item["id"],
        items="gateways",
    ),
    Row(
        SwitchTo(
            text=I18nFormat("btn-back.general"),
            id="back",
            state=RemnashopGateways.MAIN,
        ),
    ),
    IgnoreUpdate(),
    state=RemnashopGateways.PLACEMENT,
    getter=placement_getter,
)

rivara_methods = Window(
    Banner(BannerName.DASHBOARD),
    I18nFormat("msg-rivara-methods"),
    Column(
        Select(
            text=Format("{item[status]} {item[title]}"),
            id="rivara_method",
            item_id_getter=lambda item: item["id"],
            items="methods",
            type_factory=str,
            on_click=on_rivara_method_select,
        ),
    ),
    SwitchTo(text=I18nFormat("btn-back.general"), id="back", state=RemnashopGateways.SETTINGS),
    IgnoreUpdate(),
    state=RemnashopGateways.RIVARA_METHODS,
    getter=rivara_methods_getter,
)

rivara_method = Window(
    Banner(BannerName.DASHBOARD),
    I18nFormat("msg-rivara-method"),
    Button(
        text=I18nFormat("btn-rivara-method-toggle"),
        id="rivara_method_toggle",
        on_click=on_rivara_method_toggle,
    ),
    SwitchTo(
        text=I18nFormat("btn-gateway.display-name"),
        id="rivara_method_name",
        state=RemnashopGateways.RIVARA_METHOD_NAME,
    ),
    SwitchTo(
        text=I18nFormat("btn-back.general"), id="back", state=RemnashopGateways.RIVARA_METHODS
    ),
    IgnoreUpdate(),
    state=RemnashopGateways.RIVARA_METHOD,
    getter=rivara_methods_getter,
)

rivara_method_name = Window(
    Banner(BannerName.DASHBOARD),
    I18nFormat("msg-rivara-method-name"),
    MessageInput(on_rivara_method_name_input),
    Button(
        text=I18nFormat("btn-gateway.field-reset"),
        id="rivara_name_reset",
        on_click=on_rivara_method_name_reset,
    ),
    SwitchTo(text=I18nFormat("btn-back.general"), id="back", state=RemnashopGateways.RIVARA_METHOD),
    IgnoreUpdate(),
    state=RemnashopGateways.RIVARA_METHOD_NAME,
    getter=rivara_methods_getter,
)

recommended = Window(
    Banner(BannerName.DASHBOARD),
    I18nFormat("msg-gateways-recommended"),
    ScrollingGroup(
        Select(
            I18nFormat(
                "btn-gateway-recommendation-item",
                title=F["item"]["title"],
                selected=F["item"]["selected"],
            ),
            id="rec",
            item_id_getter=lambda item: item["id"],
            items="recommendation_methods",
            type_factory=str,
            on_click=on_recommended_method_select,
        ),
        id="scroll",
        width=1,
        height=8,
        hide_on_single_page=True,
    ),
    Button(
        I18nFormat("btn-gateway-recommendation-clear"),
        id="clear",
        on_click=on_recommendation_clear,
        when=F["has_recommendation"],
    ),
    SwitchTo(I18nFormat("btn-back.general"), id="back", state=RemnashopGateways.MAIN),
    IgnoreUpdate(),
    state=RemnashopGateways.RECOMMENDED,
    getter=recommendation_getter,
)

markups = Window(
    Banner(BannerName.DASHBOARD),
    I18nFormat("msg-gateways-markups"),
    MessageInput(on_gateway_markups_input, content_types=[ContentType.TEXT]),
    SwitchTo(I18nFormat("btn-back.general"), id="back", state=RemnashopGateways.SETTINGS),
    IgnoreUpdate(),
    state=RemnashopGateways.MARKUPS,
    getter=gateway_markups_getter,
)

router = Dialog(
    gateways,
    gateway_settings,
    gateway_field,
    default_currency,
    placement,
    recommended,
    markups,
    rivara_methods,
    rivara_method,
    rivara_method_name,
)
