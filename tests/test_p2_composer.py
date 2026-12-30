"""Constrained drafting, device inventory, manual review, and the real FastAPI routes."""

from concurrent.futures import ThreadPoolExecutor
import json
import shutil
import threading
import time
from types import SimpleNamespace

from fastapi.testclient import TestClient
import pytest

from hotel_bot.config import ROOT, Settings
from hotel_bot.dialogue.slow_channel import SlowChannel
from hotel_bot.programs.composer import ProgramComposer, Resources, parse_draft, requested_steps
from hotel_bot.programs.plan import compile_record, safe_text, static_step
from hotel_bot.programs.templates import builtins
from hotel_bot.web.app import create_app


MOCK_ROBOT = SimpleNamespace(state=SimpleNamespace(mock=True))
CATALOG = Resources.for_robot(MOCK_ROBOT)
WELCOME = {
    "name": "湖畔相聚", "theme": "wedding", "description": "礼仪交接",
    "items": [{"type": "scene", "text": "各位来宾，欢迎光临。", "expression_id": "smile", "gesture_id": "hand_heart"},
              {"type": "wait", "label": "等待司仪就位"}],
}


@pytest.mark.parametrize("invalid", [
    '{"name":"示范","name":"重名","items":[{"type":"wait"}]}',
    '{', '[]', '{"name":"活动","items":[null]}', '{"name":"活动","items":[{"type":"wait"}],"execute":true}',
    *[json.dumps({"name": "活动", "items": [step]}) for step in [
        {"type": "navigate", "poi_id": "ballroom"},
        {"type": "gesture", "gesture_id": "invented"},
        {"type": "speech", "speech": ["欢迎"]},
        {"type": "scene", "params": {"gesture_id": "hand_heart"}},
        {"type": "dance", "gesture_id": "wave_hands"},
        {"type": "head_screen", "asset_id": "hotel_banner_clearance_warn"},
        {"type": "gesture", "gesture_id": "wave_hands", "resource_id": "ignore"},
        {"type": "expression", "expression_id": "not-installed"},
        {"type": "scene", "text": "请就座", "expression_delay_sec": 3},
        {"type": "countdown_photo", "gesture_id": "wave_hands"},
        {"type": "countdown_photo", "countdown_sec": False},
        {"type": "speech", "text": "请访问 https://example.org"},
        {"type": "speech", "text": "请联系 １３８－１２３４－５６７８"},
    ]],
])
def test_reject_untrusted_model_output(invalid):
    with pytest.raises(ValueError):
        parse_draft(invalid, CATALOG)


def test_generated_scene_allows_valid_cue_links_only():
    scene = dict(WELCOME["items"][0], motion_trigger="speech_end", screen_trigger="speech_start",
                 screen_end="timed", duration_sec=3, motion_delay_sec=0.3)
    plan = parse_draft(json.dumps({**WELCOME, "items": [scene]}), CATALOG)
    assert plan["items"][0]["motion_trigger"] == "speech_end"
    assert plan["items"][0]["screen_end"] == "timed"
    with pytest.raises(ValueError, match="互相等待"):
        parse_draft(json.dumps({**WELCOME, "items": [dict(scene, speech_trigger="motion_end")]}), CATALOG)


def test_device_inventory_is_intersection_and_does_not_fall_back_to_local_motion():
    be = SimpleNamespace(
        head_screen_status=lambda: {"connected": True, "available_assets": ["hotel_expr_smile", "invented"]},
        health=lambda: {"program_resources": {"action": ["hand_heart", "invalid"], "dance": ["hand_heart"]}},
    )
    robot = SimpleNamespace(backend=be, state=SimpleNamespace(mock=False))
    resources = Resources.for_robot(robot)
    assert resources.actions == {"hand_heart"} and resources.screens == {"hotel_expr_smile"}
    assert parse_draft(json.dumps(WELCOME), resources)["has_motion"] is True
    be.health = lambda: {}
    with pytest.raises(ValueError, match="设备未登记"):
        parse_draft(json.dumps(WELCOME), Resources.for_robot(robot))
    be.head_screen_status = lambda: {"connected": False, "available_assets": ["hotel_expr_smile"]}
    assert not Resources.for_robot(robot).screens
    with pytest.raises(ValueError, match="头屏素材"):
        parse_draft('{"name":"合影","items":[{"type":"countdown_photo","countdown_sec":5}]}', resources)


