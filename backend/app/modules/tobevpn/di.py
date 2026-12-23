from typing import AsyncIterator

import httpx
from dishka import Provider, Scope, provide, provide_all

from app.core.config import AppConfig
from app.modules.broadcasts import AppAnnouncements
from app.modules.tobevpn.app_announcements import DeviceAnnouncements
from app.modules.tobevpn.avatar_cache import DeviceAvatarCache
from app.modules.tobevpn.catalogue import DeviceCatalogue
from app.modules.tobevpn.fcm import FCM_TIMEOUT_S, FcmClient
from app.modules.tobevpn.notification_reader import NotificationReaders
from app.modules.tobevpn.notification_repository import DeviceNotificationRepository
from app.modules.tobevpn.push_repository import DevicePushRepository
from app.modules.tobevpn.repository import (
    DevicePlanRepository,
    DevicePromocodeRepository,
    DeviceReferralRepository,
    DeviceSessionRepository,
    DeviceSubscriptionRepository,
)
from app.modules.tobevpn.traffic_reset import DeviceTrafficReset
from app.modules.tobevpn.usecases import (
    AuthenticateDeviceUseCase,
    GetCurrentSubscriptionUseCase,
    GetDeviceAccountUseCase,
    GetDeviceAvatarUseCase,
    GetDeviceCatalogueUseCase,
    GetDeviceNotificationUseCase,
    GetDeviceTrialConfigUseCase,
    GetPanelSubscriptionInfoUseCase,
    ListAppliedPromocodesUseCase,
    ListDeviceNotificationsUseCase,
    ListDeviceReferralsUseCase,
    ListPanelDevicesUseCase,
    ListPanelNodesUseCase,
    ListPanelUsersUseCase,
    PruneDeviceNotificationsUseCase,
    PublishDueNotificationsUseCase,
    ReadDeviceNotificationUseCase,
    RegisterPushTokenUseCase,
    SendDevicePushesUseCase,
)


class ToBeVpnProvider(Provider):
    scope = Scope.REQUEST

    repositories = provide_all(
        DeviceSessionRepository,
        DevicePromocodeRepository,
        DeviceReferralRepository,
        DeviceSubscriptionRepository,
        DevicePlanRepository,
        DeviceNotificationRepository,
        DevicePushRepository,
    )
    app_announcements = provide(DeviceAnnouncements, provides=AppAnnouncements)
    device_avatar_cache = provide(DeviceAvatarCache)
    device_catalogue = provide(DeviceCatalogue)
    device_traffic_reset = provide(DeviceTrafficReset)
    notification_readers = provide(NotificationReaders)
    usecases = provide_all(
        AuthenticateDeviceUseCase,
        GetCurrentSubscriptionUseCase,
        GetDeviceAccountUseCase,
        GetDeviceAvatarUseCase,
        GetDeviceCatalogueUseCase,
        GetDeviceNotificationUseCase,
        GetDeviceTrialConfigUseCase,
        GetPanelSubscriptionInfoUseCase,
        ListAppliedPromocodesUseCase,
        ListDeviceNotificationsUseCase,
        ListDeviceReferralsUseCase,
        ListPanelDevicesUseCase,
        ListPanelNodesUseCase,
        ListPanelUsersUseCase,
        PruneDeviceNotificationsUseCase,
        PublishDueNotificationsUseCase,
        ReadDeviceNotificationUseCase,
        RegisterPushTokenUseCase,
        SendDevicePushesUseCase,
    )

    @provide(scope=Scope.APP)
    async def fcm_client(self, config: AppConfig) -> AsyncIterator[FcmClient]:
        async with httpx.AsyncClient(timeout=FCM_TIMEOUT_S) as http:
            yield FcmClient(http, config)


def get_tobevpn_providers() -> list[Provider]:
    return [ToBeVpnProvider()]
