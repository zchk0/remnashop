"""Keep the mobile response format while sharing Telegram pricing with 1.2.1."""

import os
import re

import httpx
from loguru import logger

from src.web.endpoints import devices

_original_plan = devices._build_purchase_plan_data


class _DeferredLinks:
    async def get_purchase_url(self, plan_id, duration_days):
        return ""


async def purchase_plan(**kwargs):
    # Don't call getMe with the device service's deliberately unusable placeholder token.
    kwargs["bot_service"] = _DeferredLinks()
    kwargs["gateways"] = []
    plan = await _original_plan(**kwargs)
    subscription = kwargs["current_subscription"]
    request = {
        "user_id": kwargs["user"].id,
        "plan_id": plan["id"],
        "code": plan["public_code"],
        "days": [item["days"] for item in plan["durations"]],
        "purchase": plan["purchase_type"],
        "target": subscription.id if subscription and plan["purchase_type"] != "NEW" else None,
    }
    # Never substitute a stale local payment quote if upstream refuses this plan.
    answer = {}
    if os.environ.get("PILOT_QUOTES_ENABLED") == "1" and request["days"]:
        try:
            async with httpx.AsyncClient(trust_env=False, timeout=8) as client:
                response = await client.post(
                    "http://api:5000/internal/device-quotes",
                    headers={"Authorization": "Bearer " + os.environ["PILOT_DEVICE_KEY"]},
                    json=request,
                )
                response.raise_for_status()
                answer = response.json()
        except httpx.HTTPError as error:
            logger.warning("Device pricing unavailable ({})", type(error).__name__)
    username = answer.get("username") or ""
    code = plan["public_code"] or ""
    param = (
        "plan_" + code
        if request["purchase"] == "NEW" and re.fullmatch(r"[a-zA-Z0-9_-]{1,59}", code)
        else "buy"
    )
    for item in plan["durations"]:
        item["bot_start_param"] = param
        item["bot_payment_url"] = f"https://t.me/{username}?start={param}" if username else ""
        item["payment_methods"] = answer.get("methods", {}).get(str(item["days"]), [])
    return plan


def install_quotes():
    devices._build_purchase_plan_data = purchase_plan
