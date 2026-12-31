"""Unified V2 configuration loading and secret-only redaction."""

from __future__ import annotations

from dataclasses import dataclass, field
import json
import math
import os
from pathlib import Path
import re
from typing import Any

import yaml


ROOT = Path(__file__).resolve().parents[2]
SECRET_KEY_TAGS = ("token", "secret", "password", "api_key", "app_key")
_NON_SECRET_TOKEN_KEYS = frozenset(
    {"max_tokens", "cached_tokens", "prompt_tokens", "completion_tokens", "total_tokens"}
)


def is_secret_key(key: str) -> bool:
    lower = str(key).lower()
    if lower in _NON_SECRET_TOKEN_KEYS or lower.endswith("_tokens"):
        return False
    return any(tag in lower for tag in SECRET_KEY_TAGS)
_TOKEN_PARAM_RE = re.compile(
    r"(?i)(token|secret|api[_-]?key|app[_-]?key|password|authorization)=([^\s&;\"']+)"
)


def parse_env_file(path: Path) -> dict[str, str]:
    """Parse a simple KEY=VALUE .env file without mutating os.environ."""
    if not path.is_file():
        return {}
    values: dict[str, str] = {}
    for raw_line in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
            val = val[1:-1]
        if key:
            values[key] = val
    return values


def _as_bool(raw: str | None, default: bool = False) -> bool:
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def _as_int(raw: str | None, default: int) -> int:
    if raw is None or raw.strip() == "":
        return default
    return int(raw.strip())


def _as_float(raw: str | None, default: float) -> float:
    if raw is None or raw.strip() == "":
        return default
    return float(raw.strip())


