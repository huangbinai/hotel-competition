"""Offline unit tests for local Windows Module D management and readiness."""

from __future__ import annotations

import argparse
import os
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from deploy.scripts import dialogue_readiness as readiness
from deploy.scripts import hotelctl
from deploy.scripts import local_dialogue as ld
from pathlib import Path


SDK_DIR = Path(__file__).resolve().parents[1] / "modules/module_d_dialogue/03_hotel_agent_sdk"


def test_init_env_and_merge_preserve_existing_secrets(tmp_path, monkeypatch):
    env_file = tmp_path / ".env"
    monkeypatch.setattr(ld, "lock_private_file", lambda _p: True)

    changed, locked = ld.init_env_file(env_file, cloud_ssh="ops@example.invalid")
    assert changed and locked
    created = ld.read_env_file(env_file)
    assert created["HOTEL_INPUT_MODE"] == "audio2llm"
    assert created["VOLC_ASR_URL"] == "wss://openspeech.bytedance.com/api/v3/sauc/bigmodel_async"
    assert created["HOTEL_KB_PROVIDER"] == "inline_context"
    assert created["HOTEL_KB_INLINE_PATH"] == "config/hotel_knowledge_full.md"
    assert created["HOTEL_IGNORE_WHILE_SPEAKING"] == "false"
    assert created["HOTEL_FAST_ROUTE"] == "true"
    assert created["HOTEL_SKILL_ISOLATION"] == "true"
    assert created["HOTEL_CLOUD_SSH_HOST"] == "ops@example.invalid"
    assert created["HOTEL_CLOUD_FORWARD_PORT"] == "18080"
    assert created["HOTEL_CLOUD_REVERSE_PORT"] == "18765"
    assert created["DIALOGUE_METRICS_PUSH_URL"] == "http://127.0.0.1:18080/api/hub/events/dialogue"

    # Existing file is untouched unless merge_defaults=True.
    env_file.write_text("AGIBOT_APP_ID=secret-id-fixture\nCUSTOM_KEY=keep\n", encoding="utf-8")
    changed_no_merge, _ = ld.init_env_file(env_file, merge_defaults=False)
    assert not changed_no_merge
    assert ld.read_env_file(env_file) == {"AGIBOT_APP_ID": "secret-id-fixture", "CUSTOM_KEY": "keep"}

    changed_merge, _ = ld.init_env_file(env_file, merge_defaults=True)
    assert changed_merge
    merged = ld.read_env_file(env_file)
    assert merged["AGIBOT_APP_ID"] == "secret-id-fixture"
    assert merged["CUSTOM_KEY"] == "keep"
    assert merged["HOTEL_KB_PROVIDER"] == "inline_context"


def test_print_env_status_never_echoes_secret_values(capsys):
    secret = "VERY_SENSITIVE_TOKEN_123456"
    ld.print_env_status({"AGIBOT_APP_SECRET": secret, "VOLC_ASR_API_KEY": ""})
    out = capsys.readouterr().out
    assert secret not in out
    assert "AGIBOT_APP_SECRET=SET" in out
    assert "VOLC_ASR_API_KEY=EMPTY" in out


def test_tunnel_command_and_standalone_env():
    cmd = ld.build_tunnel_command(
        "user@cloud.invalid",
        forward_port=18080,
        reverse_port=18765,
        local_d_port=8765,
        cloud_hub_port=8080,
        ssh_bin="ssh",
    )
    assert "127.0.0.1:18080:127.0.0.1:8080" in cmd
    assert "127.0.0.1:18765:127.0.0.1:8765" in cmd
    assert "ExitOnForwardFailure=yes" in cmd
    assert "user@cloud.invalid" == cmd[-1]

    base = {
        "DIALOGUE_METRICS_PUSH_URL": "http://127.0.0.1:18080/api/hub/events/dialogue",
        "HUB_NAV_REQUEST_URL": "http://127.0.0.1:18080/api/hub/events/nav-request",
        "OTA_SCREEN_WEBHOOK_URL": "http://127.0.0.1:18080/api/hub/events/ota-screen",
        "HUB_INGEST_TOKEN": "token-fixture",
    }
    standalone_env = ld.build_child_env(base, standalone=True)
    assert all(standalone_env[k] == "" for k in ld.HUB_HOOK_KEYS)

    linked_env = ld.build_child_env(base, standalone=False)
    assert linked_env["HUB_INGEST_TOKEN"] == "token-fixture"
    assert linked_env["DIALOGUE_METRICS_PUSH_URL"].endswith(":18080/api/hub/events/dialogue")


