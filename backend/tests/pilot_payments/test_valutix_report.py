from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
from fastapi import HTTPException
from httpx import Response

from app.core.enums import PaymentGatewayType
from app.modules.settings.dto import UpdateShopSettingsDto
from app.modules.transactions.api import fork_valutix_report
from app.modules.transactions.api.fork_valutix_report import (
    OrderReceipt,
    gateway_token,
    receipt,
    settlement,
)
from tests.modules.transactions.gateways.support import HttpRecorder, json_response


async def test_report_uses_provider_settlement_and_keeps_real_and_test_receipts_separate(redis):
    pid = uuid4()
    now = datetime.now(UTC)
    body = {
        "id": str(pid),
        "status": "COMPLETED",
        "currency": "RUB",
        "isTest": False,
        "createdAt": now.isoformat(),
        "amount": "500",
        "settlementCurrency": "RUB",
        "received": "472.35",
    }
    http = HttpRecorder(json_response(body))
    order = await receipt(http.client, redis, "fixture", pid)
    assert http.last.url.path == f"/v1/orders/{pid}"
    assert http.last.headers["X-Api-Token"] == "fixture"
    start, end = now - timedelta(minutes=1), now + timedelta(minutes=1)
    assert settlement(order, start, end) == Decimal("472.35")
    assert settlement(order.model_copy(update={"is_test": True}), start, end) is None
    assert settlement(order.model_copy(update={"status": "CANCELED"}), start, end) is None
    assert settlement(order, end, end + timedelta(days=1)) is None
    with pytest.raises(HTTPException, match="another currency"):
        settlement(order.model_copy(update={"settlement_currency": "USD"}), start, end)
    with pytest.raises(HTTPException, match="valid settlement"):
        settlement(order.model_copy(update={"received": None}), start, end)


async def test_report_respects_retry_after(redis):
    http = HttpRecorder(lambda request: Response(429, headers={"Retry-After": "17"}))
    for _ in range(2):
        with pytest.raises(HTTPException) as caught:
            await receipt(http.client, redis, "fixture", uuid4())
        assert caught.value.status_code == 429
        assert int(caught.value.headers["Retry-After"]) <= 17
    assert len(http.requests) == 1


async def test_valutix_report_reads_shared_gateway_key(gateway_repository, uow):
    async with uow:
        await gateway_repository.update_settings(PaymentGatewayType.VALUTIX, {"api_key": "fixture"})
    async with uow:
        assert await gateway_token(gateway_repository) == "fixture"


def test_rejects_non_boolean_test_marker():
    with pytest.raises(ValueError):
        OrderReceipt.model_validate(
            {
                "id": str(uuid4()),
                "status": "COMPLETED",
                "currency": "RUB",
                "isTest": "false",
                "createdAt": datetime.now(UTC).isoformat(),
            }
        )


async def test_report_has_admin_and_independent_legacy_authorization(
    client,
    owner_auth_headers,
    monkeypatch,
    gateway_repository,
    uow,
):
    now = datetime.now(UTC)
    params = {"from_date": now.isoformat(), "until_date": (now + timedelta(days=1)).isoformat()}
    admin_url = "/api/v1/transactions/valutix-report"
    legacy_url = "/api/v1/reports/valutix"
    assert (await client.get(admin_url, params=params)).status_code == 401
    assert (await client.get(legacy_url, params=params)).status_code == 401

    async with uow:
        await gateway_repository.update_settings(PaymentGatewayType.VALUTIX, {"api_key": "fixture"})
    result = await client.get(admin_url, params=params, headers=owner_auth_headers)
    assert result.status_code == 200
    assert result.json() == {
        "total_received_rub": "0",
        "completed_payments": 0,
        "next_cursor": None,
    }

    monkeypatch.setenv("VALUTIX_REPORT_TOKEN", "fixture-report")
    assert (
        await client.get(legacy_url, params=params, headers=owner_auth_headers)
    ).status_code == 401
    result = await client.get(
        legacy_url + "/orders", params=params, headers={"X-Valutix-Report-Token": "fixture-report"}
    )
    assert result.status_code == 200
    assert result.json() == {"orders": [], "next_cursor": None}


async def test_dashboard_report_days_follow_the_shop_timezone(
    client,
    owner_auth_headers,
    monkeypatch,
    gateway_repository,
    settings_repository,
    uow,
):
    async with uow:
        await gateway_repository.update_settings(PaymentGatewayType.VALUTIX, {"api_key": "fixture"})
        await settings_repository.update_shop_settings(
            UpdateShopSettingsDto(timezone="Asia/Novosibirsk", fields_set=frozenset({"timezone"}))
        )

    async def references(_repo, start, end, _cursor, _size):
        assert start == datetime(2026, 12, 14, 16, tzinfo=UTC)
        assert end == datetime(2026, 12, 15, 18, tzinfo=UTC)
        return [], None

    monkeypatch.setattr(fork_valutix_report, "references", references)
    path = "/api/v1/transactions/valutix-report/days"
    params = {"from_day": "2026-12-15", "through_day": "2026-12-15"}
    assert (await client.get(path, params=params)).status_code == 401
    result = await client.get(path, params=params, headers=owner_auth_headers)
    assert result.status_code == 200
    assert result.json()["completed_payments"] == 0
    reversed_range = await client.get(
        path, params={**params, "through_day": "2026-12-14"}, headers=owner_auth_headers
    )
    assert reversed_range.status_code == 422
