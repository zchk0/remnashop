import httpx
import pytest
from sqlalchemy import text

from app.core.enums import CaptchaMode, SubscriptionStatus
from app.modules.settings.dto import UpdateBotRequirementsDto
from app.modules.subscriptions.dto import CreateSubscriptionDto
from app.modules.tobevpn import (
    ConfirmDeviceSignInDto,
    ConfirmDeviceSignInUseCase,
    DeviceSignInOutcome,
)
from app.modules.tobevpn.device_binder import DeviceBinder
from app.modules.tobevpn.trial_user import trial_username
from app.modules.tobevpn.usecases import PruneDeviceSignInsUseCase
from tests.fakes.remnawave import _user_payload
from tests.modules.subscriptions.factories import make_plan_snapshot
from tests.modules.tobevpn.conftest import add_session
from tests.modules.tobevpn.test_device_lifecycle import guest, linked, make_expiry, post
from tests.modules.tobevpn.test_panel import hwid, panel

__all__ = ["guest", "linked", "panel", "post"]

REQUEST, STATUS = "/api/auth/request", "/api/auth/status"
CREATE, CONFIRM, STATE = (f"/api/tv/pair/{name}" for name in ("create", "confirm", "status"))
DONE = {"success": True, "data": None}
WAITING = {"status": "pending", "telegram_id": None, "short_uuid": None}
GB = 1024**3


@pytest.fixture
def get(client):
    async def send(path, **params):
        response = await client.get(path, params=params)
        return response.status_code, response.json()

    return send


@pytest.fixture
def stored(session):
    async def find(device_id="test-device"):
        result = await session.execute(
            text("SELECT * FROM tobevpn.device_sessions WHERE device_id=:id"), {"id": device_id}
        )
        return result.mappings().one()

    return find


@pytest.fixture
def confirm(test_container, user_repository, owner):
    async def run(token="token"):
        user = await user_repository.find_by_id(owner.id)
        async with test_container() as scope:
            use_case = await scope.get(ConfirmDeviceSignInUseCase)
            return await use_case(user, ConfirmDeviceSignInDto(token=token))

    return run


@pytest.fixture
async def requested(post, guest):
    """A guest's app has asked to sign in."""
    status, body = await post(REQUEST, auth_token="token")
    assert (status, body) == (200, {"success": True, "data": {"auth_token": "token"}})


async def age(session, table, seconds):
    await session.execute(
        text(f"UPDATE tobevpn.{table} SET created_at=now()-make_interval(secs => :age)"),
        {"age": seconds},
    )


def add_guest(panel, used=0, **fields):
    payload = _user_payload(
        user_id=900, username=trial_username("test-device"), expire_at=make_expiry()
    )
    payload["userTraffic"]["lifetimeUsedTrafficBytes"] = used
    panel.users[900] = payload | fields


async def test_request_makes_a_token_for_the_link(post, get, guest, panel):
    panel.broken["/api/users"] = "refused"
    status, body = await post(REQUEST)
    assert status == 200
    token = body["data"]["auth_token"]
    assert 0 < len(token) <= 64
    assert await get(STATUS, token=token) == (200, {"success": True, "data": WAITING})
    # asked again with the same token
    assert await post(REQUEST, auth_token=token, device_id="test-device") == (200, body)


async def test_request_refusals(post, client, requested, session):
    assert (await post(REQUEST, device_id="other"))[0] == 403
    await add_session(session, "other", "other-token")
    response = await client.post(
        REQUEST, headers={"Authorization": "Bearer other-token"}, json={"auth_token": "token"}
    )
    assert response.status_code == 403
    assert response.json()["detail"] == "Auth token belongs to a different session"
    # the same device signed in anew: the old link must not serve the new session
    await session.execute(text("UPDATE tobevpn.device_sessions SET session_id=gen_random_uuid()"))
    assert (await post(REQUEST, auth_token="token"))[0] == 403
    assert (await post(REQUEST, auth_token="a\x00b"))[0] == 422
    assert (await client.post(REQUEST, json={})).status_code == 401


async def test_request_names_a_panel_user(post, guest, panel):
    refused = (
        403,
        {"code": "PERMISSION_DENIED", "detail": "Panel user does not belong to this device"},
    )
    assert await post(REQUEST, panel_user_id=900) == refused
    add_guest(panel)
    assert (await post(REQUEST, panel_user_id=900))[0] == 200
    assert await post(REQUEST, panel_user_id=901) == refused
    assert await post(REQUEST, panel_user_id=900, panel_user_uuid="panel") == refused
    panel.broken["/api/users"] = "refused"
    assert (await post(REQUEST, panel_user_id=900))[0] == 503


