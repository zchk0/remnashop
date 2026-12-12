import asyncio
from typing import Optional, cast

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest, TelegramRetryAfter
from dishka.integrations.taskiq import FromDishka, inject
from loguru import logger

from src.application.common import BroadcastDispatcher, Notifier
from src.application.common.dao import BroadcastDao
from src.application.common.uow import UnitOfWork
from src.application.dto import BroadcastDto, BroadcastMessageDto, MessagePayloadDto, UserDto
from src.application.services.broadcast import BroadcastSender
from src.application.use_cases.broadcast.commands.lifecycle import (
    FinishBroadcast,
    FinishBroadcastDto,
)
from src.application.use_cases.broadcast.commands.messages import (
    BulkUpdateBroadcastMessages,
    InitializeBroadcastMessages,
    InitializeBroadcastMessagesDto,
    UpdateBroadcastMessageStatus,
    UpdateBroadcastMessageStatusDto,
)
from src.application.use_cases.broadcast.queries.audience import (
    GetBroadcastAudienceUsers,
    GetBroadcastAudienceUsersDto,
)
from src.application.use_cases.misc.commands.maintenance import ClearOldBroadcasts
from src.core.constants import BATCH_DELAY, BATCH_SIZE_20
from src.core.enums import BroadcastChannel, BroadcastMessageStatus, BroadcastStatus
from src.core.exceptions import BroadcastDeliveryRecordError
from src.core.utils.iterables import chunked
from src.core.utils.time import datetime_now
from src.infrastructure.taskiq.broker import broker

_PROGRESS_UPDATE_INTERVAL = 15
_EMAIL_CONCURRENCY = 5


@broker.task(schedule=[{"cron": "* * * * *"}])
@inject(patch_module=True)
async def dispatch_due_broadcasts_task(
    broadcast_dao: FromDishka[BroadcastDao],
    dispatcher: FromDishka[BroadcastDispatcher],
) -> None:
    for broadcast in await broadcast_dao.get_due(datetime_now()):
        try:
            await dispatcher.start(
                broadcast,
                broadcast.plan_id,
                broadcast.excluded_telegram_ids,
                broadcast.exclude_registered_older_than_days,
            )
        except Exception:
            logger.exception(f"Could not enqueue scheduled broadcast '{broadcast.task_id}'")


@broker.task
@inject(patch_module=True)
async def send_broadcast_task(
    broadcast: BroadcastDto,
    plan_id: Optional[int],
    excluded_telegram_ids: list[int],
    exclude_registered_older_than_days: Optional[int],
    broadcast_dao: FromDishka[BroadcastDao],
    get_broadcast_audience_users: FromDishka[GetBroadcastAudienceUsers],
    initialize_broadcast_messages: FromDishka[InitializeBroadcastMessages],
    update_broadcast_message_status: FromDishka[UpdateBroadcastMessageStatus],
    finish_broadcast: FromDishka[FinishBroadcast],
    sender: FromDishka[BroadcastSender],
    uow: FromDishka[UnitOfWork],
) -> None:
    campaign_id = broadcast.campaign_id or broadcast.task_id
    try:
        async with broadcast_dao.lock_campaign(campaign_id):
            current = await broadcast_dao.get_by_task_id(broadcast.task_id, include_messages=False)
            if current is None:
                return
            if current.status == BroadcastStatus.SCHEDULED:
                async with uow:
                    if not await broadcast_dao.activate_scheduled(current.task_id, datetime_now()):
                        return
                    await uow.commit()
            elif current.status != BroadcastStatus.PROCESSING:
                return
            if current.channel == BroadcastChannel.CHANNEL:
                await _post_to_channel(current, broadcast_dao, sender, finish_broadcast)
                return
            await _send_broadcast(
                current,
                plan_id,
                excluded_telegram_ids,
                exclude_registered_older_than_days,
                broadcast_dao,
                get_broadcast_audience_users,
                initialize_broadcast_messages,
                update_broadcast_message_status,
                finish_broadcast,
                sender,
            )
    except Exception:
        logger.exception(
            f"Broadcast '{broadcast.task_id}' could not acquire or retain its campaign lock"
        )
        await finish_broadcast.system(FinishBroadcastDto(broadcast.task_id, BroadcastStatus.ERROR))


