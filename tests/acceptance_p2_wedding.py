"""Offline dress rehearsal. Run explicitly with pytest tests/acceptance_p2_wedding.py.

This longer release check uses real clocks, a loopback bridge and no robot,
vendor network, production database, microphone or model credentials.
"""

from types import SimpleNamespace
import threading
import time

from hotel_bot.programs.plan import SCREENS
from hotel_bot.programs.templates import builtins
from hotel_bot.robot.backend import HduHttpBackend
from hotel_bot.robot.service import PHOTO_CLIPS
from test_p2_bridge import ReceiptRpc, wire_stage  # noqa: F401  (pytest fixture)


def test_wedding_through_hdu_http_and_both_handoffs(wire_stage):
    wf, bridge, rpc, face = wire_stage
    assert isinstance(wf.robot.backend, HduHttpBackend) and wf.robot.backend.host == "127.0.0.1"
    assert isinstance(rpc, ReceiptRpc) and bridge.rpc is rpc and not wf.state.mock
    face.status = lambda: {"connected": True, "available_assets": sorted(SCREENS | set(PHOTO_CLIPS.values()))}
    stopped = threading.Event()

    def publish_scan():
        while not stopped.wait(0.12):
            bridge.sensor.update("scan", SimpleNamespace(ranges=[3.0]), source="/scan")

    sampler = threading.Thread(target=publish_scan, name="p2-loopback-scan", daemon=True)
    sampler.start()
    try:
        draft = wf.store_generated(builtins()[0])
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
    finally:
        stopped.set()
        sampler.join(1)
