from dataclasses import asdict

from dishka import FromDishka
from dishka.integrations.fastapi import inject
from fastapi import APIRouter, Depends, Request, Response, status

from app.api.dependencies.admin import require_admin, require_admin_user
from app.api.dependencies.public import get_current_session_id
from app.api.errors import error_responses
from app.core.actor import Actor
from app.modules.notifications.api.schemas import (
    NotificationChannelsResponse,
    NotificationChatListResponse,
    NotificationChatResponse,
    NotificationSettingsResponse,
    PushPublicKeyResponse,
    PushSubscriptionListResponse,
    PushSubscriptionResponse,
    SaveNotificationChatRequest,
    SubscribePushRequest,
    TestPushResponse,
    UpdateNotificationChannelsRequest,
    UpdateNotificationSettingsRequest,
)
from app.modules.notifications.dto import (
    NOTIFICATION_GROUPS,
    NotificationChannel,
    NotificationChannelsDto,
    NotificationGroup,
    SaveNotificationChatDto,
    SubscribePushDto,
    UpdateNotificationChannelsDto,
    UpdateNotificationSettingsDto,
)
from app.modules.notifications.usecases import (
    DeleteNotificationChatUseCase,
    DeletePushSubscriptionUseCase,
    GenerateVapidKeysUseCase,
    GetNotificationChannelsUseCase,
    GetNotificationSettingsUseCase,
    GetPushPublicKeyUseCase,
    ListNotificationChatsUseCase,
    ListPushSubscriptionsUseCase,
    SaveNotificationChatUseCase,
    SendTestPushUseCase,
    SendTestToChatUseCase,
    SubscribePushUseCase,
    UpdateNotificationChannelsUseCase,
    UpdateNotificationSettingsUseCase,
)
from app.modules.users import UserDto

router = APIRouter(prefix="/notifications", tags=["notifications"])
settings_router = APIRouter(prefix="/notifications/settings", tags=["notifications"])


def _event_types() -> dict[str, list[str]]:
    return {group: sorted(event_types) for group, event_types in NOTIFICATION_GROUPS.items()}


def _channels_response(dto: NotificationChannelsDto) -> NotificationChannelsResponse:
    return NotificationChannelsResponse.model_validate(
        {
            **asdict(dto),
            "event_types": _event_types(),
            "available_groups": list(NOTIFICATION_GROUPS),
            "available_channels": [c.value for c in NotificationChannel],
        }
    )


@router.get("/channels", response_model=NotificationChannelsResponse)
@inject
async def get_notification_channels(
    use_case: FromDishka[GetNotificationChannelsUseCase],
    actor: UserDto = Depends(require_admin_user),
) -> NotificationChannelsResponse:
    return _channels_response(await use_case(actor))


@router.put(
    "/channels", response_model=NotificationChannelsResponse, responses=error_responses(400)
)
@inject
async def update_notification_channels(
    body: UpdateNotificationChannelsRequest,
    use_case: FromDishka[UpdateNotificationChannelsUseCase],
    actor: UserDto = Depends(require_admin_user),
) -> NotificationChannelsResponse:
    return _channels_response(
        await use_case(
            actor,
            UpdateNotificationChannelsDto(
                channels=body.channels, event_channels=body.event_channels
            ),
        )
    )


@router.get("/push/public-key", response_model=PushPublicKeyResponse)
@inject
async def get_push_public_key(
    use_case: FromDishka[GetPushPublicKeyUseCase],
    actor: UserDto = Depends(require_admin_user),
) -> PushPublicKeyResponse:
    return PushPublicKeyResponse(public_key=await use_case(actor))


@router.get("/push-subscriptions", response_model=PushSubscriptionListResponse)
@inject
async def list_push_subscriptions(
    use_case: FromDishka[ListPushSubscriptionsUseCase],
    actor: UserDto = Depends(require_admin_user),
) -> PushSubscriptionListResponse:
    items = await use_case(actor)
    return PushSubscriptionListResponse(
        items=[PushSubscriptionResponse.model_validate(i, from_attributes=True) for i in items],
        total=len(items),
    )


