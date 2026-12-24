"""Run the whole M11 stack in its own loopback-only process, including shutdown."""

import json
import os
from pathlib import Path
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]


def test_live_protocol_six_tracks():
    proc = subprocess.run([sys.executable, "-B", "deploy/scripts/live_e2e_rehearsal.py", "--json"],
                          cwd=ROOT, capture_output=True, timeout=240,
                          env=dict(os.environ, HOTEL_SKILL_ISOLATION="false", MOCK_ROBOT_ENABLED="true"))
    report = json.loads(proc.stdout)
    assert proc.returncode == 0 and report["ok"] is True, report
    assert not proc.stderr and report["background_errors"] == []
    assert report["d_failed"] == report["d_dropped"] == 0
    assert report["mock_robot_enabled"] is report["b_receiver"] is False
    assert report["skill_isolation"] is True and report["mode"] == "live"
    assert report["hardware"] == "synthetic_rpc" and report["transport"] == "loopback_ws"
    assert 0 < report["bridge_port"] < 65536 and report["bridge_port"] != 18739
    assert [(t["track"], t["status"]) for t in report["tracks"]] == [(n, "PASS") for n in range(1, 7)]
    voice, nav, pms, checkin, floors, show = [t["evidence"] for t in report["tracks"]]
    assert voice["languages"] == ["en", "ja", "ko", "zh"]
    assert voice["unconfirmed_trips"] == 0 and voice["confirmed_trips"] == 1
    assert voice["stationary_frames_per_leg"] == 2 and voice["returned_to"] == "welcome_origin"
    assert voice["ota"] == checkin["ota"] == "SHOW_OTA_QR"
    catalog = json.loads((ROOT / "contracts/poi_catalog.json").read_text(encoding="utf-8"))
    assert len(nav["pois"]) == 11 and set(nav["pois"]) == {p["poi_id"] for p in catalog["pois"]}
    assert nav["cancelled"] and nav["return_command"] == "welcome_origin" and nav["battery_gate"] == "LOW_BATTERY"
    assert pms["vip"] == "completed" and 0 <= pms["ack_ms"] < pms["sla_sec"] * 1000 == 15000
    assert pms["masked"] and pms["replenishment"] == "water"
    assert all(value not in json.dumps(report, ensure_ascii=False) for value in ("陈测试", "13900008888", "330402199202020022"))
    assert checkin["cues"] == 11 and checkin["privacy_stationary"] and checkin["outcome"] == "completed_verified"
    assert checkin["retry_count"] == 2 and checkin["escalation"] == "front_desk_assist"
    assert floors == dict(journal_synced=True, guest_floor=18, phase="WHITELIST_BLOCKED")
    assert show["program"] == "COMPLETED" and show["actions"] == ["wave_hands", "bow_welcome", "hand_heart"]
    assert show["tts"] and show["mute_restored"] and show["mute_path"] == "/api/control/proactive-mute"
    assert show["clearance"] == "CLEARANCE_BLOCKED" and show["min_obstacle_m"] == 1.5 and show["dance_starts"] == 0
    assert show["interrupted"] == "STOPPED" and show["estop_latched"]
