from dishka import Provider, Scope, provide, provide_all

from app.modules.tobevpn.repository import DevicePromocodeRepository, DeviceSessionRepository
from app.modules.tobevpn.usecases import AuthenticateDeviceUseCase, ListAppliedPromocodesUseCase


class ToBeVpnProvider(Provider):
    scope = Scope.REQUEST

    repositories = provide_all(DeviceSessionRepository, DevicePromocodeRepository)
    authenticate_device_use_case = provide(AuthenticateDeviceUseCase)
    list_applied_promocodes_use_case = provide(ListAppliedPromocodesUseCase)


def get_tobevpn_providers() -> list[Provider]:
    return [ToBeVpnProvider()]
