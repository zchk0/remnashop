from typing import Final, Optional

from app.core.config import AppConfig
from app.core.db.uow import UnitOfWork
from app.core.enums import PlanAvailability
from app.modules.plans import PlanRepository
from app.modules.tobevpn.dto import DeviceTrialConfigDto

_BYTES_IN_GB: Final[int] = 1024**3
# a trial for newcomers wins over one open to everybody, the rest need a known customer
_AVAILABILITY_ORDER: Final[tuple[PlanAvailability, ...]] = (
    PlanAvailability.NEW,
    PlanAvailability.ALL,
)


class GetDeviceTrialConfigUseCase:
    """No actor: the apps ask before they have a session."""

    def __init__(self, plans: PlanRepository, uow: UnitOfWork, config: AppConfig) -> None:
        self._plans = plans
        self._uow = uow
        self._config = config

    async def execute(self) -> Optional[DeviceTrialConfigDto]:
        async with self._uow:
            plans = await self._plans.list_active()
        eligible = [
            plan
            for plan in plans
            if plan.is_trial and plan.durations and plan.availability in _AVAILABILITY_ORDER
        ]
        if not eligible:
            return None
        # stable: the repository's order decides between equals
        plan = min(eligible, key=lambda plan: _AVAILABILITY_ORDER.index(plan.availability))
        traffic_gb = self._config.tobevpn.anonymous_trial_traffic_gb or max(0, plan.traffic_limit)
        return DeviceTrialConfigDto(
            trial_plan_id=plan.id,
            trial_plan_name=plan.name,
            free_squad_uuids=[str(squad) for squad in plan.internal_squads],
            external_squad_uuid=str(plan.external_squad) if plan.external_squad else None,
            free_trial_traffic_bytes=traffic_gb * _BYTES_IN_GB,
            free_trial_days=plan.durations[0].days,
        )
