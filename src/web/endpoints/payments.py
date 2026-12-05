import hashlib
from typing import Optional
from uuid import UUID

from dishka import FromDishka
from dishka.integrations.fastapi import inject
from fastapi import APIRouter, Request, Response, status
from loguru import logger
from redis.asyncio import Redis

from src.application.common import EventPublisher
from src.application.common.dao import TransactionDao
from src.application.common.uow import UnitOfWork
from src.application.events import ErrorEvent
from src.application.use_cases.gateways.queries.providers import GetPaymentGatewayInstance
from src.core.config import AppConfig
from src.core.constants import API_V1, PAYMENTS_WEBHOOK_PATH
from src.core.enums import PaymentGatewayType, TransactionStatus
from src.core.exceptions import GatewayNotConfiguredError
from src.infrastructure.payment_gateways import FlippayGateway, PlategaGateway, RivaraGateway
from src.infrastructure.payment_gateways.base import BasePaymentGateway
from src.infrastructure.services.platega_autopay import PlategaAutopayService
from src.infrastructure.taskiq.tasks.payments import (
    handle_payment_transaction_task,
    handle_platega_autopay_task,
)

router = APIRouter(prefix=API_V1 + PAYMENTS_WEBHOOK_PATH, include_in_schema=False)


async def _build_response(
    gateway: Optional[BasePaymentGateway], request: Request, gateway_type: str
) -> Response:
    if gateway is not None:
        try:
            return await gateway.build_webhook_response(request)
        except Exception:
            logger.exception(f"Failed to build webhook response for '{gateway_type}'")
    return Response(status_code=status.HTTP_200_OK)


async def _handle_gateway_webhook(
    gateway: BasePaymentGateway,
    request: Request,
    transaction_dao: TransactionDao,
    uow: UnitOfWork,
) -> Optional[tuple[UUID, TransactionStatus]]:
    result = await gateway.handle_webhook(request)
    if isinstance(gateway, (FlippayGateway, RivaraGateway)) and result is not None:
        async with uow:
            transaction = await transaction_dao.get_by_payment_id(result[0])
            if transaction is None:
                # A fast callback can arrive before checkout has committed its order.
                raise LookupError(f"{gateway.data.type} transaction '{result[0]}' is not saved yet")
            await gateway.validate_webhook_transaction(request, transaction)
    return result


async def _build_error_response(
    gateway: Optional[BasePaymentGateway],
    request: Request,
    gateway_type: str,
    error: Exception,
) -> Response:
    if isinstance(gateway, (FlippayGateway, RivaraGateway)):
        code = (
            status.HTTP_400_BAD_REQUEST
            if isinstance(error, ValueError)
            else status.HTTP_503_SERVICE_UNAVAILABLE
        )
        return Response(status_code=code)
    return await _build_response(gateway, request, gateway_type)


async def _enqueue_payment_task(
    payment_id: UUID,
    payment_status: TransactionStatus,
    gateway_enum: PaymentGatewayType,
    gateway_type: str,
    config: AppConfig,
    event_publisher: EventPublisher,
    callback_payment_id: str | None = None,
    callback_amount: str | None = None,
) -> Optional[Response]:
    try:
        if callback_payment_id is not None or callback_amount is not None:
            await handle_payment_transaction_task.kiq(  # type: ignore[call-overload]
                payment_id,
                payment_status,
                gateway_enum,
                callback_payment_id=callback_payment_id,
                callback_amount=callback_amount,
            )
        else:
            await handle_payment_transaction_task.kiq(payment_id, payment_status, gateway_enum)  # type: ignore[call-overload]
        return None
    except Exception as e:
        logger.exception(f"Failed to enqueue payment task for '{gateway_type}'")
        error_event = ErrorEvent(**config.build.data, exception=e)
        await event_publisher.publish(error_event)
        return Response(status_code=status.HTTP_503_SERVICE_UNAVAILABLE)


async def _sync_platega_payment_method(
    gateway: BasePaymentGateway,
    payment_id: UUID,
    transaction_dao: TransactionDao,
    uow: UnitOfWork,
) -> None:
    if not isinstance(gateway, PlategaGateway):
        return
    payment_method = gateway.selected_payment_method
    if payment_method in {None, "6"}:
        return

    async with uow:
        transaction = await transaction_dao.get_by_payment_id(payment_id)
        if transaction is None:
            logger.warning(f"Transaction '{payment_id}' not found for Platega payment method sync")
            return
        if (
            transaction.gateway_type != PaymentGatewayType.PLATEGA
            or transaction.payment_method == "6"
        ):
            return

        transaction.payment_method = payment_method
        await transaction_dao.update(transaction)
        await uow.commit()