async def _post_to_channel(
    broadcast: BroadcastDto,
    broadcast_dao: BroadcastDao,
    sender: BroadcastSender,
    finish_broadcast: FinishBroadcast,
) -> None:
    task_id = broadcast.task_id
    campaign_id = broadcast.campaign_id or task_id
    chat_id = broadcast.channel_id
    if chat_id is None:
        raise ValueError("Telegram broadcast channel is missing")

    delivered = (
        await broadcast_dao.get_delivered_recipient_ids(campaign_id, broadcast.channel)
        if broadcast.exclude_delivered
        else ()
    )
    if not broadcast.channel_message_id and chat_id not in delivered:
        payload = await sender.public_payload(sender.for_recipient(broadcast.payload, None))
        while await broadcast_dao.get_status(task_id) == BroadcastStatus.PROCESSING:
            try:
                message = await sender.notifier.notify_channel(chat_id, payload)
            except TelegramRetryAfter as error:
                await asyncio.sleep(error.retry_after + BATCH_DELAY)
                continue
            if not message:
                raise ValueError("Telegram returned no channel message")
            await broadcast_dao.record_recipient_delivery(
                campaign_id,
                broadcast.channel,
                chat_id,
                task_id=task_id,
                channel_message_id=message.message_id,
            )
            break
    await finish_broadcast.system(FinishBroadcastDto(task_id, BroadcastStatus.COMPLETED))


async def _send_broadcast(  # noqa: C901
    broadcast: BroadcastDto,
    plan_id: Optional[int],
    excluded_telegram_ids: list[int],
    exclude_registered_older_than_days: Optional[int],
    broadcast_dao: BroadcastDao,
    get_broadcast_audience_users: GetBroadcastAudienceUsers,
    initialize_broadcast_messages: InitializeBroadcastMessages,
    update_broadcast_message_status: UpdateBroadcastMessageStatus,
    finish_broadcast: FinishBroadcast,
    sender: BroadcastSender,
) -> None:
    task_id = broadcast.task_id

    try:
        email = broadcast.channel == BroadcastChannel.EMAIL
        email_subject = broadcast.email_subject or ""
        if email and (not sender.email_sender.is_enabled or not email_subject):
            raise ValueError("Email delivery is unavailable")
        users = await get_broadcast_audience_users.system(
            GetBroadcastAudienceUsersDto(
                broadcast.audience,
                plan_id,
                excluded_telegram_ids,
                exclude_registered_older_than_days,
                (broadcast.campaign_id or broadcast.task_id)
                if broadcast.exclude_delivered
                else None,
                broadcast.channel,
            )
        )

        if email:
            users = [user for user in users if user.email and user.is_email_verified]
        else:
            users = [user for user in users if user.telegram_id is not None]

        messages = []
        for user in users:
            messages.append(
                BroadcastMessageDto(
                    user_id=user.id,
                    user_telegram_id=None if email else user.telegram_id,
                    status=BroadcastMessageStatus.PENDING,
                )
            )

        messages = await initialize_broadcast_messages.system(
            InitializeBroadcastMessagesDto(task_id, messages)
        )
        message_ids = {
            message.user_id: message.id
            for message in messages
            if message.status
            not in (
                BroadcastMessageStatus.SENT,
                BroadcastMessageStatus.EDITED,
                BroadcastMessageStatus.DELETED,
            )
        }
        # A restarted task must only use its original recipient rows. New users
        # remain eligible for a subsequent repeat of the campaign.
        users = [user for user in users if user.id in message_ids]
        if not users:
            logger.info(f"No undelivered recipients remain for broadcast '{task_id}'")
            await finish_broadcast.system(FinishBroadcastDto(task_id, BroadcastStatus.COMPLETED))
            return

        total_users = len(users)
        loop = asyncio.get_running_loop()
        start_time = loop.time()
        next_progress_update = start_time
        total_retry_time = 0.0
        semaphore = asyncio.Semaphore(_EMAIL_CONCURRENCY if email else BATCH_SIZE_20)
        referral_base = await sender.referral_base(broadcast.payload)

        logger.info(f"Started sending broadcast '{task_id}', total users: {total_users}")

        was_canceled = False

        async def send_one(user: UserDto) -> tuple:
            nonlocal total_retry_time
            status = BroadcastMessageStatus.FAILED
            msg_id = None
            retry_time_for_user = 0.0
            telegram_id = None if email else user.telegram_id
            payload = sender.for_recipient(broadcast.payload, user, referral_base)

            while True:
                try:
                    async with semaphore:
                        if email:
                            await sender.send_email(user, payload, email_subject)
                            tg_message = None
                        else:
                            tg_message = await sender.notifier.notify_user(user, payload=payload)

                    if email or tg_message:
                        status = BroadcastMessageStatus.SENT
                        msg_id = tg_message.message_id if tg_message else None
                        try:
                            campaign_id = broadcast.campaign_id or task_id
                            if email:
                                await broadcast_dao.record_recipient_delivery(
                                    campaign_id,
                                    broadcast.channel,
                                    user.id,
                                    broadcast_message_id=message_ids[user.id],
                                )
                            else:
                                await broadcast_dao.record_delivery(
                                    campaign_id,
                                    cast(int, user.telegram_id),
                                    broadcast_message_id=message_ids[user.id],
                                    message_id=msg_id,
                                )
                        except Exception as error:
                            raise BroadcastDeliveryRecordError from error

                    return user.id, telegram_id, status, msg_id, retry_time_for_user

                except TelegramRetryAfter as error:
                    wait_time = error.retry_after + BATCH_DELAY
                    logger.warning(f"Flood wait {error.retry_after}s for user {user.log}")
                    await asyncio.sleep(wait_time)
                    retry_time_for_user += wait_time
                    total_retry_time += wait_time
                except BroadcastDeliveryRecordError:
                    raise
                except Exception:
                    logger.exception(f"Failed to send to {user.log}")
                    return user.id, telegram_id, status, msg_id, retry_time_for_user

        for i, batch in enumerate(chunked(users, BATCH_SIZE_20), start=1):
            # Check cancellation every batch (a single cheap SELECT) so a cancel request
            # stops sending promptly instead of after up to ~100 more messages.
            if await broadcast_dao.get_status(task_id) != BroadcastStatus.PROCESSING:
                logger.info(f"Broadcast '{task_id}' was canceled")
                was_canceled = True
                break

            tasks = [asyncio.create_task(send_one(user)) for user in batch]
            gathered = await asyncio.gather(*tasks, return_exceptions=True)
            results = []
            for result in gathered:
                if isinstance(result, BaseException):
                    raise result
                results.append(result)

            now = loop.time()
            refresh_stats = now >= next_progress_update
            updates = UpdateBroadcastMessageStatusDto(
                task_id=task_id,
                refresh_stats=refresh_stats,
                messages=[
                    BroadcastMessageDto(
                        id=message_ids[uid],
                        user_id=uid,
                        user_telegram_id=tg_id,
                        status=status,
                        message_id=msg_id,
                    )
                    for uid, tg_id, status, msg_id, _ in results
                    if status != BroadcastMessageStatus.SENT
                ],
            )

            # A successful send was already recorded in its own transaction.
            await update_broadcast_message_status.system(updates)
            if refresh_stats:
                next_progress_update = now + _PROGRESS_UPDATE_INTERVAL

            sent_count = sum(
                1 for _, _, status, _, _ in results if status == BroadcastMessageStatus.SENT
            )
            failed_count = len(results) - sent_count
            batch_retry_time = sum(r[4] for r in results)

            logger.info(
                f"Batch {i}: sent={sent_count}, failed={failed_count}, "
                f"retry_time={batch_retry_time:.2f}s"
            )

        total_elapsed = loop.time() - start_time
        final_status = BroadcastStatus.CANCELED if was_canceled else BroadcastStatus.COMPLETED
        await finish_broadcast.system(FinishBroadcastDto(task_id, final_status))
        logger.success(
            f"Broadcast '{task_id}' finished in {total_elapsed:.2f}s "
            f"with total retry time {total_retry_time:.2f}s"
        )

    except Exception:
        logger.exception(f"Broadcast '{task_id}' failed with an unexpected error")
        await finish_broadcast.system(FinishBroadcastDto(task_id, BroadcastStatus.ERROR))
        return