def test_start_launches_when_ready_and_port_free(tmp_path, monkeypatch):
    env_file = tmp_path / ".env"
    env_file.write_text(
        "\n".join(f"{k}=fixture" for k in ld.REQUIRED_SECRET_KEYS) + "\nOTA_SCREEN_PORT=8765\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(ld, "ENV_PATH", env_file)
    monkeypatch.setattr(ld, "LOCK_FILE", tmp_path / "local-d.lock")
    monkeypatch.setattr(ld, "HOME", tmp_path)
    monkeypatch.setattr(ld, "run_readiness_check", lambda: (True, {"missing": []}))
    monkeypatch.setattr(ld, "check_port_free", lambda _p: True)

    fake_proc = Mock()
    fake_proc.poll.return_value = None
    monkeypatch.setattr(ld.subprocess, "Popen", Mock(return_value=fake_proc))
    monkeypatch.setattr(ld, "check_http_health", lambda _p, timeout=0.8: (True, {"status": "ok"}))
    monkeypatch.setattr(ld, "cmd_status", lambda _a: 0)
    args = argparse.Namespace(foreground=False, standalone=True, cloud_ssh="")
    assert ld.cmd_start(args) == 0


def test_local_windows_readiness_never_reads_dotenv(tmp_path, monkeypatch):
    venv = tmp_path / ".venv"
    scripts = venv / "Scripts"
    scripts.mkdir(parents=True)
    (venv / "pyvenv.cfg").write_text("home = C:\\Python312\n", encoding="utf-8")
    (scripts / "python.exe").write_bytes(b"exe")
    (tmp_path / "logs").mkdir()
    (tmp_path / "config").mkdir()
    (tmp_path / "config/asr_confusion_map.json").write_text("{}", encoding="utf-8")
    (tmp_path / "config/hotel_knowledge_full.md").write_text("# hotel", encoding="utf-8")
    private = tmp_path / ".env"
    private.write_text("SECRET=never-read", encoding="utf-8")

    orig_open = Path.open

    def guarded_open(path, *args, **kwargs):
        if path == private:
            pytest.fail("private .env must not be read")
        return orig_open(path, *args, **kwargs)

    packages = {
        "linksoul-agentsdk": "1.5.0a1",
        "openai": "2.48.0",
        "websocket-client": "1.9.0",
        "PyJWT": "2.10.0",
    }

    class FakeDist:
        def __init__(self, name):
            self.version = packages[name]

        def locate_file(self, _name):
            return venv / "Lib" / "site-packages"

    monkeypatch.setattr(Path, "open", guarded_open)
    monkeypatch.setattr(readiness.os, "name", "nt")
    monkeypatch.setattr(sys, "prefix", str(venv))
    monkeypatch.setattr(sys, "base_prefix", str(tmp_path / "base"))
    monkeypatch.setattr(sys, "version_info", (3, 12, 5, "final", 0))
    monkeypatch.setattr(readiness.metadata, "distribution", FakeDist)

    checks = readiness.local_windows_checks(tmp_path)
    assert all(checks.values())


def test_hotelctl_registers_local_d_help(monkeypatch):
    calls = []
    monkeypatch.setattr(hotelctl.subprocess, "call", lambda cmd, **kw: calls.append((cmd, kw["env"])) or 0)
    monkeypatch.setenv("PROGRAMDATA", "C:\\ProgramData")
    assert hotelctl.main(["local-d", "--help"]) == 0
    cmd, env = calls[-1]
    assert Path(cmd[-2]).name == "local_dialogue.py"
    assert cmd[-1] == "--help"
    assert env["PROGRAMDATA"] == os.environ["PROGRAMDATA"]


def test_business_handler_streams_internally_and_emits_single_frame(monkeypatch):
    monkeypatch.syspath_prepend(str(SDK_DIR))
    from base_handler import HandlerContext
    from handlers.business_handler import BusinessHandler

    class FakeLlm:
        stream_enabled = True

        def build_messages(self, text, history=None):
            return [{"role": "system", "content": "SYS"}, {"role": "user", "content": text}]

        def stream_messages(self, _messages):
            for part in ("早餐", "在13楼，\n", "周一至周五", "07:00-10:00", "。"):
                yield part

    handler = BusinessHandler.__new__(BusinessHandler)
    handler.config = SimpleNamespace(timeout_reply_text="请稍后再试。")
    handler.llm = FakeLlm()
    handler._inline_knowledge_text = "酒店知识"

    resp = Mock()
    ctx = HandlerContext("早餐在哪", "s1", None, "e1", resp, "i1", [])
    reply = handler.handle(ctx)
    expected = "早餐在13楼，周一至周五07:00-10:00。"
    assert reply == expected
    emitted = [c.args[2] for c in resp.on_vlm_item_delta.call_args_list]
    assert len(emitted) >= 2
    assert emitted[0] == "早餐在13楼，"
    assert "".join(emitted) == expected
    assert all("\n" not in c for c in emitted)
    resp.on_vlm_item_done.assert_called_once_with("e1", "i1")
    resp.on_vlm_done.assert_called_once_with("e1")


def test_general_handler_streams_smooth_clause_chunks(monkeypatch):
    monkeypatch.syspath_prepend(str(SDK_DIR))
    from base_handler import HandlerContext
    from handlers.general_chat_handler import GeneralChatHandler

    class FakeLlm:
        stream_enabled = True

        def build_messages(self, text, history=None):
            return [{"role": "system", "content": "SYS"}, {"role": "user", "content": text}]

        def stream_messages(self, _messages):
            for part in ("您好呀，", "欢迎光临\n", "嘉兴南湖雷迪森酒店！"):
                yield part

    handler = GeneralChatHandler.__new__(GeneralChatHandler)
    handler.config = SimpleNamespace(timeout_reply_text="请稍后再试。")
    handler.llm = FakeLlm()

    resp = Mock()
    ctx = HandlerContext("你好", "s2", None, "e2", resp, "i2", [])
    reply = handler.handle(ctx)
    expected = "您好呀，欢迎光临嘉兴南湖雷迪森酒店！"
    assert reply == expected
    emitted = [c.args[2] for c in resp.on_vlm_item_delta.call_args_list]
    assert len(emitted) >= 2
    assert "".join(emitted) == expected
    assert all("\n" not in c for c in emitted)
    resp.on_vlm_item_done.assert_called_once_with("e2", "i2")
    resp.on_vlm_done.assert_called_once_with("e2")


@pytest.mark.parametrize("mode", ["empty", "error"])
def test_stream_handlers_handle_empty_and_interrupted_stream(monkeypatch, mode):
    monkeypatch.syspath_prepend(str(SDK_DIR))
    from base_handler import HandlerContext
    from handlers.business_handler import BusinessHandler
    from handlers.general_chat_handler import GeneralChatHandler

    class BadLlm:
        stream_enabled = True

        def build_messages(self, text, history=None):
            return [{"role": "system", "content": "SYS"}, {"role": "user", "content": text}]

        def stream_messages(self, _messages):
            if mode == "empty":
                yield "   \n "
                return
            yield "前半句，"
            raise TimeoutError("stream broken")

    for cls, inline in ((BusinessHandler, True), (GeneralChatHandler, False)):
        handler = cls.__new__(cls)
        handler.config = SimpleNamespace(timeout_reply_text="兜底回复。")
        handler.llm = BadLlm()
        if inline:
            handler._inline_knowledge_text = "酒店知识"
        resp = Mock()
        ctx = HandlerContext("测试", "s3", None, "e3", resp, "i3", [])
        reply = handler.handle(ctx)
        if mode == "empty":
            assert reply == "兜底回复。"
            assert resp.on_vlm_item_delta.call_count == 1
        else:
            assert "前半句，" in reply
        resp.on_vlm_item_done.assert_called_once_with("e3", "i3")
        resp.on_vlm_done.assert_called_once_with("e3")


def test_sync_cloud_preserves_existing_keys_and_redacts_output(tmp_path, monkeypatch, capsys):
    env_file = tmp_path / ".env"
    env_file.write_text("AGIBOT_APP_ID=keep-id\nVOLC_ASR_API_KEY=keep-volc\n", encoding="utf-8")
    monkeypatch.setattr(ld, "lock_private_file", lambda _p: True)
    monkeypatch.setattr(
        ld,
        "_fetch_remote_env_silent",
        lambda host, cmd: {"HUB_INGEST_TOKEN": "SUPER_SECRET_HUB_TOKEN"},
    )
    monkeypatch.setattr(ld, "ENV_PATH", env_file)
    args = argparse.Namespace(cloud_ssh="ops@cloud.invalid")
    assert ld.cmd_sync_cloud(args) == 0
    out = capsys.readouterr().out
    assert "SUPER_SECRET_HUB_TOKEN" not in out
    assert "HUB_INGEST_TOKEN=SET" in out
    saved = ld.read_env_file(env_file)
    assert saved["AGIBOT_APP_ID"] == "keep-id"
    assert saved["VOLC_ASR_API_KEY"] == "keep-volc"
    assert saved["HOTEL_CLOUD_SSH_HOST"] == "ops@cloud.invalid"
    assert saved["HUB_INGEST_TOKEN"] == "SUPER_SECRET_HUB_TOKEN"


def test_warmup_messages_match_runtime_system_prefix_and_llm_warmup_guards_offline(monkeypatch):
    monkeypatch.syspath_prepend(str(SDK_DIR))
    from base_handler import HandlerContext
    from handlers.business_handler import BusinessHandler
    from llm_client import LlmClient

    captured_sys = []

    class FakeLlm:
        stream_enabled = False

        def build_messages(self, text, history=None):
            return [{"role": "system", "content": "STATIC_SYS"}, {"role": "user", "content": text}]

        def complete_message(self, messages):
            captured_sys.append(messages[0]["content"])
            return {"content": "ok"}

    handler = BusinessHandler.__new__(BusinessHandler)
    handler.config = SimpleNamespace(timeout_reply_text="请稍后再试。")
    handler.llm = FakeLlm()
    handler.knowledge_retriever = None
    handler._inline_knowledge_text = "嘉兴南湖雷迪森酒店知识"

    warmup_msgs = handler.build_warmup_messages()
    assert warmup_msgs is not None
    handler.handle(HandlerContext("早餐在几楼", "s1", None, "e1", Mock(), "i1", []))
    assert warmup_msgs[0]["content"] == captured_sys[0]

    # Offline/fixture API key must NOT issue a real network call.
    create = Mock()
    fake_client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    offline = LlmClient(
        "offline-fixture", "deepseek-v4-1-flash-261214", "https://ark.cn-beijing.volces.com/api/v3",
        "sys", "", {"user_input_label": ""}, {"user_message": "{text}"},
    )
    monkeypatch.setattr(LlmClient, "_get_client", lambda self: fake_client)
    offline.warmup(warmup_msgs)
    create.assert_not_called()

    real = LlmClient(
        "real-key-fixture", "deepseek-v4-1-flash-261214", "https://ark.cn-beijing.volces.com/api/v3",
        "sys", "", {"user_input_label": ""}, {"user_message": "{text}"},
        extra_body={"thinking": {"type": "disabled"}},
    )
    real.warmup(warmup_msgs)
    create.assert_called_once()
    assert create.call_args.kwargs["max_tokens"] == 1
    assert create.call_args.kwargs["stream"] is False
    assert create.call_args.kwargs["extra_body"] == {"thinking": {"type": "disabled"}}


def test_update_state_preserves_supervisor_fields(tmp_path, monkeypatch):
    monkeypatch.setattr(ld, "HOME", tmp_path)
    monkeypatch.setattr(ld, "STATE_FILE", tmp_path / "local-d-state.json")
    ld.write_state({
        "mode": "cloud_tunnel",
        "local_port": 8765,
        "forward_port": 18080,
        "reverse_port": 18765,
        "d_pid": 1234,
        "tunnel_state": "starting",
    })
    ld.update_state(tunnel_pid=5678, tunnel_state="connected")
    saved = ld.read_state()
    assert saved["mode"] == "cloud_tunnel"
    assert saved["d_pid"] == 1234
    assert saved["local_port"] == 8765
    assert saved["forward_port"] == 18080
    assert saved["reverse_port"] == 18765
    assert saved["tunnel_pid"] == 5678
    assert saved["tunnel_state"] == "connected"


def test_llm_stream_captures_cached_tokens_usage_and_gates_stream_options(monkeypatch):
    monkeypatch.syspath_prepend(str(SDK_DIR))
    from types import ModuleType
    from llm_client import LlmClient

    api = ModuleType("openai")
    api.APITimeoutError = TimeoutError
    monkeypatch.setitem(sys.modules, "openai", api)

    calls = []

    def make_create(stream_items):
        def _create(**kwargs):
            calls.append(kwargs)
            return iter(stream_items)
        return _create

    def chunk(content=None, reason=None, usage=None, choices_empty=False):
        choices = [] if choices_empty else [SimpleNamespace(index=0, delta=SimpleNamespace(content=content), finish_reason=reason)]
        return SimpleNamespace(id="r1", choices=choices, usage=usage, error=None)

    usage_obj = SimpleNamespace(
        prompt_tokens=5017,
        completion_tokens=46,
        prompt_tokens_details=SimpleNamespace(cached_tokens=4992),
    )
    items = [chunk("hi", None), chunk(None, "stop"), chunk(usage=usage_obj, choices_empty=True)]

    client_https = LlmClient(
        "k", "m", "https://ark.cn-beijing.volces.com/api/v3",
        "sys", "", {"user_input_label": ""}, {"user_message": "{text}"},
        stream_enabled=True,
    )
    monkeypatch.setattr(
        LlmClient, "_get_client",
        lambda self: SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=make_create(items)))),
    )
    assert "".join(client_https.stream_messages([{"role": "user", "content": "q"}])) == "hi"
    assert calls[-1]["stream_options"] == {"include_usage": True}
    assert client_https.last_usage == {"prompt_tokens": 5017, "completion_tokens": 46, "cached_tokens": 4992}

    client_mem = LlmClient(
        "k", "m", "memory://test",
        "sys", "", {"user_input_label": ""}, {"user_message": "{text}"},
        stream_enabled=True,
    )
    monkeypatch.setattr(
        LlmClient, "_get_client",
        lambda self: SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=make_create([chunk("ok", "stop")])))),
    )
    assert "".join(client_mem.stream_messages([{"role": "user", "content": "q"}])) == "ok"
    assert "stream_options" not in calls[-1]