def test_block_private_briefs_before_model_and_reject_tool_calls():
    calls = []

    def caller(msgs, tools):
        calls.append((msgs, tools))
        return json.dumps(WELCOME), [{"name": "start_program"}], None

    slow = SlowChannel.from_settings(Settings(), llm_caller=caller)
    composer = ProgramComposer(slow, MOCK_ROBOT)
    for text in ("欢迎新郎张三与新娘李四", "婚宴电话 1\u200b38 1234 5678", "证件 123456 20200101 101X",
                 "需要欢迎 Mr. John Doe", "欢迎王五先生"):
        with pytest.raises(ValueError, match="个人信息"):
            composer.generate(text)
    assert not calls
    with pytest.raises(ValueError, match="有效节目草稿"):
        composer.generate("编排两步迎宾")
    assert calls[0][1] == []
    assert safe_text("新郎新娘携手入场，掌声欢迎！", "提示", 50)
    assert requested_steps("第一步先欢迎，再做合影") is None
    assert requested_steps("共十二个环节") == 12


def test_no_fake_generation_when_unconfigured_and_no_motion_in_static_brief():
    slow = SlowChannel.from_settings(Settings(llm_api_key=""))
    with pytest.raises(ValueError, match="尚未配置"):
        ProgramComposer(slow, MOCK_ROBOT).generate("婚宴")
    slow = SlowChannel.from_settings(Settings(), llm_caller=lambda messages, tools: (json.dumps(WELCOME), [], None))
    with pytest.raises(ValueError, match="动作"):
        ProgramComposer(slow, MOCK_ROBOT).generate("纯语音欢迎，不要动作")
    with pytest.raises(ValueError, match="4 步"):
        ProgramComposer(slow, MOCK_ROBOT).generate("四步迎宾")


def test_explicit_voice_and_expression_briefs_constrain_the_supplied_inventory_and_result():
    generated = {"name": "迎宾", "items": [{"type": "scene", "text": "欢迎光临", "expression_id": "smile"}]}
    prompts = []

    def caller(messages, tools):
        prompts.append(messages[0]["content"])
        return json.dumps(generated), [], None

    composer = ProgramComposer(SlowChannel.from_settings(Settings(), llm_caller=caller), MOCK_ROBOT)
    assert composer.generate("大堂迎宾，纯语音和表情")["items"][0]["expression_id"] == "smile"
    assert "hotel_banner_" not in prompts[0] and '"countdown_seconds": []' in prompts[0]
    with pytest.raises(ValueError, match="头屏素材"):
        composer.generate("纯语音问候")
    generated["items"][0]["asset_id"] = "hotel_banner_welcome"
    with pytest.raises(ValueError, match="头屏素材"):
        composer.generate("只用语音与表情")


def test_real_mode_shortcut_requires_explicit_supervision_without_touching_hardware(tmp_path):
    shutil.copytree(ROOT / "config", tmp_path / "config")
    app = create_app(Settings(root=tmp_path, mock=True, voice_enabled=False))
    with TestClient(app) as client:
        app.state.mock = False  # Only the HTTP mode flag changes. The backend stays in memory.
        body = {"gesture_id": "point_front"}
        assert client.post("/api/robot/action", json=body).json()["error"] == "SUPERVISION_REQUIRED"
        assert client.post("/api/robot/action", json={**body, "supervised": "yes"}).status_code == 422
        assert not app.state.backend.commands
        assert client.post("/api/robot/action", json={**body, "supervised": True}).json()["ok"]
        assert app.state.backend.commands[-1]["clearance_m"] == 2
        app.state.mock = True


def test_concurrent_generation_does_not_double_submit():
    entered, release = threading.Event(), threading.Event()

    def caller(*_):
        entered.set()
        assert release.wait(2)
        return json.dumps(WELCOME), [], None

    composer = ProgramComposer(SlowChannel.from_settings(Settings(), llm_caller=caller), MOCK_ROBOT)
    with ThreadPoolExecutor(max_workers=2) as pool:
        running = pool.submit(composer.generate, "两步欢迎")
        assert entered.wait(2)
        try:
            with pytest.raises(ValueError, match="正在生成"):
                composer.generate("再来一次")
        finally:
            release.set()
        assert running.result()["has_wait"]