async def _finalize_broadcast_deletion(
    finish_broadcast: FinishBroadcast,
    notifier: Notifier,
    broadcast: BroadcastDto,
    total: int,
    deleted: int,
) -> None:
    await finish_broadcast.system(
        FinishBroadcastDto(task_id=broadcast.task_id, status=BroadcastStatus.DELETED)
    )
    await notifier.notify_admins(
        MessagePayloadDto(
            i18n_key="ntf-broadcast.deleted-success",
            i18n_kwargs={
                "task_id": str(broadcast.task_id),
                "total_count": total,
                "deleted_count": deleted,
                "failed_count": total - deleted,
            },
            disable_default_markup=False,
        )
    )


@broker.task
@inject(patch_module=True)
async def delete_broadcast_task(
    broadcast: BroadcastDto,
    broadcast_dao: FromDishka[BroadcastDao],
    bot: FromDishka[Bot],
    bulk_update_broadcast_messages: FromDishka[BulkUpdateBroadcastMessages],
    finish_broadcast: FromDishka[FinishBroadcast],
    notifier: FromDishka[Notifier],
) -> tuple[int, int, int]:
    campaign_id = broadcast.campaign_id or broadcast.task_id
    async with broadcast_dao.lock_campaign(campaign_id):
        # Reload after the sender finishes so newly sent messages are also deleted.
        current = await broadcast_dao.get_by_task_id(broadcast.task_id)
        if current is None or current.status == BroadcastStatus.DELETED:
            return 0, 0, 0
        if broadcast.status == BroadcastStatus.DRAFT and current.status != BroadcastStatus.DRAFT:
            return 0, 0, 0
        if current.channel == BroadcastChannel.CHANNEL:
            deleted = await _delete_channel_post(current, bot)
            await _finalize_broadcast_deletion(
                finish_broadcast, notifier, current, deleted, deleted
            )
            return deleted, deleted, 0
        if current.channel == BroadcastChannel.EMAIL:
            await _finalize_broadcast_deletion(finish_broadcast, notifier, current, 0, 0)
            return 0, 0, 0
        return await _delete_broadcast(
            current, bot, bulk_update_broadcast_messages, finish_broadcast, notifier
        )


