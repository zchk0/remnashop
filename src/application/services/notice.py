from dataclasses import asdict, dataclass
from typing import Any

from src.application.dto import PlanSnapshotDto
from src.core.enums import PlanType


@dataclass(frozen=True)
class NoticePlan:
    name: str
    type: PlanType
    traffic_limit: int
    device_limit: int
    duration: int

    @classmethod
    def load(cls, payload: dict[str, Any]) -> "NoticePlan":
        return cls(**{**payload, "type": PlanType(payload["type"])})


def plan_details(plan: PlanSnapshotDto | None) -> dict[str, Any]:
    if plan is None:
        return {}
    return asdict(
        NoticePlan(plan.name, plan.type, plan.traffic_limit, plan.device_limit, plan.duration)
    )