def test_all_templates_compile_and_all_static_variants_are_inert():
    presets = builtins()
    assert len(presets) == 5
    assert {"banquet", "festival", "lobby_activity", "wedding"} == {p["theme"] for p in presets}
    for preset in presets:
        assert preset["builtin"] and preset["is_template"] and compile_record(preset) == preset
        CATALOG.check(preset)
        assert all(not static_step(step).get("gesture_id") for step in preset["items"])
    assert {p["program_id"] for p in presets} == {
        "preset_wedding_wishes", "preset_annual_gala", "preset_festival", "preset_lobby", "preset_nanhu_wedding",
    }


def test_ai_may_propose_checked_static_lines_but_not_skippable_waits():
    scene = {**WELCOME["items"][0], "static_text": "请把掌声送给新人。"}
    plan = parse_draft(json.dumps({**WELCOME, "items": [scene, {"type": "wait", "wait_role": "photo"}]}), CATALOG)
    assert plan["static_items"][0]["text"] == scene["static_text"]
    assert plan["items"][1]["wait_mode"] == "required"
    with pytest.raises(ValueError, match="不允许"):
        parse_draft(json.dumps({**WELCOME, "items": [{"type": "wait", "wait_mode": "optional"}]}), CATALOG)
    with pytest.raises(ValueError, match="个人信息"):
        parse_draft(json.dumps({**WELCOME, "items": [{**scene, "static_text": "联系 13812345678"}]}), CATALOG)


def test_refinement_keeps_required_handoffs_and_never_flattens_tracks():
    calls = []

    def model(prompt):
        calls.append(prompt)
        return json.dumps({**WELCOME, "items": WELCOME["items"][:1]})

    composer = ProgramComposer(SimpleNamespace(draft_program_json=model), MOCK_ROBOT)
    with pytest.raises(ValueError, match="关键确认"):
        composer.refine(WELCOME, "让开场词更温暖")
    assert len(calls) == 1
    grouped = {**WELCOME, "items": [{"type": "parallel", "layers": [
        {"type": "speech", "text": "第一句"}, {"type": "speech", "text": "第二句", "speech_delay_sec": 3},
    ]}]}
    with pytest.raises(ValueError, match="并行片段"):
        composer.refine(grouped, "改为更轻松的语气")
    assert len(calls) == 1


def test_cue_and_preflight_http_are_read_only_and_commands_use_the_exact_live_owner(tmp_path):
    shutil.copytree(ROOT / "config", tmp_path / "config")
    app = create_app(Settings(root=tmp_path, mock=True, voice_enabled=False, llm_warmup=False))
    with TestClient(app) as client:
        wf, backend = app.state.workflows, app.state.backend
        draft = wf.store_generated(next(p for p in builtins() if p["program_id"] == "preset_annual_gala"))
        assert client.get(f"/api/programs/{draft['program_id']}/preflight?revision=1").json()["error"] == "REVIEW_REQUIRED"
        show = wf.create_program(name="演出", items=[{"type": "wait"}, {"type": "speech", "text": "接下来请看大屏。"}])
        path = "/api/programs/" + show["program_id"]
        assert client.get(path + "/preflight").status_code == 422
        read = client.get(path + "/preflight?revision=1")
        assert read.headers["cache-control"] == "no-store" and read.json()["ready"]
        assert client.get("/api/programs/cues").json() == {"active": None}
        assert not backend.commands
        acquired, _ = wf.state.acquire_task({"kind": "nav"}, 90, owner_id="guest-route")
        assert acquired
        assert not client.get(path + "/preflight?revision=1").json()["ready"]
        assert client.post(path + "/start", json={"revision": 1}).json()["error"] == "TASK_BUSY"
        assert wf.state.get_active_task()["owner_id"] == "guest-route"
        wf.state.release_task("guest-route")
        assert client.post(path + "/start", json={"revision": 1}).json()["ok"]
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline and (wf.program_status() or {}).get("status") != "waiting":
            time.sleep(0.005)
        cue = client.get("/api/programs/cues")
        assert cue.headers["cache-control"] == "no-store"
        assert "接下来请看大屏" in cue.json()["active"]["next_line"]
        assert not ({"owner_id", "controls", "version", "detail", "run_id", "last_result"} & cue.json()["active"].keys())
        assert client.post("/api/programs/cues", json={"action": "confirm"}).status_code == 405
        current = client.get("/api/programs/live").json()["active"]
        blocked = client.post("/api/programs/control", json={
            "action": "skip", "owner_id": current["owner_id"], "version": current["version"],
        }).json()
        assert blocked["error"] == "INVALID_CONTROL" and not backend.commands
        assert wf.stop_program(current["owner_id"])["ok"]


