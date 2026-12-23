from typing import Final, Optional

from app.core.config import AppConfig
from app.core.constants import GB_TO_BYTES
from app.core.enums import PlanAvailability
from app.modules.plans import PlanDto

# a trial for newcomers wins over one open to everybody, the rest need a known customer
_AVAILABILITY_ORDER: Final[tuple[PlanAvailability, ...]] = (
    PlanAvailability.NEW,
    PlanAvailability.ALL,
)


def anonymous_trial_plan(active_plans: list[PlanDto]) -> Optional[PlanDto]:
    """The plan a device without an account starts on."""
    eligible = [
        plan
        for plan in active_plans
        if plan.is_trial and plan.durations and plan.availability in _AVAILABILITY_ORDER
    ]
    if not eligible:
        return None
    # stable: the repository's order decides between equals
    return min(eligible, key=lambda plan: _AVAILABILITY_ORDER.index(plan.availability))


def anonymous_traffic_bytes(plan: PlanDto, config: AppConfig) -> int:
    """0 is unlimited."""
    return (config.tobevpn.anonymous_trial_traffic_gb or max(0, plan.traffic_limit)) * GB_TO_BYTES
