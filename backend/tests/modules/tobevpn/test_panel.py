import asyncio
import logging
from datetime import datetime, timedelta, timezone
from uuid import UUID

import httpx
import pytest
from loguru import logger
from remnapy import RemnawaveSDK
from sqlalchemy import text

from app.core.enums import SubscriptionStatus
from app.core.logger import InterceptHandler
from app.core.utils.time import datetime_now
from app.modules.subscriptions.device_name_repository import DeviceNameRepository
from app.modules.subscriptions.dto import CreateSubscriptionDto
from app.modules.tobevpn import panel as panel_module
from tests.fakes.remnawave import _user_payload, make_fake_remnawave_transport
from tests.modules.subscriptions.factories import make_plan_snapshot
from tests.modules.tobevpn.conftest import HEADERS

NOW = "2026-05-01T10:00:00Z"
UID = str(UUID(int=1))
TRAFFIC, DEVICES, NODES = "/api/device/traffic", "/api/devices", "/api/panel/nodes"
USERS, INFO = "/api/panel/user-by-telegram/123", "/api/panel/sub/short/info"
MISSING = {"is_found": False, "user": None, "links": None, "subscription_url": None}
NOT_LINKED = "Current device session is not linked to a Telegram user"

INFO_PAYLOAD = {
    "isFound": True,
    "user": {
        "shortUuid": "short",
        "username": "rs_1",
        "daysLeft": 12,
        "trafficUsed": "1 GiB",
        "trafficLimit": "10 GiB",
        "lifetimeTrafficUsed": "2 GiB",
        "trafficUsedBytes": "1073741824",
        "trafficLimitBytes": "10737418240",
        "lifetimeTrafficUsedBytes": "2147483648",
        "trafficLimitStrategy": "DAY",
        "expiresAt": NOW,
        "userStatus": "ACTIVE",
        "isActive": True,
    },
    "links": ["vless://link"],
    "ssConfLinks": {"a": "ssconf://b"},
    "subscriptionUrl": "https://panel.example/short",
}
NODE_PAYLOAD = {
    "uuid": UID,
    "id": 5,
    "name": "Node",
    "address": "192.0.2.1",
    "port": 2222,
    "proxyUrl": "socks5://hidden-proxy",
    "note": "hidden-note",
    "isConnected": True,
    "isDisabled": False,
    "isConnecting": False,
    "lastStatusChange": NOW,
    "lastStatusMessage": None,
    "xrayUptime": 12,
    "isTrafficTrackingActive": True,
    "trafficResetDay": 1,
    "trafficLimitBytes": 10,
    "trafficUsedBytes": 5,
    "notifyPercent": 80,
    "usersOnline": 3,
    "viewPosition": 1,
    "countryCode": "NL",
    "consumptionMultiplier": 1.5,
    "createdAt": NOW,
    "updatedAt": NOW,
    "configProfile": {
        "activeConfigProfileUuid": UID,
        "activeInbounds": [
            {
                "uuid": UID,
                "profileUuid": UID,
                "tag": "VLESS",
                "type": "vless",
                "network": "tcp",
                "security": "reality",
                "port": 443,
                "rawInbound": {"privateKey": "hidden-key"},
            }
        ],
    },
    "providerUuid": UID,
    "provider": {
        "uuid": UID,
        "name": "Host",
        "faviconLink": None,
        "loginUrl": None,
        "createdAt": NOW,
        "updatedAt": NOW,
    },
    "tags": ["EU"],
    "activePluginUuid": None,
}


class Panel:
    """The shared fake plus the pages only the apps read. `broken` answers in place of a path."""

    def __init__(self):
        inner, self.users, self.devices = make_fake_remnawave_transport()
        self._inner = inner.handler
        self.answers = {"/api/nodes": [NODE_PAYLOAD], "/api/sub/short/info": INFO_PAYLOAD}
        self.broken = {}

    async def __call__(self, request):
        path = request.url.path
        for prefix, problem in self.broken.items():
            if not path.startswith(prefix):
                continue
            if isinstance(problem, httpx.Response):
                return problem
            if problem == "silent":
                await asyncio.sleep(30)
            raise httpx.ConnectError("offline")
        if path in self.answers:
            return httpx.Response(200, json={"response": self.answers[path]})
        return self._inner(request)

    def add(self, panel_id, **fields):
        payload = _user_payload(
            user_id=panel_id,
            username=f"rs_{panel_id}",
            expire_at=datetime(2099, 1, 1, tzinfo=timezone.utc),
            hwid_device_limit=3,
            active_internal_squads=[UID],
        )
        self.users[panel_id] = payload | {"telegramId": 123, **fields}
        return self.users[panel_id]


