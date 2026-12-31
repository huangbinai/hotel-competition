"""A3-Ultra V3.3 AimRT ROS RPCs. Importing this module opens no ROS context.

Use one RosRpcClient per bridge and close it on shutdown. A successful RPC
confirms the wrapper and protobuf header only. Playback completion, resource
authorization, lease and safety checks remain the bridge's responsibility.
"""

from __future__ import annotations

from contextlib import ExitStack
from dataclasses import dataclass, field
import logging
from threading import Event, Lock, Thread
from time import monotonic
from uuid import uuid4


GET_EMOTICON_LIST = "/aimdk_2Eprotocol_2ERcEmoticonPlayerService/GetEmoticonList"
GET_MOTION_LIST = "/aimdk_2Eprotocol_2ERcMotionPlayerService/GetMotionList"
GET_MOTION_STATUS = "/aimdk_2Eprotocol_2EMotionCommandService/GetMotionStatus"
PLAYER_EMOTICON = "/aimdk_2Eprotocol_2ERcEmoticonPlayerService/PlayerEmoticon"
PLAYER_MOTION = "/aimdk_2Eprotocol_2ERcMotionPlayerService/PlayerMotion"
SEND_MOTION_COMMAND = "/aimdk_2Eprotocol_2EMotionCommandService/SendMotionCommand"
MC_STATUS_IDLE = 0
MC_STATUS_START = 1
MC_STATUS_OPERATING = 2
MC_STATUS_PAUSE = 3
MC_STATUS_STOP = 4
_MC_ALLOWED_STATUSES = frozenset((MC_STATUS_START, MC_STATUS_STOP))
READ_SERVICES = frozenset((GET_EMOTICON_LIST, GET_MOTION_LIST, GET_MOTION_STATUS))
WRITE_SERVICES = frozenset((PLAYER_EMOTICON, PLAYER_MOTION, SEND_MOTION_COMMAND))
_SERVICES = READ_SERVICES | WRITE_SERVICES
MAX_WIRE_BYTES = 1 << 20
MAX_FIELDS = 4096
WireFields = dict[int, list[int | bytes]]


def _varint(value: int) -> bytes:
    if type(value) is not int or not 0 <= value < 1 << 64:
        raise ValueError("expected uint64")
    buf = bytearray()
    while value >= 128:
        buf.append((value & 127) | 128)
        value >>= 7
    buf.append(value)
    return bytes(buf)


def _read_varint(raw: bytes, pos: int) -> tuple[int, int]:
    value = 0
    for shift in range(0, 64, 7):
        if pos >= len(raw):
            raise ValueError("truncated varint")
        octet = raw[pos]
        pos += 1
        if shift == 63 and octet > 1:
            raise ValueError("varint overflow")
        value |= (octet & 127) << shift
        if octet < 128:
            if shift and octet == 0:
                raise ValueError("overlong varint")
            return value, pos
    raise ValueError("invalid varint")


def _valid_number(number: int) -> bool:
    return type(number) is int and 1 <= number < 1 << 29 and not 19000 <= number <= 19999


def encode_string(number: int, value: str) -> bytes:
    """Encode a single UTF-8 string field, with a byte length prefix."""
    if not _valid_number(number) or type(value) is not str or len(value) > MAX_WIRE_BYTES:
        raise ValueError("invalid string field")
    raw = value.encode("utf-8")
    prefix = _varint(number << 3 | 2) + _varint(len(raw))
    if len(prefix) + len(raw) > MAX_WIRE_BYTES:
        raise ValueError("field too large")
    return prefix + raw


def _player_id(value: int) -> bytes:
    # Both RcPlayer*Request descriptors reserve field 1 for RequestHeader.
    if type(value) is not int or not 0 <= value < 1 << 32:
        raise ValueError("expected uint32")
    return b"\x10" + _varint(value)


def encode_emoticon_request(emoticon_id: int, is_need_data: bool = False) -> bytes:
    if type(is_need_data) is not bool:
        raise ValueError("expected bool")
    return _player_id(emoticon_id) + (b"\x18\x01" if is_need_data else b"")


