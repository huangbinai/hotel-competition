"""Offline tests for the HDU wire codec and the allowlisted ROS service client."""

import math
import sys
import unittest
from pathlib import Path
from threading import Event
from time import monotonic
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

# Load the standalone HDU module without importing the control PC's WebSocket client.
LIVE = Path(__file__).resolve().parents[1] / "modules" / "module_a_nav" / "live"
with patch.object(sys, "path", [str(LIVE), *sys.path]):
    import ros_rpc as rpc


# ResponseHeader.timestamp (seconds=150, nanoseconds=2), omitted code, field 4=1.
STATUS = bytes.fromhex("0a 07 1a 05 08 96 01 10 02 20 01")


def response(raw=STATUS, **overrides):
    fields = dict(code=0, serialization_type="pb", data=[bytes((v,)) for v in raw])
    return SimpleNamespace(**{**fields, **overrides})


class WireTest(unittest.TestCase):
    def test_player_request_tags_and_defaults(self):
        self.assertEqual(rpc.encode_empty(), b"")
        self.assertEqual(rpc.decode_wire_fields(b""), {})
        self.assertEqual(rpc.encode_motion_request(150), b"\x10\x96\x01")
        self.assertEqual(rpc.encode_emoticon_request(3), b"\x10\x03")
        self.assertEqual(rpc.encode_emoticon_request(3, True), b"\x10\x03\x18\x01")

    def test_uint32_boundaries(self):
        for number in (0, 1, 127, 128, 16383, 16384, 1 << 28, (1 << 32) - 1):
            with self.subTest(number=number):
                self.assertEqual(rpc.decode_wire_fields(rpc.encode_motion_request(number)), {2: [number]})
                raw = rpc.encode_emoticon_request(number, True)
                self.assertEqual(rpc.decode_wire_fields(raw), {2: [number], 3: [1]})
        self.assertEqual(rpc.encode_motion_request(2**32 - 1), b"\x10\xff\xff\xff\xff\x0f")

    def test_non_uint32_and_non_boolean_rejected(self):
        for value in (-1, 1 << 32, True, False, 2.5, "3", None, [], b""):
            for encoder in (rpc.encode_motion_request, rpc.encode_emoticon_request):
                with self.subTest(value=value, encoder=encoder), self.assertRaises(ValueError):
                    encoder(value)
        for value in (0, 1, "false", None, []):
            with self.subTest(value=value), self.assertRaises(ValueError):
                rpc.encode_emoticon_request(1, value)

    def test_utf8_and_repeated_fields(self):
        text = "指路_正前" * 32
        raw = rpc.encode_string(16, text) + rpc.encode_string(16, "") + rpc.encode_string(2**29 - 1, "好")
        fields = rpc.decode_wire_fields(raw)
        self.assertEqual([v.decode("utf-8") for v in fields[16]], [text, ""])
        self.assertEqual(fields[2**29 - 1], ["好".encode()])
        self.assertEqual(rpc.encode_string(1, "好"), b"\x0a\x03\xe5\xa5\xbd")

    def test_string_field_checks(self):
        for number, text in ((0, "a"), (True, "a"), (19000, "a"), (1 << 29, "a"),
                             (1, b"a"), (1, "\ud800"), (1, "a" * rpc.MAX_WIRE_BYTES)):
            with self.subTest(number=number), self.assertRaises(ValueError):
                rpc.encode_string(number, text)

    def test_header_code_default_and_explicit_uint64(self):
        self.assertEqual(rpc.decode_header_code(STATUS), 0)
        self.assertEqual(rpc.decode_header_code(b"\x0a\x00"), 0)
        self.assertEqual(rpc.decode_header_code(b"\x0a\x02\x08\x00"), 0)
        self.assertEqual(rpc.decode_header_code(b"\x0a\x03\x08\x96\x01"), 150)
        self.assertEqual(rpc.decode_header_code(b"\x0a\x0b\x08" + b"\xff" * 9 + b"\x01"), 2**64 - 1)
        fields = rpc.decode_wire_fields(STATUS)
        self.assertEqual(fields[4], [1])
        stamp = rpc.decode_wire_fields(fields[1][0])[3][0]
        self.assertEqual(rpc.decode_wire_fields(stamp), {1: [150], 2: [2]})

    def test_motion_status_preserves_one_explicit_varint_only(self):
        self.assertEqual(rpc.decode_motion_status(STATUS), 1)
        self.assertEqual(rpc.decode_motion_status(b"\x0a\x00\x20\x00"), 0)
        self.assertEqual(rpc.decode_motion_status(b"\x0a\x00\x20\x96\x01"), 150)
        for bad in (b"\x0a\x00", b"\x20\x01", STATUS + b"\x20\x01",
                    b"\x0a\x00\x22\x00", b"\x0a\x02\x08\x01\x20\x01", STATUS[:-1]):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                rpc.decode_motion_status(bad)

    def test_list_entries_are_independent_nested_messages(self):
        raw = b"\x0a\x00\x12\x05\x08\x05\x12\x01A\x12\x05\x08\x0b\x12\x01B"
        self.assertEqual(rpc.decode_header_code(raw), 0)
        items = [rpc.decode_wire_fields(v) for v in rpc.decode_wire_fields(raw)[2]]
        self.assertEqual(items, [{1: [5], 2: [b"A"]}, {1: [11], 2: [b"B"]}])

    def test_missing_duplicate_or_malformed_header(self):
        for raw in (b"", b"\x10\x01", b"\x08\x00", b"\x0a\x00" * 2,
                    b"\x0a\x04\x08\x01\x08\x00", b"\x0a\x02\x0a\x00", b"\x0a\x01\x08",
                    b"\x0a\x02\x10\x01", b"\x0a\x03\x12\x01\xff", b"\x0a\x03\x1a\x01\x08",
                    b"\x0a\x00\x12\x02x"):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                rpc.decode_header_code(raw)

    def test_truncated_overflow_and_nonminimal_varints(self):
        for raw in (b"\x80", b"\x08", b"\x08\x80", b"\x08\x81\x00", b"\x88\x00\x01",
                    b"\x08" + b"\x80" * 10 + b"\x01", b"\x08" + b"\xff" * 9 + b"\x02",
                    b"\x12\x80", b"\x12\x80\x00", b"\x12\x03xy", b"\x12\xff\xff\xff\xff\x0f"):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                rpc.decode_wire_fields(raw)

    def test_forbidden_tags_and_wire_types(self):
        for raw in (b"\x00\x00", b"\x02\x00", b"\x80\x80\x80\x80\x10\x01", b"\xc0\xa3\x09\x00",
                    b"\x09", b"\x0b", b"\x0c", b"\x0d", b"\x0e", b"\x0f"):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                rpc.decode_wire_fields(raw)

    def test_size_and_field_count_limits(self):
        for raw in (None, [], "abc", b"x" * (rpc.MAX_WIRE_BYTES + 1), b"\x08\x00" * (rpc.MAX_FIELDS + 1)):
            with self.assertRaises(ValueError):
                rpc.decode_wire_fields(raw)
        self.assertEqual(len(rpc.decode_wire_fields(b"\x08\x00" * rpc.MAX_FIELDS)[1]), rpc.MAX_FIELDS)


