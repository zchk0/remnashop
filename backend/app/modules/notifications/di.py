from dishka import Provider, Scope, provide, provide_all

from app.modules.notifications.repository import NotificationRepository
from app.modules.notifications.sources import BotTokenSource, NotificationRendererFactory
from app.modules.notifications.telegram_data import TelegramCardDataLoader
from app.modules.notifications.telegram_queue import AdminTelegramQueue
from app.modules.notifications.usecases import (
    DeleteCustomerPushSubscriptionUseCase,
    DeleteNotificationChatUseCase,
    DeletePushSubscriptionUseCase,
    DeliverNotificationUseCase,
    DrainAdminTelegramUseCase,
    GenerateVapidKeysUseCase,
    GetCustomerPushPublicKeyUseCase,
    GetNotificationChannelsUseCase,
    GetNotificationSettingsUseCase,
    GetPushPublicKeyUseCase,
    ListCustomerPushSubscriptionsUseCase,
    ListNotificationChatsUseCase,
    ListPushSubscriptionsUseCase,
    SaveNotificationChatUseCase,
    SendTestPushUseCase,
    SendTestToChatUseCase,
    SubscribeCustomerPushUseCase,
    SubscribePushUseCase,
    UpdateNotificationChannelsUseCase,
    UpdateNotificationSettingsUseCase,
)
from app.modules.notifications.webpush import WebPushSender


class NotificationsProvider(Provider):
    scope = Scope.REQUEST

    notification_repository = provide(NotificationRepository)
    web_push_sender = provide(WebPushSender)
    bot_token_source = provide(BotTokenSource)
    renderer_factory = provide(NotificationRendererFactory)
    telegram_card_data_loader = provide(TelegramCardDataLoader)
    admin_telegram_queue = provide(AdminTelegramQueue)
    use_cases = provide_all(
        GetNotificationChannelsUseCase,
        UpdateNotificationChannelsUseCase,
        GetNotificationSettingsUseCase,
        UpdateNotificationSettingsUseCase,
        GenerateVapidKeysUseCase,
        GetPushPublicKeyUseCase,
        ListPushSubscriptionsUseCase,
        SubscribePushUseCase,
        DeletePushSubscriptionUseCase,
        GetCustomerPushPublicKeyUseCase,
        ListCustomerPushSubscriptionsUseCase,
        SubscribeCustomerPushUseCase,
        DeleteCustomerPushSubscriptionUseCase,
        SendTestPushUseCase,
        DeliverNotificationUseCase,
        DrainAdminTelegramUseCase,
        ListNotificationChatsUseCase,
        SaveNotificationChatUseCase,
        DeleteNotificationChatUseCase,
        SendTestToChatUseCase,
    )


def get_notifications_providers() -> list[Provider]:
    return [NotificationsProvider()]