async def test_request_of_a_linked_device_names_its_own(post, device, panel):
    panel.broken["/api/users"] = "refused"
    assert (await post(REQUEST, panel_user_id=456, panel_user_uuid="panel"))[0] == 200


async def test_requests_are_limited(post, guest):
    for _ in range(20):
        assert (await post(REQUEST))[0] == 200
    assert (await post(REQUEST))[0] == 429


async def test_status_of_an_unknown_token(get):
    assert await get(STATUS, token="no") == (
        200,
        {"success": False, "message": "Token not found"},
    )


async def test_confirm_links_the_device(confirm, requested, get, panel, linked, stored):
    profile = panel.add(456)
    add_guest(panel, used=5 * GB)
    assert (await confirm()).outcome is DeviceSignInOutcome.DONE
    row = await linked()
    assert (row["telegram_id"], row["panel_user_id"]) == (123, 456)
    assert row["short_uuid"] == profile["shortUuid"]
    # what the guest used is added to what was saved before
    assert row["anon_traffic_bytes"] == 1000 + 5 * GB
    assert (await stored())["verified_telegram_id"] == 123
    assert 900 not in panel.users
    assert "device_id: test-device" in panel.users[456]["description"]
    # only a new trial pays for the guest's traffic
    assert panel.users[456]["trafficLimitBytes"] == 0
    assert await get(STATUS, token="token") == (
        200,
        {
            "success": True,
            "data": {
                "status": "completed",
                "telegram_id": 123,
                "short_uuid": profile["shortUuid"],
            },
        },
    )
    assert (await confirm()).outcome is DeviceSignInOutcome.UNKNOWN_TOKEN


@pytest.mark.parametrize(
    "change",
    [
        "UPDATE tobevpn.device_sessions SET revoked_at=now()",
        "UPDATE tobevpn.device_sessions SET session_id=gen_random_uuid()",
        "UPDATE tobevpn.device_sessions SET refresh_expires_at=now()-interval '1 second'",
        "UPDATE tobevpn.auth_tokens SET created_at=now()-interval '1 day'",
        "UPDATE tobevpn.auth_tokens SET device_session_id=NULL",
    ],
    ids=["revoked", "another-session", "expired-session", "expired-token", "no-session"],
)
async def test_confirm_needs_the_session_that_asked(
    change, confirm, requested, session, panel, linked
):
    panel.add(456)
    await session.execute(text(change))
    assert (await confirm()).outcome is DeviceSignInOutcome.UNKNOWN_TOKEN
    assert (await linked())["telegram_id"] is None


@pytest.mark.parametrize(
    ("change", "outcome"),
    [
        ("UPDATE tobevpn.device_sessions SET revoked_at=now()", DeviceSignInOutcome.FAILED),
        ("UPDATE tobevpn.auth_tokens SET status='completed'", DeviceSignInOutcome.ALREADY_USED),
    ],
)
async def test_confirm_overtaken_while_the_panel_answers(
    change, outcome, confirm, requested, session, panel, linked, monkeypatch
):
    panel.add(456)
    count = DeviceBinder.count_others

    async def overtaken(self, *args):
        await session.execute(text(change))
        return await count(self, *args)

    monkeypatch.setattr(DeviceBinder, "count_others", overtaken)
    assert (await confirm()).outcome is outcome
    assert (await linked())["telegram_id"] is None


async def test_confirm_over_the_device_limit(confirm, requested, get, panel, linked):
    panel.add(456)
    panel.devices[456] = [hwid(name) for name in "abc"]
    result = await confirm()
    assert (result.outcome, result.device_limit) == (DeviceSignInOutcome.DEVICE_LIMIT, 3)
    assert (await linked())["telegram_id"] is None
    # the link still works once a device is removed
    assert (await get(STATUS, token="token"))[1]["data"] == WAITING
    panel.devices[456].pop()
    assert (await confirm()).outcome is DeviceSignInOutcome.DONE


async def test_confirm_counts_linked_devices_when_the_panel_hides_them(
    confirm, requested, session, panel
):
    panel.add(456, hwidDeviceLimit=1)
    panel.broken["/api/hwid"] = "refused"
    await session.execute(
        text("""INSERT INTO tobevpn.linked_devices(device_id,telegram_id,anon_traffic_bytes)
                VALUES('tablet',123,0)""")
    )
    assert (await confirm()).outcome is DeviceSignInOutcome.DEVICE_LIMIT


