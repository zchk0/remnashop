from dataclasses import dataclass
from typing import Final


@dataclass(frozen=True)
class BotCommand:
    command: str
    description_key: str


# keep in sync by hand with the Command(...) filters in app/telegram/routers/;
# description_key is an attribute of commands.ftl's "command" message
BOT_COMMANDS: Final[tuple[BotCommand, ...]] = (
    BotCommand(command="start", description_key="command.start"),
    # Telegram Stars terms require bots taking payments to answer /paysupport
    BotCommand(command="tasks", description_key="command.tasks"),
    BotCommand(command="language", description_key="command.language"),
    BotCommand(command="paysupport", description_key="command.paysupport"),
    BotCommand(command="rules", description_key="command.rules"),
    BotCommand(command="help", description_key="command.help"),
    BotCommand(command="terms", description_key="command.terms"),
)