def encode_motion_request(motion_id: int) -> bytes:
    return _player_id(motion_id)


def encode_motion_command_request(motion_id: str, status: int, time_to_end_ms: int = 0) -> bytes:
    """Encode MotionCommandService/SendMotionCommand request.

    Schema verified from libaimdk_protocol_hera_client_control_type_support.so:
      1: header (RequestHeader), 2: motion_id (string),
      3: time_to_end_ms (int64), 4: status (MotionCommandStatus).
    """
    if (type(motion_id) is not str or not motion_id or len(motion_id.encode("utf-8")) > 256
            or motion_id != motion_id.strip() or any(ord(ch) < 32 for ch in motion_id)):
        raise ValueError("invalid motion_id")
    if type(status) is not int or status not in _MC_ALLOWED_STATUSES:
        raise ValueError("invalid motion command status")
    if type(time_to_end_ms) is not int or not 0 <= time_to_end_ms < 1 << 63:
        raise ValueError("invalid time_to_end_ms")
    body = b"\x0a\x00" + encode_string(2, motion_id)
    if time_to_end_ms > 0:
        body += b"\x18" + _varint(time_to_end_ms)
    body += b"\x20" + _varint(status)
    return body


def encode_empty() -> bytes:
    return b""


def decode_wire_fields(raw: bytes) -> WireFields:
    """Decode one level of VARINT and LEN fields, preserving repeated values.

    LEN values stay bytes. Decode known text with .decode("utf-8") and pass
    known submessages back to this function. Never guess a nested schema.
    """
    if type(raw) is not bytes or len(raw) > MAX_WIRE_BYTES:
        raise ValueError("invalid wire payload")
    fields: WireFields = {}
    pos = count = 0
    while pos < len(raw):
        count += 1
        if count > MAX_FIELDS:
            raise ValueError("too many fields")
        tag, pos = _read_varint(raw, pos)
        number, wire = divmod(tag, 8)
        if not _valid_number(number):
            raise ValueError("invalid field number")
        if wire == 0:
            value, pos = _read_varint(raw, pos)
        elif wire == 2:
            size, pos = _read_varint(raw, pos)
            if size > len(raw) - pos:
                raise ValueError("truncated field")
            value = raw[pos:pos + size]
            pos += size
        else:
            raise ValueError("unsupported wire type")
        fields.setdefault(number, []).append(value)
    return fields


def decode_header_code(raw: bytes) -> int:
    """ResponseHeader is field 1. Proto3 omits its uint64 code when zero."""
    headers = decode_wire_fields(raw).get(1, [])
    if len(headers) != 1 or type(headers[0]) is not bytes:
        raise ValueError("missing or ambiguous response header")
    header = decode_wire_fields(headers[0])
    codes = header.get(1, [0])
    if len(codes) != 1 or type(codes[0]) is not int:
        raise ValueError("invalid header code")
    for number in (2, 3, 4, 5):
        if number not in header:
            continue
        values = header[number]
        if len(values) != 1 or type(values[0]) is not bytes:
            raise ValueError("invalid response header")
        if number == 3:
            decode_wire_fields(values[0])  # Timestamp submessage
        else:
            values[0].decode("utf-8")  # msg, trace_id, domin
    return codes[0]


def decode_motion_status(raw: bytes) -> int:
    """Preserve the observed field 4 verbatim. Absence is not a state."""
    if decode_header_code(raw) != 0:
        raise ValueError("unsuccessful motion status")
    values = decode_wire_fields(raw).get(4, [])
    if len(values) != 1 or type(values[0]) is not int:
        raise ValueError("invalid motion status")
    return values[0]


