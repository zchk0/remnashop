from collections.abc import AsyncIterable

from aiohttp import ClientSession, ClientTimeout
from dishka import AnyOf, Provider, Scope, alias, provide
from remnapy import RemnawaveSDK

from src.application.common import (
    BotService,
    BroadcastDispatcher,
    Cryptographer,
    EmailSender,
    EventPublisher,
    EventSubscriber,
    FileDownloader,
    HttpClient,
    Notifier,
    PasswordHasher,
    PaymentNotificationDispatcher,
    Redirect,
    Remnawave,
    XuiDbReader,
)
from src.application.common.backup import BackupStorage
from src.application.common.delivery import Outbox
from src.application.services import (
    PricingService,
    RemnaWebhookService,
)
from src.application.services.blacklist import BlacklistSubscriptions
from src.application.services.broadcast import BroadcastSender
from src.application.services.expiry import ExpiryService
from src.application.services.traffic_ranking import LifetimeTrafficRanking
from src.application.services.trial_captcha import TrialCaptcha
from src.application.services.yearly_rewards import YearlyRewardService
from src.application.use_cases.access.queries.requirements import ChannelRefusals
from src.application.use_cases.backup.commands.files import BackupFiles
from src.core.config import AppConfig
from src.core.config.tobevpn import FcmServiceAccount
from src.infrastructure.backup_s3 import S3BackupStorage
from src.infrastructure.database.dao.outbox import PostgresOutbox
from src.infrastructure.database.dao.pricing import ShopPricing
from src.infrastructure.remnawave_v3.compat import PanelClient
from src.infrastructure.services import (
    AiogramFileDownloader,
    AiohttpClient,
    BotServiceImpl,
    BroadcastDispatcherImpl,
    CommandService,
    CryptographerImpl,
    EventBusImpl,
    HealthService,
    NotificationQueue,
    NotificationService,
    NotificationWorker,
    PasswordHasherImpl,
    PaymentNotificationDispatcherImpl,
    RedirectImpl,
    RemnawaveImpl,
    SmtpEmailSender,
    WebhookService,
    XuiDbReaderImpl,
)
from src.infrastructure.services.delivery import DeliveryWorker
from src.infrastructure.services.fcm import FcmClient
from src.infrastructure.services.platega_autopay import PlategaAutopayService
from src.infrastructure.services.referral_days import ReferralDays
from src.infrastructure.services.referral_links import ReferralLinks
from src.infrastructure.services.remnawave_v3 import RemnawaveV3Impl
from src.infrastructure.services.yookassa_autopay import YooKassaAutopayService


class ServicesProvider(Provider):
    scope = Scope.APP

    backup_files = provide(BackupFiles, scope=Scope.REQUEST)
    backup_storage = provide(S3BackupStorage, provides=BackupStorage)
    bot = provide(source=BotServiceImpl, provides=BotService)
    channel_refusals = provide(ChannelRefusals)
    health = provide(source=HealthService)
    cryptographer = provide(source=CryptographerImpl, provides=Cryptographer)
    password_hasher = provide(source=PasswordHasherImpl, provides=PasswordHasher)
    email_sender = provide(source=SmtpEmailSender, provides=EmailSender)
    broadcast_sender = provide(BroadcastSender, scope=Scope.REQUEST)
    http_client = provide(source=AiohttpClient, provides=HttpClient)
    redirect = provide(source=RedirectImpl, provides=Redirect)
    outbox = provide(
        PostgresOutbox, provides=AnyOf[PostgresOutbox, Outbox, Outbox | None], scope=Scope.REQUEST
    )
    blacklist_subscriptions = provide(BlacklistSubscriptions, scope=Scope.REQUEST)
    delivery_worker = provide(DeliveryWorker, scope=Scope.REQUEST)
    referral_days = provide(ReferralDays, scope=Scope.REQUEST)
    referral_links = provide(ReferralLinks, scope=Scope.REQUEST)
    shop_pricing = provide(ShopPricing, scope=Scope.REQUEST)

    @provide(scope=Scope.REQUEST)
    def pricing(self, source: ShopPricing) -> PricingService:
        return PricingService(source)

    lifetime_traffic_ranking = provide(source=LifetimeTrafficRanking)
    yearly_rewards = provide(source=YearlyRewardService, scope=Scope.REQUEST)
    event_bus = provide(EventBusImpl)
    publisher = alias(source=EventBusImpl, provides=EventPublisher)
    subscriber = alias(source=EventBusImpl, provides=EventSubscriber)
    file_downloader = provide(source=AiogramFileDownloader, provides=FileDownloader)

    command = provide(source=CommandService)
    webhook = provide(source=WebhookService)

    @provide
    async def fcm(self, config: AppConfig) -> AsyncIterable[FcmClient]:
        secret = config.tobevpn.fcm_service_account_json
        account = (
            FcmServiceAccount.model_validate_json(secret.get_secret_value()) if secret else None
        )
        async with ClientSession(timeout=ClientTimeout(total=8)) as http:
            yield FcmClient(http, account)

    @provide
    def remnawave(self, sdk: RemnawaveSDK, panel: PanelClient, config: AppConfig) -> Remnawave:
        if config.remnawave.api_version == 3:
            return RemnawaveV3Impl(sdk, panel.v3)
        return RemnawaveImpl(sdk)

    remna_webhook = provide(source=RemnaWebhookService, scope=Scope.REQUEST)
    platega_autopay = provide(source=PlategaAutopayService, scope=Scope.REQUEST)
    yookassa_autopay = provide(source=YooKassaAutopayService, scope=Scope.REQUEST)

    expiry = provide(ExpiryService, scope=Scope.REQUEST)
    trial_captcha = provide(TrialCaptcha)
    notification_queue = provide(source=NotificationQueue)
    notification_worker = provide(source=NotificationWorker)
    notification = provide(
        NotificationService,
        scope=Scope.REQUEST,
        provides=AnyOf[Notifier, NotificationService],
    )

    payment_dispatcher = provide(
        source=PaymentNotificationDispatcherImpl,
        provides=PaymentNotificationDispatcher,
        scope=Scope.APP,
    )
    broadcast_dispatcher = provide(
        source=BroadcastDispatcherImpl,
        provides=BroadcastDispatcher,
        scope=Scope.APP,
    )
    xui_reader = provide(source=XuiDbReaderImpl, provides=XuiDbReader, scope=Scope.APP)