def test_volc_close_ws_fast_prefers_zero_timeout_and_falls_back(monkeypatch):
    monkeypatch.syspath_prepend(str(SDK_DIR))
    import volc_asr

    seen = []

    class ModernWs:
        def close(self, timeout=3):
            seen.append(("modern", timeout))

    class LegacyWs:
        def close(self):
            seen.append(("legacy", None))

    volc_asr._close_ws_fast(ModernWs())
    volc_asr._close_ws_fast(LegacyWs())
    assert seen == [("modern", 0), ("legacy", None)]


def test_ota_trigger_dismiss_and_launcher_cmd(tmp_path, monkeypatch, capsys):
    env_file = tmp_path / ".env"
    env_file.write_text("OTA_SCREEN_PORT=8765\n", encoding="utf-8")
    monkeypatch.setattr(ld, "ENV_PATH", env_file)

    calls = []

    def fake_post(port, path, payload=None, timeout=2.0):
        calls.append((port, path, payload))
        return True, {"ok": True, "state": {"active": path.endswith("trigger"), "lang": "en", "remaining_sec": 20}}

    monkeypatch.setattr(ld, "post_local_ota", fake_post)
    assert ld.main(["ota-trigger", "--lang", "en", "--duration", "20"]) == 0
    assert ld.main(["ota-dismiss"]) == 0
    assert calls == [
        (8765, "/api/ota/trigger", {"lang": "en", "duration_sec": 20, "trigger_source": "manual_demo"}),
        (8765, "/api/ota/dismiss", None),
    ]
    out = capsys.readouterr().out
    assert "已触发 OTA 弹码" in out and "已收起 OTA 弹码" in out

    monkeypatch.setattr(ld, "post_local_ota", lambda *a, **kw: (False, {}))
    assert ld.main(["ota-trigger"]) == 1
    assert ld.main(["ota-dismiss"]) == 1

    launcher = Path(__file__).resolve().parents[1] / "本机语音与OTA控制.cmd"
    raw = launcher.read_bytes()
    assert b"\r" not in raw, "launcher cmd must use LF"
    assert b"goto" not in raw.lower(), "avoid goto in LF cmd scripts"
    assert "local-d menu".encode("utf-8") in raw
