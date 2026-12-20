"""Exercise synthetic endpoints from the isolated API container, without sending external traffic."""

import httpx

with httpx.Client(
    base_url="http://gateway:8080", trust_env=False, timeout=15
) as client:
    for route, status in (
        ("/", 200),
        ("/readyz", 200),
        ("/api/config", 200),
        ("/internal/device-quotes", 404),
        ("/internal/telegram-ui", 404),
        ("/internal/platega-autopay", 404),
        ("/api/v1/telegram", 404),
        ("/api/v1/remnawave", 400),
    ):
        resp = (
            client.post(route, json={})
            if route.startswith("/api/v1/")
            else client.get(route)
        )
        print(route, resp.status_code)
        assert resp.status_code == status
        if route == "/":
            assert "<script" in resp.text
        if route == "/api/config":
            assert "success" in resp.json()
    assert (
        client.get("http://telegram:5001/health").json()["status"]
        == "waiting_for_bot_token"
    )
    for n, code in ((2, 401), (3, 401), (1, 200), (1, 401)):
        r = client.post(
            "/api/device/refresh", json={"refresh_token": "refresh-534-" + str(n)}
        )
        print("Session", n, r.status_code)
        assert r.status_code == code
        if code == 200:
            data = r.json()["data"]
            assert (
                data["device_id"] == "fixture-534-1" and data["telegram_id"] == 9000003
            )
            valid = client.get(
                "/api/device/notifications",
                headers={"Authorization": "Bearer " + data["access_token"]},
            )
            assert valid.status_code == 200
            print("Rotated access token OK")