async def _delete_channel_post(broadcast: BroadcastDto, bot: Bot) -> int:
    if not broadcast.channel_id or not broadcast.channel_message_id:
        return 0
    try:
        if not await bot.delete_message(broadcast.channel_id, broadcast.channel_message_id):
            raise ValueError("Telegram could not delete the channel message")
    except TelegramBadRequest as error:
        if "message to delete not found" not in str(error).lower():
            raise
    return 1


async def _delete_broadcast(
    broadcast: BroadcastDto,
    bot: Bot,
    bulk_update_broadcast_messages: BulkUpdateBroadcastMessages,
    finish_broadcast: FinishBroadcast,
    notifier: Notifier,
) -> tuple[int, int, int]:
    broadcast_id = cast(int, broadcast.id)

    if not broadcast.messages:
        logger.warning(f"No messages to delete for broadcast '{broadcast_id}'")
        await _finalize_broadcast_deletion(finish_broadcast, notifier, broadcast, 0, 0)
        return 0, 0, 0

    logger.info(f"Started deleting messages for broadcast '{broadcast_id}'")

    deleted_count = 0
    total_messages = len(broadcast.messages)
    total_retry_time = 0.0

    loop = asyncio.get_running_loop()
    start_time = loop.time()
    semaphore = asyncio.Semaphore(BATCH_SIZE_20)

    async def delete_one(message: BroadcastMessageDto) -> tuple[BroadcastMessageDto, float]:
        nonlocal total_retry_time
        retry_time_for_msg = 0.0

        if (
            message.status not in (BroadcastMessageStatus.SENT, BroadcastMessageStatus.EDITED)
            or not message.message_id
            or not message.user_telegram_id
        ):
            return message, retry_time_for_msg

        user_telegram_id: int = message.user_telegram_id
        while True:
            try:
                async with semaphore:
                    if await bot.delete_message(
                        chat_id=user_telegram_id, message_id=message.message_id
                    ):
                        message.status = BroadcastMessageStatus.DELETED

                return message, retry_time_for_msg

            except TelegramRetryAfter as error:
                wait_time = error.retry_after + BATCH_DELAY
                logger.warning(
                    f"Flood wait {error.retry_after}s for user '{message.user_telegram_id}'"
                )
                await asyncio.sleep(wait_time)
                retry_time_for_msg += wait_time
                total_retry_time += wait_time

            except Exception:
                logger.exception(
                    f"Exception deleting message for user '{message.user_telegram_id}'"
                )
                return message, retry_time_for_msg

    for i, batch in enumerate(chunked(broadcast.messages, BATCH_SIZE_20), start=1):
        tasks = [asyncio.create_task(delete_one(m)) for m in batch]
        results = await asyncio.gather(*tasks)

        updated_messages = [r[0] for r in results]
        batch_retry_time = sum(r[1] for r in results)

        await bulk_update_broadcast_messages.system(updated_messages)

        batch_deleted = sum(
            1 for m in updated_messages if m.status == BroadcastMessageStatus.DELETED
        )
        deleted_count += batch_deleted

        logger.info(f"Batch {i}: deleted={batch_deleted}, retry_time={batch_retry_time:.2f}s")

        if batch_retry_time == 0:
            await asyncio.sleep(BATCH_DELAY)

    total_elapsed = loop.time() - start_time
    logger.success(
        f"Deletion finished for broadcast '{broadcast_id}' "
        f"Total: {total_messages}, Deleted: {deleted_count}, "
        f"Time: {total_elapsed:.2f}s, Retry time: {total_retry_time:.2f}s"
    )

    await _finalize_broadcast_deletion(
        finish_broadcast, notifier, broadcast, total_messages, deleted_count
    )
    return total_messages, deleted_count, total_messages - deleted_count


@broker.task(schedule=[{"cron": "0 0 */7 * *"}])
@inject(patch_module=True)
async def delete_broadcasts_task(clear_old_broadcasts: FromDishka[ClearOldBroadcasts]) -> None:
    await clear_old_broadcasts.system()
