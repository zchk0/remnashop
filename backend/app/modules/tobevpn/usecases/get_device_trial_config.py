from typing import Optional

from app.core.config import AppConfig
from app.core.db.uow import UnitOfWork
from app.modules.plans import PlanRepository
from app.modules.tobevpn.dto import DeviceTrialConfigDto
from app.modules.tobevpn.trial_plan import anonymous_traffic_bytes, anonymous_trial_plan


class GetDeviceTrialConfigUseCase:
    """No actor: the apps ask before they have a session."""

    def __init__(self, plans: PlanRepository, uow: UnitOfWork, config: AppConfig) -> None:
        self._plans = plans
        self._uow = uow
        self._config = config

    async def execute(self) -> Optional[DeviceTrialConfigDto]:
        async with self._uow:
            plan = anonymous_trial_plan(await self._plans.list_active())
        if plan is None:
            return None
        return DeviceTrialConfigDto(
            trial_plan_id=plan.id,
            trial_plan_name=plan.name,
            free_squad_uuids=[str(squad) for squad in plan.internal_squads],
            external_squad_uuid=str(plan.external_squad) if plan.external_squad else None,
            free_trial_traffic_bytes=anonymous_traffic_bytes(plan, self._config),
            free_trial_days=plan.durations[0].days,
        )
