import json
import random
import secrets
from dataclasses import dataclass
from enum import StrEnum
from typing import Final, Optional, cast

from redis.asyncio import Redis
from redis.exceptions import RedisError

from src.core.constants import TIME_1H, TIME_1M

SURGE_KEY = "remnashop:captcha_surge"
CHALLENGE_TTL_S: Final[int] = 10 * TIME_1M
PASS_TTL_S: Final[int] = 10 * TIME_1M
COOLDOWN_S: Final[int] = TIME_1H
MAX_FAILS: Final[int] = 2
OPTIONS: Final[int] = 8
# drawn the same by Apple (buttons in Telegram) and Noto (the picture): no faces,
# no animals Apple draws as a head only
POOL: Final[tuple[str, ...]] = tuple(
    "🍎🍌🍇🍉🍓🍒🍍🥝🥕🌽🍄🌵🌻🌈⚡🔥❄⭐☂🐢🐙🦋🐝🐳🚗🚲✈🚀⚓⏰🔑🎈🎁🎸⚽🏀👑💎"
)

# one challenge per user; a stale callback cannot consume a newer challenge
_ANSWER: Final[str] = """
local raw = redis.call('GET', KEYS[1])
if not raw then return 'STALE' end
local ch = cjson.decode(raw)
if ch.nonce ~= ARGV[1] then return 'STALE' end
if tonumber(redis.call('GET', KEYS[2]) or '0') >= tonumber(ARGV[3]) then
    return 'COOLDOWN'
end
local allowed = false
for _, option in ipairs(ch.options) do
    if option == ARGV[2] then allowed = true end
end
if not allowed then return 'STALE' end
redis.call('DEL', KEYS[1])
if ch.answer == ARGV[2] then
    redis.call('SET', KEYS[3], '1', 'EX', ARGV[5])
    redis.call('DEL', KEYS[2])
    return 'PASSED'
end
local failures = redis.call('INCR', KEYS[2])
redis.call('EXPIRE', KEYS[2], ARGV[4])
if failures >= tonumber(ARGV[3]) then return 'COOLDOWN' end
return 'WRONG'
"""


class CaptchaResult(StrEnum):
    PASSED = "PASSED"
    WRONG = "WRONG"
    STALE = "STALE"
    COOLDOWN = "COOLDOWN"


@dataclass(frozen=True, kw_only=True)
class TrialChallenge:
    nonce: str
    answer: str
    options: tuple[str, ...]

    @classmethod
    def new(cls) -> "TrialChallenge":
        rng = random.SystemRandom()
        answer = rng.choice(POOL)
        options = [*rng.sample([e for e in POOL if e != answer], OPTIONS - 1), answer]
        rng.shuffle(options)
        return cls(nonce=secrets.token_hex(8), answer=answer, options=tuple(options))

    def dump(self) -> str:
        data = {"nonce": self.nonce, "answer": self.answer, "options": self.options}
        return json.dumps(data, ensure_ascii=False)

    @classmethod
    def load(cls, raw: str) -> "TrialChallenge":
        data = json.loads(raw)
        return cls(nonce=data["nonce"], answer=data["answer"], options=tuple(data["options"]))


class TrialCaptcha:
    def __init__(self, redis: Redis) -> None:
        self._redis = redis

    def _keys(self, user_id: int) -> tuple[str, str, str]:
        prefix = f"remnashop:trial_captcha:{user_id}"
        return f"{prefix}:challenge", f"{prefix}:fail", f"{prefix}:pass"

    async def passed(self, user_id: int) -> bool:
        return bool(await self._redis.get(self._keys(user_id)[2]))

    async def required(self, user_id: int, mode: str) -> bool:
        if mode == "off":
            return False
        try:
            if mode == "surge" and not await self._redis.exists(SURGE_KEY):
                return False
            return not await self.passed(user_id)
        except RedisError:
            return True

    async def attempts_left(self, user_id: int) -> int:
        return max(MAX_FAILS - int(await self._redis.get(self._keys(user_id)[1]) or 0), 0)

    async def challenge(self, user_id: int) -> Optional[TrialChallenge]:
        if not await self.attempts_left(user_id):
            return None
        key = self._keys(user_id)[0]
        current = await self._redis.get(key)
        if current:
            return TrialChallenge.load(current)
        new = TrialChallenge.new()
        if await self._redis.set(key, new.dump(), ex=CHALLENGE_TTL_S, nx=True):
            return new
        current = await self._redis.get(key)
        return TrialChallenge.load(current) if current else None

    async def answer(self, user_id: int, nonce: str, choice: str) -> CaptchaResult:
        result = await self._redis.eval(  # type: ignore[misc]
            _ANSWER, 3, *self._keys(user_id), nonce, choice, MAX_FAILS, COOLDOWN_S, PASS_TTL_S
        )
        return CaptchaResult(cast(str, result))
