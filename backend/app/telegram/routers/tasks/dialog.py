from typing import Final

from aiogram import F
from aiogram.enums import ParseMode
from aiogram_dialog import Dialog, StartMode, Window
from aiogram_dialog.widgets.kbd import Button, ScrollingGroup, Select, Start, SwitchTo, Url
from aiogram_dialog.widgets.media import DynamicMedia
from aiogram_dialog.widgets.text import Format

from app.telegram.dialogs.rendering import LabelIcon
from app.telegram.routers.tasks.getters import advertise_getter, task_getter, task_list_getter
from app.telegram.routers.tasks.handlers import on_task_check, on_task_selected
from app.telegram.states import MainMenu, Tasks

_TASKS_PER_PAGE: Final[int] = 7

task_list = Window(
    DynamicMedia("banner"),
    Format("{text}"),
    ScrollingGroup(
        Select(
            Format("{item[label]}"),
            id="task",
            item_id_getter=lambda item: item["id"],
            items="tasks",
            on_click=on_task_selected,
        ),
        id="tasks_page",
        width=1,
        height=_TASKS_PER_PAGE,
        hide_on_single_page=True,
    ),
    SwitchTo(
        Format("{advertise_text}"),
        style=LabelIcon("advertise_text"),
        id="advertise",
        state=Tasks.ADVERTISE,
        when=F["is_allowed"],
    ),
    Start(
        Format("{menu_text}"),
        style=LabelIcon("menu_text"),
        id="menu",
        state=MainMenu.MAIN,
        mode=StartMode.RESET_STACK,
    ),
    parse_mode=ParseMode.HTML,
    state=Tasks.LIST,
    getter=task_list_getter,
)

task = Window(
    DynamicMedia("banner"),
    Format("{text}"),
    Url(
        Format("{open_text}"),
        Format("{channel_url}"),
        style=LabelIcon("open_text"),
        when=F["is_available"],
    ),
    Button(
        Format("{check_text}"),
        style=LabelIcon("check_text"),
        id="check",
        on_click=on_task_check,
        when=F["is_available"],
    ),
    SwitchTo(Format("{back_text}"), style=LabelIcon("back_text"), id="back", state=Tasks.LIST),
    parse_mode=ParseMode.HTML,
    state=Tasks.TASK,
    getter=task_getter,
)

advertise = Window(
    DynamicMedia("banner"),
    Format("{text}"),
    Url(
        Format("{support_text}"),
        Format("{contact_url}"),
        style=LabelIcon("support_text"),
        when=F["contact_url"],
    ),
    SwitchTo(Format("{back_text}"), style=LabelIcon("back_text"), id="back", state=Tasks.LIST),
    parse_mode=ParseMode.HTML,
    state=Tasks.ADVERTISE,
    getter=advertise_getter,
)

router = Dialog(task_list, task, advertise)
