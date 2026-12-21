"""Run in the isolated API container after synthetic cutover. Read only the test password."""

import sys

import httpx

with httpx.Client(
    base_url="http://gateway:8080", trust_env=False, timeout=15
) as client:
    assert client.get("http://telegram:5001/health").json()["status"] == "ok"
    assert client.post("/api/v1/telegram", json={}).status_code == 401
    assert client.post("/api/v1/auth/bootstrap", json={}).status_code == 404
    assert client.get("/internal/device-quotes").status_code == 404
    assert client.get("/api/config").json()["success"]
    assert client.get("/readyz").status_code == 200
    for host in ("bot2.zchk.ru", "bot2.tobevpn.help"):
        assert "<script" in client.get("/dashboard", headers={"Host": host}).text
    print("Routes OK")
    status = client.get("/api/v1/auth/status").json()
    assert status["is_login_allowed"] and not status["is_register_allowed"]
    login = client.post(
        "/api/v1/auth/login",
        json={"login": "fixture-owner", "password": sys.stdin.readline().strip()},
    )
    login.raise_for_status()
    owner = login.json()
    assert (
        owner["id"] == 1 and owner["login"] == "fixture-owner" and owner["access_token"]
    )
    print("Owner login OK")
    for n, code in ((2, 401), (3, 401), (1, 200), (1, 401)):
        r = client.post(
            "/api/device/refresh", json={"refresh_token": f"refresh-534-{n}"}
        )
        assert r.status_code == code, (n, r.status_code)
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
    print("Device session rotation and replay checks OK")
