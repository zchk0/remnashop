from typing import AsyncIterator

import httpx
from dishka import Provider, Scope, provide, provide_all
from remnapy import RemnawaveSDK

from app.core.config import AppConfig
from app.modules.broadcasts import AppAnnouncements
from app.modules.tobevpn.activation_repository import PromocodeActivationRepository
from app.modules.tobevpn.app_announcements import DeviceAnnouncements
from app.modules.tobevpn.avatar_cache import DeviceAvatarCache
from app.modules.tobevpn.catalogue import DeviceCatalogue
from app.modules.tobevpn.device_binder import DeviceBinder
from app.modules.tobevpn.device_subscriptions import DeviceSubscriptions
from app.modules.tobevpn.fcm import FCM_TIMEOUT_S, FcmClient
from app.modules.tobevpn.guest_transfer import GuestTransfer
from app.modules.tobevpn.link_sync import DeviceLinkSync
from app.modules.tobevpn.linked_device_repository import LinkedDeviceRepository
from app.modules.tobevpn.notification_reader import NotificationReaders
from app.modules.tobevpn.notification_repository import DeviceNotificationRepository
from app.modules.tobevpn.promocode_settlement import PromocodeSettlement
from app.modules.tobevpn.push_repository import DevicePushRepository
from app.modules.tobevpn.repository import (
    DevicePlanRepository,
    DevicePromocodeRepository,
    DeviceReferralRepository,
    DeviceSessionRepository,
    DeviceSubscriptionRepository,
)
from app.modules.tobevpn.sign_in_repository import DeviceSignInRepository, TvPairingRepository
from app.modules.tobevpn.traffic_ranking import LifetimeTrafficRanking
from app.modules.tobevpn.traffic_reset import DeviceTrafficReset
from app.modules.tobevpn.usecases import (
    ActivateDevicePromocodeUseCase,
    AssignDeviceReferrerUseCase,
    AuthenticateDeviceUseCase,
    BootstrapDeviceUseCase,
    CloseDeviceSessionUseCase,
    ConfirmDeviceSignInUseCase,
    ConfirmTvPairingUseCase,
    CreateTvPairingUseCase,
    EnsureDeviceUserUseCase,
    GetCurrentSubscriptionUseCase,
    GetDeviceAccountUseCase,
    GetDeviceAvatarUseCase,
    GetDeviceCatalogueUseCase,
    GetDeviceNotificationUseCase,
    GetDeviceSignInUseCase,
    GetDeviceTrialConfigUseCase,
    GetDeviceYearlyStatsUseCase,
    GetPanelSubscriptionInfoUseCase,
    GetTvPairingUseCase,
    HasDeviceReferrerUseCase,
    ListAppliedPromocodesUseCase,
    ListDeviceNotificationsUseCase,
    ListDeviceReferralsUseCase,
    ListPanelDevicesUseCase,
    ListPanelNodesUseCase,
    ListPanelUsersUseCase,
    PruneDeviceNotificationsUseCase,
    PruneDeviceSignInsUseCase,
    PublishDueNotificationsUseCase,
    ReadDeviceNotificationUseCase,
    RefreshDeviceSessionUseCase,
    RegisterDeviceUseCase,
    RegisterPushTokenUseCase,
    RequestDeviceSignInUseCase,
    ResetDeviceLinkUseCase,
    ResumePromocodeActivationsUseCase,
    SaveDeviceEmailUseCase,
    SendDevicePushesUseCase,
    UnlinkDeviceUseCase,
)
from app.modules.tobevpn.yearly_repository import YearlyStatsRepository


class ToBeVpnProvider(Provider):
    scope = Scope.REQUEST

    repositories = provide_all(
        DeviceSessionRepository,
        LinkedDeviceRepository,
        DeviceSignInRepository,
        TvPairingRepository,
        DevicePromocodeRepository,
        PromocodeActivationRepository,
        DeviceReferralRepository,
        DeviceSubscriptionRepository,
        DevicePlanRepository,
        DeviceNotificationRepository,
        DevicePushRepository,
        YearlyStatsRepository,
    )
    app_announcements = provide(DeviceAnnouncements, provides=AppAnnouncements)
    device_avatar_cache = provide(DeviceAvatarCache)
    device_binder = provide(DeviceBinder)
    device_link_sync = provide(DeviceLinkSync)
    guest_transfer = provide(GuestTransfer)
    device_catalogue = provide(DeviceCatalogue)
    device_subscriptions = provide(DeviceSubscriptions)
    device_traffic_reset = provide(DeviceTrafficReset)
    promocode_settlement = provide(PromocodeSettlement)
    notification_readers = provide(NotificationReaders)
    usecases = provide_all(
        ResetDeviceLinkUseCase,
        ConfirmDeviceSignInUseCase,
        ConfirmTvPairingUseCase,
        CreateTvPairingUseCase,
        GetDeviceSignInUseCase,
        GetTvPairingUseCase,
        PruneDeviceSignInsUseCase,
        RequestDeviceSignInUseCase,
        AssignDeviceReferrerUseCase,
        BootstrapDeviceUseCase,
        CloseDeviceSessionUseCase,
        EnsureDeviceUserUseCase,
        HasDeviceReferrerUseCase,
        RefreshDeviceSessionUseCase,
        RegisterDeviceUseCase,
        SaveDeviceEmailUseCase,
        UnlinkDeviceUseCase,
        ActivateDevicePromocodeUseCase,
        AuthenticateDeviceUseCase,
        GetCurrentSubscriptionUseCase,
        GetDeviceAccountUseCase,
        GetDeviceAvatarUseCase,
        GetDeviceCatalogueUseCase,
        GetDeviceNotificationUseCase,
        GetDeviceTrialConfigUseCase,
        GetDeviceYearlyStatsUseCase,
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
        ResumePromocodeActivationsUseCase,
        SendDevicePushesUseCase,
    )

    @provide(scope=Scope.APP)
    async def fcm_client(self, config: AppConfig) -> AsyncIterator[FcmClient]:
        async with httpx.AsyncClient(timeout=FCM_TIMEOUT_S) as http:
            yield FcmClient(http, config)

    @provide(scope=Scope.APP)
    async def lifetime_traffic_ranking(
        self, remnawave_sdk: RemnawaveSDK
    ) -> AsyncIterator[LifetimeTrafficRanking]:
        ranking = LifetimeTrafficRanking(remnawave_sdk)
        yield ranking
        await ranking.aclose()


def get_tobevpn_providers() -> list[Provider]:
    return [ToBeVpnProvider()]