@pytest.fixture
async def panel(test_container, monkeypatch):
    fake = Panel()
    client = httpx.AsyncClient(
        transport=httpx.MockTransport(fake), base_url="http://fake-panel.test/api"
    )
    sdk, shared = RemnawaveSDK(client=client), await test_container.get(RemnawaveSDK)
    for name in ("users", "nodes", "hwid", "subscription"):
        monkeypatch.setattr(shared, name, getattr(sdk, name))
    monkeypatch.setattr(panel_module, "_PANEL_TIMEOUT_S", 0.3)
    yield fake
    await client.aclose()


PROBLEMS = pytest.mark.parametrize(
    "problem",
    [
        "refused",
        "silent",
        httpx.Response(500, json={"message": "offline"}),
        httpx.Response(200, json={"response": {"unexpected": "hidden-value"}}),
    ],
    ids=["refused", "silent", "error", "unexpected"],
)


async def refusal(client, path, params=None):
    response = await client.get(path, headers=HEADERS, params=params)
    assert response.json()["code"] == "PERMISSION_DENIED"
    return response.status_code, response.json()["detail"]


def hwid(name, **fields):
    return {
        "hwid": name,
        "userId": 1,
        "platform": "Android",
        "osVersion": "15",
        "deviceModel": f"Model {name}",
        "userAgent": "ToBeVPN/1",
        "requestIp": "192.0.2.9",
        "createdAt": NOW,
        "updatedAt": NOW,
        **fields,
    }


async def test_traffic(client, device, session):
    async def used(params=None):
        response = await client.get(TRAFFIC, headers=HEADERS, params=params)
        assert response.status_code == 200
        return response.json()

    assert await used() == {"success": True, "data": {"anon_traffic_bytes": 0}}
    # a guest has no Telegram account yet
    await session.execute(
        text("UPDATE tobevpn.linked_devices SET anon_traffic_bytes=5000000000,telegram_id=NULL")
    )
    assert (await used({"device_id": "test-device"}))["data"] == {"anon_traffic_bytes": 5000000000}
    assert await refusal(client, TRAFFIC, {"device_id": "other"}) == (
        403,
        "device_id does not match current device session",
    )
    await session.execute(text("DELETE FROM tobevpn.linked_devices"))
    assert (await used())["data"] == {"anon_traffic_bytes": 0}


@pytest.mark.parametrize("path", [TRAFFIC, DEVICES, NODES, USERS, INFO])
async def test_token_is_required(client, device, panel, path):
    panel.add(1)
    assert (await client.get(path)).status_code == 401
    wrong = {"Authorization": "Bearer wrong"}
    assert (await client.get(path, headers=wrong)).status_code == 401


async def test_only_own_data(client, device, session, panel):
    panel.add(1, telegramId=124)
    foreign = (403, "telegram_id does not match current device session")
    assert await refusal(client, "/api/panel/user-by-telegram/124") == foreign
    assert await refusal(client, DEVICES, {"telegram_id": 124}) == foreign
    assert await refusal(client, "/api/panel/sub/other/info") == (
        403,
        "short_uuid does not match current device session",
    )
    # the panel holds nobody with this customer's id
    assert (await client.get(USERS, headers=HEADERS)).json() == {"response": []}
    assert await refusal(client, DEVICES) == (403, "telegram_id not authenticated")
    await session.execute(
        text("UPDATE tobevpn.linked_devices SET telegram_id=NULL,short_uuid=NULL")
    )
    assert await refusal(client, USERS) == (403, NOT_LINKED)
    assert await refusal(client, DEVICES) == (403, NOT_LINKED)
    assert await refusal(client, INFO) == (
        403,
        "Current device session is not linked to a subscription",
    )


