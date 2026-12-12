import struct
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from aiogram.enums import ContentType
from aiogram.types import CallbackQuery, Chat, Message, ReplyKeyboardRemove, User

from src.application.common import Notifier, TranslatorRunner
from src.application.common.dao import PaymentGatewayDao, SettingsDao, SubscriptionDao
from src.application.dto import MenuButtonDto, SettingsDto, TelegramUserDto, UserDto
from src.application.use_cases.misc.queries.menu import GetMenuData
from src.application.use_cases.plan.queries.match import MatchPlan
from src.application.use_cases.user.commands.reset_bot_menu import ResetBotMenuForUser
from src.application.use_cases.user.queries.plans import GetAvailablePlans
from src.core.config import AppConfig
from src.core.constants import (
    BROADCAST_SECTION_PREFIX,
    CONFIG_KEY,
    CONTAINER_KEY,
    INLINE_QUERY_INVITE,
    USER_KEY,
)
from src.core.enums import BannerName, Locale, Role
from src.infrastructure.di.providers.retort import RetortProvider
from src.telegram.keyboards import get_broadcast_buttons
from src.telegram.routers.dashboard.remnashop.menu_editor.emoji import (
    on_emoji_input,
    on_emoji_select,
)
from src.telegram.routers.extra.section_links import router as sections_router
from src.telegram.routers.menu.handlers import router as menu_router
from src.telegram.states import MainMenu, RemnashopMenuEditor, Subscription
from src.telegram.widgets.banner import Banner, get_banner
from src.telegram.widgets.tg_emoji import extract_tg_emoji


def box(kind, data):
    return struct.pack(">I4s", 8 + len(data), kind) + data


def mp4(profile=100, audio=False):
    header = bytearray(84)
    struct.pack_into(">i", header, 40, 65536)
    struct.pack_into(">II", header, 76, 640 << 16, 360 << 16)
    sample = box(b"avc1", bytes(78) + box(b"avcC", b"\x01" + bytes([profile])))
    codec = box(b"minf", box(b"stbl", box(b"stsd", bytes(4) + struct.pack(">I", 1) + sample)))
    video = box(
        b"trak", box(b"tkhd", header) + box(b"mdia", box(b"hdlr", bytes(8) + b"vide") + codec)
    )
    sound = box(b"trak", box(b"mdia", box(b"hdlr", bytes(8) + b"soun"))) if audio else b""
    movie = box(b"mvhd", bytes(12) + struct.pack(">II", 1000, 4000))
    return box(b"ftyp", b"isom" + bytes(4)) + box(b"moov", movie + video + sound)


@pytest.mark.parametrize("profile,audio", [(100, False), (110, False), (100, True)])
async def test_mp4_banner_requires_h264_without_audio(tmp_path, profile, audio):
    (tmp_path / "ru").mkdir()
    animation = tmp_path / "ru" / "menu.mp4"
    animation.write_bytes(mp4(profile, audio))
    fallback = tmp_path / "default.jpg"
    fallback.touch()
    args = (tmp_path, tmp_path, BannerName.MENU, Locale.RU, Locale.RU)
    if audio or profile != 100:
        assert get_banner(*args) == (fallback, ContentType.PHOTO)
        return
    assert get_banner(*args) == (animation, ContentType.ANIMATION)
    manager = SimpleNamespace(
        middleware_data={
            USER_KEY: TelegramUserDto(id=1, telegram_id=1, name="User", language=Locale.RU),
            CONFIG_KEY: SimpleNamespace(
                banners_dir=tmp_path, default_banners_dir=tmp_path, default_locale=Locale.RU
            ),
        }
    )
    media = await Banner(BannerName.MENU)._render_media({}, manager)
    assert media.kwargs == {"width": 640, "height": 360, "duration": 4}


@pytest.mark.parametrize(
    "payload", ["buy", "sub", "renew", "devices", "referrals", "promocode", "terms"]
)
async def test_section_link_filter_recognizes_upstream_payloads(payload):
    command_filter = sections_router.message.handlers[0].filters[0].callback
    message = Message(
        message_id=1,
        date=datetime.now(UTC),
        chat=Chat(id=1, type="private"),
        text=f"/start {payload}",
    )
    assert await command_filter(message, Mock())
    for old in ("buy_123_30", "plan_abc", "invite", "ref_abc", "ad_abc", "promo", "promo_TEST"):
        assert not await command_filter(
            message.model_copy(update={"text": f"/start {old}"}), Mock()
        )


