from aiogram import F, Router
from aiogram.filters import CommandObject, CommandStart
from aiogram.fsm.state import State
from aiogram.types import Message
from aiogram_dialog import DialogManager, ShowMode, StartMode
from dishka import FromDishka
from dishka.integrations.aiogram_dialog import inject

from src.application.common import Notifier
from src.application.common.dao import PaymentGatewayDao, SettingsDao, SubscriptionDao
from src.application.dto import TelegramUserDto
from src.application.use_cases.plan.queries.match import MatchPlan, MatchPlanDto
from src.application.use_cases.user.queries.plans import GetAvailablePlans
from src.core.enums import PurchaseType
from src.telegram.states import MainMenu, Subscription

from .commands import send_rules

router = Router(name=__name__)

SECTION_STATES = {
    "buy": Subscription.PLANS,
    "sub": Subscription.MAIN,
    "renew": Subscription.MAIN,
    "devices": MainMenu.DEVICES,
    "referrals": MainMenu.INVITE,
    "promocode": Subscription.PROMOCODE,
    "terms": MainMenu.MAIN,
}


@router.message(CommandStart(deep_link=True, ignore_case=True, magic=F.args.in_(SECTION_STATES)))
@inject
async def on_section_link(
    message: Message,
    command: CommandObject,
    user: TelegramUserDto,
    dialog_manager: DialogManager,
    subscription_dao: FromDishka[SubscriptionDao],
    settings_dao: FromDishka[SettingsDao],
    gateway_dao: FromDishka[PaymentGatewayDao],
    get_available_plans: FromDishka[GetAvailablePlans],
    notifier: FromDishka[Notifier],
    match_plan: FromDishka[MatchPlan],
) -> None:
    section = command.args or ""
    state = SECTION_STATES[section]
    data = None
    if section in {"buy", "renew"}:
        if (await settings_dao.get()).access.payments_allowed:
            state, data = await _purchase_section(
                user, section, subscription_dao, gateway_dao, get_available_plans, match_plan
            )
        else:
            state = Subscription.MAIN
    elif section == "devices":
        subscription = await subscription_dao.get_current(user.id)
        if subscription is None or not subscription.is_active:
            state = Subscription.MAIN
    elif section == "referrals" and not (await settings_dao.get()).referral.enable:
        state = MainMenu.MAIN
    elif section == "terms":
        await send_rules(user, notifier, settings_dao)

    await dialog_manager.start(
        state, data=data, mode=StartMode.RESET_STACK, show_mode=ShowMode.DELETE_AND_SEND
    )


async def _purchase_section(
    user: TelegramUserDto,
    section: str,
    subscription_dao: SubscriptionDao,
    gateway_dao: PaymentGatewayDao,
    get_available_plans: GetAvailablePlans,
    match_plan: MatchPlan,
) -> tuple[State, dict[str, int | str] | None]:
    plans = await get_available_plans.system(user)
    gateways = await gateway_dao.get_active()
    if not plans or not any(gateway.available_in("telegram") for gateway in gateways):
        return Subscription.MAIN, None
    subscription = await subscription_dao.get_current(user.id)
    if section == "renew" and subscription and not subscription.is_trial:
        if not subscription.is_unlimited:
            matched = await match_plan.system(
                MatchPlanDto(plan_snapshot=subscription.plan_snapshot, plans=plans)
            )
            if matched:
                return Subscription.PLAN, {"plan_id": matched.id}
        return Subscription.MAIN, None
    purchase_type = PurchaseType.CHANGE if subscription else PurchaseType.NEW
    return Subscription.PLANS, {"purchase_type": purchase_type.value}