async def test_panel_users(client, device, panel):
    second = panel.add(2, trafficLimitBytes=10, tag="PRO", email="a@example.com")
    first = panel.add(1)
    panel.add(3, telegramId=124)
    response = await client.get(USERS, headers=HEADERS)
    assert response.status_code == 200
    users = response.json()["response"]
    assert [user["id"] for user in users] == [1, 2]
    assert users[1] == {
        "id": 2,
        "short_uuid": second["shortUuid"],
        "username": "rs_2",
        "status": "ACTIVE",
        "expire_at": "2099-01-01T00:00:00Z",
        "subscription_url": second["subscriptionUrl"],
        "traffic_limit_bytes": 10,
        "traffic_limit_strategy": "NO_RESET",
        "user_traffic": {
            "used_traffic_bytes": 0,
            "lifetime_used_traffic_bytes": 0,
            "online_at": None,
            "first_connected_at": None,
            "last_connected_node_uuid": None,
        },
        "created_at": second["createdAt"].replace("+00:00", "Z"),
        "updated_at": second["updatedAt"].replace("+00:00", "Z"),
        "telegram_id": 123,
        "email": "a@example.com",
        "description": None,
        "tag": "PRO",
        "hwid_device_limit": 3,
        "external_squad_uuid": None,
        "active_internal_squads": [{"uuid": UID, "name": "fake-squad"}],
        "last_traffic_reset_at": None,
    }
    # an int parser in the released apps would choke on "10.0"
    assert '"traffic_limit_bytes":10,' in response.text
    for user in (first, second):
        for secret in ("trojanPassword", "ssPassword", "vlessUuid"):
            assert user[secret] not in response.text


async def test_nodes(client, device, session, panel):
    await session.execute(text("UPDATE tobevpn.linked_devices SET telegram_id=NULL"))
    response = await client.get(NODES, headers=HEADERS)
    assert response.status_code == 200
    (node,) = response.json()["response"]
    assert "hidden" not in response.text
    assert node["config_profile"]["active_inbounds"] == [
        {
            "uuid": UID,
            "profile_uuid": UID,
            "tag": "VLESS",
            "type": "vless",
            "network": "tcp",
            "security": "reality",
            "port": 443.0,
            "raw_inbound": None,
        }
    ]
    assert node["provider"]["name"] == "Host"
    expected = {"uuid": UID, "name": "Node", "address": "192.0.2.1", "port": 2222}
    expected |= {"is_connected": True, "is_disabled": False, "country_code": "NL"}
    expected |= {"view_position": 1, "users_online": 3, "tags": ["EU"], "xray_version": None}
    assert node | expected == node
    assert not {"id", "note", "proxy_url"} & node.keys()


@PROBLEMS
@pytest.mark.parametrize(
    "path,prefix,expected",
    [(USERS, "/api/users", []), (NODES, "/api/nodes", []), (INFO, "/api/sub", MISSING)],
)
async def test_panel_failure_is_an_empty_answer(
    client, device, panel, path, prefix, expected, problem, monkeypatch
):
    # every process sends the libraries' own log lines to loguru, the panel SDK's included
    monkeypatch.setattr(logging.getLogger(), "handlers", [InterceptHandler()])
    panel.add(1)
    panel.broken[prefix] = problem
    logged = []
    sink = logger.add(logged.append)
    try:
        response = await client.get(path, headers=HEADERS)
    finally:
        logger.remove(sink)
    assert (response.status_code, response.json()) == (200, {"response": expected})
    assert "Panel gave the apps no" in "".join(logged)
    assert "hidden" not in "".join(logged)


@PROBLEMS
@pytest.mark.parametrize("prefix", ["/api/users", "/api/hwid"])
async def test_devices_of_a_failed_panel(client, device, panel, prefix, problem):
    panel.add(1)
    panel.broken[prefix] = problem
    response = await client.get(DEVICES, headers=HEADERS)
    assert response.status_code == 503
    assert response.headers["retry-after"] == "5"
    assert response.json() == {
        "code": "SERVICE_UNAVAILABLE",
        "detail": "Remnawave panel is temporarily unavailable",
    }


