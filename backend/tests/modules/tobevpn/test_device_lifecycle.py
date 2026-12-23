from datetime import datetime, timezone

import httpx
import pytest
from sqlalchemy import text

from app.core.enums import AccessMode, PlanAvailability, SubscriptionStatus
from app.modules.referrals.dto import UpdateReferralSettingsDto
from app.modules.settings.dto import UpdateAccessSettingsDto
from app.modules.subscriptions.dto import CreateSubscriptionDto
from app.modules.tobevpn.trial_user import trial_username, with_device_notes
from tests.fakes.remnawave import _user_payload
from tests.modules.subscriptions.factories import make_plan_snapshot
from tests.modules.tobevpn.conftest import HEADERS, add_session
from tests.modules.tobevpn.test_panel import hwid, panel

__all__ = ["panel"]

REGISTER, UNLINK, ENSURE, EMAIL, REFERRER = (
    f"/api/device/{name}"
    for name in ("register", "unlink", "ensure-user", "save-email", "referrer")
)
DONE = {"success": True, "data": None}
USERNAME = trial_username("test-device")


@pytest.fixture
def post(client):
    async def send(path, **body):
        response = await client.post(path, headers=HEADERS, json=body)
        return response.status_code, response.json()

    return send


@pytest.fixture
def linked(session):
    async def find(device_id="test-device"):
        result = await session.execute(
            text("SELECT * FROM tobevpn.linked_devices WHERE device_id=:id"), {"id": device_id}
        )
        return result.mappings().one()

    return find


@pytest.fixture
async def guest(session, device):
    await session.execute(
        text("""UPDATE tobevpn.linked_devices SET telegram_id=NULL, panel_user_id=NULL,
                panel_user_uuid=NULL, short_uuid=NULL, anon_traffic_bytes=1000""")
    )


@pytest.fixture
async def subscription(owner, subscription_repository, add_plan):
    plan_id = await add_plan("standard")
    return await subscription_repository.create(
        CreateSubscriptionDto(
            user_id=owner.id,
            remnawave_user_id=456,
            status=SubscriptionStatus.ACTIVE,
            traffic_limit=100,
            device_limit=3,
            plan_snapshot=make_plan_snapshot(plan_id=plan_id),
            expire_at=make_expiry(),
            url="https://fake-panel.test/sub/old",
        )
    )


def make_expiry():
    return datetime(2099, 1, 1, tzinfo=timezone.utc)


async def events(session, name):
    result = await session.scalars(
        text("SELECT payload FROM public.event_outbox WHERE event_type=:name"), {"name": name}
    )
    return result.all()


async def test_register(post, device, panel, linked):
    profile = panel.add(456)
    panel.devices[456] = [hwid("test-device"), hwid("a"), hwid("b")]
    answer = await post(REGISTER, device_name="Pixel", device_type="phone", telegram_id=123)
    assert answer == (200, DONE)
    row = await linked()
    assert (row["device_name"], row["device_type"]) == ("Pixel", "phone")
    # the session's platform, the panel's current link, the same user's old uuid
    assert (row["platform"], row["short_uuid"]) == ("desktop", profile["shortUuid"])
    assert (row["panel_user_id"], row["panel_user_uuid"]) == (456, "panel")

    before = row["updated_at"]
    assert await post(REGISTER, device_id="test-device") == (200, DONE)
    assert await linked() == {**row, "updated_at": before}


async def test_register_moves_to_another_profile(post, device, panel, linked):
    panel.add(7)
    assert await post(REGISTER) == (200, DONE)
    row = await linked()
    assert (row["panel_user_id"], row["panel_user_uuid"]) == (7, None)


async def test_register_over_the_limit(post, device, panel, linked):
    panel.add(456)
    panel.devices[456] = [hwid("a"), hwid("b"), hwid("c")]
    before = await linked()
    refusal = {"success": False, "message": "Device limit reached. Maximum is 3."}
    assert await post(REGISTER, device_name="new") == (200, refusal)
    assert await linked() == before
    # the panel's list is unknown: it enforces the limit itself
    panel.broken["/api/hwid"] = "silent"
    assert await post(REGISTER) == (200, DONE)
    panel.broken.clear()
    panel.users[456]["hwidDeviceLimit"] = 0
    assert await post(REGISTER) == (200, DONE)


async def test_register_refusals(post, device, panel, session):
    async def refused(**body):
        status, answer = await post(REGISTER, **body)
        assert status == 403
        return answer["detail"]

    assert await refused() == "telegram_id not authenticated"
    assert await refused(telegram_id=9) == "telegram_id does not match current device session"
    assert await refused(device_id="x") == "device_id does not match current device session"
    panel.broken["/api/users"] = "silent"
    status, answer = await post(REGISTER)
    assert (status, answer["detail"]) == (503, "Remnawave panel is temporarily unavailable")