async def test_confirm_with_a_silent_panel_can_be_repeated(confirm, requested, get, panel):
    panel.add(456)
    panel.broken["/api/users"] = "refused"
    assert (await confirm()).outcome is DeviceSignInOutcome.FAILED
    assert (await get(STATUS, token="token"))[1]["data"] == WAITING
    panel.broken.clear()
    assert (await confirm()).outcome is DeviceSignInOutcome.DONE


async def test_newcomer_gets_the_trial(
    confirm, requested, panel, add_plan, linked, owner, subscription_repository, user_repository
):
    await add_plan("trial", durations=((3, 0),), trial=True)
    add_guest(panel, used=30 * GB)
    assert (await confirm()).outcome is DeviceSignInOutcome.DONE
    [subscription] = await subscription_repository.get_active_by_user(owner.id)
    created = panel.users[subscription.remnawave_user_id]
    assert created["telegramId"] == 123
    assert created["trafficLimitBytes"] == 70 * GB
    assert (await linked())["panel_user_id"] == subscription.remnawave_user_id
    assert not (await user_repository.find_by_id(owner.id)).is_trial_available
    assert 900 not in panel.users


async def test_newcomer_without_a_trial(confirm, requested, panel, add_plan, session, get):
    assert (await confirm()).outcome is DeviceSignInOutcome.NO_TRIAL_PLAN
    # a paid one is bought in the shop, never given away here
    await add_plan("paid", durations=((3, 10),), trial=True)
    assert (await confirm()).outcome is DeviceSignInOutcome.NO_TRIAL_PLAN
    await session.execute(text("UPDATE public.users SET is_trial_available=false"))
    session.expire_all()
    assert (await confirm()).outcome is DeviceSignInOutcome.TRIAL_USED
    assert (await get(STATUS, token="token"))[1]["data"] == WAITING


async def test_newcomer_has_to_pass_the_captcha(
    confirm, requested, panel, add_plan, settings_repository
):
    await add_plan("trial", durations=((3, 0),), trial=True)
    await settings_repository.update_bot_requirements(
        UpdateBotRequirementsDto(
            channel_required=False,
            channel_id=None,
            channel_url=None,
            trial_channel_guard=False,
            trial_captcha_enabled=True,
            trial_captcha_mode=CaptchaMode.ALWAYS,
        )
    )
    assert (await confirm()).outcome is DeviceSignInOutcome.CAPTCHA_REQUIRED


async def test_newcomer_whose_trial_fails(confirm, requested, panel, add_plan, owner, session):
    await add_plan("trial", durations=((3, 0),), trial=True)
    create = panel._inner

    def refuse(request):
        if request.method == "POST" and request.url.path == "/api/users":
            return httpx.Response(500, json={"message": "offline"})
        return create(request)

    panel._inner = refuse
    assert (await confirm()).outcome is DeviceSignInOutcome.TRIAL_FAILED
    session.expire_all()
    panel._inner = create
    assert (await confirm()).outcome is DeviceSignInOutcome.DONE


async def test_a_panel_user_somebody_owns_is_kept(
    confirm, requested, panel, linked, owner, add_plan, subscription_repository
):
    panel.add(456)
    add_guest(panel, used=GB, telegramId=777)
    assert (await confirm()).outcome is DeviceSignInOutcome.DONE
    assert 900 in panel.users
    assert (await linked())["anon_traffic_bytes"] == 1000


async def test_a_panel_user_with_a_subscription_is_kept(
    confirm, requested, panel, owner, add_plan, subscription_repository
):
    panel.add(456)
    add_guest(panel, used=GB)
    await subscription_repository.create(
        CreateSubscriptionDto(
            user_id=owner.id,
            remnawave_user_id=900,
            status=SubscriptionStatus.ACTIVE,
            traffic_limit=100,
            device_limit=3,
            plan_snapshot=make_plan_snapshot(plan_id=await add_plan("standard")),
            expire_at=make_expiry(),
            url="https://fake-panel.test/sub/old",
        )
    )
    assert (await confirm()).outcome is DeviceSignInOutcome.DONE
    assert 900 in panel.users


@pytest.fixture
async def tv(session, client):
    """Another device showing its code."""
    await add_session(session, "tv", "tv-token")
    await session.execute(
        text("UPDATE tobevpn.device_sessions SET verified_telegram_id=NULL WHERE device_id='tv'")
    )
    response = await client.post(CREATE, headers={"Authorization": "Bearer tv-token"}, json={})
    data = response.json()["data"]
    assert data["expires_in"] == 300 and len(data["code"]) == 16
    return data["code"]


