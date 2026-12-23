from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiogram_dialog import StartMode

from app.core.enums import Locale
from app.modules.tobevpn import DeviceSignInOutcome
from app.modules.tobevpn.dto import DeviceSignInDto
from app.telegram.device_start import _TEXTS, device_start
from app.telegram.i18n import build_translator_hub
from app.telegram.states import MainMenu, TrialCheck

_ASSETS = Path(__file__).parents[2] / "assets" / "translations"


def _runner(locale):
    ftl = (_ASSETS / locale.value.lower() / "menu.ftl").read_text(encoding="utf-8")
    return build_translator_hub([locale], {locale: ftl}, locale).get_translator_by_locale(locale)


def _message(text="/start abc-DEF_1", chat="private", sender=9, is_bot=False):
    return SimpleNamespace(
        text=text,
        chat=SimpleNamespace(type=chat),
        from_user=SimpleNamespace(id=sender, is_bot=is_bot),
        answer=AsyncMock(),
    )


async def _start(message, outcome=DeviceSignInOutcome.DONE, *, blocked=False, locale=Locale.RU):
    user = SimpleNamespace(telegram_id=9, is_blocked=blocked)
    manager = MagicMock(start=AsyncMock())
    confirm = AsyncMock(return_value=DeviceSignInDto(outcome=outcome, device_limit=3))
    answered = await device_start(message, user, manager, confirm, _runner(locale))
    return answered, confirm, manager


@pytest.mark.parametrize("locale", [Locale.RU, Locale.EN])
@pytest.mark.parametrize("outcome", [*_TEXTS])
async def test_every_outcome_is_answered(outcome, locale):
    message = _message()
    answered, confirm, _ = await _start(message, outcome, locale=locale)
    assert answered
    assert confirm.await_args.args[1].token == "abc-DEF_1"
    text = message.answer.await_args.args[0]
    assert "msg-device" not in text
    assert ("3" in text) == (outcome is DeviceSignInOutcome.DEVICE_LIMIT)


def test_every_outcome_has_a_text():
    assert set(_TEXTS) == set(DeviceSignInOutcome) - {DeviceSignInOutcome.UNKNOWN_TOKEN}


async def test_an_unknown_token_opens_the_menu():
    message = _message()
    answered, _, _ = await _start(message, DeviceSignInOutcome.UNKNOWN_TOKEN)
    assert not answered
    message.answer.assert_not_awaited()


async def test_the_captcha_opens_after_its_text():
    _, _, manager = await _start(_message(), DeviceSignInOutcome.CAPTCHA_REQUIRED)
    states = [call.args[0] for call in manager.start.await_args_list]
    assert states == [MainMenu.MAIN, TrialCheck.MAIN]
    assert manager.start.await_args_list[0].kwargs["mode"] is StartMode.RESET_STACK


@pytest.mark.parametrize(
    "message",
    [
        _message(chat="group"),
        _message(sender=10),
        _message(is_bot=True),
        _message("/start"),
        _message("/start a b"),
        _message("/start " + "a" * 65),
        _message("/start bad.token"),
        _message("/start ref_1"),
        _message("/start promo_X"),
    ],
)
async def test_other_starts_confirm_nothing(message):
    answered, confirm, _ = await _start(message)
    assert not answered
    confirm.assert_not_awaited()


async def test_a_blocked_customer_confirms_nothing():
    answered, confirm, _ = await _start(_message(), blocked=True)
    assert not answered
    confirm.assert_not_awaited()
