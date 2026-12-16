"""An HDU loopback-only read service. It has no device command endpoints."""

import json
import re
import socket
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Event, Thread

from ... import telemetry
from ...aimdk import _identifier
from .. import model
from .feed import DEFAULT_TF_FRAME, EDIT_ONLY, MAP_SCOPES, Feed
from .ros import start_ros
from .wire import Reader, WHOLE, TOPOLOGY, request_data, millis


PORT = 18734


def _map_uuid(reply):
    model.require(type(reply) is dict and reply.keys() <= {"header", "data"} and type(reply.get("data")) is dict,
                  "地图回执结构无效")
    data = reply["data"]
    if "header" in reply or "map_uuid" in data:
        model.require(type(reply.get("header")) is dict and reply["header"].get("code") == "0", "地图接口未成功")
    if "map_uuid" not in data:
        return None
    value = data["map_uuid"]
    model.require(type(value) is str and re.fullmatch(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}", value),
                  "地图 UUID 无效")
    return value.lower()


def _working_map(feed, reply, received):
    map_uuid = _map_uuid(reply)
    model.require(reply["data"].keys() <= {"map_id", "map_uuid"}, "工作地图字段异常")
    identifier = _identifier(reply["data"]["map_id"])
    feed.put(telemetry.MAP_RPC, {"data": {"map_id": str(identifier)}}, received, map_uuid=map_uuid)
    return identifier, map_uuid


def fetch_layout(reader, feed, stop, clock=millis):
    def query(path, identifier=None):
        request = request_data(path, identifier)
        return reader(path, request)

    current = query(telemetry.MAP_RPC)
    started = clock()
    identifier, map_uuid = _working_map(feed, current, started)
    whole = query(WHOLE, identifier)
    model.require(_map_uuid(whole) == map_uuid, "底图与工作地图不匹配")
    topology = query(TOPOLOGY, identifier)
    model.require(_map_uuid(topology) in (None, map_uuid), "点位与工作地图不匹配")
    if stop.wait(max(0, started + 5100 - clock()) / 1000):
        return
    final = query(telemetry.MAP_RPC)
    model.require(_working_map(feed, final, clock()) == (identifier, map_uuid), "地图已切换")
    doc = model.from_aimdk({"current": current, "whole": whole, "topology": topology,
                            "topology_request": request_data(TOPOLOGY, identifier)})
    feed.install(doc)


def sample_rpc(reader, feed, stop):
    refresh = 0
    while not stop.is_set():
        try:
            if feed.doc is None or millis() >= refresh:
                fetch_layout(reader, feed, stop)
                refresh = millis() + 60000
            else:
                current = reader(telemetry.MAP_RPC, request_data(telemetry.MAP_RPC))
                _working_map(feed, current, millis())
        except (ValueError, OSError, TypeError, KeyError, OverflowError):
            feed.invalidate("map")
        stop.wait(5.1)


def sample_action(reader, feed, stop):
    while not stop.is_set():
        try:
            action = reader(telemetry.ACTION_RPC, {})
            feed.put(telemetry.ACTION_RPC, action, millis())
        except (ValueError, OSError, TypeError):
            feed.invalidate("action")
        stop.wait(5.1)


def demo_feed(feed, stop):
    feed.install(model.example())
    pack = {"bms_state": "BatteryStatus_Connected", "charge": 74, "abnormal_state": "PowerAbnormalStatus_NORMAL"}
    flags = dict.fromkeys(telemetry.STOP_FLAGS + telemetry.ALARM_FLAGS, False)
    while not stop.is_set():
        now = millis()
        feed.put(telemetry.MAP_RPC, {"data": {"map_id": "1"}}, now)
        feed.put(telemetry.BMS_TOPIC, {"bms_datas": [pack, {**pack, "charge": 81}]}, now)
        feed.put(telemetry.EMERGENCY_TOPIC, {"data": {**flags, "active": False, "reason": "Reason_UNDEFINED"}}, now)
        feed.put(telemetry.ACTION_RPC, {"header": {"code": "0"},
                 "info": {"current_action": "MotionControlAction_PASSIVE",
                          "status": "MotionControlActionStatus_RUNNING"}}, now)
        feed.position(-4, 1.25, 75, now)
        stop.wait(.2)


def handler(feed):
    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            self.request.settimeout(2)
            super().setup()

        def log_message(self, *args):
            pass

        def do_GET(self):
            host = f"127.0.0.1:{self.server.server_port}"
            if self.headers.get_all("Host") != [host] or self.headers.get("Origin") or self.headers.get("Sec-Fetch-Site"):
                self.send_error(403)
                return
            if self.path == "/v1/status":
                result = feed.report(millis())
            elif self.path == "/v1/map":
                with feed.lock:
                    status = feed.report(millis())
                    if not status["map_key"] or not feed.doc:
                        self.send_error(409)
                        return
                    result = {"doc": feed.doc, "key": feed.key, "generation": feed.generation, "demo": feed.demo}
            else:
                self.send_error(404)
                return
            body = json.dumps(result, allow_nan=False, ensure_ascii=False, separators=(",", ":")).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    return Handler


