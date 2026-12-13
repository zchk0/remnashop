import re
from datetime import date
from decimal import Decimal, InvalidOperation
from time import strptime

from adaptix import Retort
from aiogram.types import CallbackQuery, Message
from aiogram_dialog import DialogManager, ShowMode, StartMode
from aiogram_dialog.widgets.input import MessageInput
from aiogram_dialog.widgets.kbd import Button
from dishka import FromDishka
from dishka.integrations.aiogram_dialog import inject

from src.application.common import Notifier, TranslatorRunner
from src.application.common.dao import PromocodeDao
from src.application.common.policy import Permission, PermissionPolicy
from src.application.dto import AdLinkDto
from src.application.use_cases.ad_link.commands.manage import (
    CreateAdLink,
    CreateAdLinkDto,
    DeleteAdLink,
    UpdateAdLink,
    UpdateAdLinkDto,
    validate_finances,
)
from src.application.use_cases.ad_link.queries.generate import GenerateAdLinkCode
from src.application.use_cases.ad_link.queries.list import GetAdLinks
from src.core.constants import USER_KEY
from src.core.enums import Currency
from src.telegram.states import RemnashopAdvertising
from src.telegram.utils import is_double_click


@inject
async def on_link_create(
    callback: CallbackQuery,
    widget: Button,
    dialog_manager: DialogManager,
    retort: FromDishka[Retort],
    i18n: FromDishka[TranslatorRunner],
    generate_code: FromDishka[GenerateAdLinkCode],
) -> None:
    user = dialog_manager.middleware_data[USER_KEY]
    dialog_manager.dialog_data.pop("saved_link", None)
    code = await generate_code(user)
    link = AdLinkDto(name=i18n.get("ad-link-default-name"), code=code)
    dialog_manager.dialog_data[AdLinkDto.__name__] = retort.dump(link)
    await dialog_manager.switch_to(RemnashopAdvertising.CONFIGURATOR)


@inject
async def on_link_select(
    callback: CallbackQuery,
    widget: Button,
    dialog_manager: DialogManager,
    get_ad_links: FromDishka[GetAdLinks],
    retort: FromDishka[Retort],
) -> None:
    link_id = int(dialog_manager.item_id)  # type: ignore[attr-defined]
    user = dialog_manager.middleware_data[USER_KEY]
    links = await get_ad_links(user)
    link = next((lnk for lnk in links if lnk.id == link_id), None)
    if link is None:
        return
    dialog_manager.dialog_data["saved_link"] = retort.dump(link)
    dialog_manager.dialog_data[AdLinkDto.__name__] = retort.dump(link)
    await dialog_manager.switch_to(RemnashopAdvertising.CONFIGURATOR)


@inject
async def on_active_toggle(
    callback: CallbackQuery,
    widget: Button,
    dialog_manager: DialogManager,
    retort: FromDishka[Retort],
) -> None:
    raw = dialog_manager.dialog_data.get(AdLinkDto.__name__)
    if not raw:
        return
    link = retort.load(raw, AdLinkDto)
    if widget.widget_id == "allow_bot":
        link.allow_bot = not link.allow_bot
    elif widget.widget_id == "allow_webcabinet":
        link.allow_webcabinet = not link.allow_webcabinet
    else:
        link.is_active = not link.is_active
    dialog_manager.dialog_data[AdLinkDto.__name__] = retort.dump(link)


@inject
async def on_name_input(
    message: Message,
    widget: MessageInput,
    dialog_manager: DialogManager,
    retort: FromDishka[Retort],
    notifier: FromDishka[Notifier],
) -> None:
    dialog_manager.show_mode = ShowMode.EDIT
    user = dialog_manager.middleware_data[USER_KEY]

    if not message.text or not message.text.strip():
        await notifier.notify_user(user, i18n_key="ntf-common.invalid-value")
        return

    raw = dialog_manager.dialog_data.get(AdLinkDto.__name__)
    link = retort.load(raw, AdLinkDto) if raw else AdLinkDto(name="", code="")
    link.name = message.text.strip()
    dialog_manager.dialog_data[AdLinkDto.__name__] = retort.dump(link)
    await dialog_manager.switch_to(RemnashopAdvertising.CONFIGURATOR)


