import httpx
import pytest
from sqlalchemy import text

from app.modules.subscriptions.dto import CreateSubscriptionDto
from tests.modules.subscriptions.factories import make_plan_snapshot
from tests.modules.tobevpn.conftest import HEADERS
from tests.modules.tobevpn.test_device_lifecycle import (
    events,
    linked,
    make_expiry,
    post,
    subscription,
)
from tests.modules.tobevpn.test_panel import hwid, panel

__all__ = ["linked", "panel", "post", "subscription"]

RESET, REVOKE = (f"/api/panel/sub/short/{name}" for name in ("reset", "revoke"))
MISMATCH = "short_uuid does not match current device session"


@pytest.fixture
def revoked(panel, monkeypatch):
    """Ids of the panel users whose link was renewed, in order."""
    calls, inner = [], panel._inner

    def count(request):
        if request.url.path.endswith("/actions/revoke"):
            calls.append(int(request.url.path.split("/")[-3]))
        return inner(request)

    monkeypatch.setattr(panel, "_inner", count)
    return calls


@pytest.fixture
async def tablet(session, device):
    await session.execute(
        text("""INSERT INTO tobevpn.linked_devices
                (device_id,telegram_id,panel_user_id,short_uuid,anon_traffic_bytes)
                VALUES ('tablet',123,456,'short',0), ('stranger',9,9,'other',0)""")
    )


async def refused(post, path=RESET):
    status, answer = await post(path)
    return status, answer["detail"]


@pytest.mark.parametrize("path", [RESET, REVOKE])
async def test_reset(
    path, post, tablet, panel, revoked, subscription, linked, session, subscription_repository
):
    panel.add(456, shortUuid="short", trafficLimitBytes=7, trafficLimitStrategy="DAY")
    status, answer = await post(path)
    data, user = answer["data"], panel.users[456]
    assert status == 200 and answer["success"] and revoked == [456]
    assert user["shortUuid"] != "short"
    current, plan = data.pop("subscription"), data.pop("current_plan")
    assert data == {
        "short_uuid": user["shortUuid"],
        "panel_user_uuid": None,
        "panel_user_id": 456,
        "traffic_limit_bytes": 7,
        "traffic_used_bytes": 0,
        "anon_traffic_bytes": 0,
        "max_devices": 3,
        "is_anonymous": False,
        "telegram_id": 123,
        "subscription_url": user["subscriptionUrl"],
        "bot_subscription_updated": True,
        "bot_subscription_changed": True,
        "linked_devices_updated": 2,
    }
    assert (current["id"], current["url"]) == (subscription.id, user["subscriptionUrl"])
    assert current["next_traffic_reset_at"] is not None and plan["name"]
    assert (await subscription_repository.get_by_id(subscription.id)).url == user["subscriptionUrl"]
    for name in ("test-device", "tablet"):
        assert (await linked(name))["short_uuid"] == user["shortUuid"]
    assert (await linked("stranger"))["short_uuid"] == "other"
    # the customer has just asked for it in the app
    assert await events(session, "DeviceLinkResetEvent") == []
    # the old address belongs to nobody now
    assert await refused(post, path) == (403, MISMATCH)


async def test_reset_without_a_shop_subscription(post, device, panel, revoked):
    panel.add(456, shortUuid="short")
    status, answer = await post(RESET)
    data = answer["data"]
    assert status == 200 and "subscription" not in data and "current_plan" not in data
    assert not data["bot_subscription_updated"] and data["linked_devices_updated"] == 1


async def test_only_the_subscription_of_the_link_changes(
    post, device, panel, subscription, subscription_repository, owner
):
    other = await subscription_repository.create(
        CreateSubscriptionDto(
            user_id=owner.id,
            remnawave_user_id=457,
            status=subscription.status,
            traffic_limit=100,
            device_limit=3,
            plan_snapshot=make_plan_snapshot(plan_id=subscription.plan_snapshot.plan_id),
            expire_at=make_expiry(),
            url="https://fake-panel.test/sub/other",
        )
    )
    panel.add(456, shortUuid="short")
    _, answer = await post(RESET)
    assert answer["data"]["subscription"]["id"] == subscription.id
    assert (await subscription_repository.get_by_id(other.id)).url == other.url


