"""Compare redacted Bridge declarations and exercise the hotel hooks on loopback only."""

import argparse
import asyncio
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
SDK = ROOT / "modules/module_d_dialogue/03_hotel_agent_sdk"
if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))

from deploy.scripts import hotel_qa as qa
from deploy.scripts.offline_pms import loopback_only


PDF = "RAGFLOW_PDF_DATASET_IDS"
MUTE = "/api/control/proactive-mute"
HOOKS = (MUTE, "/api/event/checkin_fsm", "/api/event/service_completed")


def check_selection(scope, bridge):
    summary = qa.verify_scope(scope)
    qa.check(isinstance(bridge, dict) and set(bridge) == {qa.FAQ, PDF})
    for key, other in ((qa.FAQ, qa.FAQ), (qa.DOC, PDF)):
        qa.check(qa.hashes(bridge[other]) == set(scope["selected"][key]),
                 "Bridge 与酒店 D 选库不一致，禁止混用或扩大检索范围。")
    return {k: summary[k] for k in ("source", "faq_count", "document_count", "permissions_verified")}


def missing_routes(record):
    qa.check(isinstance(record, dict) and set(record) == {"http", "published_post"}
             and type(record["http"]) is int and record["http"] == 200)
    routes = record["published_post"]
    qa.check(isinstance(routes, dict) and routes.keys() <= {*HOOKS, "/chat", "/chat/stream"}
             and all(type(value) is bool for value in routes.values()))
    return [path for path in HOOKS if routes.get(path) is not True]


def check_screen(snapshot, source, lang, session, total):
    from hub_bridge import opaque_id

    qa.check(isinstance(snapshot, dict) and snapshot.get("active") is True
             and snapshot.get("action") == "SHOW_OTA_QR" and snapshot.get("lang") == lang
             and snapshot.get("trigger_source") == source and snapshot.get("total_triggers") == total
             and snapshot.get("session_id") == opaque_id("d_session", session),
             "服务完成或入住完成的 OTA 回执与触发请求不符。")


async def exercise(client, http, manager, control):
    from hub_bridge import CHECKIN_FSM_SPEECH_MAP

    states = json.loads((ROOT / "contracts/checkin_fsm.schema.json").read_bytes())["states"]
    qa.check(states.keys() == CHECKIN_FSM_SPEECH_MAP.keys(), "入住状态集合与契约不符。")
    program = "offline-program"
    for muted, epoch in ((True, 1), (True, 1), (False, 2), (False, 2)):
        reason = "program_performing" if muted else "program_ended"
        ack = await client.set_proactive_mute(muted, reason=reason, program_id=program)
        readback = (await http.get(MUTE)).raise_for_status().json()
        qa.check(isinstance(ack, dict) and ack.get("ok") is True
                 and all(isinstance(r, dict) and r.get("program_id") == program and r.get("proactive_muted") is muted
                         for r in (ack, readback)) and control.guide_mute_state == (muted, epoch),
                 "静音回执、节目编号或重复请求后的状态不一致。")
    total = 0
    for lang in qa.LANGUAGES:
        session = "offline-" + lang
        # Independent hook probes. No hotel workflow, payment or identity checks are executed.
        for name, spec in states.items():
            reply = await client.trigger_checkin_fsm(session, name, lang=lang)
            speech = CHECKIN_FSM_SPEECH_MAP[name]["speech"].get(lang)
            ota = spec.get("trigger_ota", False)
            qa.check(isinstance(reply, dict) and reply.get("ok") is True and reply.get("state") == name
                     and reply.get("session_id") == session and reply.get("lang") == lang
                     and all(reply.get(k) == spec[k] for k in ("d_speech_key", "a_gesture"))
                     and reply.get("escalated_to_human") is spec.get("create_front_desk_alert", False)
                     and reply.get("ota_triggered") is ota and isinstance(speech, str) and speech.strip()
                     and reply.get("speech_text") == speech, "入住状态、手势、话术或人工升级回执不符。")
            if ota:
                total += 1
                check_screen(manager.get_snapshot(), "checkin_done", lang, session, total)
            qa.check(manager.get_snapshot()["total_triggers"] == total, "发生非预期 OTA 触发。")
        for event in ("nav_arrived", "checkin_done"):
            reply = await client.notify_service_completed(event, lang=lang, session_id=session)
            total += 1
            qa.check(isinstance(reply, dict) and reply.get("ok") is True, "服务完成回调失败。")
            check_screen(reply.get("state"), event, lang, session, total)
    return {"mute_roundtrips": 4, "languages": len(qa.LANGUAGES), "checkin": len(states) * len(qa.LANGUAGES),
            "service_completed": 2 * len(qa.LANGUAGES), "ota_triggers": total}


