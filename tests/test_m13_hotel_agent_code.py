"""Verify allowed LinkSoul agent codes include both lab and hotel competition agents."""

from __future__ import annotations

import os
from unittest.mock import patch

import pytest

from deploy.scripts import deploy_preflight as pf
from deploy.scripts.dialogue_rehearsal import SDK, _engine_module


def _base_env() -> dict[str, str]:
    data = pf.env(SDK / ".env.example")
    data.update({
        "AGIBOT_APP_ID": "offline-app",
        "AGIBOT_APP_KEY": "offline-key",
        "AGIBOT_APP_SECRET": "offline-secret",
        "VOLC_ASR_API_KEY": "offline-asr",
        "SCOPE_ROUTER_LLM_API_KEY": "offline-llm",
        "GENERAL_CHAT_LLM_API_KEY": "offline-llm",
        "BUSINESS_LLM_API_KEY": "offline-llm",
    })
    return data


def test_accepts_lab_and_hotel_agent_codes_and_rejects_others(monkeypatch) -> None:
    monkeypatch.chdir(SDK)
    with patch.dict(os.environ, _base_env(), clear=True), _engine_module() as entry:
        entry._validate_competition_config("AI_AGENT_4d183159")
        entry._validate_competition_config("AI_AGENT_7f9ffc45")
        with pytest.raises(ValueError, match="dedicated hotel agent"):
            entry._validate_competition_config("AI_AGENT_other")