async def test_a_lost_answer_does_not_reset_twice(
    post, device, panel, revoked, subscription, linked, monkeypatch, subscription_repository
):
    panel.add(456, shortUuid="short")
    inner = panel._inner

    def lose(request):
        answer = inner(request)
        if request.url.path.endswith("/actions/revoke"):
            return httpx.Response(502, json={"message": "lost"})
        return answer

    monkeypatch.setattr(panel, "_inner", lose)
    status, answer = await post(RESET)
    assert (status, answer["code"]) == (503, "SERVICE_UNAVAILABLE")
    assert (await linked())["short_uuid"] == "short"
    monkeypatch.setattr(panel, "_inner", inner)
    before = len(revoked)
    status, answer = await post(RESET)
    user = panel.users[456]
    assert status == 200 and answer["data"]["short_uuid"] == user["shortUuid"]
    assert len(revoked) == before
    assert (await linked())["short_uuid"] == user["shortUuid"]
    assert (await subscription_repository.get_by_id(subscription.id)).url == user["subscriptionUrl"]


async def test_reset_with_a_silent_panel(post, client, device, panel, revoked, linked):
    panel.add(456, shortUuid="short")
    panel.broken["/api/users"] = "silent"
    response = await client.post(RESET, headers=HEADERS)
    assert (response.status_code, response.headers["retry-after"]) == (503, "5")
    panel.broken.clear()
    assert revoked == [] and (await linked())["short_uuid"] == "short"
    assert (await post(RESET))[0] == 200


async def test_reset_finds_a_user_by_the_link(post, device, panel, session, revoked, linked):
    await session.execute(text("UPDATE tobevpn.linked_devices SET panel_user_id=NULL"))
    panel.answers["/api/users/by-short-uuid/short"] = panel.add(456, shortUuid="short")
    assert (await post(RESET))[0] == 200
    assert revoked == [456] and (await linked())["panel_user_id"] == 456


async def test_reset_refusals(post, client, device, panel, session, revoked):
    assert (await client.post(RESET)).status_code == 401
    assert await refused(post) == (404, "Panel user not found")
    assert await refused(post, "/api/panel/sub/other/reset") == (403, MISMATCH)
    # the panel user has gone to another customer since
    panel.add(456, shortUuid="short", telegramId=9)
    assert await refused(post) == (403, MISMATCH)
    await session.execute(
        text("UPDATE tobevpn.linked_devices SET telegram_id=NULL, short_uuid=NULL")
    )
    assert await refused(post) == (403, "Current device session is not linked to a subscription")
    assert revoked == []


async def test_resets_are_limited_on_both_paths_together(post, device, panel):
    for path in (RESET, REVOKE, RESET, REVOKE, RESET):
        assert (await post(path))[0] == 404
    assert (await post(REVOKE))[0] == 429


async def test_a_deleted_subscription_is_not_returned(
    post, device, panel, subscription, session, subscription_repository
):
    await session.execute(text("UPDATE public.subscriptions SET status='DELETED'"))
    session.expire_all()
    panel.add(456, shortUuid="short")
    panel.devices[456] = [hwid("test-device"), hwid("lost")]
    status, answer = await post(RESET)
    assert status == 200 and "subscription" not in answer["data"]
    assert not answer["data"]["bot_subscription_updated"]
    status, answer = await post("/api/device/unlink", device_id="lost")
    data = answer["data"]
    assert status == 200 and data["subscription_link_reset"] and "subscription" not in data
    assert not data["notification_sent"]
    assert await events(session, "DeviceLinkResetEvent") == []


async def test_the_panel_user_is_deleted_during_a_reset(post, device, panel, monkeypatch):
    panel.add(456, shortUuid="short")
    inner = panel._inner

    def delete(request):
        if request.url.path.endswith("/actions/revoke"):
            panel.users.clear()
        return inner(request)

    monkeypatch.setattr(panel, "_inner", delete)
    assert await refused(post) == (404, "Panel user not found")