async def local_hooks():
    import httpx
    from hub.config import HubConfig
    from hub.d_dialogue_client import DDialogueClient

    sys.path.insert(0, str(SDK))
    try:
        from hub_bridge import DialogueControlState
        from ota_manager import OtaReviewManager, OtaScreenServer
    finally:
        sys.path.pop(0)
    manager = OtaReviewManager(webhook_url="", ingest_token="offline-only")
    control = DialogueControlState()
    server = OtaScreenServer(manager, host="127.0.0.1", port=0, control_state=control)
    try:
        server.start()
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{server.port}", trust_env=False) as http:
            return await exercise(DDialogueClient(HubConfig(), http_client=http), http, manager, control)
    finally:
        server.stop()
        manager.close()


def load(path):
    return json.loads(qa.input_file(path, ".json").read_text(encoding="utf-8-sig"), object_pairs_hook=qa.unique_object)


class Parser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, "参数无效。请查阅 ai --help，仅提供仓库外的脱敏清单。\n")


def main(argv=None):
    parser = Parser(description="仅核对本地脱敏资料与回环钩子，不启动语音实例或访问 4090。", allow_abbrev=False)
    parser.add_argument("--scope", type=qa.local_path, help="与 qa 共用的酒店专库摘要声明")
    parser.add_argument("--bridge-selection", type=qa.local_path, help="独立取得的 Bridge FAQ 和 PDF 库摘要")
    parser.add_argument("--routes", type=qa.local_path, help="脱敏的 bridge_routes 对象 JSON")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    if bool(args.scope) != bool(args.bridge_selection):
        parser.error("pair")
    try:
        scope = load(args.scope) if args.scope else qa.example_scope()
        if args.scope:
            qa.check(isinstance(scope, dict) and scope.get("source") == "declaration", "外部清单须为专库声明。")
        selection = load(args.bridge_selection) if args.bridge_selection else {
            qa.FAQ: [qa.digest("synthetic-faq")], PDF: [qa.digest("synthetic-doc")]}
        libraries = check_selection(scope, selection)
        missing = missing_routes(load(args.routes)) if args.routes else None
        simulation = qa.InMemoryRag(libraries).replay(qa.load_cases())
        hooks = asyncio.run(local_hooks())
    except qa.InvalidEvidence as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except Exception as exc:
        print("本机复核未完成，请检查资料格式、依赖或回环钩子。", type(exc).__name__, file=sys.stderr)
        return 1
    result = {"scope": libraries, "missing_post": missing, "simulation": simulation, "loopback": hooks,
              "remote_callbacks_verified": False, "voice_ownership_verified": False, "production_ready": False}
    if args.json:
        print(json.dumps(result, allow_nan=False))
    else:
        print("本机合成检索", simulation["cases"], "题，选库来源", libraries["source"], "，未调用模型。")
        print("回环静音及恢复", hooks["mute_roundtrips"], "次，入住", hooks["checkin"], "次，服务完成",
              hooks["service_completed"], "次。")
        print("远端清单", "未提供" if missing is None else ("缺少 " + "、".join(missing) if missing else "列出三条回调"))
        print("未核实专库权限、远端行为或唯一语音实例归属。")
    return int(bool(missing))


if __name__ == "__main__":
    sys.addaudithook(loopback_only)
    raise SystemExit(main())
