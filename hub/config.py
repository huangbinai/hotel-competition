"""Unified configuration loader for Hub and Module C."""

from __future__ import annotations

import json
import math
import os
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any

from dotenv import dotenv_values

REPO_ROOT = Path(__file__).resolve().parent.parent
CONTRACTS_DIR = REPO_ROOT / "contracts"
SHANGHAI_TZ = timezone(timedelta(hours=8))


def now_shanghai() -> datetime:
    """Return current timezone-aware datetime in UTC+08:00 (Asia/Shanghai)."""
    return datetime.now(SHANGHAI_TZ)


def now_iso() -> str:
    """Return current ISO-8601 timestamp with +08:00 offset."""
    return now_shanghai().isoformat(timespec="seconds")


def now_iso_ms() -> str:
    """Return current ISO-8601 timestamp with millisecond precision and +08:00 offset."""
    return now_shanghai().isoformat(timespec="milliseconds")


@lru_cache(maxsize=1)
def load_poi_catalog() -> list[dict[str, Any]]:
    """Load the 11 standard POI definitions from contracts/poi_catalog.json."""
    catalog_path = CONTRACTS_DIR / "poi_catalog.json"
    data = json.loads(catalog_path.read_text(encoding="utf-8"))
    pois = data.get("pois")
    if not isinstance(pois, list):
        raise ValueError("Invalid contracts/poi_catalog.json: missing 'pois' list")
    return pois


def get_poi_map() -> dict[str, dict[str, Any]]:
    """Return a mapping of poi_id -> POI metadata dict."""
    return {poi["poi_id"]: poi for poi in load_poi_catalog()}


def _parse_bool(value: Any, default: bool) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    raw = str(value).strip().lower()
    if raw in {"1", "true", "yes", "on"}:
        return True
    if raw in {"0", "false", "no", "off"}:
        return False
    return default


def _parse_int(value: Any, default: int) -> int:
    if value is None or str(value).strip() == "":
        return default
    return int(value)


def _parse_float(value: Any, default: float) -> float:
    if value is None or str(value).strip() == "":
        return default
    return float(value)


def _parse_str_list(value: Any, default: list[str]) -> list[str]:
    if value is None:
        return list(default)
    if isinstance(value, (list, tuple)):
        return [str(item).strip() for item in value if str(item).strip()]
    items = [part.strip() for part in str(value).split(",") if part.strip()]
    return items or list(default)


def _parse_int_list(value: Any, default: list[int]) -> list[int]:
    if value is None:
        return list(default)
    if isinstance(value, (list, tuple)):
        return [int(item) for item in value]
    items = [int(part.strip()) for part in str(value).split(",") if part.strip()]
    return items or list(default)


def _resolve_db_path(raw_path: Any) -> Path:
    text = str(raw_path or "./runtime/hub_c.sqlite3").strip()
    if text == ":memory:":
        return Path(":memory:")
    candidate = Path(text)
    if not candidate.is_absolute():
        candidate = (REPO_ROOT / candidate).resolve()
    return candidate