def decode_motion_status_response(raw: bytes) -> dict:
    """Decode MotionCommandService/GetMotionStatus MotionCommandResponse.

    Fields: 1 header, 2 time_to_end_ms (int64), 3 status (enum),
            4 is_neck_enable (bool), 5 motion_id (string).
    """
    if decode_header_code(raw) != 0:
        raise ValueError("unsuccessful motion status")
    fields = decode_wire_fields(raw)
    t_vals = fields.get(2, [0])
    s_vals = fields.get(3, [0])
    n_vals = fields.get(4, [0])
    m_vals = fields.get(5, [b""])
    if (len(t_vals) != 1 or type(t_vals[0]) is not int
            or len(s_vals) != 1 or type(s_vals[0]) is not int
            or len(n_vals) != 1 or type(n_vals[0]) is not int
            or len(m_vals) != 1 or type(m_vals[0]) is not bytes):
        raise ValueError("invalid motion status response")
    status = s_vals[0]
    if status not in (MC_STATUS_IDLE, MC_STATUS_START, MC_STATUS_OPERATING, MC_STATUS_PAUSE, MC_STATUS_STOP):
        raise ValueError("unknown motion status enum")
    return {
        "time_to_end_ms": t_vals[0],
        "status": status,
        "is_neck_enable": bool(n_vals[0]),
        "motion_id": m_vals[0].decode("utf-8"),
    }


def is_allowed_write_payload(service: str, payload: bytes, resource: str | int | None = None) -> bool:
    """Validate that a write RPC payload matches the allowlisted schema and optional resource."""
    if service not in WRITE_SERVICES or type(payload) is not bytes:
        return False
    try:
        if service == SEND_MOTION_COMMAND:
            fields = decode_wire_fields(payload)
            if set(fields) - {1, 2, 3, 4}:
                return False
            header = fields.get(1, [None])
            motion_vals = fields.get(2, [None])
            status_vals = fields.get(4, [None])
            time_vals = fields.get(3, [0])
            if (len(header) != 1 or header[0] != b""
                    or len(motion_vals) != 1 or type(motion_vals[0]) is not bytes
                    or len(status_vals) != 1 or type(status_vals[0]) is not int
                    or len(time_vals) != 1 or type(time_vals[0]) is not int):
                return False
            motion_id = motion_vals[0].decode("utf-8")
            status = status_vals[0]
            time_to_end_ms = time_vals[0]
            if resource is not None and (type(resource) is not str or motion_id != resource):
                return False
            return payload == encode_motion_command_request(motion_id, status, time_to_end_ms)
        if not 2 <= len(payload) <= 8:
            return False
        fields = decode_wire_fields(payload)
        parsed = fields.get(2, [None])[0]
        if type(parsed) is not int or parsed == 0:
            return False
        if resource is not None and (type(resource) is not int or parsed != resource):
            return False
        if service == PLAYER_EMOTICON:
            return payload == encode_emoticon_request(parsed, 3 in fields)
        return service == PLAYER_MOTION and payload == encode_motion_request(parsed)
    except (ValueError, UnicodeDecodeError):
        return False


def _is_stop_motion_command(service: str, data) -> bool:
    if service != SEND_MOTION_COMMAND:
        return False
    try:
        raw = wrapper_octets(data)
        if not is_allowed_write_payload(service, raw):
            return False
        return decode_wire_fields(raw).get(4, [None])[0] == MC_STATUS_STOP
    except ValueError:
        return False


def _valid_request(service: str, payload: bytes) -> bool:
    if type(payload) is not bytes:
        return False
    if service in READ_SERVICES:
        return payload == b""
    return is_allowed_write_payload(service, payload)


def wrapper_octets(data) -> bytes:
    if not isinstance(data, (bytes, bytearray, list, tuple)) or len(data) > MAX_WIRE_BYTES:
        raise ValueError("invalid wrapper data")
    if isinstance(data, (bytes, bytearray)):
        return bytes(data)
    # Jazzy sequence<octet> uses a list of single-byte bytes objects.
    if all(type(v) is bytes and len(v) == 1 for v in data):
        return b"".join(data)
    if all(type(v) is int and 0 <= v <= 255 for v in data):
        return bytes(data)
    raise ValueError("invalid octet sequence")


def _failure(error: str, **details) -> dict:
    return {"ok": False, "error": error, **details}


