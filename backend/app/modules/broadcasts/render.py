from dataclasses import dataclass
from datetime import datetime, tzinfo
from pathlib import Path
from typing import Any, Final, Optional

from fluent_compiler.bundle import FluentBundle
from loguru import logger

from app.core.constants import (
    BROADCAST_SECTION_CALLBACK_PREFIX,
    BUY_START_PAYLOAD,
    CUSTOMER_NOTIFICATION_CLOSE_CALLBACK,
    DEVICES_START_PAYLOAD,
    LEGAL_START_PAYLOAD,
    PROMOCODE_INPUT_START_PAYLOAD,
    REFERRALS_START_PAYLOAD,
    RENEW_START_PAYLOAD,
    SUBSCRIPTIONS_START_PAYLOAD,
    T_ME,
    TASKS_START_PAYLOAD,
    TIMEZONE,
)
from app.core.enums import Locale
from app.modules.broadcasts.content import render_text
from app.modules.broadcasts.dto import (
    BroadcastButtonDto,
    BroadcastButtonKind,
    BroadcastContentDto,
    BroadcastDto,
    RecipientContextDto,
    ReferralLinkBasesDto,
)
from app.modules.broadcasts.referral import (
    NO_REFERRAL_LINKS,
    REFERRAL_LINK_VARIABLE,
    share_url,
)
from app.modules.broadcasts.storage import media_path
from app.modules.broadcasts.telegram_api import OutgoingMedia
from app.modules.subscriptions import is_unlimited_expiry
from app.modules.translations import TranslationRepository

UNSUBSCRIBE_KEY: Final[str] = "btn-broadcast.unsubscribe"
FALLBACK_UNSUBSCRIBE: Final[str] = "Unsubscribe"
_DATE_FORMAT: Final[str] = "%d.%m.%Y"
# callback data in a chat, /start payload in a channel post; a section goes through its own
# /start link, so a window the shop doesn't show falls back as the link does
_START_BUTTONS: Final[dict[BroadcastButtonKind, tuple[str, str]]] = {
    BroadcastButtonKind.MENU: ("bc:menu", "menu"),
    **{
        kind: (f"{BROADCAST_SECTION_CALLBACK_PREFIX}{payload}", payload)
        for kind, payload in (
            (BroadcastButtonKind.BUY, BUY_START_PAYLOAD),
            (BroadcastButtonKind.SUBSCRIPTIONS, SUBSCRIPTIONS_START_PAYLOAD),
            (BroadcastButtonKind.DEVICES, DEVICES_START_PAYLOAD),
            (BroadcastButtonKind.RENEW, RENEW_START_PAYLOAD),
            (BroadcastButtonKind.REFERRALS, REFERRALS_START_PAYLOAD),
            (BroadcastButtonKind.ENTER_PROMOCODE, PROMOCODE_INPUT_START_PAYLOAD),
            (BroadcastButtonKind.LEGAL_DOCUMENTS, LEGAL_START_PAYLOAD),
            (BroadcastButtonKind.TASKS, TASKS_START_PAYLOAD),
        )
    },
}


@dataclass(frozen=True, kw_only=True)
class RenderedMessage:
    text: str
    reply_markup: Optional[dict[str, Any]]


def recipient_values(
    context: RecipientContextDto,
    now: datetime,
    promocode_code: Optional[str],
    referral_base: Optional[str] = None,
    zone: tzinfo = TIMEZONE,
) -> dict[str, str]:
    # an unlimited subscription has no date to show: the line holding it drops
    expire_at = (
        None
        if context.expire_at is None or is_unlimited_expiry(context.expire_at)
        else context.expire_at
    )
    return {
        "name": context.name,
        "username": f"@{context.username}" if context.username else "",
        "plan": context.plan_name or "",
        # the shop's date, like every other date a customer reads
        "expire_date": expire_at.astimezone(zone).strftime(_DATE_FORMAT) if expire_at else "",
        "days_left": str(max((expire_at - now).days, 0)) if expire_at else "",
        "bonus_days": str(context.bonus_days),
        "points": str(context.points),
        "promocode": promocode_code or "",
        REFERRAL_LINK_VARIABLE: (
            f"{referral_base}{context.referral_code}"
            if referral_base and context.referral_code
            else ""
        ),
    }