class ClientTest(unittest.TestCase):
    def setUp(self):
        self.calls = []

    def transport(self, service, request, timeout_sec):
        self.calls.append((service, request, timeout_sec))
        return response()

    def test_exact_service_names(self):
        self.assertEqual(rpc.READ_SERVICES, {
            "/aimdk_2Eprotocol_2ERcEmoticonPlayerService/GetEmoticonList",
            "/aimdk_2Eprotocol_2ERcMotionPlayerService/GetMotionList",
            "/aimdk_2Eprotocol_2EMotionCommandService/GetMotionStatus",
        })
        self.assertEqual(rpc.WRITE_SERVICES, {
            "/aimdk_2Eprotocol_2ERcEmoticonPlayerService/PlayerEmoticon",
            "/aimdk_2Eprotocol_2ERcMotionPlayerService/PlayerMotion",
            "/aimdk_2Eprotocol_2EMotionCommandService/SendMotionCommand",
        })

    def test_no_arbitrary_service_or_remapping(self):
        client = rpc.RosRpcClient(self.transport, allow_write=True)
        for service in (None, [], b"GetMotionList", "PlayerMotion", rpc.GET_MOTION_STATUS + "\x00",
                        rpc.GET_MOTION_LIST + "/", rpc.PLAYER_MOTION + ":=/other",
                        "/aimdk_2Eprotocol_2EMotionCommandService/GetMotionList",
                        "/aimdk_2Eprotocol_2EMotionCommandService/EnableMotionPlayer"):
            with self.subTest(service=service):
                self.assertEqual(client.call(service)["error"], "SERVICE_NOT_ALLOWED")
        self.assertFalse(self.calls)

    def test_write_guard_requires_literal_true(self):
        for flag in (False, 1, "true", None):
            client = rpc.RosRpcClient(self.transport, allow_write=flag)
            for service in rpc.WRITE_SERVICES:
                self.assertEqual(client.call(service, b"\x10\x03")["error"], "WRITE_DISABLED")
        self.assertFalse(self.calls)

    def test_valid_reads_and_default_write_protection(self):
        with rpc.RosRpcClient(self.transport) as client:
            for service in rpc.READ_SERVICES:
                result = client.call(service, timeout_sec=.5)
                self.assertEqual(result, dict(ok=True, error=None, wrapper_code=0, header_code=0,
                                              serialization_type="pb", data=STATUS))
                name, request, timeout = self.calls[-1]
                self.assertEqual((name, request.serialization_type, request.context, request.data),
                                 (service, "pb", [], []))
                self.assertTrue(0 < timeout <= .5)
            for service in rpc.WRITE_SERVICES:
                self.assertEqual(client.call(service, b"\x10\x01")["error"], "WRITE_DISABLED")
        self.assertEqual(len(self.calls), 3)

    def test_write_fake_transport_uses_only_approved_request_fields(self):
        with rpc.RosRpcClient(self.transport, allow_write=True) as client:
            for service, raw in ((rpc.PLAYER_EMOTICON, rpc.encode_emoticon_request(11, True)),
                                 (rpc.PLAYER_EMOTICON, rpc.encode_emoticon_request(12)),
                                 (rpc.PLAYER_MOTION, rpc.encode_motion_request(2**32 - 1))):
                self.assertTrue(client.call(service, raw)["ok"])
                name, request, _ = self.calls[-1]
                self.assertEqual((name, request.serialization_type, request.context), (service, "pb", []))
                self.assertEqual(request.data, [bytes((v,)) for v in raw])
        self.assertEqual(len(self.calls), 3)

    def test_malformed_or_cross_service_payload_never_dispatched(self):
        client = rpc.RosRpcClient(self.transport, allow_write=True)
        for service in rpc.WRITE_SERVICES:
            for raw in (None, [], b"", b"\x10\x00", b"\x10\x80", b"\x10\x01\x10\x02",
                        b"\x10\x01\x18\x02", b"\x10\x80\x80\x80\x80\x10", b"\x10\x01\x22\x00",
                        b"\x0a\x00\x10\x03", b"\x12\x01x", b"\x10\x03" * 10):
                self.assertEqual(client.call(service, raw)["error"], "INVALID_REQUEST")
        self.assertEqual(client.call(rpc.PLAYER_MOTION, b"\x10\x03\x18\x01")["error"], "INVALID_REQUEST")
        for service in rpc.READ_SERVICES:
            self.assertEqual(client.call(service, b"\x10\x01")["error"], "INVALID_REQUEST")
        self.assertFalse(self.calls)

    def test_wrapper_and_protobuf_failures_are_distinct(self):
        for reply, expected in (
            (None, "INVALID_WRAPPER"), (response(code=False), "INVALID_WRAPPER"),
            (response(code=1 << 63), "INVALID_WRAPPER"), (response(code=-7), "WRAPPER_ERROR"),
            (response(serialization_type="json"), "INVALID_SERIALIZATION"),
            (response(serialization_type="PB"), "INVALID_SERIALIZATION"),
            (response(raw=b"\x0a\x02\x08\x09"), "HEADER_ERROR"),
            (response(raw=b""), "INVALID_PROTOBUF"), (response(raw=b"\x0a\x01"), "INVALID_PROTOBUF"),
        ):
            with self.subTest(expected=expected):
                client = rpc.RosRpcClient(lambda *_: reply)
                result = client.call(rpc.GET_MOTION_STATUS)
                self.assertFalse(result["ok"])
                self.assertEqual(result["error"], expected)
                self.assertNotIn("data", result)
                if expected == "HEADER_ERROR":
                    self.assertEqual(result["header_code"], 9)
                if expected == "WRAPPER_ERROR":
                    self.assertEqual(result["wrapper_code"], -7)

    def test_wrapper_octets(self):
        for data in (STATUS, bytearray(STATUS), list(STATUS), tuple(bytes((v,)) for v in STATUS)):
            client = rpc.RosRpcClient(lambda *_: response(data=data))
            self.assertEqual(client.call(rpc.GET_MOTION_STATUS)["data"], STATUS)
        for data in (1, None, [True], [256], [-1], [b""], [STATUS], [b"\x0a", 0],
                     b"x" * (rpc.MAX_WIRE_BYTES + 1)):
            client = rpc.RosRpcClient(lambda *_: response(data=data))
            self.assertEqual(client.call(rpc.GET_MOTION_STATUS)["error"], "INVALID_PROTOBUF")

    def test_no_ros_import_for_rejected_calls_and_structured_unavailable(self):
        with patch.dict(sys.modules, {"rclpy": None, "ros2_plugin_proto": None}):
            with rpc.RosRpcClient() as client:
                self.assertEqual(client.call(rpc.PLAYER_MOTION)["error"], "WRITE_DISABLED")
                self.assertEqual(client.call(rpc.GET_MOTION_STATUS)["error"], "ROS_UNAVAILABLE")

    def test_invalid_timeout_never_dispatched(self):
        for timeout in (0, -1, math.nan, math.inf, True, "1", 31, 2**1024):
            client = rpc.RosRpcClient(self.transport, timeout_sec=timeout)
            self.assertEqual(client.call(rpc.GET_MOTION_STATUS)["error"], "INVALID_TIMEOUT")
        self.assertFalse(self.calls)

    def test_transport_errors_are_sanitized(self):
        for exc, expected in ((TimeoutError("private"), "RPC_TIMEOUT"), (OSError("private"), "RPC_ERROR")):
            def fail(*args):
                raise exc

            result = rpc.RosRpcClient(fail).call(rpc.GET_MOTION_STATUS)
            self.assertEqual(result, {"ok": False, "error": expected})

    def test_blocked_transport_times_out_without_duplicate_dispatch(self):
        release = Event()

        def blocked(*args):
            self.calls.append(args)
            release.wait(3)
            return response()

        client = rpc.RosRpcClient(blocked, allow_write=True)
        start = monotonic()
        try:
            result = client.call(rpc.PLAYER_MOTION, b"\x10\x05", timeout_sec=.1)
            self.assertLess(monotonic() - start, 1)
            self.assertEqual(result["error"], "RPC_TIMEOUT")
            self.assertEqual(client.call(rpc.PLAYER_MOTION, b"\x10\x05")["error"], "RPC_BUSY")
            self.assertEqual(len(self.calls), 1)
        finally:
            release.set()
            client.close()

    def test_closed_client_never_reopens(self):
        client = rpc.RosRpcClient(self.transport)
        client.close()
        client.close()
        self.assertEqual(client.call(rpc.GET_MOTION_STATUS)["error"], "CLIENT_CLOSED")
        self.assertFalse(self.calls)