@dataclass(slots=True)
class HubConfig:
    """Central configuration dataclass aligned with .env.example."""

    deploy_mode: str = "cloud_nginx"
    app_env: str = "production"
    log_level: str = "INFO"
    tz: str = "Asia/Shanghai"

    public_base_url: str = "https://hotel.example.com"
    public_ws_url: str = "wss://hotel.example.com"

    hub_host: str = "127.0.0.1"
    hub_port: int = 8080
    hub_db_path: Path = field(default_factory=lambda: (REPO_ROOT / "runtime" / "hub_c.sqlite3").resolve())
    hotel_content_db_path: Path = field(default_factory=lambda: REPO_ROOT / "runtime/hotel_content.sqlite3")
    pms_inventory_source: str = "unknown"
    hub_cors_origins: list[str] = field(default_factory=lambda: ["https://hotel.example.com"])

    admin_username: str = "manager"
    admin_password: str = "CHANGE_ME_STRONG_PASSWORD"
    jwt_secret: str = "CHANGE_ME_64HEX_RANDOM_SECRET"
    jwt_expire_minutes: int = 720

    robot_device_id: str = "a3u-nanhu-01"
    robot_device_token: str = "CHANGE_ME_ROBOT_BEARER_TOKEN"
    robot_heartbeat_interval_sec: float = 1.0
    robot_heartbeat_timeout_sec: float = 5.0
    mock_robot_enabled: bool = False

    pms_base_url: str = "http://127.0.0.1:8082"
    pms_poll_interval_sec: float = 2.0
    pms_summary_sync_sec: float = 10.0
    pms_public_view_url: str = "https://hotel.example.com/pms/"

    dialogue_base_url: str = "http://127.0.0.1:8765"
    dialogue_metrics_push_url: str = "http://127.0.0.1:8080/api/hub/events/dialogue"
    ota_screen_webhook_url: str = "http://127.0.0.1:8080/api/hub/events/ota-screen"
    ota_display_duration_sec: int = 30
    head_screen_enabled: bool = True
    hub_ingest_token: str = ""

    checkin_max_retry: int = 2
    checkin_session_idle_timeout_sec: float = 120.0
    checkin_session_max_duration_sec: float = 600.0
    pms_reconcile_interval_sec: float = 2.0
    pms_task_max_age_sec: float = 900.0
    reception_cancel_wait_timeout_sec: float = 8.0
    dance_require_clearance_2m: bool = True
    default_floor_whitelist: list[int] = field(default_factory=lambda: [1, 2, 12, 13])

    def __post_init__(self) -> None:
        for name in ("checkin_session_idle_timeout_sec", "checkin_session_max_duration_sec",
                     "pms_reconcile_interval_sec", "pms_task_max_age_sec", "reception_cancel_wait_timeout_sec"):
            value = getattr(self, name)
            if not math.isfinite(value) or value <= 0:
                raise ValueError(f"{name} must be finite and positive")

    @classmethod
    def from_env(
        cls,
        env_file: Path | str | None = None,
        overrides: dict[str, Any] | None = None,
    ) -> HubConfig:
        """Load config from .env file, os.environ, and explicit overrides."""
        target_env = Path(env_file) if env_file is not None else (REPO_ROOT / ".env")
        file_values: dict[str, Any] = {}
        if target_env.exists():
            file_values = {
                k: v for k, v in dotenv_values(target_env).items() if v is not None
            }

        merged: dict[str, Any] = dict(file_values)
        for key, value in os.environ.items():
            merged[key] = value
        if overrides:
            for key, value in overrides.items():
                merged[key.upper()] = value
                merged[key] = value

        def get_val(env_key: str, attr_key: str, default: Any = None) -> Any:
            if attr_key in merged:
                return merged[attr_key]
            if env_key in merged:
                return merged[env_key]
            return default

        deploy_mode = str(get_val("DEPLOY_MODE", "deploy_mode", "cloud_nginx")).strip() or "cloud_nginx"
        if deploy_mode not in {"cloud_nginx", "lan_fallback"}:
            raise ValueError(f"Unsupported DEPLOY_MODE: {deploy_mode!r}")

        return cls(
            deploy_mode=deploy_mode,
            app_env=str(get_val("APP_ENV", "app_env", "production")).strip(),
            log_level=str(get_val("LOG_LEVEL", "log_level", "INFO")).strip().upper(),
            tz=str(get_val("TZ", "tz", "Asia/Shanghai")).strip(),
            public_base_url=str(get_val("PUBLIC_BASE_URL", "public_base_url", "https://hotel.example.com")).strip(),
            public_ws_url=str(get_val("PUBLIC_WS_URL", "public_ws_url", "wss://hotel.example.com")).strip(),
            hub_host=str(get_val("HUB_HOST", "hub_host", "127.0.0.1")).strip(),
            hub_port=_parse_int(get_val("HUB_PORT", "hub_port"), 8080),
            hub_db_path=_resolve_db_path(get_val("HUB_DB_PATH", "hub_db_path", "./runtime/hub_c.sqlite3")),
            hub_cors_origins=_parse_str_list(
                get_val("HUB_CORS_ORIGINS", "hub_cors_origins"),
                ["https://hotel.example.com"],
            ),
            admin_username=str(get_val("ADMIN_USERNAME", "admin_username", "manager")).strip(),
            admin_password=str(get_val("ADMIN_PASSWORD", "admin_password", "CHANGE_ME_STRONG_PASSWORD")),
            jwt_secret=str(get_val("JWT_SECRET", "jwt_secret", "CHANGE_ME_64HEX_RANDOM_SECRET")),
            jwt_expire_minutes=_parse_int(get_val("JWT_EXPIRE_MINUTES", "jwt_expire_minutes"), 720),
            robot_device_id=str(get_val("ROBOT_DEVICE_ID", "robot_device_id", "a3u-nanhu-01")).strip(),
            robot_device_token=str(get_val("ROBOT_DEVICE_TOKEN", "robot_device_token", "CHANGE_ME_ROBOT_BEARER_TOKEN")),
            robot_heartbeat_interval_sec=_parse_float(
                get_val("ROBOT_HEARTBEAT_INTERVAL_SEC", "robot_heartbeat_interval_sec"),
                1.0,
            ),
            robot_heartbeat_timeout_sec=_parse_float(
                get_val("ROBOT_HEARTBEAT_TIMEOUT_SEC", "robot_heartbeat_timeout_sec"),
                5.0,
            ),
            mock_robot_enabled=_parse_bool(get_val("MOCK_ROBOT_ENABLED", "mock_robot_enabled"), False),
            hotel_content_db_path=_resolve_db_path(get_val(
                "HOTEL_CONTENT_DB_PATH", "hotel_content_db_path") or "./runtime/hotel_content.sqlite3"),
            pms_inventory_source=str(get_val("PMS_INVENTORY_SOURCE", "pms_inventory_source", "unknown")).strip(),
            pms_base_url=str(get_val("PMS_BASE_URL", "pms_base_url", "http://127.0.0.1:8082")).strip().rstrip("/"),
            pms_poll_interval_sec=_parse_float(get_val("PMS_POLL_INTERVAL_SEC", "pms_poll_interval_sec"), 2.0),
            pms_summary_sync_sec=_parse_float(get_val("PMS_SUMMARY_SYNC_SEC", "pms_summary_sync_sec"), 10.0),
            pms_public_view_url=str(
                get_val("PMS_PUBLIC_VIEW_URL", "pms_public_view_url", "https://hotel.example.com/pms/")
            ).strip(),
            dialogue_base_url=str(
                get_val("DIALOGUE_BASE_URL", "dialogue_base_url", "http://127.0.0.1:8765")
            ).strip().rstrip("/"),
            dialogue_metrics_push_url=str(
                get_val(
                    "DIALOGUE_METRICS_PUSH_URL",
                    "dialogue_metrics_push_url",
                    "http://127.0.0.1:8080/api/hub/events/dialogue",
                )
            ).strip(),
            ota_screen_webhook_url=str(
                get_val(
                    "OTA_SCREEN_WEBHOOK_URL",
                    "ota_screen_webhook_url",
                    "http://127.0.0.1:8080/api/hub/events/ota-screen",
                )
            ).strip(),
            ota_display_duration_sec=_parse_int(
                get_val("OTA_DISPLAY_DURATION_SEC", "ota_display_duration_sec"),
                30,
            ),
            head_screen_enabled=_parse_bool(
                get_val("HEAD_SCREEN_ENABLED", "head_screen_enabled"),
                True,
            ),
            hub_ingest_token=str(get_val("HUB_INGEST_TOKEN", "hub_ingest_token", "")).strip(),
            checkin_max_retry=_parse_int(get_val("CHECKIN_MAX_RETRY", "checkin_max_retry"), 2),
            checkin_session_idle_timeout_sec=_parse_float(
                get_val("CHECKIN_SESSION_IDLE_TIMEOUT_SEC", "checkin_session_idle_timeout_sec"), 120.0),
            checkin_session_max_duration_sec=_parse_float(
                get_val("CHECKIN_SESSION_MAX_DURATION_SEC", "checkin_session_max_duration_sec"), 600.0),
            pms_reconcile_interval_sec=_parse_float(
                get_val("PMS_RECONCILE_INTERVAL_SEC", "pms_reconcile_interval_sec"), 2.0),
            pms_task_max_age_sec=_parse_float(
                get_val("PMS_TASK_MAX_AGE_SEC", "pms_task_max_age_sec"), 900.0),
            reception_cancel_wait_timeout_sec=_parse_float(
                get_val("RECEPTION_CANCEL_WAIT_TIMEOUT_SEC", "reception_cancel_wait_timeout_sec"), 8.0),
            dance_require_clearance_2m=_parse_bool(
                get_val("DANCE_REQUIRE_CLEARANCE_2M", "dance_require_clearance_2m"),
                True,
            ),
            default_floor_whitelist=_parse_int_list(
                get_val("DEFAULT_FLOOR_WHITELIST", "default_floor_whitelist"),
                [1, 2, 12, 13],
            ),
        )


@lru_cache(maxsize=1)
def checkin_contract() -> dict[str, Any]:
    return json.loads((CONTRACTS_DIR / "checkin_fsm.schema.json").read_text(encoding="utf-8"))
