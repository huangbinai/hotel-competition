"""Drive the candidate hotel callback adapter entirely in memory."""

from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path
import sys

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from deploy.scripts import hotel_ai_check as ai
from deploy.scripts.offline_pms import loopback_only


class SyntheticHost:
    """A test-only voice host with neither an SDK nor a networked OTA sink."""

    def __init__(self):
        sys.path.insert(0, str(ai.SDK))
        try:
            from hotel_callbacks import create_hotel_callbacks
            from hub_bridge import DialogueControlState
            from ota_manager import OtaReviewManager
        finally:
            sys.path.pop(0)
        self.control_state = DialogueControlState()
        self.ota_manager = OtaReviewManager(webhook_url="", ingest_token="offline-only")
        self.cues = []
        self.app = create_hotel_callbacks(self)

    def is_proactive_blocked(self):
        return self.control_state.proactive_muted

    def accept_checkin(self, record):
        self.cues.append(record)
        return True


async def rehearse():
    import httpx
    from hub.config import HubConfig
    from hub.d_dialogue_client import DDialogueClient

    host = SyntheticHost()
    try:
        transport = httpx.ASGITransport(app=host.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1", trust_env=False) as http:
            client = DDialogueClient(HubConfig(), http_client=http)
            checks = await ai.exercise(client, http, host.ota_manager, host.control_state)
            ai.qa.check(len(host.cues) == checks["checkin"] == len({(r["state"], r["lang"]) for r in host.cues}))
            start = {"muted": True, "reason": "program_performing", "program_id": "demo"}
            stop = {"muted": False, "reason": "program_ended", "program_id": "demo"}
            (await http.post(ai.MUTE, json=start)).raise_for_status()
            for body, expected in (({**stop, "program_id": "other"}, 409), ({**start, "program_id": "other"}, 409),
                                   ({**stop, "muted": 0}, 400)):
                reply = await http.post(ai.MUTE, json=body)
                ai.qa.check(reply.status_code == expected and reply.json()["ok"] is False
                            and host.is_proactive_blocked() is True
                            and host.control_state.get_proactive_mute()["program_id"] == "demo")
            (await http.post(ai.MUTE, json=stop)).raise_for_status()
            ai.qa.check(host.is_proactive_blocked() is False)
            # Inject a detached greeting gate. A successful state write alone must fail.
            host.is_proactive_blocked = lambda: False
            mismatch = await http.post(ai.MUTE, json=start)
            ai.qa.check(mismatch.status_code == 503 and mismatch.json()["ok"] is False
                        and host.control_state.proactive_muted is True)
            del host.is_proactive_blocked
            (await http.post(ai.MUTE, json=stop)).raise_for_status()
            host.accept_checkin = lambda _cue: False
            refused = await http.post(ai.HOOKS[1], json={"session_id": "demo", "lang": "zh",
                                                         "state": "DONE", "retry_count": 0})
            ai.qa.check(refused.status_code == 503 and refused.json()["ok"] is False
                        and host.ota_manager.get_snapshot()["total_triggers"] == checks["ota_triggers"])
            return {"mode": "offline", "transport": "asgi", "hooks": checks, "accepted_cues": len(host.cues),
                    "rejections_checked": 5, "remote_callbacks_verified": False, "playback_verified": False,
                    "screen_verified": False, "production_ready": False, "field_accepted": False}
    finally:
        host.ota_manager.close()


class Parser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, "参数无效，请使用 callbacks [--json]。\n")


def main(argv=None):
    parser = Parser(description="离线核验同进程酒店回调候选，不启动语音或网络服务。", allow_abbrev=False)
    parser.add_argument("--json", action="store_true", help="输出脱敏 JSON 摘要")
    args = parser.parse_args(argv)
    try:
        result = asyncio.run(rehearse())
    except Exception:
        print("回调演练未通过，请检查宿主绑定、回执和本机依赖。", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(result, allow_nan=False))
    else:
        checks = result["hooks"]
        print(f"离线四语回调通过。静音回读 {checks['mute_roundtrips']} 次，入住入队 {result['accepted_cues']} 次，"
              f"服务完成 {checks['service_completed']} 次，OTA 快照 {checks['ota_triggers']} 次。")
        print(f"异常拦截 {result['rejections_checked']} 项。未连接远端，未验证现场播音或亮码。")
    return 0


if __name__ == "__main__":
    sys.addaudithook(loopback_only)
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    raise SystemExit(main())
