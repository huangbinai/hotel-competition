"""Offline dress rehearsal. Run explicitly with pytest tests/acceptance_p2_wedding.py.

This longer release check uses real clocks, a loopback bridge and no robot,
vendor network, production database, microphone or model credentials.
"""

from types import SimpleNamespace
import threading
import time

import pytest

from hotel_bot.programs.plan import SCREENS
from hotel_bot.programs.templates import builtins
from p2_handoff_fixture import handoff_plan
from hotel_bot.robot.backend import HduHttpBackend
from hotel_bot.robot.service import PHOTO_CLIPS
from test_p2_bridge import ReceiptRpc, wire_stage  # noqa: F401  (pytest fixture)


@pytest.fixture
def wedding_stage(wire_stage):
    wf, bridge, rpc, face = wire_stage
    assert isinstance(wf.robot.backend, HduHttpBackend) and wf.robot.backend.host == "127.0.0.1"
    assert isinstance(rpc, ReceiptRpc) and bridge.rpc is rpc and not wf.state.mock
    face.status = lambda: {"connected": True, "available_assets": sorted(SCREENS | set(PHOTO_CLIPS.values()))}
    stopped = threading.Event()

    def publish_scan():
        while not stopped.wait(0.12):
            bridge.sensor.update("scan", SimpleNamespace(ranges=[3.0]), source="/scan")

    sampler = threading.Thread(target=publish_scan, name="p2-preset-scan", daemon=True)
    sampler.start()
    try:
        yield wf, rpc, face
    finally:
        stopped.set()
        sampler.join(1)


@pytest.mark.parametrize("static", [False, True], ids=["normal", "static"])
def test_competition_wedding_preflight_and_receipts_over_http(wedding_stage, static):
    wf, rpc, face = wedding_stage
    preset = next(p for p in builtins() if p["program_id"] == "preset_nanhu_wedding")
    plan = wf.create_program(name=preset["name"], items=preset["items"], theme=preset["theme"])
    pid = plan["program_id"]
    report = wf.preflight_program(pid, revision=1, static_mode=static)
    assert report["ready"], [row for row in report["checks"] if not row["ok"]]
    assert report["needs_supervision"] is not static
    assert not wf.state.get_active_task() and not face.played and not rpc.spoken_at
    assert not any(m in ("Action", "Dance", "PlayTTS") for m, _ in rpc.vendor.calls)
    assert wf.start_program(pid, revision=1, supervised=not static, static_mode=static, only_if_idle=True)["ok"]
    deadline = time.monotonic() + 100
    waits, digits = [], []
    while time.monotonic() < deadline:
        live = wf.program_status()
        if not live:
            break
        assert live["status"] not in {"failed", "blocked", "inventory_failed"}, live
        number = live.get("countdown_left")
        if number and (not digits or digits[-1] != number):
            digits.append(number)
        if live["status"] == "waiting" and not live.get("transitioning"):
            waits.append((live["step_number"], live["wait_role"]))
            assert live["controls"] == ["confirm"]
            args = dict(owner_id=live["owner_id"], version=live["version"])
            assert wf.control_program(action="skip", **args)["error"] == "INVALID_CONTROL"
            assert wf.control_program(action="confirm", **args)["ok"]
            assert not wf.control_program(action="confirm", **args)["ok"]
        time.sleep(0.02)
    result = wf.list_runs()[0]
    assert result["status"] == ("degraded" if static else "completed"), result
    assert waits == [(2, "safety"), (6, "photo")] and digits == [3, 2, 1]
    assert len(result["steps"]) == 9 and not wf.state.proactive_muted
    calls = [m for m, _ in rpc.vendor.calls if m in ("Action", "Dance")]
    assert calls == ([] if static else ["Action", "Dance"]) and not rpc.motion
    spoken = [text for _, text in rpc.spoken_at]
    assert spoken[-4:-1] == ["三", "二", "一"]
    assert any("请大家接一句" in text for text in spoken) is static
    assert any("我来比心" in text for text in spoken) is not static
    assert any(s["asset_id"] == "hotel_p2_countdown_3" and s["repeat"] == 1 for s in face.played)
    assert face.played[-1]["asset_id"] == "hotel_expr_neutral"
    assert wf.program_cues() is None


def test_wedding_through_hdu_http_and_both_handoffs(wedding_stage):
    wf, rpc, face = wedding_stage
    draft = wf.store_generated(handoff_plan())
    pid = draft["program_id"]
    review = wf.preview_review(pid, 1)
    approved = wf.confirm_review(pid, revision=1, preview_id=review["preview_id"], confirmed=True)
    assert approved["ok"]
    assert wf.start_program(pid, revision=2, supervised=True)["ok"]
    limit = time.monotonic() + 110
    confirmed = []
    digits = []
    while time.monotonic() < limit:
        live = wf.program_status()
        if not live:
            break
        assert live["status"] not in ("failed", "blocked", "inventory_failed"), live
        number = live.get("countdown_left")
        if number and (not digits or digits[-1] != number):
            digits.append(number)
        if live["status"] == "waiting" and not live.get("transitioning"):
            confirmed.append(live["step_number"])
            assert wf.control_program(action="confirm", owner_id=live["owner_id"], version=live["version"])["ok"]
        time.sleep(0.02)
    result = wf.list_runs()[0]
    assert result["status"] == "completed" and len(result["steps"]) == 10, result
    assert all(r["status"] == "completed" for r in result["steps"])
    assert confirmed == [4, 8] and digits == [5, 4, 3, 2, 1]
    methods = [method for method, _ in rpc.vendor.calls]
    assert (methods.count("Action"), methods.count("Dance"), methods.count("PlayTTS")) == (2, 1, 13)
    assert [s for _, s in rpc.spoken_at][-6:-1] == ["五", "四", "三", "二", "一"]
    assert any(e["asset_id"] == "hotel_p2_countdown_5" and e["repeat"] == 1 for e in face.played)
    assert face.played[-1]["asset_id"] == "hotel_expr_neutral"
    assert not wf.state.get_active_task() and not wf.state.proactive_muted