async def dispatch_start(router, text, dependencies):
    message = Message(
        message_id=1,
        date=datetime.now(UTC),
        chat=Chat(id=1, type="private"),
        text=text,
    )
    manager = SimpleNamespace(start=AsyncMock())
    container = SimpleNamespace(get=AsyncMock(side_effect=lambda dep, **kw: dependencies[dep]))
    await router.message.trigger(
        message,
        bot=Mock(),
        user=TelegramUserDto(id=1, telegram_id=1, name="User"),
        dialog_manager=manager,
        **{CONTAINER_KEY: container},
    )
    return manager.start


@pytest.mark.parametrize(
    "section, subscription, state, data",
    [
        ("buy", None, Subscription.PLANS, {"purchase_type": "NEW"}),
        (
            "renew",
            SimpleNamespace(is_trial=False, is_unlimited=False, plan_snapshot=Mock()),
            Subscription.PLAN,
            {"plan_id": 17},
        ),
        ("devices", None, Subscription.MAIN, None),
        ("devices", SimpleNamespace(is_active=True), MainMenu.DEVICES, None),
    ],
)
async def test_section_link_starts_eligible_view(section, subscription, state, data):
    dependencies = {
        SubscriptionDao: SimpleNamespace(get_current=AsyncMock(return_value=subscription)),
        SettingsDao: SimpleNamespace(get=AsyncMock(return_value=SettingsDto())),
        PaymentGatewayDao: SimpleNamespace(
            get_active=AsyncMock(return_value=[SimpleNamespace(available_in=lambda _: True)])
        ),
        GetAvailablePlans: SimpleNamespace(system=AsyncMock(return_value=[SimpleNamespace(id=17)])),
        Notifier: Mock(),
        MatchPlan: SimpleNamespace(
            system=AsyncMock(return_value=SimpleNamespace(id=17, renewable=True))
        ),
    }
    start = await dispatch_start(sections_router, f"/start {section}", dependencies)
    start.assert_awaited_once()
    assert start.await_args.args == (state,)
    assert start.await_args.kwargs["data"] == data


@pytest.mark.parametrize(
    "trial, unlimited, state, data",
    [
        (False, False, Subscription.PLAN, {"plan_id": 17}),
        (False, True, Subscription.MAIN, None),
        (True, False, Subscription.PLANS, {"purchase_type": "CHANGE"}),
    ],
)
async def test_broadcast_renew_button_uses_the_section_flow(
    monkeypatch, trial, unlimited, state, data
):
    subscription = SimpleNamespace(is_trial=trial, is_unlimited=unlimited, plan_snapshot=Mock())
    dependencies = {
        SubscriptionDao: SimpleNamespace(get_current=AsyncMock(return_value=subscription)),
        SettingsDao: SimpleNamespace(get=AsyncMock(return_value=SettingsDto())),
        PaymentGatewayDao: SimpleNamespace(
            get_active=AsyncMock(return_value=[SimpleNamespace(available_in=lambda _: True)])
        ),
        GetAvailablePlans: SimpleNamespace(system=AsyncMock(return_value=[SimpleNamespace(id=17)])),
        Notifier: Mock(),
        MatchPlan: SimpleNamespace(
            system=AsyncMock(return_value=SimpleNamespace(id=17, renewable=True))
        ),
    }
    user = TelegramUserDto(id=4, telegram_id=23, name="User")
    callback = CallbackQuery(
        id="button",
        from_user=User(id=23, first_name="User", is_bot=False),
        chat_instance="chat",
        data=f"{BROADCAST_SECTION_PREFIX}renew",
        message=Message(message_id=7, date=datetime.now(UTC), chat=Chat(id=23, type="private")),
    )
    manager = SimpleNamespace(start=AsyncMock())
    dialog_manager = SimpleNamespace(bg=Mock(return_value=manager))
    container = SimpleNamespace(get=AsyncMock(side_effect=lambda dep, **kw: dependencies[dep]))
    answer = AsyncMock()
    monkeypatch.setattr(CallbackQuery, "answer", answer)
    await sections_router.callback_query.trigger(
        callback, user=user, dialog_manager=dialog_manager, **{CONTAINER_KEY: container}
    )
    answer.assert_awaited_once()
    dialog_manager.bg.assert_called_once_with(user_id=23, chat_id=23)
    assert manager.start.await_args.args == (state,)
    assert manager.start.await_args.kwargs["data"] == data