async def test_tv_pairing(post, get, device, tv, panel, linked, stored):
    profile = panel.add(456)
    waiting = {"success": True, "data": {"status": "pending", "telegram_id": None}}
    assert await get(STATE, code=tv) == (200, waiting)
    assert await post(CONFIRM, code=tv, telegram_id=123) == (200, DONE)
    row = await linked("tv")
    assert (row["telegram_id"], row["panel_user_id"]) == (123, 456)
    assert (await stored("tv"))["verified_telegram_id"] == 123
    completed = {
        "status": "completed",
        "telegram_id": 123,
        "short_uuid": profile["shortUuid"],
        "panel_user_uuid": None,
        "panel_user_id": 456,
    }
    assert await get(STATE, code=tv) == (200, {"success": True, "data": completed})
    status, body = await post(CONFIRM, code=tv)
    assert (status, body["detail"]) == (409, "Pairing code already used")
    panel.broken["/api/users"] = "refused"
    completed |= {"short_uuid": None, "panel_user_id": None}
    assert (await get(STATE, code=tv))[1]["data"] == completed


async def test_tv_is_not_verified_by_an_unverified_phone(
    post, device, tv, panel, session, linked, stored
):
    panel.add(456)
    await session.execute(text("UPDATE tobevpn.device_sessions SET verified_telegram_id=NULL"))
    assert await post(CONFIRM, code=tv) == (200, DONE)
    assert (await linked("tv"))["telegram_id"] == 123
    assert (await stored("tv"))["verified_telegram_id"] is None


async def test_a_tv_session_opened_later_is_not_verified(post, device, tv, panel, session, stored):
    panel.add(456)
    await session.execute(
        text("UPDATE tobevpn.device_sessions SET session_id=gen_random_uuid() WHERE device_id='tv'")
    )
    assert await post(CONFIRM, code=tv) == (200, DONE)
    assert (await stored("tv"))["verified_telegram_id"] is None


async def test_tv_pairing_refusals(post, get, device, tv, panel, session):
    async def refused(**body):
        status, answer = await post(CONFIRM, **body)
        return status, answer["detail"]

    assert await refused(code=tv, telegram_id=9) == (
        403,
        "telegram_id does not match current device session",
    )
    assert await refused(code=tv) == (403, "telegram_id not authenticated")
    panel.add(456)
    assert await refused(code="NO") == (404, "Pairing code not found")
    panel.broken["/api/users"] = "refused"
    assert (await refused(code=tv))[0] == 503
    panel.broken.clear()
    await age(session, "tv_pairing_codes", 301)
    assert await refused(code=tv) == (410, "Pairing code expired")
    assert (await get(STATE, code=tv))[1]["data"] == {"status": "expired", "telegram_id": None}
    assert (await get(STATE, code="NO"))[1] == {
        "success": False,
        "message": "Pairing code not found",
    }


async def test_tv_pairing_needs_a_linked_phone(post, guest, tv, panel):
    assert (await post(CONFIRM, code=tv))[0] == 403


async def test_tv_over_the_device_limit(post, get, device, tv, panel):
    panel.add(456)
    panel.devices[456] = [hwid(name) for name in "abc"]
    assert await post(CONFIRM, code=tv) == (
        200,
        {"success": False, "message": "Device limit reached. Maximum is 3."},
    )
    # nothing is spent: the same code works after a device is removed
    assert (await get(STATE, code=tv))[1]["data"]["status"] == "pending"
    panel.devices[456].pop()
    assert await post(CONFIRM, code=tv) == (200, DONE)


async def test_pruning(test_container, session, post, device, tv, panel):
    await post(REQUEST, auth_token="fresh")
    await session.execute(
        text("""
            INSERT INTO tobevpn.auth_tokens(token,device_id,status,created_at) VALUES
            ('old','d','pending',now()-interval '25 hours'),
            ('done','d','completed',now()-interval '25 hours');
        """)
    )
    await session.execute(
        text("""
            INSERT INTO tobevpn.tv_pairing_codes(code,device_id,status,created_at) VALUES
            ('OLD','d','pending',now()-interval '16 minutes'),
            ('ASKED','d','pending',now()-interval '6 minutes')
        """)
    )
    await add_session(session, "gone", "gone-token")
    await session.execute(
        text("""UPDATE tobevpn.device_sessions SET refresh_expires_at=now()-interval '1 day'
                WHERE device_id='gone'""")
    )
    async with test_container() as scope:
        assert await (await scope.get(PruneDeviceSignInsUseCase)).system() == 3

    async def left(column, table):
        return set(await session.scalars(text(f"SELECT {column} FROM tobevpn.{table}")))

    assert await left("token", "auth_tokens") == {"fresh", "done"}
    assert await left("code", "tv_pairing_codes") == {"ASKED", tv}
    assert await left("device_id", "device_sessions") == {"test-device", "tv"}
