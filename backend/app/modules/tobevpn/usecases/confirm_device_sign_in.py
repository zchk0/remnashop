from typing import Optional
from uuid import UUID

from loguru import logger
from remnapy import RemnawaveSDK
from remnapy.models import UserResponseDto

from app.core.db.uow import UnitOfWork
from app.core.error_codes import ErrorCode
from app.core.exceptions import ValidationError
from app.core.security.permissions import Permission
from app.core.usecase import UseCase
from app.core.utils.time import datetime_now
from app.modules.subscriptions import (
    ActivateTrialDto,
    ActivateTrialSubscriptionUseCase,
    GetAvailableTrialUseCase,
)
from app.modules.tobevpn.device_binder import DeviceBinder
from app.modules.tobevpn.dto import (
    ConfirmDeviceSignInDto,
    DeviceSignInDto,
    DeviceSignInOutcome,
)
from app.modules.tobevpn.exceptions import (
    DeviceLimitReachedError,
    DevicePanelError,
    DeviceSessionChangedError,
    DeviceTrialUnavailableError,
    SignInUsedError,
)
from app.modules.tobevpn.guest_transfer import GuestTransfer
from app.modules.tobevpn.linked_device_repository import LinkedDeviceRepository
from app.modules.tobevpn.panel import find_panel_user, find_profile, panel_call
from app.modules.tobevpn.repository import DeviceSessionRepository
from app.modules.tobevpn.sign_in_codes import SIGN_IN_LIFETIME
from app.modules.tobevpn.sign_in_repository import DeviceSignInRepository
from app.modules.users import UserDto


class ConfirmDeviceSignInUseCase(UseCase[ConfirmDeviceSignInDto, DeviceSignInDto, UserDto]):
    """The customer opened the app's link in the bot; a newcomer gets the trial on the way."""

    required_permission = Permission.PUBLIC

    def __init__(
        self,
        remnawave_sdk: RemnawaveSDK,
        sign_ins: DeviceSignInRepository,
        sessions: DeviceSessionRepository,
        linked_devices: LinkedDeviceRepository,
        device_binder: DeviceBinder,
        guest_transfer: GuestTransfer,
        get_available_trial_use_case: GetAvailableTrialUseCase,
        activate_trial_subscription_use_case: ActivateTrialSubscriptionUseCase,
        uow: UnitOfWork,
    ) -> None:
        self._remnawave_sdk = remnawave_sdk
        self._sign_ins = sign_ins
        self._sessions = sessions
        self._linked_devices = linked_devices
        self._device_binder = device_binder
        self._guest_transfer = guest_transfer
        self._get_available_trial_use_case = get_available_trial_use_case
        self._activate_trial_subscription_use_case = activate_trial_subscription_use_case
        self._uow = uow

    async def _execute(self, actor: UserDto, data: ConfirmDeviceSignInDto) -> DeviceSignInDto:
        now = datetime_now()
        async with self._uow:
            request = await self._sign_ins.find_confirmable(
                data.token, now=now, created_after=now - SIGN_IN_LIFETIME
            )
        if request is None or request.device_session_id is None or actor.telegram_id is None:
            return DeviceSignInDto(outcome=DeviceSignInOutcome.UNKNOWN_TOKEN)
        try:
            async with panel_call("the customer's profile"):
                profile = await find_profile(self._remnawave_sdk, actor.telegram_id)
            is_new_trial = profile is None
            if profile is None:
                profile = await self._start_trial(actor)
            if profile is None:
                return DeviceSignInDto(outcome=DeviceSignInOutcome.FAILED)
            await self._link(
                data.token,
                profile,
                device_id=request.device_id,
                session_id=request.device_session_id,
                telegram_id=actor.telegram_id,
            )
        except DeviceTrialUnavailableError as error:
            logger.info(f"{actor.log} App sign-in without a trial: '{error.outcome}'")
            return DeviceSignInDto(outcome=error.outcome)
        except (DevicePanelError, DeviceSessionChangedError):
            return DeviceSignInDto(outcome=DeviceSignInOutcome.FAILED)
        except SignInUsedError:
            return DeviceSignInDto(outcome=DeviceSignInOutcome.ALREADY_USED)
        except DeviceLimitReachedError as error:
            return DeviceSignInDto(
                outcome=DeviceSignInOutcome.DEVICE_LIMIT, device_limit=error.limit
            )
        logger.info(f"{actor.log} Signed in to the app")
        await self._guest_transfer.run(request.device_id, profile, is_new_trial=is_new_trial)
        return DeviceSignInDto(outcome=DeviceSignInOutcome.DONE)

    async def _start_trial(self, actor: UserDto) -> Optional[UserResponseDto]:
        trial = await self._get_available_trial_use_case(actor)
        if not trial.is_trial_available:
            raise DeviceTrialUnavailableError(DeviceSignInOutcome.TRIAL_USED)
        if trial.plan is None or not trial.is_free:
            raise DeviceTrialUnavailableError(DeviceSignInOutcome.NO_TRIAL_PLAN)
        try:
            subscription = await self._activate_trial_subscription_use_case(
                actor, ActivateTrialDto()
            )
        except Exception as error:
            if isinstance(error, ValidationError) and error.code == ErrorCode.CAPTCHA_FAILED:
                raise DeviceTrialUnavailableError(DeviceSignInOutcome.CAPTCHA_REQUIRED) from error
            logger.exception(f"{actor.log} Trial activation for the app failed")
            raise DeviceTrialUnavailableError(DeviceSignInOutcome.TRIAL_FAILED) from error
        async with panel_call("the new trial's user"):
            return await find_panel_user(self._remnawave_sdk, subscription.remnawave_user_id)

    async def _link(
        self,
        token: str,
        profile: UserResponseDto,
        *,
        device_id: str,
        session_id: UUID,
        telegram_id: int,
    ) -> None:
        others = await self._device_binder.count_others(profile, device_id)
        async with self._uow:
            # the row before the account, as the old device service locks them
            if not await self._sign_ins.complete(
                token, telegram_id=telegram_id, short_uuid=profile.short_uuid
            ):
                raise SignInUsedError
            await self._linked_devices.lock_account(telegram_id)
            await self._device_binder.bind(device_id, telegram_id, profile, others)
            # signed out or in again while the panel was answering
            if not await self._sessions.verify_telegram(device_id, session_id, telegram_id):
                raise DeviceSessionChangedError
