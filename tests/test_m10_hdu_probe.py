"""Unit tests for the standalone observer. Never import the live parent package."""

import importlib.util
import json
import math
from pathlib import Path
import struct
import subprocess
from types import SimpleNamespace
import unittest
from unittest.mock import patch


SOURCE = Path(__file__).resolve().parents[1] / "modules/module_a_nav/live/hdu_probe.py"
SPEC = importlib.util.spec_from_file_location("m10_hdu_probe", SOURCE)
probe = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(probe)


class ProbeTransportTests(unittest.TestCase):
    def test_alias_first_then_direct_stdin_only(self):
        data = probe.MARKER + b'{"motion_authorized":false}\n'
        with patch.object(probe.subprocess, "run", side_effect=[
            subprocess.CompletedProcess([], 255, b""),
            subprocess.CompletedProcess([], 0, b"banner\n" + data),
        ]) as run:
            report = probe.via_ssh(b"source")
        self.assertEqual(report["ssh"], "direct")
        self.assertEqual([call.args[0][-2] for call in run.call_args_list], list(probe.TARGETS))
        for call in run.call_args_list:
            self.assertIn("ClearAllForwardings=yes", call.args[0])
            self.assertIn("StrictHostKeyChecking=yes", call.args[0])
            self.assertEqual(call.kwargs["input"], b"source")
            self.assertEqual(call.kwargs["stderr"], subprocess.DEVNULL)
            self.assertTrue(call.args[0][-1].endswith("python3 -B -"))

    def test_failed_ssh_does_not_generate_synthetic_results(self):
        with patch.object(probe.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, b"bad")):
            with self.assertRaises(RuntimeError):
                probe.via_ssh(b"")

    def test_listener_check_is_conservative_and_protocol_specific(self):
        sample = ("tcp LISTEN 0 4096 0.0.0.0:22 0.0.0.0:*\n"
                  "tcp LISTEN 0 4096 [::]:22 [::]:*\n"
                  "udp UNCONN 0 0 127.0.0.1:18739 0.0.0.0:*\n")
        result = probe.listening_ports(sample)
        self.assertEqual(result["tcp_listen"], [22])
        self.assertTrue(result["loopback_18739_free"])
        for ip in ("*", "127.0.0.1", "[::]", "0.0.0.0"):
            self.assertFalse(probe.listening_ports(f"tcp LISTEN 0 0 {ip}:18739 *:*")["loopback_18739_free"])
        self.assertIsNone(probe.listening_ports("unexpected")["loopback_18739_free"])

    def test_player_queries_only_target_known_hdu_http_listeners(self):
        sample = ("tcp LISTEN 0 5 127.0.0.1:56424 *:*\n"
                  "tcp LISTEN 0 5 10.42.10.10:51049 *:*\n"
                  "tcp LISTEN 0 5 10.42.10.12:51048 *:*\n"
                  "tcp LISTEN 0 5 *:59301 *:*\n"
                  "tcp LISTEN 0 5 *:22 *:*\n"
                  "udp UNCONN 0 0 *:56666 *:*\n")
        self.assertEqual(probe.listening_ports(sample)["hdu_http_listen"], [51049, 59301])
        with patch.object(probe.http.client, "HTTPConnection") as connection:
            for name, port in (("RcMotionPlayerService/PlayerMotion", 51049),
                               ("RcEmoticonPlayerService/PlayerEmoticon", 59301),
                               ("MotionControlMotionService/SelectDanceType", 51048),
                               ("TTSService/GetAudioStatus", 51048),
                               ("RcMotionPlayerService/GetMotionList", 22),
                               ("RcEmoticonPlayerService/GetEmoticonList", None)):
                with self.assertRaises(ValueError):
                    probe.query(name, port=port)
            connection.assert_not_called()
            response = connection.return_value.getresponse.return_value
            response.status = 200
            for method, key in probe.PLAYER_LISTS.items():
                for payload in ({}, {"unrelated": []}, {key: "text"}, {key: [None]}):
                    response.read.return_value = json.dumps(payload).encode()
                    self.assertFalse(probe.query(method, port=51049)["ok"])
                response.read.return_value = json.dumps({"header": {"code": 0},
                                                         key: [{"name": "private"}]}).encode()
                result = probe.query(method, port=51049)
                self.assertTrue(result["ok"])
                self.assertEqual(result["count"], 1)
                self.assertNotIn("private", json.dumps(result))
                self.assertEqual(connection.call_args.args, ("10.42.10.10", 51049))
                self.assertEqual(connection.return_value.request.call_args.args[:3],
                                 ("POST", "/rpc/aimdk.protocol." + method, b"{}"))

    def test_supplement_separates_ros_listing_from_http_availability(self):
        ros = {"service_metadata_only": [
            {"service": "/aimdk_2Eprotocol_2ERcMotionPlayerService/GetMotionList",
             "types": ["ros2_plugin_proto/srv/RosRpcWrapper"]}]}
        with (patch.object(probe, "environment", return_value={"hdu_http_listen": [51049]}),
              patch.object(probe, "ros_probe", return_value=ros),
              patch.object(probe, "query", return_value={"ok": False, "http_status": 404}) as query):
            report = probe.hdu_survey(supplement=True)
        self.assertEqual([c.args[0] for c in query.call_args_list], list(probe.PLAYER_LISTS))
        self.assertTrue(all(c.kwargs == {"port": 51049} for c in query.call_args_list))
        motion = report["transports"]["RcMotionPlayerService/GetMotionList"]
        self.assertEqual(motion, {"http_endpoints": [], "ros_rpc_wrapper_listed": True})
        self.assertFalse(report["motion_authorized"])
        self.assertFalse(report["execution_verified"])

    def test_only_known_queries_and_resource_selectors_can_reach_http(self):
        self.assertTrue(all(method.split("/")[-1].startswith(("Get", "SLAMGet", "ActionGetState"))
                            for method in probe.QUERIES))
        with patch.object(probe.http.client, "HTTPConnection") as connection:
            for method, selector in (("PncService/PlanningNaviToGoal", None),
                                     ("MotionControlActionService/SetAction", None),
                                     ("TTSService/PlayTTS", None),
                                     ("PncService/ActionGetState", "unexpected"),
                                     (probe.RESOURCE, "RESOURCE_TYPE_MAP"),
                                     (probe.RESOURCE, None)):
                with self.assertRaises(ValueError):
                    probe.query(method, selector)
            connection.assert_not_called()

    def test_http_query_discards_speech_and_headers(self):
        with patch.object(probe.http.client, "HTTPConnection") as connection:
            client = connection.return_value
            response = client.getresponse.return_value
            response.status = 200
            response.read.return_value = json.dumps({
                "header": {"code": "0", "trace_id": "private"},
                "tts_status": {"tts_status": "TTSStatusType_Playing", "text": "private"},
            }).encode()
            result = probe.query("TTSService/GetAudioStatus")
            self.assertTrue(result["ok"])
            self.assertEqual(result["tts_status"], "TTSStatusType_Playing")
            self.assertNotIn("private", json.dumps(result))
            self.assertLessEqual(connection.call_args.kwargs["timeout"], 1.5)
            client.request.assert_called_once_with(
                "POST", "/rpc/aimdk.protocol.TTSService/GetAudioStatus", b"{}", {"Content-Type": "application/json"})
            client.close.assert_called_once()

    def test_redirect_invalid_payload_and_timeout_are_not_forwarded(self):
        with patch.object(probe.http.client, "HTTPConnection") as connection:
            client = connection.return_value
            response = client.getresponse.return_value
            response.status = 302
            self.assertEqual(probe.query("HDSService/GetAlertList")["error"], "HTTP_STATUS")
            response.read.assert_not_called()
            response.status = 200
            response.read.return_value = b'{"header":{"code":"17","msg":"private"}}'
            self.assertEqual(probe.query("HDSService/GetAlertList")["error"], "RPC_STATUS")
            response.read.return_value = b"private"
            self.assertEqual(probe.query("HDSService/GetAlertList")["error"], "UNEXPECTED_REPLY")
            client.getresponse.side_effect = TimeoutError("private")
            result = probe.query("HDSService/GetAlertList")
            self.assertEqual(result["error"], "TIMEOUT")
            self.assertNotIn("private", json.dumps(result))
            self.assertEqual(client.request.call_count, 4)

    def test_resources_are_typed_and_style_preserved_without_paths(self):
        kind = "RESOURCE_TYPE_EMOTICON"
        entry = {"resource_id": 12, "resource_type": kind, "source": "default",
                 "resource_name": "舞蹈通用", "resource_path": "private", "resource_key": "private"}
        rows = [{**entry, "style": "style_tech"}, {**entry, "style": "style_anthropomorphic"},
                {**entry, "source": "custom", "resource_id": 10001, "resource_name": "private"},
                {**entry, "resource_type": "RESOURCE_TYPE_MOTION"}]
        result = probe.rpc_summary(probe.RESOURCE, {"resources": rows}, kind)
        self.assertEqual(result["type_id"], 2)
        self.assertEqual([r["resource_id"] for r in result["resources"]], [12, 12, 10001])
        self.assertEqual(result["resources"][0]["style"], "style_anthropomorphic")
        self.assertEqual(result["resources"][-1], {"resource_id": 10001})
        self.assertNotIn("private", json.dumps(result))

    def test_motion_name_is_not_a_resource_id_and_working_map_is_redacted(self):
        summary = probe.rpc_summary("MotionControlMotionService/GetDanceTypeList", {
            "dance_list": [{"dance_name": "放克派对", "dance_duration": 45.68,
                            "dance_model_path": "private"}]}, None)
        self.assertEqual(summary["items"], [{"name": "放克派对", "duration_s": 45.68}])
        self.assertEqual(probe.rpc_summary("MappingService/GetCurrentWorkingMap", {
            "data": {"map_id": "124", "map_uuid": "private", "bitmap": "private"}}, None),
            {"working_map_present": True})

    def test_conflicting_gesture_labels_flagged_and_free_text_withheld(self):
        kind = "RESOURCE_TYPE_MOTION"
        entry = {"resource_id": 161, "resource_type": kind, "source": "default"}
        rows = [{**entry, "motion_extra_info": {"display_name": {
            "zh_CN": "引导-向右请", "en_US": "Guide-to_left"}}},
            {**entry, "resource_id": 200, "resource_name": "非公开内容"}]
        result = probe.resource_rows(rows, kind)
        self.assertTrue(result[0]["direction_conflict"])
        self.assertTrue(result[0]["gesture_candidate"])
        self.assertEqual(result[1], {"resource_id": 200})

    def test_descriptor_metadata_requires_matching_message_and_field(self):
        descriptor = b"\n\x15RcPlayerMotionRequest\x12\x11\n\x09motion_id\x18\x02\x20\x01\x28\x0d"
        with patch.object(Path, "read_bytes", return_value=descriptor):
            self.assertEqual(probe.request_metadata(), {"RcPlayerMotionRequest": {"motion_id": "uint32"}})
        with patch.object(Path, "read_bytes", side_effect=OSError):
            self.assertEqual(probe.request_metadata(), {})


