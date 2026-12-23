from typing import Final, Optional, Union

from app.core.enums import BroadcastDelivery, Locale
from app.core.error_codes import ErrorCode
from app.core.exceptions import ConflictError, ValidationError
from app.core.utils.telegram_text import (
    TELEGRAM_CAPTION_LIMIT,
    TELEGRAM_TEXT_LIMIT,
    telegram_length,
    validate_telegram_html,
)
from app.core.utils.time import datetime_now
from app.modules.broadcasts.channels import sends_app, sends_email, sends_telegram
from app.modules.broadcasts.content import (
    BROADCAST_VARIABLES,
    CHANNEL_VARIABLES,
    longest_text,
    used_variables,
)
from app.modules.broadcasts.dto import (
    BroadcastAppAudience,
    BroadcastAudienceDto,
    BroadcastButtonDto,
    BroadcastButtonKind,
    BroadcastContentDto,
    BroadcastDto,
    SaveBroadcastDto,
)
from app.modules.broadcasts.email_html import email_image_ids, validate_email_html
from app.modules.broadcasts.repository import BroadcastRepository
from app.modules.broadcasts.storage import MAX_EMAIL_IMAGES_PER_LETTER_BYTES
from app.modules.promocodes import PromocodeRepository, is_promocode_live

MAX_TITLE_LENGTH: Final[int] = 120
MAX_BUTTONS: Final[int] = 10
MAX_BUTTON_LABEL_LENGTH: Final[int] = 64
MAX_USER_IDS: Final[int] = 10_000
MAX_FILTER_DAYS: Final[int] = 3650
MAX_NOT_CONNECTED_DAYS: Final[int] = 30
MAX_EMAIL_SUBJECT_LENGTH: Final[int] = 200
# the app's feed stores no more
MAX_APP_TITLE_LENGTH: Final[int] = 100
MAX_APP_TEXT_LENGTH: Final[int] = 3000
_APP_BUTTONS: Final[frozenset[BroadcastButtonKind]] = frozenset(
    {
        BroadcastButtonKind.APP_PLANS,
        BroadcastButtonKind.APP_CHANNEL,
        BroadcastButtonKind.APP_YEAR_SUMMARY,
    }
)
_URL_SCHEMES: Final[tuple[str, ...]] = ("https://", "http://", "tg://")


def validate_text_lengths(contents: dict[Locale, BroadcastContentDto], *, has_media: bool) -> None:
    limit = TELEGRAM_CAPTION_LIMIT if has_media else TELEGRAM_TEXT_LIMIT
    for locale, content in contents.items():
        # a recipient's long name must not push the message past the limit
        length = telegram_length(longest_text(content.text))
        if length > limit:
            raise ValidationError(
                f"Text ({locale}) is {length} characters long, the limit is {limit}",
                code=ErrorCode.BROADCAST_TEXT_TOO_LONG,
            )


def _validate_texts_filled(contents: dict[Locale, BroadcastContentDto], *, has_media: bool) -> None:
    if has_media:
        return
    for locale, content in contents.items():
        if not content.text.strip():
            raise ValidationError(
                f"No text for locale {locale}", code=ErrorCode.BROADCAST_TEXT_EMPTY
            )


def _buttons_invalid(reason: str) -> ValidationError:
    return ValidationError(reason, code=ErrorCode.BROADCAST_BUTTONS_INVALID)


def _validate_button_url(url: str) -> None:
    if any(c.isspace() for c in url):
        raise _buttons_invalid(f"Invalid button URL: {url!r}")
    if not url.startswith(_URL_SCHEMES):
        raise _buttons_invalid(f"Invalid button URL: {url!r}")
    if url in _URL_SCHEMES:
        raise _buttons_invalid(f"Invalid button URL: {url!r}")


def _validate_button_labels(
    content: BroadcastContentDto, buttons: list[BroadcastButtonDto], locale: Locale
) -> None:
    if len(content.button_labels) != len(buttons):
        raise _buttons_invalid(f"Button labels ({locale}) don't match the buttons")
    for label in content.button_labels:
        if not label.strip() or len(label) > MAX_BUTTON_LABEL_LENGTH:
            raise _buttons_invalid(f"Button labels ({locale}) don't match the buttons")


def validate_texts(
    contents: dict[Locale, BroadcastContentDto], default_locale: Locale, *, has_media: bool
) -> BroadcastContentDto:
    default = contents.get(default_locale)
    if default is None or (not default.text.strip() and not has_media):
        raise ValidationError(
            f"No text for the default locale {default_locale}",
            code=ErrorCode.BROADCAST_DEFAULT_LOCALE_MISSING,
        )
    _validate_texts_filled(contents, has_media=has_media)
    return default


