from typing import Final

from src.application.common import Interactor

from .commands.lifecycle import (
    CancelBroadcast,
    DeleteBroadcast,
    DuplicateBroadcast,
    FinishBroadcast,
    SaveBroadcastDraft,
    StartBroadcast,
)
from .commands.messages import (
    BulkUpdateBroadcastMessages,
    InitializeBroadcastMessages,
    UpdateBroadcastMessageStatus,
)
from .queries.audience import (
    GetBroadcastAudienceCount,
    GetBroadcastAudienceUsers,
    HasAvailableBroadcastPlans,
)

BROADCAST_USE_CASES: Final[tuple[type[Interactor], ...]] = (
    GetBroadcastAudienceCount,
    GetBroadcastAudienceUsers,
    HasAvailableBroadcastPlans,
    StartBroadcast,
    SaveBroadcastDraft,
    DuplicateBroadcast,
    DeleteBroadcast,
    CancelBroadcast,
    InitializeBroadcastMessages,
    UpdateBroadcastMessageStatus,
    FinishBroadcast,
    BulkUpdateBroadcastMessages,
)
