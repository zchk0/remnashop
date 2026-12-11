from aiogram import Router
from aiogram.filters import Command as FilterCommand
from aiogram.types import Message
from aiogram_dialog import DialogManager, ShowMode, StartMode
from dishka import FromDishka
from dishka.integrations.aiogram_dialog import inject
from loguru import logger

from src.application.common import BotService, Notifier, TranslatorRunner
from src.application.common.dao import SettingsDao
from src.application.dto import MessagePayloadDto, TelegramUserDto
from src.core.enums import Command
from src.telegram.keyboards import get_contact_support_keyboard
from src.telegram.states import Earning, MainMenu

router = Router(name=__name__)


@router.message(FilterCommand(Command.TASKS.value.command))
async def on_tasks_command(
    message: Message,
    user: TelegramUserDto,
    dialog_manager: DialogManager,
) -> None:
    logger.info(f"{user.log} Called '/tasks' command")
    await dialog_manager.start(
        state=Earning.MAIN,
        mode=StartMode.RESET_STACK,
        show_mode=ShowMode.DELETE_AND_SEND,
    )


@router.message(FilterCommand(Command.LANGUAGE.value.command))
async def on_language_command(
    message: Message,
    user: TelegramUserDto,
    dialog_manager: DialogManager,
) -> None:
    logger.info(f"{user.log} Called '/language' command")
    await dialog_manager.start(
        state=MainMenu.LANGUAGE,
        mode=StartMode.RESET_STACK,
        show_mode=ShowMode.DELETE_AND_SEND,
    )


@inject
@router.message(FilterCommand(Command.PAYSUPPORT.value.command))
async def on_paysupport_command(
    message: Message,
    user: TelegramUserDto,
    bot_service: FromDishka[BotService],
    i18n: FromDishka[TranslatorRunner],
    notifier: FromDishka[Notifier],
) -> None:
    logger.info(f"{user.log} Called '/paysupport' command")
    support_url = bot_service.get_support_url(
        text=i18n.get("message.paysupport", telegram_id=user.telegram_id)
    )

    await notifier.notify_user(
        user=user,
        payload=MessagePayloadDto(
            i18n_key="ntf-command.paysupport",
            reply_markup=get_contact_support_keyboard(support_url),
            disable_default_markup=False,
            delete_after=None,
        ),
    )


@inject
@router.message(FilterCommand(Command.RULES.value.command))
async def on_rules_command(
    message: Message,
    user: TelegramUserDto,
    notifier: FromDishka[Notifier],
    settings_dao: FromDishka[SettingsDao],
) -> None:
    logger.info(f"{user.log} Called '/rules' command")
    await send_rules(user, notifier, settings_dao)


async def send_rules(user: TelegramUserDto, notifier: Notifier, settings_dao: SettingsDao) -> None:
    settings = await settings_dao.get()
    await notifier.notify_user(
        user=user,
        payload=MessagePayloadDto(
            i18n_key="ntf-command.rules",
            i18n_kwargs={"url": settings.requirements.rules_url},
            disable_default_markup=False,
            delete_after=None,
        ),
    )


@inject
@router.message(FilterCommand(Command.HELP.value.command))
async def on_help_command(
    message: Message,
    user: TelegramUserDto,
    bot_service: FromDishka[BotService],
    i18n: FromDishka[TranslatorRunner],
    notifier: FromDishka[Notifier],
) -> None:
    logger.info(f"{user.log} Called '/help' command")
    support_url = bot_service.get_support_url(
        text=i18n.get("message.help", telegram_id=user.telegram_id)
    )

    await notifier.notify_user(
        user=user,
        payload=MessagePayloadDto(
            i18n_key="ntf-command.help",
            reply_markup=get_contact_support_keyboard(support_url),
            disable_default_markup=False,
            delete_after=None,
        ),
    )