def validate_broadcast(data: SaveBroadcastDto, *, has_media: bool, images: dict[int, int]) -> None:
    if data.title is not None and len(data.title.strip()) > MAX_TITLE_LENGTH:
        raise ValidationError(
            f"Title is longer than {MAX_TITLE_LENGTH} characters",
            code=ErrorCode.BROADCAST_TITLE_TOO_LONG,
        )
    _validate_delivery(data)
    if sends_app(data.delivery):
        _validate_app(data)
    if sends_telegram(data.delivery):
        _validate_telegram(data, has_media=has_media)
    for content in data.email_contents.values():
        validate_email_html(content.html)  # stored content is always safe
    if sends_email(data.delivery, data.email_fallback):
        _validate_email(data, images)


def _validate_delivery(data: SaveBroadcastDto) -> None:
    if data.email_fallback and data.delivery is not BroadcastDelivery.TELEGRAM:
        raise ValidationError(
            "Email fallback is only for Telegram delivery",
            code=ErrorCode.BROADCAST_DELIVERY_INVALID,
        )
    if data.post_to_channel and not sends_telegram(data.delivery):
        raise ValidationError(
            "A channel post needs Telegram delivery", code=ErrorCode.BROADCAST_DELIVERY_INVALID
        )
    is_app = sends_app(data.delivery)
    if is_app and data.promocode_id is not None:
        raise ValidationError(
            "An app announcement has no promocode", code=ErrorCode.BROADCAST_DELIVERY_INVALID
        )
    if data.audience.app_audience is not BroadcastAppAudience.CUSTOMERS:
        if not is_app:
            raise ValidationError(
                "App audience needs app delivery", code=ErrorCode.BROADCAST_DELIVERY_INVALID
            )
        # installations have no customer to filter by: ignoring the filters would send to all
        if data.audience != BroadcastAudienceDto(app_audience=data.audience.app_audience):
            raise _audience_invalid("Customer filters don't apply to all installations")


def _validate_app(data: SaveBroadcastDto) -> None:
    title = (data.title or "").strip()
    if not title or len(title) > MAX_APP_TITLE_LENGTH:
        raise ValidationError(
            f"Announcement title must be 1-{MAX_APP_TITLE_LENGTH} characters",
            code=ErrorCode.BROADCAST_APP_TITLE_INVALID,
        )
    # the feed keeps one text for everyone, as it is: no languages, HTML or variables
    content = data.contents.get(data.default_locale)
    if content is None or len(data.contents) != 1:
        raise ValidationError(
            "An app announcement has one text", code=ErrorCode.BROADCAST_DEFAULT_LOCALE_MISSING
        )
    body = content.text.strip()
    if not body or len(body) > MAX_APP_TEXT_LENGTH:
        raise ValidationError(
            f"Announcement text must be 1-{MAX_APP_TEXT_LENGTH} characters",
            code=ErrorCode.BROADCAST_APP_TEXT_INVALID,
        )
    if used_variables(body):
        raise ValidationError(
            "An app announcement can't contain variables",
            code=ErrorCode.BROADCAST_VARIABLE_UNKNOWN,
        )
    if len(data.buttons) > 1 or any(b.kind not in _APP_BUTTONS for b in data.buttons):
        raise _buttons_invalid("An app announcement takes one button that opens an app screen")


def _validate_email(data: SaveBroadcastDto, images: dict[int, int]) -> None:
    if data.default_locale not in data.email_contents:
        raise ValidationError(
            f"No email for the default locale {data.default_locale}",
            code=ErrorCode.BROADCAST_DEFAULT_LOCALE_MISSING,
        )
    for locale, content in data.email_contents.items():
        subject = content.subject.strip()
        if not subject or len(subject) > MAX_EMAIL_SUBJECT_LENGTH:
            raise ValidationError(
                f"Email subject ({locale}) must be 1-{MAX_EMAIL_SUBJECT_LENGTH} characters",
                code=ErrorCode.BROADCAST_EMAIL_SUBJECT_INVALID,
            )
        variables = used_variables(content.subject) | used_variables(content.html)
        unknown = variables - BROADCAST_VARIABLES
        if unknown:
            raise ValidationError(
                f"Unknown variables ({locale}): {', '.join(sorted(unknown))}",
                code=ErrorCode.BROADCAST_VARIABLE_UNKNOWN,
            )
        if "promocode" in variables and data.promocode_id is None:
            raise ValidationError(
                "{ $promocode } without a promocode", code=ErrorCode.BROADCAST_PROMOCODE_REQUIRED
            )
        used = email_image_ids(content.html)
        if used - images.keys():
            raise ValidationError(
                f"Email ({locale}) references a missing image",
                code=ErrorCode.BROADCAST_EMAIL_IMAGE_INVALID,
            )
        if sum(images[i] for i in used) > MAX_EMAIL_IMAGES_PER_LETTER_BYTES:
            raise ValidationError(
                f"Email ({locale}) images exceed {MAX_EMAIL_IMAGES_PER_LETTER_BYTES} bytes",
                code=ErrorCode.BROADCAST_EMAIL_IMAGE_INVALID,
            )