@inject
async def on_code_regenerate(
    callback: CallbackQuery,
    widget: Button,
    dialog_manager: DialogManager,
    retort: FromDishka[Retort],
    generate_code: FromDishka[GenerateAdLinkCode],
) -> None:
    user = dialog_manager.middleware_data[USER_KEY]
    raw = dialog_manager.dialog_data.get(AdLinkDto.__name__)
    link = retort.load(raw, AdLinkDto) if raw else AdLinkDto(name="", code="")
    link.code = await generate_code(user)
    dialog_manager.dialog_data[AdLinkDto.__name__] = retort.dump(link)


@inject
async def on_code_input(
    message: Message,
    widget: MessageInput,
    dialog_manager: DialogManager,
    retort: FromDishka[Retort],
    notifier: FromDishka[Notifier],
) -> None:
    dialog_manager.show_mode = ShowMode.EDIT
    user = dialog_manager.middleware_data[USER_KEY]

    code = (message.text or "").strip()
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,61}", code):
        await notifier.notify_user(user, i18n_key="ntf-common.invalid-value")
        return

    raw = dialog_manager.dialog_data.get(AdLinkDto.__name__)
    link = retort.load(raw, AdLinkDto) if raw else AdLinkDto(name="", code="")
    link.code = code
    dialog_manager.dialog_data[AdLinkDto.__name__] = retort.dump(link)
    await dialog_manager.switch_to(RemnashopAdvertising.CONFIGURATOR)


@inject
async def on_link_confirm(
    callback: CallbackQuery,
    widget: Button,
    dialog_manager: DialogManager,
    retort: FromDishka[Retort],
    notifier: FromDishka[Notifier],
    create_ad_link: FromDishka[CreateAdLink],
    update_ad_link: FromDishka[UpdateAdLink],
) -> None:
    user = dialog_manager.middleware_data[USER_KEY]
    raw = dialog_manager.dialog_data.get(AdLinkDto.__name__)
    if not raw:
        return
    link = retort.load(raw, AdLinkDto)

    if not link.name or len(link.name) > 128:
        await notifier.notify_user(user, i18n_key="ntf-common.invalid-value")
        return

    if not is_double_click(dialog_manager, key=f"ad_link_confirm_{link.id}", cooldown=10):
        await notifier.notify_user(user, i18n_key="ntf-common.double-click-confirm")
        return

    try:
        if link.id:
            saved = dialog_manager.dialog_data.get("saved_link")
            if not saved:
                raise ValueError("Reopen the campaign")
            original = retort.load(saved, AdLinkDto)
            # Only send edited fields. Unchanged promo assignments require no promo permission.
            for field in (
                "name",
                "code",
                "is_active",
                "allow_bot",
                "allow_webcabinet",
                "promocode_id",
                "cost",
                "cost_currency",
                "revenue_share_percent",
            ):
                setattr(original, field, getattr(link, field))
            if not await update_ad_link(user, UpdateAdLinkDto(link=original)):
                raise ValueError("Campaign no longer exists")
            i18n_key = "ntf-ad-link.updated"
        else:
            result = await create_ad_link(
                user,
                CreateAdLinkDto(
                    cost=link.cost,
                    cost_currency=link.cost_currency,
                    revenue_share_percent=link.revenue_share_percent,
                    name=link.name,
                    code=link.code or None,
                    promocode_id=link.promocode_id,
                    allow_bot=link.allow_bot,
                    allow_webcabinet=link.allow_webcabinet,
                    is_active=link.is_active,
                ),
            )
            dialog_manager.dialog_data[AdLinkDto.__name__] = retort.dump(result)
            i18n_key = "ntf-ad-link.created"
    except ValueError:
        await notifier.notify_user(user, i18n_key="ntf-common.invalid-value")
        return

    await notifier.notify_user(user, i18n_key=i18n_key)
    await dialog_manager.start(state=RemnashopAdvertising.MAIN, mode=StartMode.RESET_STACK)