@router.post(
    "/push-subscriptions",
    response_model=PushSubscriptionResponse,
    status_code=status.HTTP_201_CREATED,
    responses=error_responses(400),
)
@inject
async def subscribe_push(
    body: SubscribePushRequest,
    request: Request,
    response: Response,
    use_case: FromDishka[SubscribePushUseCase],
    actor: UserDto = Depends(require_admin_user),
    session_id: int = Depends(get_current_session_id),
) -> PushSubscriptionResponse:
    subscribed = await use_case(
        actor,
        SubscribePushDto(
            endpoint=str(body.endpoint),
            p256dh=body.keys.p256dh,
            auth=body.keys.auth,
            session_id=session_id,
            user_agent=request.headers.get("user-agent"),
        ),
    )
    if not subscribed.created:
        response.status_code = status.HTTP_200_OK
    return PushSubscriptionResponse.model_validate(subscribed.subscription, from_attributes=True)


@router.delete(
    "/push-subscriptions/{subscription_id:int}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=error_responses(404),
)
@inject
async def delete_push_subscription(
    subscription_id: int,
    use_case: FromDishka[DeletePushSubscriptionUseCase],
    actor: UserDto = Depends(require_admin_user),
) -> None:
    await use_case(actor, subscription_id)


@router.post(
    "/push-subscriptions/actions/test",
    response_model=TestPushResponse,
    responses=error_responses(400),
)
@inject
async def send_test_push(
    use_case: FromDishka[SendTestPushUseCase],
    actor: UserDto = Depends(require_admin_user),
) -> TestPushResponse:
    return TestPushResponse(delivered=await use_case(actor))


@settings_router.get("", response_model=NotificationSettingsResponse)
@inject
async def get_notification_settings(
    use_case: FromDishka[GetNotificationSettingsUseCase],
    actor: Actor = Depends(require_admin),
) -> NotificationSettingsResponse:
    return NotificationSettingsResponse.model_validate(await use_case(actor), from_attributes=True)


@settings_router.patch(
    "", response_model=NotificationSettingsResponse, responses=error_responses(400)
)
@inject
async def update_notification_settings(
    body: UpdateNotificationSettingsRequest,
    use_case: FromDishka[UpdateNotificationSettingsUseCase],
    actor: Actor = Depends(require_admin),
) -> NotificationSettingsResponse:
    settings = await use_case(
        actor,
        UpdateNotificationSettingsDto(
            vapid_contact=body.vapid_contact,
            daily_report_hour=body.daily_report_hour,
        ),
    )
    return NotificationSettingsResponse.model_validate(settings, from_attributes=True)


@settings_router.post("/actions/generate-vapid-keys", response_model=NotificationSettingsResponse)
@inject
async def generate_vapid_keys(
    use_case: FromDishka[GenerateVapidKeysUseCase],
    actor: UserDto = Depends(require_admin_user),
) -> NotificationSettingsResponse:
    return NotificationSettingsResponse.model_validate(await use_case(actor), from_attributes=True)


@settings_router.get("/chats", response_model=NotificationChatListResponse)
@inject
async def list_notification_chats(
    use_case: FromDishka[ListNotificationChatsUseCase],
    actor: Actor = Depends(require_admin),
) -> NotificationChatListResponse:
    items = await use_case(actor)
    return NotificationChatListResponse(
        items=[NotificationChatResponse.model_validate(i, from_attributes=True) for i in items],
        total=len(items),
        event_types=_event_types(),
    )


@settings_router.put(
    "/chats/{group}", response_model=NotificationChatResponse, responses=error_responses(400)
)
@inject
async def save_notification_chat(
    group: NotificationGroup,
    body: SaveNotificationChatRequest,
    use_case: FromDishka[SaveNotificationChatUseCase],
    actor: Actor = Depends(require_admin),
) -> NotificationChatResponse:
    saved = await use_case(
        actor,
        SaveNotificationChatDto(
            group=group,
            chat=body.chat,
            topic_id=body.topic_id,
            also_personal=body.also_personal,
            disabled_event_types=body.disabled_event_types,
        ),
    )
    return NotificationChatResponse.model_validate(saved, from_attributes=True)


@settings_router.delete(
    "/chats/{group}", status_code=status.HTTP_204_NO_CONTENT, responses=error_responses(404)
)
@inject
async def delete_notification_chat(
    group: NotificationGroup,
    use_case: FromDishka[DeleteNotificationChatUseCase],
    actor: Actor = Depends(require_admin),
) -> None:
    await use_case(actor, group)


@settings_router.post(
    "/chats/{group}/actions/test",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=error_responses(400, 404),
)
@inject
async def send_test_to_notification_chat(
    group: NotificationGroup,
    use_case: FromDishka[SendTestToChatUseCase],
    actor: Actor = Depends(require_admin),
) -> None:
    await use_case(actor, group)
