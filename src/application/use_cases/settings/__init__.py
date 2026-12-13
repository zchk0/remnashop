from typing import Final

from src.application.common import Interactor

from .commands.access import ChangeAccessMode, TogglePayments, ToggleRegistration
from .commands.backup import (
    ToggleBackupEnabled,
    ToggleBackupSendToChat,
    UpdateBackupInterval,
    UpdateBackupMaxFiles,
)
from .commands.currency import UpdateDefaultCurrency
from .commands.defaults import CreateDefaultSettings
from .commands.extra import (
    CycleSubscriptionSetting,
    ToggleMiniAppReserve,
    ToggleResetFeature,
    ToggleTrialChannelGuard,
    UpdateResetCooldown,
)
from .commands.notifications import (
    ToggleNotification,
    UpdateDefaultNotificationRoute,
    UpdateReportSchedule,
    UpdateSystemNotificationRoute,
)
from .commands.pricing import ConfigurePricing
from .commands.referral import (
    ToggleReferralSystem,
    UpdateReferralAccrualStrategy,
    UpdateReferralInvitationReward,
    UpdateReferralLevel,
    UpdateReferralRewardConfig,
    UpdateReferralRewardStrategy,
    UpdateReferralRewardType,
)
from .commands.requirements import (
    ToggleConditionRequirement,
    UpdateChannelRequirement,
    UpdateRulesRequirement,
)

SETTINGS_USE_CASES: Final[tuple[type[Interactor], ...]] = (
    CreateDefaultSettings,
    ConfigurePricing,
    ChangeAccessMode,
    ToggleConditionRequirement,
    ToggleNotification,
    UpdateReportSchedule,
    TogglePayments,
    ToggleReferralSystem,
    ToggleRegistration,
    UpdateChannelRequirement,
    UpdateReferralAccrualStrategy,
    UpdateReferralInvitationReward,
    UpdateReferralLevel,
    UpdateReferralRewardConfig,
    UpdateReferralRewardStrategy,
    UpdateReferralRewardType,
    UpdateRulesRequirement,
    UpdateDefaultCurrency,
    UpdateSystemNotificationRoute,
    UpdateDefaultNotificationRoute,
    ToggleBackupEnabled,
    ToggleBackupSendToChat,
    UpdateBackupInterval,
    UpdateBackupMaxFiles,
    ToggleResetFeature,
    ToggleTrialChannelGuard,
    CycleSubscriptionSetting,
    ToggleMiniAppReserve,
    UpdateResetCooldown,
)
