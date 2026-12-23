from typing import Any, Final, Optional

from loguru import logger
from remnapy import RemnawaveSDK
from remnapy.exceptions import ConflictError
from remnapy.models import CreateUserRequestDto, UpdateUserRequestDto, UserResponseDto

from app.core.config import AppConfig
from app.core.db.uow import UnitOfWork
from app.core.enums import AdLinkChannel
from app.core.utils.time import datetime_now
from app.modules.access import (
    AccessDenial,
    CheckRegistrationAccessDto,
    CheckRegistrationAccessUseCase,
)
from app.modules.plans import PlanDto, PlanRepository
from app.modules.subscriptions import expiry_after
from app.modules.tobevpn.dto import DevicePanelUserDto, DeviceSessionDto, DeviceTrialRefusal
from app.modules.tobevpn.exceptions import DevicePanelError, DeviceTrialRefusedError
from app.modules.tobevpn.panel import find_by_username, find_panel_user, find_profile, panel_call
from app.modules.tobevpn.trial_plan import anonymous_traffic_bytes, anonymous_trial_plan
from app.modules.tobevpn.trial_user import trial_username, with_device_notes

_REFUSALS: Final[dict[AccessDenial, DeviceTrialRefusal]] = {
    AccessDenial.RESTRICTED: DeviceTrialRefusal.REGISTRATION_CLOSED,
    AccessDenial.REGISTRATION_DISABLED: DeviceTrialRefusal.REGISTRATION_CLOSED,
    AccessDenial.INVITE_ONLY: DeviceTrialRefusal.REGISTRATION_INVITE_ONLY,
}


class EnsureDeviceUserUseCase:
    """The panel user a device connects with; a device without an account gets a trial one."""

    def __init__(
        self,
        remnawave_sdk: RemnawaveSDK,
        check_registration_access_use_case: CheckRegistrationAccessUseCase,
        plans: PlanRepository,
        uow: UnitOfWork,
        config: AppConfig,
    ) -> None:
        self._remnawave_sdk = remnawave_sdk
        self._check_registration_access_use_case = check_registration_access_use_case
        self._plans = plans
        self._uow = uow
        self._config = config

    async def execute(self, session: DeviceSessionDto) -> DevicePanelUserDto:
        saved_traffic = session.anon_traffic_bytes or 0
        if session.is_bound:
            return self._linked(await self._find_linked(session), saved_traffic)
        try:
            async with panel_call("the trial user", share=0.4):
                user = await find_by_username(
                    self._remnawave_sdk, trial_username(session.device_id)
                )
        except DevicePanelError as error:
            raise DeviceTrialRefusedError(DeviceTrialRefusal.NOT_CREATED) from error
        if user is not None:
            return await self._existing(user, session.device_id, saved_traffic)

        denial = await self._check_registration_access_use_case.system(
            CheckRegistrationAccessDto(channel=AdLinkChannel.BOT)
        )
        if denial is not None:
            raise DeviceTrialRefusedError(_REFUSALS[denial])
        async with self._uow:
            plan = anonymous_trial_plan(await self._plans.list_active())
        if plan is None:
            raise DeviceTrialRefusedError(DeviceTrialRefusal.TRIAL_NOT_CONFIGURED)
        return await self._create(plan, session.device_id, saved_traffic)

    async def _find_linked(self, session: DeviceSessionDto) -> UserResponseDto:
        user = None
        async with panel_call("the linked user"):
            if session.panel_user_id is not None:
                user = await find_panel_user(self._remnawave_sdk, session.panel_user_id)
            if user is None and session.telegram_id is not None:
                user = await find_profile(self._remnawave_sdk, session.telegram_id)
        if user is None:
            raise DeviceTrialRefusedError(DeviceTrialRefusal.PANEL_USER_NOT_FOUND)
        return user

    async def _existing(
        self, user: UserResponseDto, device_id: str, saved_traffic: int
    ) -> DevicePanelUserDto:
        description = with_device_notes(user.description, device_id, saved_traffic)
        if description != (user.description or "").strip():
            try:
                async with panel_call("the trial user's notes", share=0.3):
                    await self._remnawave_sdk.users.update_user(
                        UpdateUserRequestDto(id=user.id, description=description)
                    )
            except DevicePanelError:
                # already logged; the next start of the app writes them again
                pass
        return self._anonymous(user, saved_traffic)

    async def _create(
        self, plan: PlanDto, device_id: str, saved_traffic: int
    ) -> DevicePanelUserDto:
        limit = anonymous_traffic_bytes(plan, self._config)
        fields: dict[str, Any] = {
            "username": trial_username(device_id),
            # what the device used up before counts; 0 would lift the limit
            "traffic_limit_bytes": max(limit - saved_traffic, 1) if limit else 0,
            "traffic_limit_strategy": plan.traffic_limit_strategy,
            "expire_at": expiry_after(datetime_now(), plan.durations[0].days, exact_days=True),
            "hwid_device_limit": plan.device_limit,
            "active_internal_squads": plan.internal_squads or None,
            "external_squad_uuid": plan.external_squad,
            "tag": plan.tag,
            "description": with_device_notes(
                plan.description or f"ToBeVPN trial: {plan.name}", device_id, saved_traffic
            ),
        }
        # the SDK sends every field it was given, and the panel refuses null in some
        body = CreateUserRequestDto(**{k: v for k, v in fields.items() if v is not None})
        created: Optional[UserResponseDto] = None
        try:
            async with panel_call("a new trial user", share=0.6):
                try:
                    created = await self._remnawave_sdk.users.create_user(body)
                except ConflictError:
                    # a parallel request of the same device has just created it
                    user = await find_by_username(self._remnawave_sdk, body.username)
        except DevicePanelError as error:
            raise DeviceTrialRefusedError(DeviceTrialRefusal.NOT_CREATED) from error
        if created is not None:
            logger.info(f"Trial panel user '{created.id}' created for a device")
            return self._anonymous(created, saved_traffic, limit=limit, trial_plan_id=plan.id)
        if user is None:
            raise DeviceTrialRefusedError(DeviceTrialRefusal.NOT_CREATED)
        return await self._existing(user, device_id, saved_traffic)

    def _linked(self, user: UserResponseDto, saved_traffic: int) -> DevicePanelUserDto:
        return DevicePanelUserDto(
            panel_user_id=user.id,
            panel_user_uuid=None,
            short_uuid=user.short_uuid,
            telegram_id=user.telegram_id,
            traffic_limit_bytes=int(user.traffic_limit_bytes or 0),
            traffic_used_bytes=int(user.user_traffic.used_traffic_bytes),
            anon_traffic_bytes=saved_traffic,
            max_devices=user.hwid_device_limit or 0,
            is_anonymous=False,
        )

    def _anonymous(
        self,
        user: UserResponseDto,
        saved_traffic: int,
        *,
        limit: Optional[int] = None,
        trial_plan_id: Optional[int] = None,
    ) -> DevicePanelUserDto:
        return DevicePanelUserDto(
            panel_user_id=user.id,
            panel_user_uuid=None,
            short_uuid=user.short_uuid,
            telegram_id=user.telegram_id,
            traffic_limit_bytes=int(user.traffic_limit_bytes or 0) if limit is None else limit,
            traffic_used_bytes=int(user.user_traffic.used_traffic_bytes) + saved_traffic,
            anon_traffic_bytes=saved_traffic,
            max_devices=user.hwid_device_limit or 0,
            is_anonymous=True,
            trial_plan_id=trial_plan_id,
        )
