from decimal import Decimal
from typing import Optional
from uuid import UUID

import pytest

from app.core.config import AppConfig
from app.core.enums import PlanAvailability, PlanType
from app.modules.plans.dto import (
    CreatePlanDto,
    PlanAccessDto,
    PlanSquadsDto,
    ReorderPlansDto,
    SetPlanDurationDto,
    UpdatePlanDto,
)
from app.modules.tobevpn.api import dependencies

CONFIG = "/api/config"
SQUADS = (UUID(int=7), UUID(int=3))
MISSING = {"success": False, "message": "Trial plan is not configured", "data": None}


@pytest.fixture
def add_plan(plan_repository):
    async def add(
        name: str,
        availability: PlanAvailability = PlanAvailability.NEW,
        *,
        days: tuple[int, ...] = (3,),
        traffic: int = 10,
        squads: tuple[UUID, ...] = (),
        external_squad: Optional[UUID] = None,
        trial: bool = True,
        active: bool = True,
    ) -> int:
        plan = await plan_repository.create(
            CreatePlanDto(
                public_code=name,
                name=name,
                type=PlanType.BOTH,
                traffic_limit=traffic,
                device_limit=1,
                is_trial=trial,
            )
        )
        await plan_repository.set_durations(
            plan.id,
            [
                SetPlanDurationDto(days=value, order_index=index, base_price=Decimal(0))
                for index, value in enumerate(days)
            ],
        )
        await plan_repository.update_squads(
            plan.id, PlanSquadsDto(internal_squads=list(squads), external_squad=external_squad)
        )
        await plan_repository.update_access(
            plan.id,
            PlanAccessDto(availability=availability, allowed_telegram_ids=[], allowed_emails=[]),
        )
        await plan_repository.update(UpdatePlanDto(plan_id=plan.id, is_active=active))
        return plan.id

    return add


async def test_trial_plan(client, add_plan):
    plan = await add_plan(
        "Trial",
        days=(5, 3),
        squads=SQUADS,
        external_squad=UUID(int=9),
    )
    response = await client.get(CONFIG)
    assert response.status_code == 200
    assert response.json() == {
        "success": True,
        "data": {
            "trial_plan_id": plan,
            "trial_plan_name": "Trial",
            "free_squad_uuid": str(SQUADS[0]),
            "free_squad_uuids": [str(squad) for squad in SQUADS],
            "external_squad_uuid": str(UUID(int=9)),
            "free_trial_traffic_bytes": 10 * 1024**3,
            "free_trial_days": 5,
        },
    }


async def test_plan_choice(client, add_plan, plan_repository):
    for availability in PlanAvailability:
        if availability not in (PlanAvailability.NEW, PlanAvailability.ALL):
            await add_plan(availability.value, availability)
    await add_plan("Off", active=False)
    await add_plan("Paid", trial=False)
    await add_plan("Without durations", days=())
    assert (await client.get(CONFIG)).json() == MISSING

    async def chosen() -> int:
        return (await client.get(CONFIG)).json()["data"]["trial_plan_id"]

    everybody = await add_plan("Everybody", PlanAvailability.ALL, traffic=0)
    data = (await client.get(CONFIG)).json()["data"]
    assert (data["trial_plan_id"], data["free_trial_traffic_bytes"]) == (everybody, 0)
    assert (data["free_squad_uuid"], data["free_squad_uuids"]) == (None, [])
    assert data["external_squad_uuid"] is None

    first, second = await add_plan("First"), await add_plan("Second")
    assert await chosen() == first
    rest = [p.id for p in await plan_repository.list_all() if p.id not in (first, second)]
    await plan_repository.reorder(ReorderPlansDto(plan_ids=[*rest, second, first]))
    assert await chosen() == second


async def test_traffic_override(client, add_plan, config: AppConfig, monkeypatch):
    await add_plan("Trial")
    monkeypatch.setattr(config.tobevpn, "anonymous_trial_traffic_gb", 2)
    data = (await client.get(CONFIG)).json()["data"]
    assert data["free_trial_traffic_bytes"] == 2 * 1024**3


async def test_address_quota(client, monkeypatch):
    monkeypatch.setattr(dependencies, "_RATE_LIMIT", 1)
    assert (await client.get(CONFIG)).status_code == 200
    refused = await client.get(CONFIG)
    assert refused.status_code == 429
    assert refused.json() == {"code": "RATE_LIMITED", "detail": "Rate limit exceeded"}
    assert int(refused.headers["retry-after"]) > 0