class NativeAdapterTest(unittest.TestCase):
    """Run the production ROS adapter against a minimal in-memory Jazzy API."""

    def setUp(self):
        self.context = Mock()
        self.executor = Mock()
        self.node = Mock()
        self.client = self.node.create_client.return_value
        self.client.service_is_ready.return_value = True
        self.create_node = Mock(return_value=self.node)
        self.wrapper = SimpleNamespace(Request=SimpleNamespace)
        modules = {
            "rclpy": SimpleNamespace(create_node=self.create_node),
            "rclpy.context": SimpleNamespace(Context=lambda: self.context),
            "rclpy.executors": SimpleNamespace(SingleThreadedExecutor=lambda context: self.executor),
            "ros2_plugin_proto.srv": SimpleNamespace(RosRpcWrapper=self.wrapper),
        }
        self.enterContext(patch.dict(sys.modules, modules))

    @staticmethod
    def future(done=True):
        future = Mock()
        future.done.return_value = done
        future.result.return_value = response()
        return future

    def test_native_request_reuse_and_context_cleanup(self):
        self.client.call_async.side_effect = [self.future(), self.future()]
        with rpc.RosRpcClient() as client:
            for _ in range(2):
                self.assertEqual(client.call(rpc.GET_MOTION_STATUS)["data"], STATUS)
        self.context.init.assert_called_once_with(args=[], initialize_logging=False)
        self.assertIs(self.create_node.call_args.kwargs["context"], self.context)
        self.assertFalse(self.create_node.call_args.kwargs["use_global_arguments"])
        self.node.create_client.assert_called_once_with(self.wrapper, rpc.GET_MOTION_STATUS)
        request = self.client.call_async.call_args.args[0]
        self.assertEqual(vars(request), {"serialization_type": "pb", "context": [], "data": []})
        self.executor.remove_node.assert_called_once_with(self.node)
        self.executor.shutdown.assert_called_once_with()
        self.node.destroy_node.assert_called_once_with()
        self.context.shutdown.assert_called_once_with()

    def test_cold_read_retries_once_and_removes_lost_future(self):
        lost = self.future(False)
        self.client.call_async.side_effect = [lost, self.future()]
        with rpc.RosRpcClient(timeout_sec=1) as client:
            self.assertTrue(client.call(rpc.GET_MOTION_LIST)["ok"])
        self.client.remove_pending_request.assert_called_once_with(lost)
        lost.cancel.assert_called_once_with()
        waits = self.executor.spin_until_future_complete.call_args_list
        self.assertEqual(len(waits), 2)
        self.assertTrue(0 < waits[0].kwargs["timeout_sec"] <= .5)
        self.assertTrue(0 < waits[1].kwargs["timeout_sec"] <= 1)

    def test_cold_motion_status_does_not_double_poll_on_timeout(self):
        lost = self.future(False)
        self.client.call_async.return_value = lost
        with rpc.RosRpcClient() as client:
            self.assertEqual(client.call(rpc.GET_MOTION_STATUS)["error"], "RPC_TIMEOUT")
        self.client.call_async.assert_called_once()
        self.client.remove_pending_request.assert_called_once_with(lost)

    def test_read_retry_exhausted(self):
        first, second = self.future(False), self.future(False)
        self.client.call_async.side_effect = [first, second]
        with rpc.RosRpcClient() as client:
            self.assertEqual(client.call(rpc.GET_MOTION_LIST)["error"], "RPC_TIMEOUT")
        self.assertEqual(self.client.remove_pending_request.call_args_list, [call(first), call(second)])
        first.cancel.assert_called_once_with()
        second.cancel.assert_called_once_with()

    def test_unavailable_service_never_called(self):
        self.client.service_is_ready.return_value = False
        with rpc.RosRpcClient(timeout_sec=.2) as client:
            self.assertEqual(client.call(rpc.GET_EMOTICON_LIST)["error"], "SERVICE_UNAVAILABLE")
        self.client.call_async.assert_not_called()

    def test_native_write_guard_rechecked_after_discovery(self):
        order = []
        self.client.service_is_ready.side_effect = lambda: order.append("ready") or True
        guard = lambda: order.append("guard") or False
        with rpc.RosRpcClient(allow_write=True, write_guard=guard) as client:
            result = client.call(rpc.PLAYER_MOTION, rpc.encode_motion_request(5))
        self.assertEqual(result["error"], "WRITE_DISABLED")
        self.assertEqual(order, ["ready", "guard"])
        self.client.call_async.assert_not_called()

    def test_missing_native_library_is_unavailable_before_any_send(self):
        self.context.init.side_effect = OSError("private")
        with rpc.RosRpcClient(allow_write=True) as client:
            result = client.call(rpc.PLAYER_EMOTICON, rpc.encode_emoticon_request(3))
        self.assertEqual(result, {"ok": False, "error": "ROS_UNAVAILABLE"})
        self.client.call_async.assert_not_called()

    def test_timed_out_write_is_never_retried(self):
        lost = self.future(False)
        self.client.call_async.return_value = lost
        with rpc.RosRpcClient(allow_write=True) as client:
            result = client.call(rpc.PLAYER_EMOTICON, rpc.encode_emoticon_request(11, True))
        self.assertEqual(result["error"], "RPC_TIMEOUT")
        self.client.call_async.assert_called_once_with(
            SimpleNamespace(serialization_type="pb", context=[], data=[b"\x10", b"\x0b", b"\x18", b"\x01"]))
        self.client.remove_pending_request.assert_called_once_with(lost)
        lost.cancel.assert_called_once_with()

    def test_late_initialization_cannot_send_after_timeout_or_outlive_close(self):
        gate = Event()
        started = Event()

        def cold_init(**kwargs):
            started.set()
            gate.wait(2)

        self.context.init.side_effect = cold_init
        with rpc.RosRpcClient(allow_write=True, timeout_sec=.1) as client:
            try:
                result = client.call(rpc.PLAYER_MOTION, rpc.encode_motion_request(5))
                self.assertTrue(started.is_set())
                self.assertEqual(result["error"], "RPC_TIMEOUT")
            finally:
                gate.set()
        self.client.call_async.assert_not_called()
        self.node.destroy_node.assert_called_once_with()
        self.context.shutdown.assert_called_once_with()

    def test_motion_command_encode_decode_and_allowlist(self):
        req = rpc.encode_motion_command_request("见面招手.db", rpc.MC_STATUS_START)
        fields = rpc.decode_wire_fields(req)
        self.assertEqual(fields, {1: [b""], 2: ["见面招手.db".encode("utf-8")], 4: [rpc.MC_STATUS_START]})
        req_stop = rpc.encode_motion_command_request("见面招手.db", rpc.MC_STATUS_STOP, 1200)
        self.assertEqual(rpc.decode_wire_fields(req_stop), {
            1: [b""], 2: ["见面招手.db".encode("utf-8")], 3: [1200], 4: [rpc.MC_STATUS_STOP],
        })
        self.assertTrue(rpc.is_allowed_write_payload(rpc.SEND_MOTION_COMMAND, req, "见面招手.db"))
        self.assertTrue(rpc.is_allowed_write_payload(rpc.SEND_MOTION_COMMAND, req_stop, "见面招手.db"))
        self.assertFalse(rpc.is_allowed_write_payload(rpc.SEND_MOTION_COMMAND, req, "摊手.db"))
        self.assertFalse(rpc.is_allowed_write_payload(rpc.SEND_MOTION_COMMAND, req, 123))
        for bad_id in ("", "  bad", "bad\n", 123):
            with self.subTest(bad_id=bad_id), self.assertRaises(ValueError):
                rpc.encode_motion_command_request(bad_id, rpc.MC_STATUS_START)
        for bad_status in (rpc.MC_STATUS_IDLE, rpc.MC_STATUS_OPERATING, rpc.MC_STATUS_PAUSE, 9):
            with self.subTest(bad_status=bad_status), self.assertRaises(ValueError):
                rpc.encode_motion_command_request("见面招手.db", bad_status)
        status_raw = b"\x0a\x00\x10\xe8\x07\x18\x02\x20\x01" + rpc.encode_string(5, "见面招手.db")
        self.assertEqual(rpc.decode_motion_status_response(status_raw), {
            "time_to_end_ms": 1000,
            "status": rpc.MC_STATUS_OPERATING,
            "is_neck_enable": True,
            "motion_id": "见面招手.db",
        })
        self.assertTrue(rpc._is_stop_motion_command(rpc.SEND_MOTION_COMMAND, [bytes((b,)) for b in req_stop]))
        self.assertFalse(rpc._is_stop_motion_command(rpc.SEND_MOTION_COMMAND, [bytes((b,)) for b in req]))

    def test_stop_motion_command_bypasses_write_guard(self):
        order = []
        self.client.service_is_ready.side_effect = lambda: order.append("ready") or True
        fut = self.future(True)
        fut.result.return_value = response(b"\x0a\x00")
        self.client.call_async.return_value = fut
        guard = lambda: order.append("guard") or False
        stop_req = rpc.encode_motion_command_request("见面招手.db", rpc.MC_STATUS_STOP)
        with rpc.RosRpcClient(allow_write=True, write_guard=guard) as client:
            result = client.call(rpc.SEND_MOTION_COMMAND, stop_req)
        self.assertTrue(result["ok"])
        self.assertEqual(order, ["ready"])
        self.client.call_async.assert_called_once()

    def test_partial_initialization_releases_context(self):
        self.create_node.side_effect = RuntimeError("unavailable")
        with rpc.RosRpcClient() as client:
            self.assertEqual(client.call(rpc.GET_MOTION_STATUS)["error"], "RPC_ERROR")
        self.context.shutdown.assert_called_once_with()
        self.client.call_async.assert_not_called()