@dataclass
class Settings:
    """Single source of truth for V2 runtime configuration."""

    root: Path = ROOT
    host: str = "0.0.0.0"
    port: int = 8080
    log_level: str = "INFO"

    mock: bool = False
    # Standalone adapter integrations only. The dashboard does not load connection settings.
    pms_snapshot_url: str = ""
    pms_token: str = ""
    pms_checkout_cutoff_hour: int = 14
    pms_forecast_horizon_days: int = 3
    bridge_url: str = "http://127.0.0.1:18739"
    bridge_token: str = ""
    ssh_host: str = ""
    bindings_path: str = ""
    nav_stop_timeout_sec: float = 3.0
    nav_stop_poll_sec: float = 0.2
    voice_resume_ttl_sec: float = 180.0

    llm_base_url: str = "https://ark.cn-beijing.volces.com/api/v3"
    llm_model: str = "deepseek-v4-1-flash-261214"
    llm_api_key: str = ""
    llm_timeout_sec: float = 8.0
    llm_max_tokens: int = 450
    llm_temperature: float = 0.15
    llm_stream: bool = True
    llm_warmup: bool = True

    voice_enabled: bool = True
    input_mode: str = "audio2llm"
    ignore_while_speaking: bool = True
    tts_playing_max_sec: float = 8.0
    volc_asr_api_key: str = ""
    volc_asr_url: str = "wss://openspeech.bytedance.com/api/v3/sauc/bigmodel_nostream"
    agibot_app_id: str = ""
    agibot_app_key: str = ""
    agibot_app_secret: str = ""
    agibot_agent_code: str = "AI_AGENT_7f9ffc45"

    extra_secrets: tuple[str, ...] = field(default_factory=tuple)

    def __post_init__(self) -> None:
        for name in ("nav_stop_timeout_sec", "nav_stop_poll_sec", "voice_resume_ttl_sec"):
            value = getattr(self, name)
            if type(value) not in (float, int) or not math.isfinite(value) or value <= 0:
                raise ValueError(f"{name} 必须是有限正数")
        if (
            type(self.pms_checkout_cutoff_hour) is not int
            or not (0 <= self.pms_checkout_cutoff_hour <= 23)
        ):
            raise ValueError("pms_checkout_cutoff_hour 必须是 0..23 的整数")
        if (
            type(self.pms_forecast_horizon_days) is not int
            or not (1 <= self.pms_forecast_horizon_days <= 14)
        ):
            raise ValueError("pms_forecast_horizon_days 必须是 1..14 的整数")

    @property
    def config_dir(self) -> Path:
        return self.root / "config"

    @property
    def runtime_dir(self) -> Path:
        return self.root / "runtime"

    @property
    def pois_path(self) -> Path:
        return self.config_dir / "pois.json"

    @property
    def fast_intents_path(self) -> Path:
        return self.config_dir / "fast_intents.yaml"

    @property
    def prompts_path(self) -> Path:
        return self.config_dir / "prompts.yaml"

    @property
    def knowledge_path(self) -> Path:
        return self.config_dir / "hotel_knowledge.md"

    @property
    def asr_corrections_path(self) -> Path:
        return self.config_dir / "asr_corrections.json"

    @property
    def db_path(self) -> Path:
        return self.runtime_dir / "hotel_bot.sqlite3"

    @property
    def log_path(self) -> Path:
        return self.runtime_dir / "hotel_bot.log"

    @property
    def frontend_dist_dir(self) -> Path:
        return self.root / "frontend" / "dist"

    @classmethod
    def load(
        cls,
        *,
        root: Path | None = None,
        env_file: Path | None = None,
        environ: dict[str, str] | None = None,
        legacy_env: bool = False,
    ) -> "Settings":
        base = (root or ROOT).resolve()
        file_values: dict[str, str] = {}
        if legacy_env:
            d_env = base / "modules" / "module_d_dialogue" / "03_hotel_agent_sdk" / ".env"
            a_env = base / "runtime" / "hotelctl" / "live-a.env"
            file_values.update(parse_env_file(d_env))
            file_values.update(parse_env_file(a_env))
        primary_env = env_file if env_file is not None else (base / ".env")
        file_values.update(parse_env_file(primary_env))

        os_env = dict(os.environ if environ is None else environ)

        def get(key: str, fallback: str = "") -> str:
            if key in os_env and os_env[key] != "":
                return os_env[key]
            return file_values.get(key, fallback)

        llm_key = (
            get("HOTEL_LLM_API_KEY")
            or get("BUSINESS_LLM_API_KEY")
            or get("GENERAL_CHAT_LLM_API_KEY")
            or get("SCOPE_ROUTER_LLM_API_KEY")
        )
        bridge_url = get("ROBOT_BRIDGE_URL", "http://127.0.0.1:18739")
        bridge_token = get("ROBOT_BRIDGE_TOKEN") or get("HOTEL_HDU_BRIDGE_TOKEN")
        ssh_host = get("ROBOT_SSH_HOST") or get("HOTEL_HDU_SSH_HOST")
        bindings_path = get("ROBOT_BINDINGS_PATH") or get("HOTEL_A_BINDINGS_PATH")

        input_mode_raw = (get("HOTEL_INPUT_MODE", "audio2llm") or "audio2llm").strip().lower()
        input_mode = input_mode_raw if input_mode_raw in ("audio2llm", "asr2llm") else "audio2llm"

        collected_extra = tuple(
            v.strip()
            for k, v in {**file_values, **os_env}.items()
            if is_secret_key(k) and isinstance(v, str) and v.strip()
        )
        return cls(
            root=base,
            host=get("HOTEL_HOST", "0.0.0.0"),
            port=_as_int(get("HOTEL_PORT"), 8080),
            log_level=get("HOTEL_LOG_LEVEL", "INFO").upper(),
            mock=_as_bool(get("HOTEL_MOCK"), False),
            pms_checkout_cutoff_hour=_as_int(get("HOTEL_PMS_CHECKOUT_CUTOFF_HOUR"), 14),
            pms_forecast_horizon_days=_as_int(get("HOTEL_PMS_FORECAST_HORIZON_DAYS"), 3),
            bridge_url=bridge_url,
            bridge_token=bridge_token,
            ssh_host=ssh_host,
            bindings_path=bindings_path,
            nav_stop_timeout_sec=_as_float(get("HOTEL_NAV_STOP_TIMEOUT_SEC"), 3.0),
            nav_stop_poll_sec=_as_float(get("HOTEL_NAV_STOP_POLL_SEC"), 0.2),
            voice_resume_ttl_sec=_as_float(get("HOTEL_VOICE_RESUME_TTL_SEC"), 180.0),
            llm_base_url=get("HOTEL_LLM_BASE_URL", "https://ark.cn-beijing.volces.com/api/v3"),
            llm_model=get("HOTEL_LLM_MODEL", "deepseek-v4-1-flash-261214"),
            llm_api_key=llm_key,
            llm_timeout_sec=_as_float(get("HOTEL_LLM_TIMEOUT_SEC"), 8.0),
            llm_max_tokens=_as_int(get("HOTEL_LLM_MAX_TOKENS"), 450),
            llm_temperature=_as_float(get("HOTEL_LLM_TEMPERATURE"), 0.15),
            llm_stream=_as_bool(get("HOTEL_LLM_STREAM"), True),
            llm_warmup=_as_bool(get("HOTEL_LLM_WARMUP"), True),
            voice_enabled=_as_bool(get("HOTEL_VOICE_ENABLED"), True),
            input_mode=input_mode,
            ignore_while_speaking=_as_bool(get("HOTEL_IGNORE_WHILE_SPEAKING"), True),
            tts_playing_max_sec=max(1.0, _as_float(get("HOTEL_TTS_PLAYING_MAX_SEC"), 8.0)),
            volc_asr_api_key=get("VOLC_ASR_API_KEY"),
            volc_asr_url=get(
                "VOLC_ASR_URL",
                "wss://openspeech.bytedance.com/api/v3/sauc/bigmodel_nostream",
            ),
            agibot_app_id=get("AGIBOT_APP_ID"),
            agibot_app_key=get("AGIBOT_APP_KEY"),
            agibot_app_secret=get("AGIBOT_APP_SECRET"),
            agibot_agent_code=get("AGIBOT_AGENT_CODE", "AI_AGENT_7f9ffc45"),
            extra_secrets=collected_extra,
        )

    def secret_values(self) -> list[str]:
        raw = [
            self.pms_token,
            self.bridge_token,
            self.llm_api_key,
            self.volc_asr_api_key,
            self.agibot_app_key,
            self.agibot_app_secret,
            *self.extra_secrets,
        ]
        cleaned = {item.strip() for item in raw if item and item.strip() and len(item.strip()) >= 4}
        return sorted(cleaned, key=len, reverse=True)

    def load_pois(self) -> dict[str, Any]:
        return json.loads(self.pois_path.read_text(encoding="utf-8"))

    def load_prompts(self) -> dict[str, Any]:
        return yaml.safe_load(self.prompts_path.read_text(encoding="utf-8")) or {}

    def load_fast_intents(self) -> dict[str, Any]:
        return yaml.safe_load(self.fast_intents_path.read_text(encoding="utf-8")) or {}

    def load_knowledge_text(self) -> str:
        return self.knowledge_path.read_text(encoding="utf-8").strip()


def redact_text(text: str, secrets: list[str] | tuple[str, ...] = ()) -> str:
    """Mask secret values with *** while keeping full error messages and tracebacks."""
    out = text
    for secret in sorted({s for s in secrets if s}, key=len, reverse=True):
        out = out.replace(secret, "***")
    out = _TOKEN_PARAM_RE.sub(r"\1=***", out)
    return out


def redact_obj(value: Any, secrets: list[str] | tuple[str, ...] = ()) -> Any:
    """Recursively mask secret values inside dict/list/str structures."""
    if isinstance(value, dict):
        return {
            k: "***"
            if is_secret_key(str(k)) and v
            else redact_obj(v, secrets)
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [redact_obj(item, secrets) for item in value]
    if isinstance(value, tuple):
        return [redact_obj(item, secrets) for item in value]
    if isinstance(value, str):
        return redact_text(value, secrets)
    return value