class ProbeRosTests(unittest.TestCase):
    def test_static_cloud_pools_finite_z_and_filters_each_advancing_frame(self):
        fields = [SimpleNamespace(name=k, datatype=7, count=1, offset=i * 4) for i, k in enumerate("xyz")]
        points = [(0, 0, 1), (.35, 0, 1), (0, .5, 0), (0, 1, 2), (2, -1, .1),
                  (0, 1, 3), (1, 1, -1), (1, math.inf, 5), (1, 1, math.nan)]
        msg = SimpleNamespace(header=SimpleNamespace(frame_id="pelvis_link",
                                                     stamp=SimpleNamespace(sec=10, nanosec=0)),
                              fields=fields, width=len(points), height=1, row_step=12 * len(points) + 4,
                              point_step=12, is_bigendian=True,
                              data=b"".join(struct.pack(">fff", *p) for p in points) + b"row!")
        sample = probe.StaticCloud()
        self.assertIsNone(sample.summary()["z_m"])
        self.assertIsNone(sample.summary()["min_obstacle_m"])
        with patch.object(probe.time, "time_ns", return_value=10_500_000_000):
            sample.receive(msg)
            sample.receive(msg)
            msg.header.stamp.nanosec = 10_000_000
            msg.header.frame_id = "map"
            sample.receive(msg)
            msg.header.frame_id = "pelvis_link"
            msg.header.stamp.nanosec = 501_000_000
            sample.receive(msg)
        report = sample.summary()
        self.assertEqual(report["frame_count"], 1)
        self.assertEqual(report["finite_xyz_count"], 7)
        self.assertEqual(report["frames"][0]["filtered_points"], 2)
        self.assertEqual(report["min_obstacle_m"], 1)
        self.assertEqual([report["z_m"][k] for k in ("min", "p50", "max")], [-1, 1, 3])
        self.assertIsNone(report["stationary"])
        self.assertNotIn("data", report)

    def test_classification_and_metadata_only_service_names(self):
        self.assertEqual(probe.tags_for("/depth/cloud", [probe.CLOUD]), ["PointCloud2", "depth"])
        self.assertIn("LaserScan", probe.tags_for("/front", [probe.SCAN]))
        self.assertIn("tf", probe.tags_for("/tf_static", []))
        self.assertIn("localization", probe.tags_for("/slam/localization/odometry", []))
        self.assertIn("bms", probe.tags_for("/aima/bms/data", [probe.WRAPPER]))
        self.assertIn("estop", probe.tags_for("/hal_state/emergency", [probe.WRAPPER]))
        self.assertIsNone(probe.identifier("/abc/token/private"))
        services = [("/aimdk_2Eprotocol_2ERcMotionPlayerService/PlayerMotion", ["a/srv/B"]),
                    ("/unrelated", [])]
        self.assertEqual(probe.execution_metadata(services), [{"service": services[0][0], "types": ["a/srv/B"]}])

    def test_laserscan_must_have_valid_returns_and_cover_two_metres(self):
        msg = SimpleNamespace(ranges=[math.nan, math.inf, -1.0, .35, 4], range_min=.1, range_max=3)
        self.assertFalse(probe.valid_geometry(msg, probe.SCAN))
        msg.ranges.append(.9)
        self.assertTrue(probe.valid_geometry(msg, probe.SCAN))
        msg.range_max = 1.8
        self.assertFalse(probe.valid_geometry(msg, probe.SCAN))

    def test_padded_big_endian_cloud_no_raw_data_retained(self):
        fields = [SimpleNamespace(name=k, datatype=7, count=1, offset=i * 4) for i, k in enumerate("xyz")]
        msg = SimpleNamespace(fields=fields, width=1, height=2, row_step=16, point_step=12,
                              is_bigendian=True, data=struct.pack(">fff4xfff4x", math.nan, 1, 1, -1, 0, .2))
        self.assertTrue(probe.valid_geometry(msg, probe.CLOUD))
        msg.data = msg.data[:16]
        self.assertFalse(probe.valid_geometry(msg, probe.CLOUD))
        msg.height = 1
        self.assertFalse(probe.valid_geometry(msg, probe.CLOUD))
        msg.data = struct.pack(">fff4x", 0, .1, .3)
        self.assertFalse(probe.valid_geometry(msg, probe.CLOUD))

    def test_readiness_requires_received_fresh_robot_frame_valid_geometry(self):
        sample = {"frame_id": "pelvis_link", "source_age_ms": 500, "stamp_advanced": True,
                  "valid_geometry": True, "decode_errors": 0}
        topic = {"name": "/perception/pcl_filtered_body", "types": [probe.CLOUD], "sample": sample}
        self.assertEqual(probe.clearance_candidates([topic]), [topic["name"]])
        for change in ({"source_age_ms": 501}, {"source_age_ms": -1}, {"source_age_ms": None},
                       {"frame_id": "map"}, {"frame_id": "livox_frame"}, {"valid_geometry": False},
                       {"stamp_advanced": False}, {"decode_errors": 1}):
            self.assertEqual(probe.clearance_candidates([{**topic, "sample": {**sample, **change}}]), [])
        for change in ({"types": ["sensor_msgs/msg/Image"]}, {"name": "/perception/dbg/cloud"},
                       {"sample": {}}, {"name": "/exploration/cloud"}):
            self.assertEqual(probe.clearance_candidates([{**topic, **change}]), [])

    def test_tf_chain_is_bidirectional_static_edges_do_not_age(self):
        edges = {("head", "map"): 990, ("pelvis_link", "head"): None}
        result = probe.tf_chain(edges, "pelvis_link", 1000)
        self.assertEqual(result["frames"], ["map", "head", "pelvis_link"])
        self.assertTrue(result["fresh"])
        self.assertFalse(probe.tf_chain(edges, "pelvis_link", 1500)["fresh"])
        self.assertFalse(probe.tf_chain(edges, "base_link", 1000)["observed"])

    def test_safety_wire_values_are_selected_not_copied(self):
        header = b"\x0a\x04\x12\x02\x18\x2a"
        battery = header + b"\x1a\x05\x3d" + struct.pack("<f", 73.0)
        self.assertEqual(probe.safety_sample("BmsStateChannel", battery),
                         (42, {"frame_id": None, "battery_pct": [73.0]}))
        _, status = probe.safety_sample("EmergencyStateChannel", header + b"\x12\x05\x08\x01\x98\x01\x01")
        self.assertTrue(status["active"])
        self.assertTrue(status["wired_stop"])
        self.assertFalse(status["wireless_stop"])
        sample = probe.Sample("EmergencyStateChannel", probe.WRAPPER, {})
        sample.receive(SimpleNamespace(serialization_type="pb", data=b"\x12\x05"))
        self.assertEqual(sample.errors, 1)
        self.assertNotIn("active", sample.details)

    def test_missing_ros_target_fails_closed(self):
        env = {}
        with patch.object(probe.importlib, "import_module", side_effect=ImportError("private")):
            result = probe.ros_probe(env)
        self.assertFalse(env["rclpy"])
        self.assertEqual(result["error"], "RCLPY_UNAVAILABLE")
        self.assertFalse(result["discovery_complete"])
        self.assertEqual(probe.clearance_candidates(result["topics"]), [])


if __name__ == "__main__":
    unittest.main()