@contextmanager
def sampling(*, demo, scope=None, tf_frame=DEFAULT_TF_FRAME, verified_trial_pelvis=False):
    feed = Feed(demo=demo, scope=scope, tf_frame=tf_frame, verified_trial_pelvis=verified_trial_pelvis)
    stop = Event()
    workers = []
    try:
        if demo:
            workers.append(Thread(target=demo_feed, args=(feed, stop), daemon=True))
        else:
            reader = Reader()
            jobs = (sample_rpc,) if scope else (sample_rpc, sample_action)
            workers.extend(Thread(target=job, args=(reader, feed, stop), daemon=True) for job in jobs)
        for worker in workers:
            worker.start()
        if not demo and scope != "map-only":
            workers.append(start_ros(feed, stop, tf_only=scope == "map-tf"))
        yield feed, stop
    finally:
        stop.set()
        for worker in workers:
            if worker.is_alive():
                worker.join(1)


def summarize(samples):
    valid = sum(item["can_record"] and not item["demo"] for item in samples)
    maps = {(item["map_key"], item["generation"]) for item in samples}
    problems = sorted({problem for item in samples for problem in item["blockers"]})
    if len(maps) > 1:
        problems.append("map.changed")
    if any(item["demo"] for item in samples):
        problems.append("source.demo")
    if not samples:
        problems.append("source.empty")
    return {"samples": len(samples), "valid": valid, "blockers": problems,
            "missing": sorted({name for item in samples for name in item["missing"]}),
            "max_age_ms": {key: max((item["ages"][key] for item in samples if item["ages"][key] is not None),
                                    default=None) for key in (*telemetry.CHANNELS, "position")},
            "passed": not problems and len(samples) == valid, "motion_authorized": False}


def summarize_map(samples, scope):
    model.require(scope in MAP_SCOPES, "未知地图采样模式")
    result = summarize(samples)
    problems = set(result["blockers"]) - {EDIT_ONLY}
    if any(item.get("scope") != scope for item in samples):
        problems.add("scope.mismatch")
    if len(samples) != 20:
        problems.add("samples.incomplete")
    valid = sum(bool(item["map_key"]) and item.get("scope") == scope and item["blockers"] == [EDIT_ONLY]
                and not item["demo"] and not item["motion_authorized"] and not item["can_record"]
                and (scope == "map-only" or item["position"] is not None) for item in samples)
    return {**result, "scope": scope, "blockers": sorted(problems), "valid": valid,
            "passed": not problems and valid == 20}


def probe(*, scope=None, tf_frame=DEFAULT_TF_FRAME, verified_trial_pelvis=False):
    with socket.socket() as reserve:
        reserve.bind(("127.0.0.1", PORT))
        return _probe(scope=scope, tf_frame=tf_frame, verified_trial_pelvis=verified_trial_pelvis)


def _probe(*, scope=None, tf_frame=DEFAULT_TF_FRAME, verified_trial_pelvis=False):
    with sampling(demo=False, scope=scope, tf_frame=tf_frame, verified_trial_pelvis=verified_trial_pelvis) as (feed, stop):
        stop.wait(12)
        start = millis()
        samples = []
        for _ in range(20):
            stop.wait(.5)
            samples.append(feed.report(millis()))
        report = summarize_map(samples, scope) if scope else summarize(samples)
        if scope == "map-tf" or verified_trial_pelvis:
            report["tf_frame"] = feed.tf_frame
        return {**report, "elapsed_ms": millis() - start}


def serve(*, demo, scope=None, tf_frame=DEFAULT_TF_FRAME, verified_trial_pelvis=False):
    with HTTPServer(("127.0.0.1", PORT), BaseHTTPRequestHandler) as server, sampling(
        demo=demo, scope=scope, tf_frame=tf_frame, verified_trial_pelvis=verified_trial_pelvis
    ) as (feed, _):
        server.RequestHandlerClass = handler(feed)
        try:
            label = "DEMO" if demo else "HDU READ ONLY"
            detail = f" {scope}" if scope else ""
            if scope == "map-tf" or verified_trial_pelvis:
                detail += f" {feed.tf_frame}"
            print(f"{label} 127.0.0.1 {PORT}{detail}", flush=True)
            server.serve_forever()
        except KeyboardInterrupt:
            pass