async def test_unlink_another_device(
    post, client, device, panel, session, subscription, subscription_repository, linked
):
    panel.add(456)
    panel.devices[456] = [hwid("test-device"), hwid("lost")]
    await add_session(session, "lost", "lost-token")
    await session.execute(
        text("""INSERT INTO tobevpn.linked_devices (device_id,telegram_id,panel_user_id,
                short_uuid,anon_traffic_bytes) VALUES ('lost',123,456,'short',5)""")
    )
    status, answer = await post(UNLINK, device_id="lost")
    assert status == 200
    data = answer["data"]
    url = panel.users[456]["subscriptionUrl"]
    assert data.pop("current_plan")["id"] == subscription.plan_snapshot.plan_id
    shown = data.pop("subscription")
    assert (shown["id"], shown["url"]) == (subscription.id, url)
    assert data == {
        "remaining_devices": 1,
        "subscription_url": url,
        "subscription_link_reset": True,
        "bot_subscription_updated": True,
        "bot_subscription_changed": True,
        "linked_devices_updated": 1,
        "notification_sent": True,
    }
    assert (await subscription_repository.get_by_id(subscription.id)).url == url
    assert (await linked())["short_uuid"] == panel.users[456]["shortUuid"]
    lost = await linked("lost")
    assert (lost["telegram_id"], lost["panel_user_id"], lost["short_uuid"]) == (None,) * 3
    assert lost["anon_traffic_bytes"] == 5
    headers = {"Authorization": "Bearer lost-token"}
    assert (await client.get("/api/device/traffic", headers=headers)).status_code == 401
    (payload,) = await events(session, "DeviceLinkResetEvent")
    assert url not in str(payload)


async def test_unlink_itself(post, device, panel, subscription, linked, session):
    panel.add(456)
    panel.devices[456] = [hwid("test-device")]
    old_link = panel.users[456]["shortUuid"]
    status, answer = await post(UNLINK)
    assert (status, answer["data"]["remaining_devices"]) == (200, 0)
    assert answer["data"]["subscription_url"] is None and "subscription" not in answer["data"]
    assert panel.users[456]["shortUuid"] == old_link
    assert (await linked())["telegram_id"] is None
    assert (await post(UNLINK))[0] == 401
    assert await events(session, "DeviceLinkResetEvent") == []


async def test_unlink_keeping_the_link(post, device, panel, subscription):
    panel.add(456)
    panel.devices[456] = [hwid("test-device"), hwid("tv")]
    status, answer = await post(UNLINK, device_id="tv", reset_subscription=False)
    data = answer["data"]
    assert status == 200 and not data["subscription_link_reset"] and not data["notification_sent"]
    assert data["subscription_url"] == panel.users[456]["subscriptionUrl"]
    assert data["subscription"]["id"] == subscription.id


async def test_unlink_refusals(post, device, panel, session, linked):
    assert (await post(UNLINK))[1]["detail"] == "telegram_id not authenticated"
    panel.add(456)
    not_linked = "Device is not linked to current Telegram user"
    status, answer = await post(UNLINK, device_id="stranger")
    assert (status, answer["detail"]) == (403, not_linked)
    panel.devices[456] = [hwid("taken")]
    await session.execute(
        text("""INSERT INTO tobevpn.linked_devices (device_id,telegram_id,anon_traffic_bytes)
                VALUES ('taken',9,0)""")
    )
    status, answer = await post(UNLINK, device_id="taken")
    assert (status, answer["detail"]) == (403, "Device is linked to another Telegram user")
    assert (await linked("taken"))["telegram_id"] == 9
    assert panel.devices[456]


async def test_unlink_can_be_repeated(post, session, device, panel, subscription, linked):
    panel.add(456)
    panel.devices[456] = [hwid("test-device"), hwid("lost")]
    await session.execute(
        text("""INSERT INTO tobevpn.linked_devices (device_id,telegram_id,anon_traffic_bytes)
                VALUES ('lost',123,0)""")
    )
    panel.broken["/api/hwid/devices/delete"] = httpx.Response(500, json={"message": "offline"})
    assert (await post(UNLINK, device_id="lost"))[0] == 503
    assert (await post(UNLINK))[0] == 503
    assert (await linked())["telegram_id"] == 123
    # the panel may have removed it without telling: it is unlinked here in any case
    assert (await linked("lost"))["telegram_id"] is None
    panel.broken.clear()
    assert (await post(UNLINK, device_id="lost"))[0] == 200


