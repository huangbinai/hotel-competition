"""Hub package exports for cross-module orchestration."""

from .a_ws_gateway import RobotOfflineError, RobotRuntimeState, RobotWSGateway
from .b_pms_bridge import BPmsBridge, sanitize_guest_salutation
from .checkin_fsm import CheckinConflictError, CheckinFsmError, CheckinFsmManager
from .config import HubConfig, get_poi_map, load_poi_catalog, now_iso, now_shanghai
from .d_dialogue_client import DDialogueClient
from .db import HubDatabase
from .event_bus import EventBus, VALID_EVENT_TYPES, VALID_SOURCE_MODULES, make_event
from .mutex_lock import AcquireResult, LockLease, RobotMutexLock, TaskPriority
from .program_runner import ProgramBusyError, ProgramRunner, cron_matches
from .whitelist_sync import WhitelistSyncManager

__all__ = [
    "AcquireResult",
    "BPmsBridge",
    "CheckinConflictError",
    "CheckinFsmError",
    "CheckinFsmManager",
    "DDialogueClient",
    "EventBus",
    "HubConfig",
    "HubDatabase",
    "LockLease",
    "ProgramBusyError",
    "ProgramRunner",
    "RobotMutexLock",
    "RobotOfflineError",
    "RobotRuntimeState",
    "RobotWSGateway",
    "TaskPriority",
    "VALID_EVENT_TYPES",
    "VALID_SOURCE_MODULES",
    "WhitelistSyncManager",
    "cron_matches",
    "get_poi_map",
    "load_poi_catalog",
    "make_event",
    "now_iso",
    "now_shanghai",
    "sanitize_guest_salutation",
]
