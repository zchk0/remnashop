import asyncio
from dataclasses import fields, is_dataclass
from datetime import datetime, timedelta
from hashlib import sha256
from typing import Any, Optional, Union, cast
from uuid import UUID

import httpx
from loguru import logger
from packaging.version import Version
from remnapy import RemnawaveSDK
from remnapy.exceptions import AuthenticationError, ConflictError, NotFoundError
from remnapy.exceptions.handler import handle_api_error
from remnapy.models import (
    CreateUserRequestDto,
    DropByUserUuids,
    DropConnectionsRequestDto,
    GetAllUsersResponseDto,
    GetMetadataResponseDto,
    TargetAllNodes,
    UpdateUserRequestDto,
)
from remnapy.models.hwid import HwidDeviceDto

from src.application.common import Remnawave
from src.application.common.remnawave import T
from src.application.dto import (
    PlanSnapshotDto,
    RemnaSubscriptionDto,
    SquadInfoDto,
    SubscriptionDto,
    UserDto,
)
from src.application.dto.settings import ExtraSettingsDto
from src.application.services.terms import term_end
from src.core.constants import REMNAWAVE_MIN_VERSION
from src.core.enums import SubscriptionStatus
from src.core.types import RemnaDeviceDto, RemnaUserDto
from src.core.utils.converters import gb_to_bytes
from src.core.utils.panel_identity import (
    PanelApiVersionMismatchError,
    PanelUserRef,
    subscription_ref,
)
from src.core.utils.time import datetime_now
from src.infrastructure.remnawave_client import TELEGRAM_LINKED_USERS_FILTER