async def test_trial_user_is_created_once(post, guest, panel, add_plan, linked):
    await add_plan("everybody", trial=True, durations=((3, 0),))
    plan_id = await add_plan("newcomers", PlanAvailability.NEW, trial=True, durations=((5, 0),))
    status, answer = await post(ENSURE, device_id="test-device")
    (user,) = panel.users.values()
    limit = 100 * 1024**3
    expected = {
        "short_uuid": user["shortUuid"],
        "panel_user_uuid": None,
        "panel_user_id": user["id"],
        "traffic_limit_bytes": limit,
        "traffic_used_bytes": 1000,
        "anon_traffic_bytes": 1000,
        "max_devices": 3,
        "is_anonymous": True,
        "telegram_id": None,
    }
    assert (status, answer) == (
        200,
        {"success": True, "data": expected | {"trial_plan_id": plan_id}},
    )
    assert (user["username"], user["trafficLimitBytes"]) == (USERNAME, limit - 1000)
    assert user["description"].splitlines() == [
        "ToBeVPN trial: newcomers",
        "device_id: test-device",
        "created_with_saved_anon_traffic: true",
        "saved_anon_traffic_bytes: 1000",
    ]
    again = await post(ENSURE)
    assert again == (
        200,
        {"success": True, "data": expected | {"traffic_limit_bytes": limit - 1000}},
    )
    assert len(panel.users) == 1


async def test_trial_user_created_by_a_parallel_request(post, guest, panel, add_plan, monkeypatch):
    await add_plan("trial", trial=True)
    lookups, inner = [], panel._inner

    def answer(request):
        if request.url.path.startswith("/api/users/by-username/"):
            lookups.append(1)
            if len(lookups) == 1:
                panel.users[5] = _user_payload(
                    user_id=5, username=USERNAME, expire_at=make_expiry()
                )
                return httpx.Response(404, json={"message": "User not found"})
        return inner(request)

    monkeypatch.setattr(panel, "_inner", answer)
    status, body = await post(ENSURE)
    assert (status, body["data"]["panel_user_id"], len(panel.users)) == (200, 5, 1)
    assert "device_id: test-device" in panel.users[5]["description"]


async def test_trial_refusals(post, guest, panel, settings_repository, add_plan):
    assert (await post(ENSURE))[1] == {"success": False, "message": "Trial plan is not configured"}
    await add_plan("trial", trial=True)
    await settings_repository.update_access_settings(
        UpdateAccessSettingsDto(mode=AccessMode.INVITED)
    )
    assert (await post(ENSURE))[1] == {
        "success": False,
        "message": "Registration requires an invitation",
        "code": "REGISTRATION_INVITE_ONLY",
    }
    await settings_repository.update_access_settings(
        UpdateAccessSettingsDto(mode=AccessMode.RESTRICTED)
    )
    closed = {"message": "Registration is closed", "code": "REGISTRATION_CLOSED"}
    assert (await post(ENSURE))[1] == {"success": False} | closed
    assert panel.users == {}
    panel.broken["/api/users"] = "refused"
    failed = {"success": False, "message": "Failed to create user"}
    assert await post(ENSURE) == (200, failed)


async def test_ensure_user_of_a_linked_device(post, device, panel):
    missing = {"success": False, "message": "Device is linked but panel user was not found"}
    assert await post(ENSURE) == (200, missing)
    panel.add(7)
    assert (await post(ENSURE))[1]["data"]["panel_user_id"] == 7
    panel.add(456)
    data = (await post(ENSURE))[1]["data"]
    assert (data["panel_user_id"], data["is_anonymous"], data["telegram_id"]) == (456, False, 123)
    assert "trial_plan_id" not in data
    panel.broken["/api/users"] = "silent"
    assert (await post(ENSURE))[0] == 503


async def test_trials_of_one_address_are_limited(post, device, panel):
    panel.add(456)
    for _ in range(30):
        assert (await post(ENSURE))[0] == 200
    assert (await post(ENSURE))[0] == 429


def test_device_notes():
    assert with_device_notes(" text\nDevice_ID : a ", "a", 0) == "text\nDevice_ID : a"
    old = "device_id: a\nsaved_anon_traffic_bytes: 1\ncreated_with_saved_anon_traffic: true"
    assert with_device_notes(old, "a", 2).splitlines() == [
        "device_id: a",
        "created_with_saved_anon_traffic: true",
        "saved_anon_traffic_bytes: 2",
    ]
    assert with_device_notes(None, "", 0) == ""