@pytest.mark.parametrize("enabled", [True, False])
async def test_start_removes_reply_keyboard_only_when_enabled(enabled, monkeypatch):
    answer = AsyncMock()
    monkeypatch.setattr(Message, "answer", answer)
    dependencies = {
        AppConfig: SimpleNamespace(bot=SimpleNamespace(remove_reply_keyboard=enabled)),
        TranslatorRunner: SimpleNamespace(get=lambda key: key),
    }
    start = await dispatch_start(menu_router, "/start", dependencies)
    if enabled:
        assert isinstance(answer.await_args.kwargs["reply_markup"], ReplyKeyboardRemove)
    else:
        answer.assert_not_awaited()
    start.assert_awaited_once()
    assert start.await_args.kwargs["state"] == MainMenu.MAIN


async def test_support_can_reset_linked_customers_menu():
    actor = UserDto(id=1, telegram_id=1, name="Admin", role=Role.ADMIN)
    target = UserDto(id=2, telegram_id=10, name="Customer")
    dao = SimpleNamespace(get_by_id=AsyncMock(return_value=target))
    redirect = SimpleNamespace(to_main_menu=AsyncMock())
    reset = ResetBotMenuForUser(dao, redirect)
    await reset(actor, target.id)
    redirect.to_main_menu.assert_awaited_once_with(target.telegram_id)
    for field in ("is_blocked", "is_bot_blocked"):
        setattr(target, field, True)
        with pytest.raises(ValueError):
            await reset(actor, target.id)
        setattr(target, field, False)
    target.telegram_id = None
    with pytest.raises(ValueError):
        await reset(actor, target.id)
    redirect.to_main_menu.assert_awaited_once()


async def test_pick_premium_emoji_pack_without_replacing_localized_label():
    retort = RetortProvider().get_retort()
    button = MenuButtonDto(index=1, text="btn-test", is_active=True, required_role=Role.ADMIN)
    manager = SimpleNamespace(
        middleware_data={
            USER_KEY: TelegramUserDto(id=1, telegram_id=1, name="Owner", role=Role.OWNER)
        },
        dialog_data={"button": retort.dump(button)},
        switch_to=AsyncMock(),
    )
    sticker = SimpleNamespace(custom_emoji_id="123456789", emoji="\U0001f680")
    bot = SimpleNamespace(
        get_sticker_set=AsyncMock(
            return_value=SimpleNamespace(sticker_type="custom_emoji", stickers=[sticker])
        )
    )
    notifier = SimpleNamespace(notify_user=AsyncMock())
    await on_emoji_input.__dishka_orig_func__(
        SimpleNamespace(text="https://t.me/addemoji/MyPack", entities=[]),
        Mock(),
        manager,
        bot,
        retort,
        notifier,
    )
    bot.get_sticker_set.assert_awaited_once_with("MyPack")
    manager.switch_to.assert_awaited_once_with(RemnashopMenuEditor.EMOJI_PACK)
    await on_emoji_select.__dishka_orig_func__(
        SimpleNamespace(answer=AsyncMock()),
        Mock(),
        manager,
        sticker.custom_emoji_id,
        retort,
    )
    saved = retort.load(manager.dialog_data["button"], MenuButtonDto)
    assert saved.text == button.text
    settings = SettingsDto()
    settings.menu.buttons = [saved]
    service = GetMenuData(
        Mock(),
        SimpleNamespace(get=AsyncMock(return_value=settings)),
        SimpleNamespace(get_current=AsyncMock(return_value=None)),
        SimpleNamespace(get_referral_url=AsyncMock(return_value="https://t.me/bot")),
        SimpleNamespace(get=lambda _: "Localized"),
        SimpleNamespace(system=AsyncMock(return_value=None)),
        Mock(),
    )
    owner = await service(UserDto(id=1, name="Owner", role=Role.OWNER))
    member = await service(UserDto(id=2, name="Member", role=Role.USER))
    assert extract_tg_emoji(owner.custom_buttons[0].text) == ("Localized", sticker.custom_emoji_id)
    assert not member.custom_buttons


def test_share_and_close_broadcast_buttons():
    buttons = get_broadcast_buttons("https://t.me/support", is_referral_enable=True)
    assert buttons[-2].switch_inline_query_chosen_chat.query == INLINE_QUERY_INVITE
    assert buttons[-1].callback_data
    disabled = get_broadcast_buttons("https://t.me/support", is_referral_enable=False)
    assert all(button.switch_inline_query_chosen_chat is None for button in disabled)
