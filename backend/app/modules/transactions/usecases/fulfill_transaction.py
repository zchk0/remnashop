from functools import partial

from loguru import logger

from app.core.actor import Actor
from app.core.db.uow import UnitOfWork
from app.core.enums import FulfillmentHold, PurchaseType, TransactionStatus
from app.core.error_codes import ErrorCode
from app.core.exceptions import ConflictError, ValidationError
from app.core.ports import EventPublisher
from app.core.security.permissions import Permission
from app.core.usecase import UseCase
from app.modules.subscriptions import PurchaseIdempotencyRepository, PurchaseSubscriptionDispatch
from app.modules.transactions.dto import (
    FulfillTransactionDto,
    TransactionDto,
    TransactionWithUserDto,
)
from app.modules.transactions.events import TransactionFulfilledManuallyEvent
from app.modules.transactions.fulfillment import dispatch_fulfillment, link_fulfilled_order
from app.modules.transactions.ports import RecurringOrderHooks
from app.modules.transactions.repository import TransactionRepository
from app.modules.transactions.unpaid_orders import UNPAID_FINAL
from app.modules.transactions.visibility import visible_transaction
from app.modules.users import UserRepository


class FulfillTransactionUseCase(UseCase[FulfillTransactionDto, TransactionWithUserDto]):
    required_permission = Permission.TRANSACTIONS_FULFILL

    def __init__(
        self,
        transaction_repository: TransactionRepository,
        idempotency_repository: PurchaseIdempotencyRepository,
        user_repository: UserRepository,
        event_publisher: EventPublisher,
        uow: UnitOfWork,
        purchase_dispatch: PurchaseSubscriptionDispatch,
        recurring_hooks: RecurringOrderHooks,
    ) -> None:
        self._transaction_repository = transaction_repository
        self._idempotency_repository = idempotency_repository
        self._user_repository = user_repository
        self._event_publisher = event_publisher
        self._uow = uow
        self._recurring_hooks = recurring_hooks
        self._purchase_dispatch = purchase_dispatch

    async def _execute(self, actor: Actor, data: FulfillTransactionDto) -> TransactionWithUserDto:
        reason = data.reason.strip()
        if not 1 <= len(reason) <= 500:
            raise ValidationError(
                "Enter a manual fulfillment reason (1–500 characters)",
                code=ErrorCode.PAYMENT_ORDER_NOT_FULFILLABLE,
            )
        async with self._uow:
            # two admins clicking at once: the second waits here and sees the first's result
            order = await self._transaction_repository.get_by_id_for_update(data.transaction_id)
            user = await self._user_repository.find_by_id(order.user_id)
            unpaid = order.status in UNPAID_FINAL
            unfulfilled = order.status is TransactionStatus.PAID and order.fulfilled_at is None
            if (
                order.is_test
                or user is None
                or user.deleted_at is not None
                or (unpaid and (order.fulfillment_approved or order.fulfilled_at is not None))
                or not (unpaid or unfulfilled)
            ):
                raise ConflictError(
                    f"Transaction '{order.id}' can't be fulfilled",
                    code=ErrorCode.PAYMENT_ORDER_NOT_FULFILLABLE,
                )

            order = await self._assign_target(order, data)
            linked = await self._idempotency_repository.find_subscription_id(order.idempotency_key)
            if linked is not None:
                # already provisioned, the reconciliation sweep just hasn't recorded it
                marked = await link_fulfilled_order(
                    self._transaction_repository, self._idempotency_repository, order, linked
                )
                if marked is not None:
                    await self._recurring_hooks.on_fulfilled(marked, linked)
            else:
                if order.fulfillment_hold is FulfillmentHold.PLAN_CHANGED:
                    # renewing the plan it changed to is the admin's call; kept on the
                    # order, so the sweep's redispatch carries it too
                    await self._transaction_repository.approve_fulfillment(order.id)
                    order = order.model_copy(
                        update={"fulfillment_hold": None, "fulfillment_approved": True}
                    )
                elif order.fulfillment_hold is not None:
                    await self._transaction_repository.clear_fulfillment_hold(order.id)
                    if order.fulfillment_hold is FulfillmentHold.PURCHASE_DISCOUNT_SPENT:
                        # back with the customer since (another order of theirs
                        # expired): this one spends it; a no-op while it's gone
                        await self._user_repository.spend_purchase_discount(
                            order.user_id, order.discount_percent, order.discount_promocode_id
                        )
                    order = order.model_copy(update={"fulfillment_hold": None})
                if unpaid:
                    # Authorize fulfillment without asserting that money arrived.
                    await self._transaction_repository.approve_fulfillment(order.id)
                    order = order.model_copy(update={"fulfillment_approved": True})
                await self._event_publisher.publish(
                    TransactionFulfilledManuallyEvent(
                        actor=actor,
                        target=user,
                        order_id=order.id,
                        previous_status=order.status,
                        reason=reason,
                        ip_address=data.client_ip,
                    )
                )
                await self._uow.after_commit(
                    partial(dispatch_fulfillment, self._purchase_dispatch, order)
                )
                logger.info(
                    f"{actor.log} Fulfilled transaction '{order.id}' ({order.status.value}) "
                    f"manually"
                )

        async with self._uow:
            order = await self._transaction_repository.get_by_id(data.transaction_id)
        return visible_transaction(actor, order, user)

    async def _assign_target(
        self, order: TransactionDto, data: FulfillTransactionDto
    ) -> TransactionDto:
        if order.purchase_type is PurchaseType.NEW or order.target_subscription_id is not None:
            if data.target_subscription_id is not None:
                raise ValidationError(
                    "This order does not need a replacement subscription",
                    code=ErrorCode.PAYMENT_ORDER_NOT_FULFILLABLE,
                )
            return order
        if data.target_subscription_id is None:
            raise ValidationError(
                "Confirm the target subscription for this imported order",
                code=ErrorCode.TARGET_SUBSCRIPTION_REQUIRED,
            )
        target = await self._transaction_repository.owned_target(
            data.target_subscription_id, order.user_id
        )
        if target is None:
            raise ValidationError(
                "Target subscription does not belong to this order",
                code=ErrorCode.PAYMENT_ORDER_NOT_FULFILLABLE,
            )
        source_plan = target.plan_snapshot.get("plan_id")
        if (order.purchase_type is PurchaseType.RENEW) != (
            source_plan == order.plan_snapshot.plan_id
        ):
            raise ValidationError(
                "Target subscription does not match the purchase type",
                code=ErrorCode.PAYMENT_ORDER_NOT_FULFILLABLE,
            )
        await self._transaction_repository.assign_target(order.id, target.id)
        return order.model_copy(update={"target_subscription_id": target.id})