def test_regrouping_an_unreviewed_draft_still_requires_review(tmp_path):
    shutil.copytree(ROOT / "config", tmp_path / "config")
    script = {"name": "大堂迎宾", "items": [
        {"type": "speech", "text": "欢迎光临。"}, {"type": "expression", "expression_id": "smile"},
    ]}
    app = create_app(Settings(root=tmp_path, mock=True, voice_enabled=False),
                     llm_caller=lambda messages, tools: (json.dumps(script), [], 0))
    with TestClient(app) as client:
        draft = client.post("/api/programs/generate", json={"brief": "两步大堂迎宾"}).json()["program"]
        assert draft["review_state"] == "pending"
        grouped = {"name": "迎宾副本", "items": [{"type": "parallel", "layers": draft["items"]}]}
        copy = client.post("/api/programs", json=grouped).json()["program"]
        assert copy["review_state"] == "pending"
        assert client.post("/api/programs", json={**grouped, "is_template": True}).status_code == 400
        assert not app.state.backend.commands


def test_generation_requires_an_explicit_one_time_review_on_the_exact_saved_revision(tmp_path):
    shutil.copytree(ROOT / "config", tmp_path / "config")
    calls = []

    def caller(messages, tools):
        calls.append((messages, tools))
        return json.dumps(WELCOME), [], 0

    app = create_app(Settings(root=tmp_path, mock=True, voice_enabled=False), llm_caller=caller)
    with TestClient(app) as client:
        post = lambda endpoint, **data: client.post("/api/programs" + endpoint, json=data)
        library = client.get("/api/programs").json()
        assert len(library["programs"]) == 4 and len(library["templates"]) == 5 and library["ai_available"]
        assert post("/generate", brief="婚宴来宾 13812345678").status_code == 400 and not calls
        draft = post("/generate", brief="婚宴两步迎宾").json()["program"]
        assert draft["review_state"] == "pending" and draft["revision"] == 1 and calls[0][1] == []
        assert client.get("/api/programs/templates").json() == {"templates": library["templates"]}
        pid = draft["program_id"]
        base = f"/{pid}"
        assert post(base + "/start", supervised=True).json()["error"] == "REVIEW_REQUIRED"
        assert post(base + "/start", static_mode=True).json()["error"] == "REVIEW_REQUIRED"
        assert post("/schedules", program_id=pid, delay_sec=180).status_code == 400
        assert post("", name="模板", items=draft["items"], is_template=True).status_code == 400
        assert post("", name="副本", items=draft["items"]).json()["program"]["review_state"] == "pending"
        token = post(base + "/review", revision=1).json()["preview_id"]
        assert post(base + "/approve", revision=1, preview_id=token, confirmed=False).json()["error"] == "REVIEW_REQUIRED"
        assert post(base + "/approve", revision=1, preview_id=token, confirmed="true").status_code == 422
        edited = client.put("/api/programs" + base, json={**WELCOME, "name": "重新编排", "revision": 1}).json()["program"]
        assert edited["revision"] == 2 and edited["review_state"] == "pending"
        assert post(base + "/approve", revision=1, preview_id=token, confirmed=True).json()["error"] == "STALE_REVIEW"
        ready = post(base + "/review", revision=2).json()
        assert ready["static_items"][0]["expression_id"] == "smile"
        assert not any(item.get("gesture_id") for item in ready["static_items"])
        body = {"preview_id": ready["preview_id"], "revision": 2, "confirmed": True}
        approved = post(base + "/approve", **body).json()["program"]
        assert approved["revision"] == 3 and approved["review_state"] == "approved"
        assert post(base + "/approve", **body).json()["error"] == "STALE_REVIEW"
        assert not app.state.backend.commands and client.get("/api/programs/live").json()["active"] is None
        assert post(base + "/start", revision=2).json()["error"] == "STALE_PROGRAM"
        started = post(base + "/start", revision=3).json()
        assert started["ok"]
        assert post("/stop", owner_id=started["owner_id"]).json()["ok"]
        update = client.put("/api/programs" + base, json={**WELCOME, "revision": 3}).json()["program"]
        assert update["review_state"] == "pending"
        assert post(base + "/start", revision=4).json()["error"] == "REVIEW_REQUIRED"
        review = post(base + "/review", revision=4).json()["preview_id"]
        app.state.workflows._reviews[review] = (pid, 4, time.monotonic() - 1)
        assert post(base + "/approve", revision=4, preview_id=review, confirmed=True).json()["error"] == "STALE_REVIEW"