async def _enqueue_rivara_payment_task(
    request: Request,
    payment_id: UUID,
    payment_status: TransactionStatus,
    config: AppConfig,
    event_publisher: EventPublisher,
    redis: Redis,
) -> Optional[Response]:
    event_id = request.headers["X-Event-Id"]
    key = "rivarapay:webhook:" + hashlib.sha256(event_id.encode()).hexdigest()
    # The short lease allows retries after a crash before enqueueing. In-flight duplicates
    # must retry too; acknowledging them before the first delivery is queued can lose an event.
    claimed = await redis.set(key, "pending", nx=True, ex=60)
    if not claimed:
        previous = await redis.get(key)
        return Response(status_code=200 if previous in {b"queued", "queued"} else 503)
    error = await _enqueue_payment_task(
        payment_id,
        payment_status,
        PaymentGatewayType.RIVARAPAY,
        "rivarapay",
        config,
        event_publisher,
    )
    if error is not None:
        await redis.delete(key)
        return error
    await redis.set(key, "queued", ex=7 * 24 * 60 * 60)
    return None


async def _dispatch_verified_payment(
    gateway: BasePaymentGateway,
    request: Request,
    result: tuple[UUID, TransactionStatus],
    config: AppConfig,
    event_publisher: EventPublisher,
    transaction_dao: TransactionDao,
    uow: UnitOfWork,
    redis: Optional[Redis],
) -> Optional[Response]:
    payment_id, payment_status = result
    if isinstance(gateway, PlategaGateway):
        await _sync_platega_payment_method(gateway, payment_id, transaction_dao, uow)
    if isinstance(gateway, RivaraGateway):
        if redis is None:
            return Response(status_code=status.HTTP_503_SERVICE_UNAVAILABLE)
        try:
            return await _enqueue_rivara_payment_task(
                request, payment_id, payment_status, config, event_publisher, redis
            )
        except Exception:
            logger.exception("Failed to persist/enqueue Rivara Pay callback")
            return Response(status_code=status.HTTP_503_SERVICE_UNAVAILABLE)
    return await _enqueue_payment_task(
        payment_id,
        payment_status,
        gateway.data.type,
        gateway.data.type.value.lower(),
        config,
        event_publisher,
        getattr(request.state, "payment_provider_id", None),
        getattr(request.state, "payment_amount", None),
    )


async def _process_payment_webhook(
    gateway_type: str,
    request: Request,
    config: AppConfig,
    event_publisher: EventPublisher,
    get_payment_gateway_instance: GetPaymentGatewayInstance,
    transaction_dao: TransactionDao,
    uow: UnitOfWork,
    autopay: PlategaAutopayService,
    redis: Optional[Redis] = None,
) -> Response:
    try:
        gateway_enum = PaymentGatewayType(gateway_type.upper())
    except ValueError:
        logger.exception(f"Invalid gateway type received: '{gateway_type}'")
        return Response(status_code=status.HTTP_404_NOT_FOUND)

    gateway: Optional[BasePaymentGateway] = None
    try:
        gateway = await get_payment_gateway_instance.for_webhook(gateway_enum)
        result = await _handle_gateway_webhook(gateway, request, transaction_dao, uow)
    except GatewayNotConfiguredError:
        logger.warning(f"Webhook received for inactive/unconfigured gateway '{gateway_enum}'")
        return Response(status_code=status.HTTP_404_NOT_FOUND)
    except PermissionError:
        logger.warning(f"Webhook signature verification failed for '{gateway_enum}'")
        return Response(status_code=400 if gateway_enum == PaymentGatewayType.RIVARAPAY else 403)
    except Exception as e:
        logger.exception(f"Error processing webhook for '{gateway_type}': {e}")
        error_event = ErrorEvent(**config.build.data, exception=e)
        await event_publisher.publish(error_event)
        return await _build_error_response(gateway, request, gateway_type, e)

    if isinstance(gateway, PlategaGateway) and gateway.recurring_webhook is not None:
        try:
            event_id = await autopay.receive(gateway.recurring_webhook)
            await handle_platega_autopay_task.kiq(event_id)  # type: ignore[call-overload]
        except Exception:
            logger.exception("Failed to persist/enqueue Platega recurring callback")
            return Response(status_code=status.HTTP_503_SERVICE_UNAVAILABLE)

    if result is not None:
        enqueue_error = await _dispatch_verified_payment(
            gateway, request, result, config, event_publisher, transaction_dao, uow, redis
        )
        if enqueue_error is not None:
            return enqueue_error

    return await _build_response(gateway, request, gateway_type)


@router.post("/{gateway_type}")
@inject
async def payments_webhook(
    gateway_type: str,
    request: Request,
    config: FromDishka[AppConfig],
    event_publisher: FromDishka[EventPublisher],
    get_payment_gateway_instance: FromDishka[GetPaymentGatewayInstance],
    transaction_dao: FromDishka[TransactionDao],
    uow: FromDishka[UnitOfWork],
    autopay: FromDishka[PlategaAutopayService],
    redis: FromDishka[Redis],
) -> Response:
    return await _process_payment_webhook(
        gateway_type=gateway_type,
        request=request,
        config=config,
        event_publisher=event_publisher,
        get_payment_gateway_instance=get_payment_gateway_instance,
        transaction_dao=transaction_dao,
        uow=uow,
        autopay=autopay,
        redis=redis,
    )
