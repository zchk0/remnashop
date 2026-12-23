from dishka import Provider, Scope, provide, provide_all

from app.modules.tobevpn.avatar_cache import DeviceAvatarCache
from app.modules.tobevpn.catalogue import DeviceCatalogue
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
    GetDeviceTrialConfigUseCase,
    GetPanelSubscriptionInfoUseCase,
    ListAppliedPromocodesUseCase,
    ListDeviceReferralsUseCase,
    ListPanelDevicesUseCase,
    ListPanelNodesUseCase,
    ListPanelUsersUseCase,
)


class ToBeVpnProvider(Provider):
    scope = Scope.REQUEST

    repositories = provide_all(
        DeviceSessionRepository,
        DevicePromocodeRepository,
        DeviceReferralRepository,
        DeviceSubscriptionRepository,
        DevicePlanRepository,
    )
    device_avatar_cache = provide(DeviceAvatarCache)
    device_catalogue = provide(DeviceCatalogue)
    device_traffic_reset = provide(DeviceTrafficReset)
    usecases = provide_all(
        AuthenticateDeviceUseCase,
        GetCurrentSubscriptionUseCase,
        GetDeviceAccountUseCase,
        GetDeviceAvatarUseCase,
        GetDeviceCatalogueUseCase,
        GetDeviceTrialConfigUseCase,
        GetPanelSubscriptionInfoUseCase,
        ListAppliedPromocodesUseCase,
        ListDeviceReferralsUseCase,
        ListPanelDevicesUseCase,
        ListPanelNodesUseCase,
        ListPanelUsersUseCase,
    )


def get_tobevpn_providers() -> list[Provider]:
    return [ToBeVpnProvider()]
