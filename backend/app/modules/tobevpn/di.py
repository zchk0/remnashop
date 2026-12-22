from dishka import Provider, Scope, provide, provide_all

from app.modules.tobevpn.avatar_cache import DeviceAvatarCache
from app.modules.tobevpn.repository import (
    DevicePromocodeRepository,
    DeviceReferralRepository,
    DeviceSessionRepository,
)
from app.modules.tobevpn.usecases import (
    AuthenticateDeviceUseCase,
    GetDeviceAvatarUseCase,
    GetDeviceTrialConfigUseCase,
    ListAppliedPromocodesUseCase,
    ListDeviceReferralsUseCase,
)


class ToBeVpnProvider(Provider):
    scope = Scope.REQUEST

    repositories = provide_all(
        DeviceSessionRepository,
        DevicePromocodeRepository,
        DeviceReferralRepository,
    )
    device_avatar_cache = provide(DeviceAvatarCache)
    usecases = provide_all(
        AuthenticateDeviceUseCase,
        GetDeviceAvatarUseCase,
        GetDeviceTrialConfigUseCase,
        ListAppliedPromocodesUseCase,
        ListDeviceReferralsUseCase,
    )


def get_tobevpn_providers() -> list[Provider]:
    return [ToBeVpnProvider()]