def _decode_response(response) -> dict:
    code = getattr(response, "code", None)
    if type(code) is not int or not -(1 << 63) <= code < 1 << 63:
        return _failure("INVALID_WRAPPER")
    if code != 0:
        return _failure("WRAPPER_ERROR", wrapper_code=code)
    if getattr(response, "serialization_type", None) != "pb":
        return _failure("INVALID_SERIALIZATION")
    try:
        raw = wrapper_octets(getattr(response, "data", None))
        header_code = decode_header_code(raw)
    except ValueError:
        return _failure("INVALID_PROTOBUF")
    if header_code != 0:
        return _failure("HEADER_ERROR", wrapper_code=code, header_code=header_code)
    return dict(ok=True, error=None, wrapper_code=code, header_code=header_code,
                serialization_type="pb", data=raw)


@dataclass
class _Request:
    """Mirrors RosRpcWrapper.Request for transports running without ROS."""

    data: list[bytes]
    serialization_type: str = "pb"
    context: list[str] = field(default_factory=list)


class _NotReady(Exception):
    pass


class _WriteBlocked(Exception):
    pass


class _RosTransport:
    def __init__(self, write_guard=None):
        self._stack = ExitStack()
        self._clients = {}
        self._node = None
        self._write_guard = write_guard
        self.closing = Event()

    def _open(self):
        import rclpy
        from rclpy.context import Context
        from rclpy.executors import SingleThreadedExecutor
        from ros2_plugin_proto.srv import RosRpcWrapper

        # Never spin, remap or shut down the bridge's telemetry context.
        with ExitStack() as stack:
            context = Context()
            context.init(args=[], initialize_logging=False)
            stack.callback(context.shutdown)
            node = rclpy.create_node("hotel_rpc_" + uuid4().hex, context=context,
                                     use_global_arguments=False, enable_rosout=False,
                                     start_parameter_services=False)
            stack.callback(node.destroy_node)
            executor = SingleThreadedExecutor(context=context)
            stack.callback(executor.shutdown)
            executor.add_node(node)
            stack.callback(executor.remove_node, node)
            self._wrapper, self._node, self._executor = RosRpcWrapper, node, executor
            self._stack = stack.pop_all()

    def __call__(self, service: str, request: _Request, timeout_sec: float):
        deadline = monotonic() + timeout_sec
        if self._node is None:
            try:
                self._open()
            except OSError as exc:
                raise ImportError("ROS runtime unavailable") from exc
        first = service not in self._clients
        if first:
            self._clients[service] = self._node.create_client(self._wrapper, service)
        client = self._clients[service]
        # Leave time for the response. Graph metadata can include client-only names.
        now = monotonic()
        discover_until = now + max(0, deadline - now) * .8
        while not client.service_is_ready():
            remaining = discover_until - monotonic()
            if remaining <= 0:
                raise _NotReady
            if self.closing.wait(min(.02, remaining)):
                raise TimeoutError
        message = self._wrapper.Request(serialization_type=request.serialization_type,
                                        context=request.context, data=request.data)
        # On the HDU, the first read can lose its reply just after DDS discovery.
        # Retry only catalogue reads. Status observations have a fixed poll budget.
        attempts = 2 if first and service in (GET_EMOTICON_LIST, GET_MOTION_LIST) else 1
        for left in range(attempts, 0, -1):
            # Discovery can outlast a lease, a clearance sample or a stop.
            # Never let write_guard suppress an emergency/cancel STOP command.
            if (service in WRITE_SERVICES and self._write_guard is not None
                    and not _is_stop_motion_command(service, request.data)
                    and not self._write_guard()):
                raise _WriteBlocked
            if self.closing.is_set() or monotonic() >= deadline:
                raise TimeoutError
            future = client.call_async(message)
            try:
                remaining = max(0, deadline - monotonic())
                wait = min(.5, remaining / 2) if left == 2 else remaining
                slice_deadline = monotonic() + wait
                while not self.closing.is_set() and not future.done():
                    step = min(0.05, slice_deadline - monotonic())
                    if step <= 0:
                        break
                    self._executor.spin_until_future_complete(future, timeout_sec=step)
                if future.done():
                    return future.result()
            finally:
                if not future.done():
                    client.remove_pending_request(future)
                    future.cancel()
        raise TimeoutError

    def close(self):
        self._stack.close()