def _validate_telegram(data: SaveBroadcastDto, *, has_media: bool) -> None:
    default = validate_texts(data.contents, data.default_locale, has_media=has_media)
    validate_text_lengths(data.contents, has_media=has_media)

    if len(data.buttons) > MAX_BUTTONS:
        raise _buttons_invalid(f"{len(data.buttons)} buttons, the limit is {MAX_BUTTONS}")
    for button in data.buttons:
        if button.kind in _APP_BUTTONS:
            raise _buttons_invalid("App buttons need app delivery")
        if button.kind is BroadcastButtonKind.URL:
            url = button.url or ""
            _validate_button_url(url)
        if button.kind is BroadcastButtonKind.PROMOCODE and data.promocode_id is None:
            raise ValidationError(
                "Promocode button without a promocode", code=ErrorCode.BROADCAST_PROMOCODE_REQUIRED
            )

    for locale, content in data.contents.items():
        validate_telegram_html(content.text, code=ErrorCode.BROADCAST_HTML_INVALID)
        variables = used_variables(content.text)
        unknown = variables - BROADCAST_VARIABLES
        if unknown:
            raise ValidationError(
                f"Unknown variables ({locale}): {', '.join(sorted(unknown))}",
                code=ErrorCode.BROADCAST_VARIABLE_UNKNOWN,
            )
        if "promocode" in variables and data.promocode_id is None:
            raise ValidationError(
                "{ $promocode } without a promocode", code=ErrorCode.BROADCAST_PROMOCODE_REQUIRED
            )
        _validate_button_labels(content, data.buttons, locale)

    if data.post_to_channel and used_variables(default.text) - CHANNEL_VARIABLES:
        raise ValidationError(
            "A channel post can't contain personal variables",
            code=ErrorCode.BROADCAST_CHANNEL_PERSONAL_VARIABLES,
        )


def _audience_invalid(reason: str) -> ValidationError:
    return ValidationError(reason, code=ErrorCode.BROADCAST_AUDIENCE_INVALID)


def validate_audience(audience: BroadcastAudienceDto) -> None:
    if len(audience.user_ids) > MAX_USER_IDS:
        raise _audience_invalid(f"More than {MAX_USER_IDS} users")
    for ids in (audience.user_ids, audience.plan_ids, audience.ad_link_ids):
        if any(value <= 0 for value in ids):
            raise _audience_invalid("Ids must be positive")
    if audience.exclude_broadcast_id is not None and audience.exclude_broadcast_id <= 0:
        raise _audience_invalid("Ids must be positive")
    for days in (audience.expires_within_days, audience.expired_within_days):
        if days is not None and not 0 < days <= MAX_FILTER_DAYS:
            raise _audience_invalid(f"Days must be between 1 and {MAX_FILTER_DAYS}")
    days = audience.not_connected_within_days
    if days is not None and not 0 < days <= MAX_NOT_CONNECTED_DAYS:
        raise _audience_invalid(f"Days must be between 1 and {MAX_NOT_CONNECTED_DAYS}")
    if (audience.registered_from is None) != (audience.registered_to is None):
        raise _audience_invalid("registered_from and registered_to go together")
    if (
        audience.registered_from is not None
        and audience.registered_to is not None
        and audience.registered_from > audience.registered_to
    ):
        raise _audience_invalid("registered_from is after registered_to")


async def promocode_is_usable(
    promocode_repository: PromocodeRepository, promocode_id: int
) -> Optional[str]:
    promo = await promocode_repository.find_by_id(promocode_id)
    if promo is None or not is_promocode_live(promo, datetime_now()):
        return None
    if promo.max_activations is not None:
        if await promocode_repository.get_activations_count(promo.id) >= promo.max_activations:
            return None
    return promo.code


async def assert_recipients_known(
    broadcast_repository: BroadcastRepository, campaign_id: int
) -> None:
    if await broadcast_repository.has_pruned_recipients(campaign_id):
        raise ConflictError(
            f"Who got broadcast '{campaign_id}' is no longer known",
            code=ErrorCode.BROADCAST_RECIPIENTS_PRUNED,
        )


async def assert_references(
    data: Union[SaveBroadcastDto, BroadcastDto],
    broadcast_repository: BroadcastRepository,
    promocode_repository: PromocodeRepository,
) -> None:
    if await broadcast_repository.has_missing_references(data.audience):
        raise ValidationError(
            "Audience references a missing plan, ad link, user or broadcast",
            code=ErrorCode.BROADCAST_AUDIENCE_INVALID,
        )
    excluded = data.audience.exclude_broadcast_id
    if excluded is not None:
        await assert_recipients_known(broadcast_repository, excluded)
    if data.promocode_id is not None and not await promocode_is_usable(
        promocode_repository, data.promocode_id
    ):
        raise ValidationError(
            f"Promocode '{data.promocode_id}' is not usable",
            code=ErrorCode.BROADCAST_PROMOCODE_UNUSABLE,
        )
