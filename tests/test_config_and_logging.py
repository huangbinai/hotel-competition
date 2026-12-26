"""Tests for unified V2 config loading, secret redaction, and ring-buffer logging."""

from __future__ import annotations

import logging
from pathlib import Path

from hotel_bot.config import Settings, redact_obj, redact_text
from hotel_bot.logging_setup import setup_logging


def test_settings_load_single_env(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(
        "\n".join(
            [
                "HOTEL_PORT=9090",
                "HOTEL_MOCK=true",
                "HOTEL_LLM_API_KEY=sk-test-secret-123456",
                "ROBOT_BRIDGE_TOKEN=bridge-tok-9999",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    settings = Settings.load(root=tmp_path, env_file=env_file, environ={})
    assert settings.port == 9090
    assert settings.mock is True
    assert settings.llm_api_key == "sk-test-secret-123456"
    assert settings.bridge_token == "bridge-tok-9999"
    assert "sk-test-secret-123456" in settings.secret_values()
    assert "bridge-tok-9999" in settings.secret_values()


def test_redact_preserves_traceback_while_masking_secrets() -> None:
    sample = (
        "Traceback (most recent call last):\n"
        "  File 'app.py', line 42, in call\n"
        "RuntimeError: upstream 401 token=super-secret-xyz key=sk-secret-9999\n"
    )
    masked = redact_text(sample, ["sk-secret-9999", "super-secret-xyz"])
    assert "Traceback (most recent call last):" in masked
    assert "File 'app.py', line 42" in masked
    assert "RuntimeError: upstream 401" in masked
    assert "super-secret-xyz" not in masked
    assert "sk-secret-9999" not in masked

    obj = redact_obj(
        {"api_key": "abc1234", "msg": "err sk-secret-9999"},
        ["sk-secret-9999"],
    )
    assert obj["api_key"] == "***"
    assert obj["msg"] == "err ***"


def test_ring_buffer_captures_masked_logs_and_traceback(tmp_path: Path) -> None:
    settings = Settings(root=tmp_path, llm_api_key="sk-ring-secret-8888", log_level="INFO")
    ring = setup_logging(settings)
    logger = logging.getLogger("hotel_bot.test_logging")
    try:
        raise RuntimeError("boom with sk-ring-secret-8888")
    except RuntimeError:
        logger.exception("caught error sk-ring-secret-8888")

    items = ring.tail(10)
    assert items
    last = items[-1]
    assert last["level"] == "ERROR"
    assert "sk-ring-secret-8888" not in last["message"]
    assert "***" in last["message"]
    assert last["traceback"] is not None
    assert "RuntimeError: boom" in last["traceback"]
    assert "sk-ring-secret-8888" not in last["traceback"]
