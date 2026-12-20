from dishka import FromDishka
from dishka.integrations.fastapi import inject
from fastapi import APIRouter, Request, Response, status

from app.api.errors import ApiError, error_responses
from app.core.constants import MAX_WEBHOOK_BODY_BYTES, PAYMENTS_WEBHOOK_PATH
from app.core.db.uow import UnitOfWork
from app.core.enums import PaymentGatewayType
from app.core.error_codes import ErrorCode
from app.core.exceptions import PaymentGatewayError, ValidationError
from app.core.utils.http import read_bounded_body, resolve_client_ip
from app.modules.gateways import GatewayRepository
from app.modules.subscriptions import PurchaseSubscriptionDispatch
from app.modules.transactions.api.fork_platega_api import recognize, recurring_callback
from app.modules.transactions.dto import HandleWebhookDto, WebhookRequest
from app.modules.transactions.gateways.factory import PaymentGatewayFactory
from app.modules.transactions.repository import TransactionRepository
from app.modules.transactions.usecases import HandlePaymentWebhookUseCase

router = APIRouter(tags=["transactions"])


@router.post(PAYMENTS_WEBHOOK_PATH + "/{gateway_type}", responses=error_responses(403, 404, 502))
@inject
async def receive_payment_webhook(
    gateway_type: str,
    request: Request,
    use_case: FromDishka[HandlePaymentWebhookUseCase],
    gateways: FromDishka[GatewayRepository],
    factory: FromDishka[PaymentGatewayFactory],
    uow: FromDishka[UnitOfWork],
    transactions: FromDishka[TransactionRepository],
    dispatch: FromDishka[PurchaseSubscriptionDispatch],
) -> Response:
    try:
        parsed_type = PaymentGatewayType(gateway_type.upper())
    except ValueError:
        raise ApiError(
            status.HTTP_404_NOT_FOUND,
            f"Unknown payment gateway '{gateway_type}'",
            code=ErrorCode.GATEWAY_NOT_SUPPORTED,
        ) from None

    webhook_request = WebhookRequest(
        body=await read_bounded_body(request, MAX_WEBHOOK_BODY_BYTES),
        headers={key.lower(): value for key, value in request.headers.items()},
        client_ip=resolve_client_ip(request),
    )
    try:
        recurring = recognize(webhook_request, parsed_type)
        if recurring is not None:
            await recurring_callback(
                recurring, webhook_request, gateways, factory, uow, transactions, dispatch
            )
            return Response(status_code=status.HTTP_200_OK)
        ack = await use_case.system(
            HandleWebhookDto(gateway_type=parsed_type, request=webhook_request)
        )
    except ValidationError as error:
        raise ApiError(status.HTTP_404_NOT_FOUND, str(error), code=error.code) from None
    except PaymentGatewayError as error:
        raise ApiError(
            status.HTTP_502_BAD_GATEWAY,
            "Could not verify payment",
            code=ErrorCode.PAYMENT_GATEWAY_ERROR,
        ) from error
    return Response(content=ack.body, media_type=ack.media_type, status_code=status.HTTP_200_OK)
