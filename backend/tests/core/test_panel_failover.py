import asyncio

import httpx
import pytest

from app.core.config.remnawave import RemnawaveConfig
from app.core.panel_failover import PanelFailover


@pytest.mark.parametrize(
    "method,problem,retry",
    [
        ("GET", 503, True),
        ("GET", 403, False),
        ("GET", httpx.ReadTimeout, True),
        ("POST", httpx.ConnectError, True),
        ("POST", httpx.ReadTimeout, False),
        ("PATCH", 502, False),
    ],
)
async def test_panel_selection(method, problem, retry):
    config = RemnawaveConfig(
        host="one.example.org", hosts="one.example.org,two.example.org", token="dummy"
    )
    calls = []

    def handler(req):
        calls.append(req.headers["host"])
        assert req.url.raw_path == b"/api/users?x=1"
        assert req.content == b"sample"
        if len(calls) == 1:
            if isinstance(problem, int):
                return httpx.Response(problem)
            raise problem("test")
        return httpx.Response(200)

    transport = PanelFailover(httpx.MockTransport(handler), config.panel_urls)
    async with httpx.AsyncClient(transport=transport) as client:
        try:
            await client.request(method, "https://one.example.org/api/users?x=1", content=b"sample")
        except httpx.ReadTimeout:
            assert method == "POST"
        assert calls == (["one.example.org", "two.example.org"] if retry else ["one.example.org"])
        await client.request("GET", "https://one.example.org/api/users?x=1", content=b"sample")
        assert calls[-1] == ("one.example.org" if problem == 403 else "two.example.org")


async def test_silent_panel_is_left_after_the_callers_deadline():
    calls = []

    async def handler(req):
        calls.append(req.headers["host"])
        if req.headers["host"] == "one.example.org":
            await asyncio.sleep(30)
        return httpx.Response(200)

    transport = PanelFailover(
        httpx.MockTransport(handler), ["https://one.example.org", "https://two.example.org"]
    )
    async with httpx.AsyncClient(transport=transport) as client:
        with pytest.raises(TimeoutError):
            async with asyncio.timeout(0.05):
                await client.get("https://one.example.org/api/users")
        assert (await client.get("https://one.example.org/api/users")).status_code == 200
    assert calls == ["one.example.org", "two.example.org"]