class RosRpcClient:
    """One native write at a time, with an independent motion status reader.
    Inject transport(service, request, timeout_sec)
    returning a RosRpcWrapper.Response-shaped object for offline tests.

    call() returns a dict with ok/error, plus data (bytes) and both codes on
    success. Do not forward raw protobuf data to HTTP clients or logs.
    """

    def __init__(self, transport=None, *, allow_write: bool = False, timeout_sec: float = 3.0,
                 write_guard=None):
        self._owns_transport = transport is None
        self._transport = _RosTransport(write_guard) if transport is None else transport
        # Native executors cannot be spun concurrently. Isolate the status
        # reader so an emergency STOP never gets RPC_BUSY from a status poll.
        # Injected single-flight transports keep their existing contract.
        self._status_transport = _RosTransport() if self._owns_transport else None
        self._allow_write = allow_write is True
        self._timeout = timeout_sec
        self._lock = Lock()
        self._closed = False
        self._worker = None
        self._status_worker = None

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def close(self):
        with self._lock:
            if self._closed:
                return
            self._closed = True
            worker = self._worker
            status_worker = self._status_worker
        if self._owns_transport:
            # A caller can time out while native ROS code is still unwinding.
            # Finish that work before destroying the node or exiting Python.
            self._transport.closing.set()
            self._status_transport.closing.set()
            if worker is not None:
                worker.join(timeout=2.0)
            if status_worker is not None:
                status_worker.join(timeout=2.0)
            try:
                if worker is None or not worker.is_alive():
                    self._transport.close()
                else:
                    logging.warning("ros_rpc_worker_still_alive_on_close")
            finally:
                if status_worker is None or not status_worker.is_alive():
                    self._status_transport.close()
                else:
                    logging.warning("ros_rpc_status_worker_still_alive_on_close")

    def call(self, service: str, payload: bytes = b"", *, timeout_sec: float | None = None) -> dict:
        if type(service) is not str or service not in _SERVICES:
            return _failure("SERVICE_NOT_ALLOWED")
        if service in WRITE_SERVICES and not self._allow_write:
            return _failure("WRITE_DISABLED")
        if not _valid_request(service, payload):
            return _failure("INVALID_REQUEST")
        timeout = self._timeout if timeout_sec is None else timeout_sec
        if type(timeout) not in (float, int) or not 0 < timeout <= 30:
            return _failure("INVALID_TIMEOUT")
        deadline = monotonic() + timeout
        reading_status = service == GET_MOTION_STATUS and self._status_transport is not None
        transport = self._status_transport if reading_status else self._transport
        # Bound cold imports and blocked transports too. Never queue a write for
        # later dispatch or retry one whose result is unknown after timeout.
        result = _failure("RPC_ERROR")

        def invoke():
            nonlocal result
            try:
                request = _Request([bytes((v,)) for v in payload])
                remaining = deadline - monotonic()
                if remaining <= 0:
                    raise TimeoutError
                result = _decode_response(transport(service, request, remaining))
            except _NotReady:
                result = _failure("SERVICE_UNAVAILABLE")
            except _WriteBlocked:
                result = _failure("WRITE_DISABLED")
            except TimeoutError:
                result = _failure("RPC_TIMEOUT")
            except ImportError:
                result = _failure("ROS_UNAVAILABLE")
            except Exception:
                logging.exception("native_ros_rpc_failed service=%s", service)
                result = _failure("RPC_ERROR")

        with self._lock:
            if self._closed:
                return _failure("CLIENT_CLOSED")
            active = self._status_worker if reading_status else self._worker
            if active is not None and active.is_alive():
                return _failure("RPC_BUSY")
            worker = Thread(target=invoke, name="hotel-ros-rpc", daemon=not self._owns_transport)
            try:
                worker.start()
            except RuntimeError:
                logging.exception("native_ros_worker_start_failed service=%s", service)
                return _failure("RPC_ERROR")
            if reading_status:
                self._status_worker = worker
            else:
                self._worker = worker
        worker.join(max(0, deadline - monotonic()))
        if worker.is_alive():
            return _failure("RPC_TIMEOUT")
        return result
