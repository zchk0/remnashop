from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Optional

from src.application.common import BotService, Interactor, Remnawave, TranslatorRunner
from src.application.common.dao import PlanDao, SettingsDao, SubscriptionDao
from src.application.common.policy import Permission
from src.application.dto import MenuButtonDto, PlanDto, SubscriptionDto, UserDto
from src.application.services.traffic import get_subscription_traffic_reset_at
from src.application.use_cases.user.queries.plans import GetAvailableTrial
from src.core.enums import Role


@dataclass(frozen=True)
class GetMenuDataResultDto:
    is_referral_enabled: bool
    is_trial_available: bool
    available_trial: Optional[PlanDto]
    current_subscription: Optional[SubscriptionDto]
    referral_url: str
    custom_buttons: list[MenuButtonDto] = field(default_factory=list)
    traffic_reset_at: Optional[datetime] = None


class GetMenuData(Interactor[None, GetMenuDataResultDto]):
    required_permission = Permission.PUBLIC

    def __init__(
        self,
        plan_dao: PlanDao,
        settings_dao: SettingsDao,
        subscription_dao: SubscriptionDao,
        bot_service: BotService,
        i18n: TranslatorRunner,
        get_available_trial: GetAvailableTrial,
        remnawave: Remnawave,
    ) -> None:
        self.plan_dao = plan_dao
        self.settings_dao = settings_dao
        self.subscription_dao = subscription_dao
        self.bot_service = bot_service
        self.i18n = i18n
        self.get_available_trial = get_available_trial
        self.remnawave = remnawave

    async def _execute(self, actor: UserDto, data: None) -> GetMenuDataResultDto:
        current_subscription = await self.subscription_dao.get_current(actor.id)

        plan = None
        if actor.is_trial_available:
            plan = await self.get_available_trial.system(actor)

        settings = await self.settings_dao.get()
        is_referral_enabled = settings.referral.enable
        referral_url = await self.bot_service.get_referral_url(actor.referral_code)

        custom_buttons = []
        for button in settings.menu.buttons:
            role_ok = actor.role.value >= button.required_role.value
            sub_ok = (
                not button.subscribers_only
                or actor.role > Role.USER
                or (current_subscription is not None and current_subscription.is_active)
            )
            if button.is_active and role_ok and sub_ok:
                translated = button.label_with_icon(self.i18n.get(button.text))
                custom_buttons.append(replace(button, text=translated))

        traffic_reset_at = None
        if current_subscription is not None:
            traffic_reset_at = await self.get_traffic_reset_at(current_subscription)

        return GetMenuDataResultDto(
            is_referral_enabled=is_referral_enabled,
            is_trial_available=actor.is_trial_available,
            available_trial=plan,
            current_subscription=current_subscription,
            referral_url=referral_url,
            custom_buttons=custom_buttons,
            traffic_reset_at=traffic_reset_at,
        )

    async def get_traffic_reset_at(self, subscription: SubscriptionDto) -> Optional[datetime]:
        return await get_subscription_traffic_reset_at(subscription, self.remnawave)
