"""Keep the mobile response format while sharing Telegram pricing with 1.2.1."""

import asyncio
import hashlib
import json
import os
import re
from functools import wraps

import httpx
from cachetools import TTLCache
from loguru import logger

from src.web.endpoints import devices

_original_plan = devices._build_purchase_plan_data
_prices = TTLCache(maxsize=8 * 1024 * 1024, ttl=5, getsizeof=len)
_pending = {}


class _DeferredLinks:
    async def get_purchase_url(self, plan_id, duration_days):
        return ""


async def purchase_plan(**kwargs):
    # Don't call getMe with the device service's deliberately unusable placeholder token.
    kwargs["bot_service"] = _DeferredLinks()
    kwargs["gateways"] = []
    plan = await _original_plan(**kwargs)
    subscription = kwargs["current_subscription"]
    user = kwargs["user"]
    plan["_price_state"] = (
        user.updated_at,
        user.personal_discount,
        user.purchase_discount,
        (
            subscription.id,
            subscription.updated_at,
            subscription.expire_at,
            subscription.status,
        )
        if subscription
        else None,
    )
    plan["_device_quote"] = {
        "user_id": kwargs["user"].id,
        "plan_id": plan["id"],
        "code": plan["public_code"],
        "days": [item["days"] for item in plan["durations"]],
        "purchase": plan["purchase_type"],
        "target": subscription.id
        if subscription and plan["purchase_type"] != "NEW"
        else None,
    }
    return plan


async def _fetch_prices(requests, key):
    answers = {}
    cacheable = True
    async with httpx.AsyncClient(trust_env=False, timeout=8) as client:
        for start in range(0, len(requests), 100):
            batch = requests[start : start + 100]
            try:
                response = await client.post(
                    "http://api:5000/internal/device-quotes",
                    headers={
                        "Authorization": "Bearer " + os.environ["PILOT_DEVICE_KEY"]
                    },
                    json={
                        "user_id": batch[0]["user_id"],
                        "plans": [
                            {k: v for k, v in item.items() if k != "user_id"}
                            for item in batch
                        ],
                    },
                )
                response.raise_for_status()
                data = response.json()
                rows = data["plans"]
                if not isinstance(rows, dict) or set(rows) != {
                    str(p["plan_id"]) for p in batch
                }:
                    raise ValueError("Unexpected pricing response")
                cacheable = cacheable and data.get("cacheable") is True
                answers.update(rows)
            except (httpx.HTTPError, ValueError, KeyError, TypeError) as error:
                cacheable = False
                logger.warning("Device pricing unavailable ({})", type(error).__name__)
    if cacheable:
        encoded = json.dumps(answers, separators=(",", ":")).encode()
        if len(encoded) <= _prices.maxsize:
            _prices[key] = encoded
    return answers


async def catalog_prices(requests, state):
    if not requests or os.environ.get("PILOT_QUOTES_ENABLED") != "1":
        return {}
    key = hashlib.sha256(
        json.dumps((requests, state), default=str, sort_keys=True).encode()
    ).digest()
    cached = _prices.get(key)
    if cached is not None:
        return json.loads(cached)
    # A client retry may arrive while the first request is still in flight.
    task = _pending.get(key)
    if task is None:
        task = asyncio.create_task(_fetch_prices(requests, key))
        _pending[key] = task
        task.add_done_callback(lambda _: _pending.pop(key, None))
    return await asyncio.shield(task)


def apply_prices(plan, answer):
    username = answer.get("username") or ""
    code = plan["public_code"] or ""
    param = (
        "plan_" + code
        if plan["purchase_type"] == "NEW" and re.fullmatch(r"[a-zA-Z0-9_-]{1,59}", code)
        else "buy"
    )
    for item in plan["durations"]:
        item["bot_start_param"] = param
        item["bot_payment_url"] = (
            f"https://t.me/{username}?start={param}" if username else ""
        )
        item["payment_methods"] = answer.get("methods", {}).get(str(item["days"]), [])


@wraps(devices.get_available_purchase_plans)
async def catalog(*args, **kwargs):
    response = await devices.get_available_purchase_plans(*args, **kwargs)
    plans = response["data"]["plans"]
    requests = [plan.pop("_device_quote") for plan in plans]
    states = [plan.pop("_price_state") for plan in plans]
    answers = await catalog_prices(
        [req for req in requests if req["days"]],
        (states, response["data"]["effective_discount_percent"], plans),
    )
    for plan in plans:
        apply_prices(plan, answers.get(str(plan["id"]), {}))
    return response


def install_quotes():
    devices._build_purchase_plan_data = purchase_plan
    # FastAPI clones this router in include_router after installing the adapter.
    (route,) = (r for r in devices.router.routes if r.path == "/api/purchase/plans")
    route.endpoint = catalog