@inject
async def on_link_delete(
    callback: CallbackQuery,
    widget: Button,
    dialog_manager: DialogManager,
    retort: FromDishka[Retort],
    notifier: FromDishka[Notifier],
    delete_ad_link: FromDishka[DeleteAdLink],
) -> None:
    user = dialog_manager.middleware_data[USER_KEY]
    raw = dialog_manager.dialog_data.get(AdLinkDto.__name__)
    if not raw:
        return
    link = retort.load(raw, AdLinkDto)

    if is_double_click(dialog_manager, key=f"ad_link_delete_{link.id}", cooldown=10):
        if not await delete_ad_link(user, link.id):
            await notifier.notify_user(user, i18n_key="ntf-ad-link.pause-first")
            return
        dialog_manager.dialog_data.pop(AdLinkDto.__name__, None)
        await notifier.notify_user(user, i18n_key="ntf-ad-link.deleted")
        await dialog_manager.start(state=RemnashopAdvertising.MAIN, mode=StartMode.RESET_STACK)
        return

    await notifier.notify_user(user, i18n_key="ntf-ad-confirm-delete")


@inject
async def on_offer_input(
    message: Message,
    widget: MessageInput,
    dialog_manager: DialogManager,
    retort: FromDishka[Retort],
    notifier: FromDishka[Notifier],
    promos: FromDishka[PromocodeDao],
) -> None:
    if not PermissionPolicy.has_permission(
        dialog_manager.middleware_data[USER_KEY], Permission.MANAGE_PROMOCODE
    ):
        return
    link = retort.load(dialog_manager.dialog_data[AdLinkDto.__name__], AdLinkDto)
    raw = (message.text or "").strip().upper()
    if raw == "-":
        link.promocode_id = None
    else:
        promo = await promos.get_by_code(raw)
        if not promo or not promo.is_active or promo.deleted_at or promo.yearly_reward_key:
            await notifier.notify_user(
                dialog_manager.middleware_data[USER_KEY], i18n_key="ntf-common.invalid-value"
            )
            return
        link.promocode_id = promo.id
    dialog_manager.dialog_data[AdLinkDto.__name__] = retort.dump(link)
    dialog_manager.show_mode = ShowMode.DELETE_AND_SEND


@inject
async def on_finance_input(
    message: Message,
    widget: MessageInput,
    dialog_manager: DialogManager,
    retort: FromDishka[Retort],
    notifier: FromDishka[Notifier],
) -> None:
    dialog_manager.show_mode = ShowMode.EDIT
    try:
        amount, unit, percent = (message.text or "").replace(",", ".").split()
        cost, share = Decimal(amount), Decimal(percent.removesuffix("%"))
        currency = Currency(unit.upper())
        validate_finances(cost, share)
    except (ValueError, InvalidOperation):
        await notifier.notify_user(
            dialog_manager.middleware_data[USER_KEY], i18n_key="ntf-common.invalid-value"
        )
        return
    link = retort.load(dialog_manager.dialog_data[AdLinkDto.__name__], AdLinkDto)
    link.cost, link.cost_currency, link.revenue_share_percent = cost, currency, share
    dialog_manager.dialog_data[AdLinkDto.__name__] = retort.dump(link)
    await dialog_manager.switch_to(RemnashopAdvertising.CONFIGURATOR)


@inject
async def on_period_input(
    message: Message,
    widget: MessageInput,
    dialog_manager: DialogManager,
    notifier: FromDishka[Notifier],
) -> None:
    dialog_manager.show_mode = ShowMode.EDIT
    try:
        start, end = [
            date(*strptime(part, "%d.%m.%Y")[:3]) for part in (message.text or "").split()
        ]
        if start > end or start.year <= 1 or end.year >= 9999:
            raise ValueError
    except ValueError:
        await notifier.notify_user(
            dialog_manager.middleware_data[USER_KEY], i18n_key="ntf-common.invalid-value"
        )
        return
    dialog_manager.dialog_data["period"] = [start.isoformat(), end.isoformat()]
    await dialog_manager.switch_to(RemnashopAdvertising.PAYOUT)