class RemnawaveImpl(Remnawave):
    api_version = 2

    def __init__(self, sdk: RemnawaveSDK) -> None:
        self.sdk = sdk

    async def _legacy_uuid(self, reference: PanelUserRef) -> UUID:
        if isinstance(reference, UUID):
            return reference
        return (await self.sdk.users.get_user_by_id(reference)).uuid

    @staticmethod
    def _extract_response_data(payload: Any) -> dict[str, Any]:
        if isinstance(payload, dict) and isinstance(payload.get("response"), dict):
            return cast(dict[str, Any], payload["response"])
        if isinstance(payload, dict):
            return payload

        return {}

    @staticmethod
    def _normalize_hwid_devices_response(
        payload: Any,
        user_uuid: PanelUserRef,
    ) -> tuple[int, list[HwidDeviceDto]]:
        data = RemnawaveImpl._extract_response_data(payload)
        raw_devices = data.get("devices", [])
        if not isinstance(raw_devices, list):
            raw_devices = []

        total = int(data.get("total") or len(raw_devices))

        devices: list[HwidDeviceDto] = []
        for raw_device in raw_devices:
            if not isinstance(raw_device, dict):
                continue

            device_data = dict(raw_device)
            device_data.setdefault("userUuid", str(user_uuid))
            devices.append(HwidDeviceDto.model_validate(device_data))

        return total, devices

    @staticmethod
    def _raise_remnawave_error(response: httpx.Response) -> None:
        try:
            response.raise_for_status()
        except httpx.HTTPStatusError as e:
            handle_api_error(e.response)

    async def try_connection(self) -> Version:
        for attempt in range(1, 4):
            try:
                metadata = await self.sdk.system.get_metadata()
                break
            except AuthenticationError as e:
                logger.error(f"Authentication failed when connecting to Remnawave panel: '{e}'")
                raise
            except Exception as e:
                if attempt < 3:
                    logger.warning(
                        f"Failed to connect to Remnawave panel (attempt {attempt}/3): '{e}', "
                        f"retrying in 5s..."
                    )
                    await asyncio.sleep(5)
                else:
                    logger.error(f"Failed to connect to Remnawave panel after 3 attempts: '{e}'")
                    raise

        if not isinstance(metadata, GetMetadataResponseDto):
            logger.error(f"Invalid response from Remnawave panel: '{metadata}'")
            raise ValueError(f"Invalid response from Remnawave panel: {metadata}")

        panel_version = Version(metadata.version)
        if panel_version.major != 2:
            raise PanelApiVersionMismatchError(
                "REMNAWAVE_API_VERSION=2 requires a panel running 2.x"
            )
        if panel_version < REMNAWAVE_MIN_VERSION:
            logger.error(
                f"Remnawave panel version '{panel_version}' is not compatible. "
                f"Minimum required version: '{REMNAWAVE_MIN_VERSION}'"
            )
            raise ValueError(
                f"Remnawave panel version '{panel_version}' is not compatible. "
                f"Minimum required version: '{REMNAWAVE_MIN_VERSION}'"
            )

        logger.info(f"Successfully connected to Remnawave panel (version: {panel_version})")
        return panel_version

    async def create_user(
        self,
        user: UserDto,
        plan: Optional[PlanSnapshotDto] = None,
        subscription: Optional[SubscriptionDto] = None,
        *,
        short_uuid: Optional[str] = None,
    ) -> RemnaUserDto:
        request_dto = self._build_create_request(user, plan, subscription)
        if short_uuid is not None:
            request_dto.short_uuid = short_uuid

        try:
            remna_user = await self.sdk.users.create_user(request_dto)
            logger.info(
                f"RemnaUser '{remna_user.username}' created successfully. "
                f"UUID: '{remna_user.uuid}', telegram_id: '{remna_user.telegram_id}'"
            )
            return remna_user
        except ConflictError:
            existing = await self.get_user_by_short_uuid(short_uuid) if short_uuid else None
            if (
                short_uuid is not None
                and existing is not None
                and existing.short_uuid == short_uuid
                and existing.telegram_id == request_dto.telegram_id
                and existing.username == request_dto.username
            ):
                return existing
            if request_dto.uuid is not None:
                existing = await self.get_user_by_uuid(request_dto.uuid)
                if existing is not None:
                    logger.info(
                        f"RemnaUser with deterministic UUID '{request_dto.uuid}' "
                        f"already exists; treating create as idempotent success"
                    )
                    return existing
            logger.warning(
                f"RemnaUser '{request_dto.username}' with UUID '{request_dto.uuid}' "
                f"already exists in panel"
            )
            raise

    async def update_user_subscription(
        self,
        uuid: PanelUserRef,
        plan: Optional[PlanSnapshotDto] = None,
        subscription: Optional[SubscriptionDto] = None,
        reset_traffic: bool = False,
    ) -> RemnaUserDto:
        uuid = await self._legacy_uuid(uuid)
        request_dto = self._build_update_request(uuid, plan, subscription)
        remna_user = await self._patch_user(request_dto)
        logger.info(f"Subscription fields for RemnaUser '{uuid}' updated successfully")

        if reset_traffic:
            await self.reset_traffic(uuid)

        return remna_user

    async def update_user_description(self, uuid: PanelUserRef, description: str) -> RemnaUserDto:
        uuid = await self._legacy_uuid(uuid)
        remna_user = await self._patch_user(
            UpdateUserRequestDto(uuid=uuid, description=description)
        )
        logger.info(f"Description for RemnaUser '{uuid}' updated successfully")
        return remna_user

    async def update_user_email(self, uuid: PanelUserRef, email: str) -> RemnaUserDto:
        uuid = await self._legacy_uuid(uuid)
        return await self._patch_user(UpdateUserRequestDto(uuid=uuid, email=email))

    async def update_user_traffic_limit(
        self,
        uuid: PanelUserRef,
        traffic_limit_bytes: int,
    ) -> RemnaUserDto:
        uuid = await self._legacy_uuid(uuid)
        remna_user = await self._patch_user(
            UpdateUserRequestDto(uuid=uuid, traffic_limit_bytes=traffic_limit_bytes)
        )
        logger.info(
            f"Traffic limit for RemnaUser '{uuid}' updated to '{traffic_limit_bytes}' bytes"
        )
        return remna_user

    async def update_user_device_limit(
        self,
        uuid: PanelUserRef,
        device_limit: int,
    ) -> RemnaUserDto:
        uuid = await self._legacy_uuid(uuid)
        remna_user = await self._patch_user(
            UpdateUserRequestDto(uuid=uuid, hwid_device_limit=device_limit)
        )
        logger.info(f"Device limit for RemnaUser '{uuid}' updated to '{device_limit}'")
        return remna_user

    async def update_user_expire_at(
        self,
        uuid: PanelUserRef,
        expire_at: datetime,
    ) -> RemnaUserDto:
        uuid = await self._legacy_uuid(uuid)
        remna_user = await self._patch_user(UpdateUserRequestDto(uuid=uuid, expire_at=expire_at))
        logger.info(f"Expiration time for RemnaUser '{uuid}' updated to '{expire_at}'")
        return remna_user

    async def update_user_internal_squads(
        self,
        uuid: PanelUserRef,
        squad_ids: list[UUID],
    ) -> RemnaUserDto:
        uuid = await self._legacy_uuid(uuid)
        remna_user = await self._patch_user(
            UpdateUserRequestDto(uuid=uuid, active_internal_squads=squad_ids)
        )
        logger.info(f"Internal squads for RemnaUser '{uuid}' updated")
        return remna_user

    async def update_user_external_squad(
        self,
        uuid: PanelUserRef,
        squad_id: Optional[UUID],
    ) -> RemnaUserDto:
        uuid = await self._legacy_uuid(uuid)
        remna_user = await self._patch_user(
            UpdateUserRequestDto(uuid=uuid, external_squad_uuid=squad_id)
        )
        logger.info(f"External squad for RemnaUser '{uuid}' updated to '{squad_id}'")
        return remna_user

    async def _patch_user(self, request_dto: UpdateUserRequestDto) -> RemnaUserDto:
        try:
            return await self.sdk.users.update_user(request_dto)
        except NotFoundError:
            identifier = request_dto.uuid or request_dto.username
            logger.warning(f"RemnaUser '{identifier}' not found")
            raise

    async def set_grace_access(
        self, subscription: SubscriptionDto, settings: ExtraSettingsDto | None
    ) -> None:
        fields: dict[str, Any]
        if settings is not None:
            fields = {
                "expire_at": subscription.grace_until,
                "status": SubscriptionStatus.ACTIVE,
                "traffic_limit_bytes": settings.grace_traffic_mb * 1024**2,
                "traffic_limit_strategy": settings.grace_strategy,
                "hwid_device_limit": subscription.device_limit,
                "active_internal_squads": settings.grace_squads or subscription.internal_squads,
                "external_squad_uuid": settings.grace_external or subscription.external_squad,
                "tag": settings.grace_tag or subscription.tag,
            }
        else:
            # The panel rejects dates in the past. Restore limits only, leaving access expired.
            fields = {
                "traffic_limit_bytes": gb_to_bytes(subscription.traffic_limit),
                "traffic_limit_strategy": subscription.traffic_limit_strategy,
                "active_internal_squads": subscription.internal_squads,
                "external_squad_uuid": subscription.external_squad,
                "tag": subscription.tag,
            }
        await self._write_grace(subscription_ref(subscription), fields)

    async def _write_grace(self, ref: PanelUserRef, fields: dict[str, Any]) -> None:
        await self._patch_user(UpdateUserRequestDto(uuid=await self._legacy_uuid(ref), **fields))

    async def enable_user(self, uuid: PanelUserRef) -> None:
        try:
            uuid = await self._legacy_uuid(uuid)
            await self.sdk.users.enable_user(uuid)
            logger.info(f"RemnaUser '{uuid}' enabled successfully")
        except NotFoundError:
            logger.debug(f"RemnaUser '{uuid}' not found in panel")
            raise

    async def disable_user(self, uuid: PanelUserRef) -> None:
        try:
            uuid = await self._legacy_uuid(uuid)
            await self.sdk.users.disable_user(uuid)
            logger.info(f"RemnaUser '{uuid}' disabled successfully")
        except NotFoundError:
            logger.debug(f"RemnaUser '{uuid}' not found in panel")
            raise

    async def delete_user(self, uuid: PanelUserRef) -> bool:
        try:
            uuid = await self._legacy_uuid(uuid)
            response = await self.sdk.users.delete_user(uuid)
        except NotFoundError:
            logger.debug(f"RemnaUser '{uuid}' not found in panel")
            return False

        if response.is_deleted:
            logger.info(f"RemnaUser '{uuid}' deleted successfully")
        else:
            logger.warning(f"Failed to delete RemnaUser '{uuid}'")

        return response.is_deleted

    async def get_user_by_uuid(self, uuid: PanelUserRef) -> Optional[RemnaUserDto]:
        try:
            remna_user = (
                await self.sdk.users.get_user_by_id(uuid)
                if isinstance(uuid, int)
                else await self.sdk.users.get_user_by_uuid(uuid)
            )
            logger.info(f"Fetched RemnaUser '{uuid}' from panel")
            return remna_user
        except NotFoundError:
            logger.debug(f"RemnaUser '{uuid}' not found in panel")
            return None

    async def get_users_by_telegram_id(self, telegram_id: int) -> list[RemnaUserDto]:
        response = await self.sdk.users.get_users_by_telegram_id(telegram_id)
        logger.debug(f"Fetched {len(response.root)} RemnaUsers for telegram_id '{telegram_id}'")
        return list(response.root)

    async def get_all_users(
        self, limit: int, offset: int, *, telegram_linked_only: bool = False
    ) -> list[RemnaUserDto]:
        if telegram_linked_only:
            # The pinned SDK does not expose the filters query parameter.
            assert self.sdk._client is not None
            response = await self.sdk._client.get(
                "/users",
                params={"start": offset, "size": limit, "filters": TELEGRAM_LINKED_USERS_FILTER},
            )
            self._raise_remnawave_error(response)
            page = GetAllUsersResponseDto.model_validate(
                self._extract_response_data(response.json())
            )
        else:
            page = await self.sdk.users.get_all_users(start=offset, size=limit)
        logger.debug(f"Fetched {len(page.users)} RemnaUsers (limit={limit}, offset={offset})")
        return list(page.users)

    async def get_users_by_email(self, email: str) -> list[RemnaUserDto]:
        response = await self.sdk.users.get_users_by_email(email)
        logger.debug(f"Fetched {len(response.root)} RemnaUsers for email '{email}'")
        return list(response.root)

    async def get_user_by_username(self, username: str) -> Optional[RemnaUserDto]:
        try:
            return await self.sdk.users.get_user_by_username(username)
        except NotFoundError:
            return None

    async def get_user_by_short_uuid(self, short_uuid: str) -> Optional[RemnaUserDto]:
        try:
            return await self.sdk.users.get_user_by_short_uuid(short_uuid)
        except NotFoundError:
            return None

    async def get_devices(self, user_uuid: PanelUserRef) -> list[RemnaDeviceDto]:
        user_uuid = await self._legacy_uuid(user_uuid)
        assert self.sdk._client is not None
        response = await self.sdk._client.get(f"/hwid/devices/{user_uuid}")  # noqa: SLF001
        self._raise_remnawave_error(response)

        total, devices = self._normalize_hwid_devices_response(response.json(), user_uuid)
        logger.debug(f"Fetched {total} devices for RemnaUser '{user_uuid}'")
        return list(devices) if total else []

    async def delete_device(self, user_uuid: PanelUserRef, hwid_uuid: str) -> Optional[int]:
        try:
            user_uuid = await self._legacy_uuid(user_uuid)
            assert self.sdk._client is not None
            response = await self.sdk._client.post(  # noqa: SLF001
                "/hwid/devices/delete",
                json={"userUuid": str(user_uuid), "hwid": hwid_uuid},
            )
            self._raise_remnawave_error(response)
            total, _ = self._normalize_hwid_devices_response(response.json(), user_uuid)
            logger.info(
                f"Deleted HWID device '{hwid_uuid}' for RemnaUser '{user_uuid}'. "
                f"Total devices now: {total}"
            )
        except NotFoundError:
            logger.debug(f"RemnaUser '{user_uuid}' not found in panel")
            return None

        return total

    async def delete_all_devices(self, user_uuid: PanelUserRef) -> None:
        try:
            user_uuid = await self._legacy_uuid(user_uuid)
            assert self.sdk._client is not None
            response = await self.sdk._client.post(  # noqa: SLF001
                "/hwid/devices/delete-all",
                json={"userUuid": str(user_uuid)},
            )
            self._raise_remnawave_error(response)
            total, _ = self._normalize_hwid_devices_response(response.json(), user_uuid)
        except NotFoundError:
            logger.debug(f"RemnaUser '{user_uuid}' not found in panel")
            return
        logger.info(f"Deleted all HWID devices ({total}) for RemnaUser '{user_uuid}'")

    async def drop_connections(self, user_uuid: PanelUserRef) -> None:
        try:
            user_uuid = await self._legacy_uuid(user_uuid)
            await self.sdk.ip_control.drop_connections(
                body=DropConnectionsRequestDto(
                    drop_by=DropByUserUuids(user_uuids=[user_uuid]),
                    target_nodes=TargetAllNodes(),
                )
            )
            logger.info(f"Dropped connections for RemnaUser '{user_uuid}'")
        except Exception as e:
            logger.warning(f"Failed to drop connections for RemnaUser '{user_uuid}': {e}")

    async def reset_traffic(self, uuid: PanelUserRef) -> Optional[RemnaUserDto]:
        try:
            uuid = await self._legacy_uuid(uuid)
            remna_user = await self.sdk.users.reset_user_traffic(uuid)
            logger.info(f"Traffic for RemnaUser '{remna_user.uuid}' reset successfully")
            return remna_user
        except NotFoundError:
            logger.debug(f"RemnaUser '{uuid}' not found in panel")
            return None

    async def revoke_subscription(self, uuid: PanelUserRef) -> Optional[RemnaUserDto]:
        try:
            uuid = await self._legacy_uuid(uuid)
            remna_user = await self.sdk.users.revoke_user_subscription(uuid)
            logger.info(f"Subscription for RemnaUser '{uuid}' revoked successfully")
            return remna_user
        except NotFoundError:
            logger.debug(f"RemnaUser '{uuid}' not found in panel")
            return None

    async def get_squads_available(self) -> bool:
        result = await self.sdk.internal_squads.get_internal_squads()
        return bool(result.internal_squads)

    async def get_internal_squads(self) -> list[SquadInfoDto]:
        result = await self.sdk.internal_squads.get_internal_squads()
        return [SquadInfoDto(uuid=s.uuid, name=s.name) for s in result.internal_squads]

    async def get_external_squads(self) -> list[SquadInfoDto]:
        result = await self.sdk.external_squads.get_external_squads()
        return [SquadInfoDto(uuid=s.uuid, name=s.name) for s in result.external_squads]

    def apply_sync(self, target: T, source: Union[SubscriptionDto, RemnaSubscriptionDto]) -> T:
        if not is_dataclass(target) or not is_dataclass(source):
            raise TypeError("Both target and source must be dataclasses")

        target_fields = {f.name for f in fields(target)}
        source_fields = {f.name for f in fields(source)}

        field_map = {"user_remna_id": "uuid"}

        for target_field, source_field in field_map.items():
            if target_field in target_fields and source_field in source_fields:
                old_value = getattr(target, target_field)
                new_value = getattr(source, source_field)

                if new_value is None and getattr(target, "panel_user_id", None) == getattr(
                    source, "panel_user_id", None
                ):
                    continue
                if old_value != new_value:
                    logger.debug(
                        f"Field '{target_field}' changed from '{old_value}' to '{new_value}'"
                    )
                    setattr(target, target_field, new_value)

        common_fields = target_fields & source_fields

        for field_name in common_fields:
            old_value = getattr(target, field_name)
            new_value = getattr(source, field_name)

            # Old cached DTOs may not have a numeric ID yet.
            if field_name == "panel_user_id" and new_value is None:
                continue

            if old_value != new_value:
                logger.debug(f"Field '{field_name}' changed from '{old_value}' to '{new_value}'")
                setattr(target, field_name, new_value)

        return target

    def _build_create_request(
        self,
        user: UserDto,
        plan: Optional[PlanSnapshotDto],
        subscription: Optional[SubscriptionDto],
    ) -> CreateUserRequestDto:
        if subscription:
            return CreateUserRequestDto(
                uuid=subscription.user_remna_id,
                username=user.remna_name,
                telegram_id=user.telegram_id,
                expire_at=subscription.expire_at,
                traffic_limit_strategy=subscription.traffic_limit_strategy,
                traffic_limit_bytes=gb_to_bytes(subscription.traffic_limit),
                hwid_device_limit=subscription.device_limit,
                description=user.remna_description,
                email=user.email,
                tag=subscription.tag,
                active_internal_squads=subscription.internal_squads,
                external_squad_uuid=subscription.external_squad,
            )

        if plan:
            return CreateUserRequestDto(
                username=f"rs_{sha256(plan.panel_key.encode()).hexdigest()[:16]}"
                if plan.additional and plan.panel_key
                else user.remna_name,
                telegram_id=user.telegram_id,
                expire_at=term_end(datetime_now(), plan.duration)[0],
                traffic_limit_strategy=plan.traffic_limit_strategy,
                traffic_limit_bytes=gb_to_bytes(plan.traffic_limit),
                hwid_device_limit=plan.device_limit,
                description=user.remna_description,
                email=user.email,
                tag=plan.tag,
                active_internal_squads=plan.internal_squads,
                external_squad_uuid=plan.external_squad,
            )

        return CreateUserRequestDto(
            username=user.remna_name,
            telegram_id=user.telegram_id,
            expire_at=datetime_now() + timedelta(days=3650),
            description=user.remna_description,
            email=user.email,
        )

    def _build_update_request(
        self,
        uuid: Optional[UUID],
        plan: Optional[PlanSnapshotDto],
        subscription: Optional[SubscriptionDto],
    ) -> UpdateUserRequestDto:
        if subscription:
            return UpdateUserRequestDto(
                uuid=uuid,
                expire_at=subscription.expire_at,
                status=(
                    SubscriptionStatus.DISABLED
                    if subscription.status == SubscriptionStatus.DISABLED
                    else SubscriptionStatus.ACTIVE
                ),
                traffic_limit_strategy=subscription.traffic_limit_strategy,
                traffic_limit_bytes=gb_to_bytes(subscription.traffic_limit),
                hwid_device_limit=subscription.device_limit,
                tag=subscription.tag,
                active_internal_squads=subscription.internal_squads,
                external_squad_uuid=subscription.external_squad,
            )

        if plan:
            return UpdateUserRequestDto(
                uuid=uuid,
                expire_at=term_end(datetime_now(), plan.duration)[0],
                status=SubscriptionStatus.ACTIVE,
                traffic_limit_strategy=plan.traffic_limit_strategy,
                traffic_limit_bytes=gb_to_bytes(plan.traffic_limit),
                hwid_device_limit=plan.device_limit,
                tag=plan.tag,
                active_internal_squads=plan.internal_squads,
                external_squad_uuid=plan.external_squad,
            )

        raise ValueError("Either 'plan' or 'subscription' must be provided")
