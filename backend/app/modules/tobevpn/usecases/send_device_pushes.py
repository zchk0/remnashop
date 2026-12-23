import asyncio
import time
from datetime import datetime, timedelta
from random import uniform
from typing import Final

from loguru import logger

from app.core.actor import Actor
from app.core.config import AppConfig
from app.core.db.uow import UnitOfWork
from app.core.usecase import UseCase
from app.core.utils.time import datetime_now
from app.modules.tobevpn.dto import PUSH_LIFETIME, DevicePushDto, PushResultDto
from app.modules.tobevpn.fcm import FcmClient
from app.modules.tobevpn.push_repository import DevicePushRepository

_RUN_S: Final[int] = 35
_BATCH: Final[int] = 16
# far above what a batch may take: two calls of FCM_TIMEOUT_S each
_LEASE: Final[timedelta] = timedelta(minutes=2)
_MAX_ATTEMPTS: Final[int] = 5
_FIRST_RETRY_S: Final[int] = 60
_MAX_RETRY_S: Final[int] = 86_400
_JITTER_S: Final[int] = 15


class SendDevicePushesUseCase(UseCase[None, None]):
    """A row belongs to whoever leased it, so several senders never share one."""

    required_permission = None

    def __init__(
        self,
        pushes: DevicePushRepository,
        fcm: FcmClient,
        config: AppConfig,
        uow: UnitOfWork,
    ) -> None:
        self._pushes = pushes
        self._fcm = fcm
        self._config = config
        self._uow = uow

    async def _execute(self, actor: Actor, data: None) -> None:
        if not (self._config.tobevpn.is_push_handler and self._fcm.is_configured):
            return
        deadline = time.monotonic() + _RUN_S
        delivered = failed = 0
        while time.monotonic() < deadline:
            now = datetime_now()
            lease_until = now + _LEASE
            async with self._uow:
                claimed = await self._pushes.claim(now, lease_until, limit=_BATCH)
                batch = await self._pushes.list_sendable(claimed, now, now - PUSH_LIFETIME)
            if not claimed:
                break
            results = await asyncio.gather(*(self._fcm.send(push) for push in batch))
            outcome = list(zip(batch, results, strict=True))
            retried = await self._record(claimed, outcome, lease_until)
            sent = sum(result.is_delivered for result in results)
            delivered += sent
            failed += len(batch) - sent - retried
        if delivered or failed:
            logger.info(f"App pushes: accepted by Firebase {delivered}, failed {failed}")

    async def _record(
        self,
        claimed: list[int],
        outcome: list[tuple[DevicePushDto, PushResultDto]],
        lease_until: datetime,
    ) -> int:
        finished = set(claimed)
        async with self._uow:
            for push, result in outcome:
                if result.is_unregistered:
                    await self._pushes.forget_token(push)
                if result.retry_after is None or push.attempts >= _MAX_ATTEMPTS:
                    continue
                backoff = max(result.retry_after, _FIRST_RETRY_S * 2 ** (push.attempts - 1))
                delay = min(backoff, _MAX_RETRY_S) + uniform(0, _JITTER_S)
                await self._pushes.postpone(
                    push.id, datetime_now() + timedelta(seconds=delay), lease_until
                )
                finished.discard(push.id)
            await self._pushes.finish(sorted(finished), lease_until)
        return len(claimed) - len(finished)