async def test_save_email(post, device, panel, session):
    async def saved(**body):
        return await post(EMAIL, email="buyer@example.com", **body)

    status, answer = await saved()
    assert (status, answer["detail"]) == (403, "Current device session has no panel user")
    panel.add(456)
    assert await saved(panel_user_id=456, panel_user_uuid="panel") == (200, DONE)
    assert panel.users[456]["email"] == "buyer@example.com"
    for field, value in (("panel_user_id", 9), ("panel_user_uuid", "other")):
        status, answer = await saved(**{field: value})
        assert (status, answer["detail"]) == (403, f"{field} does not match current device session")
    assert (await post(EMAIL, email="nonsense"))[0] == 422
    panel.broken["/api/users/456"] = "refused"
    assert (await saved())[0] == 503
    # a guest's own trial user
    panel.broken.clear()
    await session.execute(
        text("UPDATE tobevpn.linked_devices SET telegram_id=NULL, panel_user_id=NULL")
    )
    panel.users[5] = _user_payload(user_id=5, username=USERNAME, expire_at=make_expiry())
    assert await saved() == (200, DONE)
    assert panel.users[5]["email"] == "buyer@example.com"


async def test_save_email_failures(post, device, panel, monkeypatch):
    panel.add(456)
    inner = panel._inner
    for code, message in ((404, "User not found"), (500, "Failed to save email")):

        def answer(request, code=code):
            if request.method == "PATCH":
                return httpx.Response(code, json={"message": "no"})
            return inner(request)

        monkeypatch.setattr(panel, "_inner", answer)
        refusal = {"success": False, "message": message}
        assert await post(EMAIL, email="buyer@example.com") == (200, refusal)


@pytest.fixture
async def program(referral_repository):
    await referral_repository.update_settings(UpdateReferralSettingsDto(enabled=True, max_level=2))


async def test_referrer(
    post, session, device, program, owner, add_user, referral_repository, link_referral
):
    referrer, invited = await add_user(50, "Referrer"), await add_user(51, "Invited before")
    await link_referral(owner, invited)
    data = {"referrer_id": 50, "created": True}
    assert await post(REFERRER, referrer_id=50) == (200, {"success": True, "data": data})
    edge = await referral_repository.find_by_referred_id(owner.id)
    assert (edge.referrer_id, edge.level) == (referrer.id, 1)
    # one level deeper with a referrer above
    session.expire_all()
    assert (await referral_repository.find_by_referred_id(invited.id)).level == 2
    again = await post(REFERRER, referrer_id=50)
    assert again == (200, {"success": True, "data": data | {"created": False}})


@pytest.fixture
def link_referral(referral_repository):
    async def add(referrer, referred):
        await referral_repository.create_referral(
            referrer_id=referrer.id, referred_id=referred.id, level=1
        )

    return add


async def test_referrer_refusals(
    post, device, add_user, referral_repository, link_referral, user_repository, session
):
    async def refused(referrer_id=50):
        status, answer = await post(REFERRER, referrer_id=referrer_id)
        return status, answer["detail"]

    assert await refused() == (404, "Current Remnashop user not found")
    owner = await add_user(123, "owner")
    assert await refused() == (404, "Referrer not found")
    assert await refused(123) == (409, "A user cannot refer themselves")
    referrer, middle = await add_user(50, "Referrer"), await add_user(51, "Middle")
    await referral_repository.update_settings(UpdateReferralSettingsDto(enabled=False))
    assert await refused() == (409, "Referral program is disabled")
    await referral_repository.update_settings(UpdateReferralSettingsDto(enabled=True))
    await link_referral(owner, middle)
    await link_referral(middle, referrer)
    assert await refused() == (409, "The referrer would create a referral cycle")
    blocked = await add_user(52, "Blocked")
    await session.execute(
        text("UPDATE public.users SET is_blocked=true WHERE id=:id"), {"id": blocked.id}
    )
    session.expire_all()
    assert await refused(52) == (409, "Unable to assign referrer")
    await link_referral(await add_user(53, "First"), owner)
    assert await refused() == (409, "A different referrer is already assigned")
    assert (await post(REFERRER, referrer_id=2**63))[0] == 422
    assert (await post(REFERRER, referrer_id=0))[0] == 422


async def test_referrer_guessing_is_limited(post, device, program, owner, add_user, link_referral):
    for number in range(20):
        assert (await post(REFERRER, referrer_id=1000 + number))[0] == 404
    referrer = await add_user(50, "Referrer")
    status, answer = await post(REFERRER, referrer_id=50)
    assert (status, answer["detail"]) == (429, "Referrer assignment error limit exceeded")
    # a repeat of what is already done isn't a guess
    await link_referral(referrer, owner)
    assert (await post(REFERRER, referrer_id=50))[0] == 200


async def test_referrer_needs_a_linked_device(post, guest):
    status, answer = await post(REFERRER, referrer_id=50)
    assert (status, answer["code"]) == (403, "PERMISSION_DENIED")
