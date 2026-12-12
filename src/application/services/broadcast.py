import html
import re
from dataclasses import replace
from html.parser import HTMLParser

from aiogram.types import InlineKeyboardMarkup, Message

from src.application.common import BotService, EmailSender, Notifier
from src.application.common.dao import SettingsDao
from src.application.dto import MessagePayloadDto, UserDto
from src.core.constants import BROADCAST_SECTION_PREFIX, RAW_BUTTON_TEXT_PREFIX
from src.core.enums import BroadcastChannel

REFERRAL_VARIABLE = re.compile(r"\{\s*\$referral_link\s*\}")
# A referral code may occupy up to 64 characters and a bot username up to 32.
REFERRAL_LINK_MAX_LENGTH = len("https://t.me/?start=ref_") + 32 + 64
_REFERRAL_ANCHOR = re.compile(
    r"""<a\s+href=(["'])(?:\{\s*\$referral_link\s*\})\1>(.*?)</a>""", re.IGNORECASE | re.DOTALL
)
_LEGACY_SECTIONS = {
    "btn-goto.subscription": "sub",
    "btn-goto.promocode": "promocode",
    "btn-goto.invite": "referrals",
}


class _EmailText(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.href = ""

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in {"br", "p", "blockquote", "li"}:
            self.parts.append("\n")
        if tag == "a":
            self.href = dict(attrs).get("href") or ""

    def handle_endtag(self, tag: str) -> None:
        if tag == "a" and self.href:
            if self.href.startswith(("https://", "http://")):
                self.parts.append(f" ({self.href})")
            self.href = ""
        if tag in {"p", "blockquote", "li"}:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        self.parts.append(data)


class BroadcastSender:
    def __init__(
        self,
        notifier: Notifier,
        bot_service: BotService,
        settings_dao: SettingsDao,
        email_sender: EmailSender,
    ) -> None:
        self.notifier = notifier
        self.bot_service = bot_service
        self.settings_dao = settings_dao
        self.email_sender = email_sender

    async def referral_base(self, payload: MessagePayloadDto) -> str:
        text = str(payload.i18n_kwargs.get("content", ""))
        if not REFERRAL_VARIABLE.search(text):
            return ""
        if not (await self.settings_dao.get()).referral.enable:
            return ""
        return f"{await self.bot_service.get_referral_url('')}_"

    @staticmethod
    def for_recipient(
        payload: MessagePayloadDto, user: UserDto | None, referral_base: str = ""
    ) -> MessagePayloadDto:
        text = payload.i18n_kwargs.get("content")
        if not isinstance(text, str) or not REFERRAL_VARIABLE.search(text):
            return payload
        link = (
            f"{referral_base}{user.referral_code}"
            if referral_base and user and user.referral_code
            else ""
        )
        if not link:
            text = _REFERRAL_ANCHOR.sub(r"\2", text)
        rendered = REFERRAL_VARIABLE.sub(lambda _: html.escape(link or "—"), text)
        return replace(payload, i18n_kwargs={**payload.i18n_kwargs, "content": rendered})

    async def public_payload(self, payload: MessagePayloadDto) -> MessagePayloadDto:
        markup = payload.reply_markup
        rows = []
        if isinstance(markup, InlineKeyboardMarkup):
            for row in markup.inline_keyboard:
                urls = []
                for button in row:
                    url = button.url
                    if button.text == "btn-goto.contact-support":
                        url = self.bot_service.get_support_url()
                    if button.callback_data:
                        section = (
                            button.callback_data.removeprefix(BROADCAST_SECTION_PREFIX)
                            if button.callback_data.startswith(BROADCAST_SECTION_PREFIX)
                            else _LEGACY_SECTIONS.get(button.text)
                        )
                        if section:
                            url = await self.bot_service.get_start_url(section)
                    if url:
                        urls.append(button.model_copy(update={"url": url, "callback_data": None}))
                if urls:
                    rows.append(urls)
        return replace(
            payload,
            reply_markup=InlineKeyboardMarkup(inline_keyboard=rows) if rows else None,
            delete_after=None,
            disable_default_markup=True,
        )

    async def send_email(
        self, user: UserDto, payload: MessagePayloadDto, subject: str
    ) -> None:
        if not user.email or not user.is_email_verified:
            raise ValueError("A broadcast email requires a verified address")
        body = await self.email_body(payload)
        if not body:
            raise ValueError("A broadcast email requires text or links")
        await self.email_sender.send(to=user.email, subject=subject, body=body)

    async def email_body(self, payload: MessagePayloadDto) -> str:
        parser = _EmailText()
        parser.feed(str(payload.i18n_kwargs.get("content", "")))
        parser.close()
        text = "".join(parser.parts).strip()
        public = await self.public_payload(payload)
        if isinstance(public.reply_markup, InlineKeyboardMarkup):
            links = [
                f"{button.text.removeprefix(RAW_BUTTON_TEXT_PREFIX)}: {button.url}"
                if button.text.startswith(RAW_BUTTON_TEXT_PREFIX)
                else str(button.url)
                for row in public.reply_markup.inline_keyboard
                for button in row
            ]
            text = "\n\n".join((text, "\n".join(links))).strip()
        return text

    async def preview(
        self,
        user: UserDto,
        payload: MessagePayloadDto,
        channel: BroadcastChannel,
        email_subject: str | None,
    ) -> Message | None:
        if channel == BroadcastChannel.CHANNEL:
            public = await self.public_payload(self.for_recipient(payload, None))
            if user.telegram_id is not None:
                return await self.notifier.notify_channel(user.telegram_id, public)
            return None
        personal = self.for_recipient(payload, user, await self.referral_base(payload))
        if channel == BroadcastChannel.EMAIL:
            body = await self.email_body(personal)
            personal = MessagePayloadDto(
                i18n_key="raw-message",
                i18n_kwargs={"content": html.escape(f"{email_subject or '—'}\n\n{body}")},
                delete_after=None,
            )
        return await self.notifier.notify_user(user, payload=personal)
