"""Select a healthy panel before applying the shared circuit breaker."""

import asyncio

import httpx


class PanelFailover(httpx.AsyncBaseTransport):
    def __init__(self, wrapped: httpx.AsyncBaseTransport, urls: list[str]) -> None:
        self.inner = wrapped
        self.bases = [httpx.URL(url.rstrip("/") + "/api/") for url in dict.fromkeys(urls)]
        self.preferred = 0

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        base = self.bases[0]
        if (
            len(self.bases) == 1
            or request.url.netloc != base.netloc
            or request.url.scheme != base.scheme
            or not request.url.raw_path.startswith(base.raw_path)
        ):
            return await self.inner.handle_async_request(request)
        content = await request.aread()
        suffix = request.url.raw_path[len(base.raw_path) :]
        safe = request.method in {"GET", "HEAD", "OPTIONS"}
        count = len(self.bases)
        start = self.preferred
        for offset in range(count):
            index = (start + offset) % count
            target = self.bases[index]
            headers = request.headers.copy()
            headers.pop("host", None)
            if target.scheme == "http":
                headers["x-forwarded-proto"] = "https"
                headers["x-forwarded-for"] = "127.0.0.1"
            else:
                headers.pop("x-forwarded-proto", None)
                headers.pop("x-forwarded-for", None)
            current = httpx.Request(
                request.method,
                target.copy_with(raw_path=target.raw_path + suffix),
                headers=headers,
                content=content,
                extensions=dict(request.extensions),
            )
            last = offset + 1 == count
            try:
                response = await self.inner.handle_async_request(current)
            except asyncio.CancelledError:
                # a caller with a deadline shorter than ours: the next call tries the other host
                self.preferred = (index + 1) % count
                raise
            except (
                httpx.NetworkError,
                httpx.TimeoutException,
                httpx.RemoteProtocolError,
                httpx.ProxyError,
            ) as error:
                self.preferred = (index + 1) % count
                if last or not (
                    safe or isinstance(error, (httpx.ConnectError, httpx.ConnectTimeout))
                ):
                    raise
                continue
            if response.status_code not in {502, 503, 504}:
                self.preferred = index
                return response
            self.preferred = (index + 1) % count
            if last or not safe:
                return response
            await response.aclose()
        raise RuntimeError("Missing panel endpoint")

    async def aclose(self) -> None:
        await self.inner.aclose()
