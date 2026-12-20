from decimal import Decimal
from uuid import uuid4

import pytest

from app.core.exceptions import PaymentGatewayError
from app.modules.transactions.gateways.platega import PlategaGateway
from tests.modules.transactions.gateways.support import (
    RETURN_URL,
    WEBHOOK_URL,
    HttpRecorder,
    json_response,
    webhook,
)


def gateway(http):
    return PlategaGateway(
        settings={"merchant_id": "test", "api_key": "test"},
        webhook_url=WEBHOOK_URL,
        return_url=RETURN_URL,
        http=http.client,
    )


async def test_platega_setup_has_own_method_and_stable_email():
    pid = uuid4()
    http = HttpRecorder(
        json_response(
            {
                "paymentMethod": "Subscription",
                "transactionId": str(pid),
                "status": "PENDING",
                "redirect": "https://billing.example/setup",
            }
        )
    )
    adapter = gateway(http).subscriptions
    data = {
        "price": Decimal("510"),
        "days": 60,
        "description": "Subscription",
        "user_id": 9,
        "telegram_id": 900_009,
        "email": None,
    }
    result = await adapter.create(**data)
    assert result.provider_payment_id == str(pid)
    assert http.last.url.host == "api.payplatform.cc"
    assert http.last.url.path == "/transaction/process"
    assert http.last_json()["paymentDetails"] == {
        "amount": 510,
        "currency": "RUB",
        "interval": 3,
        "intervalCount": 2,
    }
    assert http.last_json()["paymentMethod"] == 6
    assert http.last_json()["metadata"]["user_email"] == "900009@telegram.org"
    with pytest.raises(ValueError):
        await adapter.create(**{**data, "price": Decimal("100.01")})
    assert len(http.requests) == 1


async def test_platega_reads_and_cancels_the_matching_mandate():
    pid = uuid4()
    http = HttpRecorder(
        json_response(
            {
                "id": str(pid),
                "status": "Active",
                "amount": 510,
                "currencyCode": "RUB",
                "intervalUnit": "Month",
                "intervalCount": 1,
            }
        )
    )
    assert (await gateway(http).subscriptions.read(pid)).id == pid
    with pytest.raises(PaymentGatewayError):
        await gateway(http).subscriptions.read(uuid4())
    cancel = HttpRecorder(json_response({"subscriptionId": str(pid), "status": "cancelled"}))
    await gateway(cancel).subscriptions.cancel(pid)
    assert cancel.last.url.path == f"/subscription/{pid}/cancel"
    with pytest.raises(PaymentGatewayError):
        await gateway(cancel).subscriptions.cancel(uuid4())


@pytest.mark.parametrize(
    "extra",
    [
        {"subscriptionId": str(uuid4())},
        {"paymentMethod": "6"},
        {"paymentMethod": "Subscription"},
        {"status": "SUBSCRIPTION_ACTIVATED"},
    ],
)
async def test_one_time_hook_does_not_acknowledge_recurring_events(extra):
    http = HttpRecorder(json_response({}))
    body = {"id": str(uuid4()), "status": "CONFIRMED", **extra}
    request = webhook(body, {"X-MerchantId": "test", "X-Secret": "test"})
    with pytest.raises(PaymentGatewayError, match="recurring handler"):
        await gateway(http).parse_webhook(request)
    assert not http.requests