class BroadcastRenderer:
    def __init__(
        self,
        broadcast: BroadcastDto,
        *,
        promocode_code: Optional[str],
        referral_bases: ReferralLinkBasesDto = NO_REFERRAL_LINKS,
        zone: tzinfo = TIMEZONE,
    ) -> None:
        self._broadcast = broadcast
        self._promocode_code = promocode_code
        self._referral_bases = referral_bases
        self._zone = zone

    def _content(self, locale: Locale) -> tuple[Locale, BroadcastContentDto]:
        content = self._broadcast.contents.get(locale)
        if content is not None:
            return locale, content
        default = self._broadcast.default_locale
        return default, self._broadcast.contents[default]

    def _action(
        self,
        button: BroadcastButtonDto,
        *,
        channel: bool,
        link: Optional[str],
        referral_link: Optional[str],
    ) -> Optional[dict[str, str]]:
        if button.kind is BroadcastButtonKind.URL and button.url:
            return {"url": button.url}
        if button.kind is BroadcastButtonKind.PROMOCODE and self._promocode_code:
            if not channel:
                return {"callback_data": f"bc:promo:{self._broadcast.id}"}
            if link:
                return {"url": f"{link}?start=bc_{self._broadcast.id}"}
        start = _START_BUTTONS.get(button.kind)
        if start is not None:
            callback, payload = start
            if not channel:
                return {"callback_data": callback}
            if link:
                return {"url": f"{link}?start={payload}"}
        # a subscriber can't delete a channel post
        if button.kind is BroadcastButtonKind.CLOSE and not channel:
            return {"callback_data": CUSTOMER_NOTIFICATION_CLOSE_CALLBACK}
        if button.kind is BroadcastButtonKind.SHARE_REFERRAL and referral_link:
            return {"url": share_url(referral_link)}
        return None

    def _keyboard(
        self,
        labels: list[str],
        *,
        channel: bool = False,
        bot_username: Optional[str] = None,
        referral_link: Optional[str] = None,
    ) -> Optional[dict[str, Any]]:
        rows: list[list[dict[str, str]]] = []
        link = f"{T_ME}{bot_username}" if bot_username else None
        for button, label in zip(self._broadcast.buttons, labels, strict=True):
            action = self._action(button, channel=channel, link=link, referral_link=referral_link)
            if action is None:
                continue
            if button.icon_custom_emoji_id:
                action["icon_custom_emoji_id"] = button.icon_custom_emoji_id
            rows.append([{"text": label, **action}])
        return {"inline_keyboard": rows} if rows else None

    def render(self, context: RecipientContextDto, now: datetime) -> RenderedMessage:
        # no unsubscribe button in Telegram for now: a marketing email carries its unsubscribe link,
        # the bot keeps answering bc:unsub for messages sent before
        _, content = self._content(context.language)
        values = recipient_values(
            context, now, self._promocode_code, self._referral_bases.bot, self._zone
        )
        return RenderedMessage(
            text=render_text(content.text, values),
            reply_markup=self._keyboard(
                content.button_labels, referral_link=values[REFERRAL_LINK_VARIABLE] or None
            ),
        )

    def render_channel(self, bot_username: Optional[str]) -> RenderedMessage:
        content = self._broadcast.contents[self._broadcast.default_locale]
        return RenderedMessage(
            text=render_text(content.text, {"promocode": self._promocode_code or ""}),
            reply_markup=self._keyboard(
                content.button_labels, channel=True, bot_username=bot_username
            ),
        )


async def load_unsubscribe_labels(
    translation_repository: TranslationRepository, locales: list[Locale]
) -> dict[Locale, str]:
    texts = await translation_repository.get_fluent_text_by_locale(locales)
    labels: dict[Locale, str] = {}
    for locale, text in texts.items():
        bundle = FluentBundle.from_string(locale.value, text, use_isolating=False)  # type: ignore[no-untyped-call]
        try:
            value, errors = bundle.format(UNSUBSCRIBE_KEY, {})
        except KeyError:
            continue
        for error in errors:
            logger.warning(f"Broadcast unsubscribe label ({locale}): {error}")
        labels[locale] = str(value)
    return labels


def outgoing_media(media_dir: Path, broadcast: BroadcastDto) -> Optional[OutgoingMedia]:
    if broadcast.media_type is None:
        return None
    return OutgoingMedia(
        media_type=broadcast.media_type,
        file_id=broadcast.media_file_id,
        # no file of its own: an attachment of the old bot, sent by its Telegram id
        path=(
            media_path(media_dir, broadcast.id, broadcast.media_version, broadcast.media_extension)
            if broadcast.media_extension is not None
            else None
        ),
        content_type=broadcast.media_content_type,
    )