async def test_devices(client, device, panel, session, owner, subscription_repository):
    async def listed(**params):
        response = await client.get(DEVICES, headers=HEADERS, params=params)
        assert response.status_code == 200, response.text
        assert response.json()["success"] is True
        assert "192.0.2.9" not in response.text
        return response.json()["data"]

    async def subscribe(panel_id):
        return await subscription_repository.create(
            CreateSubscriptionDto(
                user_id=owner.id,
                remnawave_user_id=panel_id,
                status=SubscriptionStatus.ACTIVE,
                traffic_limit=100,
                device_limit=3,
                expire_at=datetime_now() + timedelta(days=30),
                url="https://panel.example",
                plan_snapshot=make_plan_snapshot(plan_id=1),
            )
        )

    panel.add(2, hwidDeviceLimit=9)
    panel.add(1, hwidDeviceLimit=None)
    panel.devices[1] = [hwid("a"), hwid("b", deviceModel=None)]
    panel.devices[2] = [hwid("foreign")]
    data = await listed(telegram_id=123)
    assert (data["current_count"], data["max_devices"]) == (2, 0)
    assert data["devices"][0] == {
        "device_id": "a",
        "hwid": "a",
        "device_name": "Model a",
        "name": None,
        "device_type": "hwid",
        "platform": "Android",
        "device_model": "Model a",
        "user_agent": "ToBeVPN/1",
        "linked_at": None,
        "last_seen_at": None,
        "created_at": NOW,
        "last_fetched_at": NOW,
    }
    assert data["devices"][1]["device_name"] is None

    first, second = await subscribe(1), await subscribe(2)
    names = DeviceNameRepository(session)
    await names.set(first.id, "a", "Phone")
    await names.set(second.id, "a", "Another subscription's")

    async def choose(subscription_id):
        await session.execute(
            text(
                "INSERT INTO tobevpn.profile(user_id,current_subscription_id) VALUES(:user,:id)"
                " ON CONFLICT(user_id) DO UPDATE SET current_subscription_id=:id"
            ),
            {"user": owner.id, "id": subscription_id},
        )

    await choose(first.id)
    named = (await listed())["devices"][0]
    assert (named["name"], named["device_name"], named["device_model"]) == (
        "Phone",
        "Phone",
        "Model a",
    )
    # the chosen subscription is another profile, so its names don't describe these devices
    await choose(second.id)
    assert (await listed())["devices"][0]["name"] is None


async def test_subscription_info(client, device, panel):
    async def info():
        response = await client.get(INFO, headers=HEADERS)
        assert response.status_code == 200
        return response.json()["response"]

    user = panel.add(1, trafficLimitBytes=10, trafficLimitStrategy="DAY")
    panel.answers["/api/users/by-short-uuid/short"] = user
    found = await info()
    reset_at = found["user"].pop("next_traffic_reset_at")
    timestamp = found["user"].pop("next_traffic_reset_at_ts")
    assert int(datetime.fromisoformat(reset_at).timestamp()) == timestamp
    assert timestamp > datetime_now().timestamp()
    assert found == {
        "is_found": True,
        "user": {
            "short_uuid": "short",
            "username": "rs_1",
            "days_left": 12.0,
            "traffic_used": "1 GiB",
            "traffic_limit": "10 GiB",
            "lifetime_traffic_used": "2 GiB",
            "traffic_used_bytes": "1073741824",
            "traffic_limit_bytes": "10737418240",
            "lifetime_traffic_used_bytes": "2147483648",
            "traffic_limit_strategy": "DAY",
            "expires_at": NOW,
            "user_status": "ACTIVE",
            "is_active": True,
        },
        "links": ["vless://link"],
        "ss_conf_links": {"a": "ssconf://b"},
        "subscription_url": "https://panel.example/short",
    }
    user["trafficLimitBytes"] = 0
    assert (await info())["user"]["next_traffic_reset_at"] is None
    user["trafficLimitBytes"] = 10
    for problem in ("refused", "silent"):
        panel.broken["/api/users"] = problem
        found = await info()
        assert found["is_found"] is True
        assert found["user"]["next_traffic_reset_at"] is None
        assert found["user"]["next_traffic_reset_at_ts"] is None


async def test_removed_subscription(client, device, panel):
    panel.broken["/api/sub"] = httpx.Response(404, json={"message": "no", "errorCode": "A063"})
    response = await client.get(INFO, headers=HEADERS)
    assert (response.status_code, response.json()) == (200, {"response": MISSING})
