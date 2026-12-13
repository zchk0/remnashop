from dataclasses import dataclass
from typing import Optional

from fastapi import HTTPException
from loguru import logger

from src.application.common import Cryptographer, EventPublisher, Interactor
from src.application.common.dao import AdLinkDao, SettingsDao, UserDao
from src.application.common.uow import UnitOfWork
from src.application.dto import UserDto
from src.application.events import BlacklistRegistrationAttemptEvent, UserRegisteredEvent
from src.application.use_cases.referral.commands.attachment import AttachReferral, AttachReferralDto


@dataclass
class RegisterWebUserDto:
    user: UserDto
    referral_code: Optional[str] = None
    ad_code: str | None = None


class RegisterWebUser(Interactor[RegisterWebUserDto, UserDto]):
    required_permission = None

    def __init__(
        self,
        uow: UnitOfWork,
        user_dao: UserDao,
        cryptographer: Cryptographer,
        event_publisher: EventPublisher,
        attach_referral: AttachReferral,
        settings_dao: SettingsDao,
        links: AdLinkDao,
    ) -> None:
        self.uow = uow
        self.user_dao = user_dao
        self.cryptographer = cryptographer
        self.event_publisher = event_publisher
        self.attach_referral = attach_referral
        self.settings_dao = settings_dao
        self.links = links

    async def _execute(self, actor: UserDto, data: RegisterWebUserDto) -> UserDto:
        new_user = data.user

        settings = await self.settings_dao.get_fresh()
        if not settings.access.can_register(invited=True):
            raise HTTPException(403, detail="Registration is closed")
        link = await self.links.get_by_code(data.ad_code) if data.ad_code else None
        if link and (not link.is_active or not link.allow_webcabinet):
            link = None
        new_user.ad_link_id = link.id if link else None
        new_user.ad_link_channel = "WEBCABINET" if link else None
        inviter = (
            await self.user_dao.get_by_referral_code(data.referral_code)
            if data.referral_code
            else None
        )
        valid_referral = inviter is not None and not inviter.is_blocked
        if not settings.access.can_register(invited=valid_referral or link is not None):
            raise HTTPException(403, detail="Registration requires an invitation")
        if new_user.telegram_id in settings.blacklist.blocked_ids:
            new_user.is_blocked = True

        async def persist(referral_code: str) -> UserDto:
            new_user.referral_code = referral_code
            return await self.user_dao.create(new_user)

        async with self.uow:
            created = await self.uow.persist_with_unique_code(
                generate=lambda: self.cryptographer.generate_unique_code(
                    self.user_dao.get_by_referral_code
                ),
                persist=persist,
                column="referral_code",
            )
            await self.uow.commit()

        if created.is_blocked:
            logger.warning(
                f"New web user '{created.remna_name}' created as blocked (found in blacklist)"
            )
            await self.event_publisher.publish(
                BlacklistRegistrationAttemptEvent(
                    user_id=created.id,
                    telegram_id=created.telegram_id,
                    username=created.username,
                    name=created.name,
                    email=created.email,
                )
            )
            raise HTTPException(403, detail="User is blocked")

        referrer = None
        if data.referral_code and valid_referral:
            referrer = await self.attach_referral.system(
                AttachReferralDto(user_id=created.id, referral_code=data.referral_code)
            )

        await self.event_publisher.publish(
            UserRegisteredEvent(
                user_id=created.id,
                telegram_id=created.telegram_id,
                username=created.username,
                name=created.name,
                email=created.email,
                ad_link_id=created.ad_link_id,
                ad_link_code=link.code if link else None,
                ad_link_name=link.name if link else None,
                referrer_user_id=referrer.id if referrer else None,
                referrer_telegram_id=referrer.telegram_id if referrer else None,
                referrer_email=referrer.email if referrer else None,
                referrer_username=referrer.username if referrer else None,
                referrer_name=referrer.name if referrer else None,
            )
        )

        return created
