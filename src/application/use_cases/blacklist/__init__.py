from typing import Final

from src.application.common import Interactor

from .commands.sources import (
    AddBlacklistSource,
    RemoveBlacklistSource,
    SetBlacklistAction,
    SyncBlacklistSources,
)
from .queries.fetch import FetchBlacklistIds, ParseBlacklistIds
from .queries.sources import GetBlacklistSources

BLACKLIST_USE_CASES: Final[tuple[type[Interactor], ...]] = (
    AddBlacklistSource,
    RemoveBlacklistSource,
    SetBlacklistAction,
    SyncBlacklistSources,
    GetBlacklistSources,
    FetchBlacklistIds,
    ParseBlacklistIds,
)

__all__ = [
    "AddBlacklistSource",
    "FetchBlacklistIds",
    "ParseBlacklistIds",
    "RemoveBlacklistSource",
    "SetBlacklistAction",
    "SyncBlacklistSources",
    "GetBlacklistSources",
    "BLACKLIST_USE_CASES",
]
