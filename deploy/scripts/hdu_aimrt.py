"""Short-lived HDU decoder. No ROS imports, network access or device commands.

Only the two reviewed AimRT type support libraries are loaded. Their public C
interfaces are defined in aimrt_module_c_interface/util/{type_support,buffer}_base.h.
The observer passes bounded packets through a private pipe, never over SSH.
"""

import ctypes as c
import hashlib
import json
from pathlib import Path
import sys


LIBRARIES = {
    "hal_bms_channel": ("pb:aimdk.protocol.BmsStateChannel",
                        "d7746a9c09e9ec9db5816839521f2975b7ea6f7386a982306b8d82e9e200ad49"),
    "hal_state_channel": ("pb:aimdk.protocol.EmergencyStateChannel",
                          "752ee935912dc45d93ebc590c8bd33b28c6a8608969951ab4661b09b04a434d6"),
}
LIMIT = 65536
P, N, Fn = c.c_void_p, c.c_size_t, c.CFUNCTYPE


class View(c.Structure):
    _fields_ = [("data", P), ("size", N)]

    def text(self):
        if not self.data or not 0 < self.size < 256:
            raise ValueError("invalid type name")
        return c.string_at(self.data, self.size).decode("ascii")


class Buffers(c.Structure):
    _fields_ = [("data", c.POINTER(View)), ("size", N), ("capacity", N)]


class Allocator(c.Structure):
    _fields_ = [("reserve", P), ("allocate", P), ("release", P), ("impl", P)]


class Support(c.Structure):
    _fields_ = [
        ("name", Fn(View, P)), ("create", Fn(P, P)), ("destroy", Fn(None, P, P)),
        ("copy", P), ("move", P),
        ("serialize", Fn(c.c_bool, P, View, P, c.POINTER(Allocator), c.POINTER(Buffers))),
        ("deserialize", Fn(c.c_bool, P, View, View, P)),
        ("format_count", Fn(N, P)), ("formats", Fn(c.POINTER(View), P)), ("custom", P), ("impl", P),
    ]


def load(package):
    expected, digest = LIBRARIES[package]
    path = Path("/agibot/software/v0/bin") / f"libaimdk_protocol_{package}_type_support.so"
    with path.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != digest:
            raise ValueError("unreviewed library")
    lib = c.CDLL(str(path))
    count, entries = lib.AimRTDynlibGetTypeSupportArrayLength, lib.AimRTDynlibGetTypeSupportArray
    count.argtypes, count.restype = [], N
    entries.argtypes, entries.restype = [], c.POINTER(c.POINTER(Support))
    length, array = count(), entries()
    if not 1 <= length <= 128:
        raise ValueError("type count")
    matches = []
    for i in range(length):
        item = array[i].contents
        if item.name(item.impl).text() == expected:
            matches.append(item)
    support, = matches
    n = support.format_count(support.impl)
    formats = support.formats(support.impl)
    if not 1 <= n <= 10 or not {"pb", "json"} <= {formats[i].text() for i in range(n)}:
        raise ValueError("serialization formats")
    support.library = lib  # Keep the native callbacks alive for the whole window.
    return support


def convert(support, raw, *, encode=False):
    """One fixed-capacity output buffer. Refuse oversized or multi-buffer results."""
    import _cffi_backend as ffi

    if not 0 < len(raw) <= LIMIT:
        raise ValueError("packet length")
    # ctypes does not support callbacks returning a C struct by value.
    pointer = ffi.new_pointer_type(ffi.new_void_type())
    size = ffi.new_primitive_type("size_t")
    buffer_type = ffi.new_struct_type("struct aimrt_buffer_t")
    ffi.complete_struct_or_union(buffer_type, [("data", pointer), ("len", size)])
    callback = ffi.new_function_type((pointer, pointer, size), buffer_type, False)
    memory = c.create_string_buffer(LIMIT)
    view = View(c.addressof(memory), 0)
    output = Buffers(c.pointer(view), 0, 1)

    def allocate(_impl, array, length):
        if int(ffi.cast(size, array)) != c.addressof(output) or output.size or not 0 < length <= LIMIT:
            return ffi.cast(pointer, 0), 0
        output.size, view.size = 1, length
        return ffi.cast(pointer, c.addressof(memory)), length

    def release(_impl, array):
        array[0] = Buffers()

    alloc = ffi.callback(callback, allocate)
    reserve = Fn(c.c_bool, P, c.POINTER(Buffers), N)(lambda _, __, n: n <= 1)
    free = Fn(None, P, c.POINTER(Buffers))(release)
    allocator = Allocator(c.cast(reserve, P), int(ffi.cast(size, alloc)), c.cast(free, P), None)
    source = c.create_string_buffer(raw)
    part = View(c.addressof(source), len(raw))
    pb, text = c.create_string_buffer(b"pb"), c.create_string_buffer(b"json")
    src, dst = View(c.addressof(pb), 2), View(c.addressof(text), 4)
    if encode:
        src, dst = dst, src
    impl = support.impl
    message = support.create(impl)
    if not message:
        raise ValueError("message creation")
    try:
        if not support.deserialize(impl, src, View(c.addressof(part), 1), message):
            raise ValueError("decode")
        if not support.serialize(impl, dst, message, c.byref(allocator), c.byref(output)):
            raise ValueError("encode")
        if output.size != 1 or not 0 < view.size <= LIMIT or view.data != c.addressof(memory):
            raise ValueError("output bounds")
        data = memory.raw[:view.size]
        return data if encode else json.loads(data)
    finally:
        support.destroy(impl, message)


def controls(bms, emergency):
    """Only in-memory codec checks. These messages are never published."""
    def roundtrip(binding, value):
        return convert(binding, convert(binding, json.dumps(value).encode(), encode=True))

    empty = roundtrip(bms, {"bms_datas": [{}, {}]})["bms_datas"]
    for slot in empty:
        if (slot.get("charge") != 0 or slot.get("current") != 0
                or slot.get("bms_state") != "BatteryStatus_NotPulgin"
                or slot.get("abnormal_state") != "PowerAbnormalStatus_NORMAL"
                or slot.get("charger_state") != "ChargerNotPulgin"
                or slot.get("power_supply_status") == "PowerSupplyStatus_CHARGING"):
            raise ValueError("battery defaults")
    test = roundtrip(bms, {"bms_datas": [{"charge": 41}, {"charge": 83}]})
    if len(empty) != 2 or [s["charge"] for s in test["bms_datas"]] != [41, 83]:
        raise ValueError("battery control")
    default = roundtrip(emergency, {"data": {}})["data"]
    marked = roundtrip(emergency, {"data": {"wired_emergency_stop": True}})["data"]
    if default.get("active") is not False or marked.get("wired_emergency_stop") is not True:
        raise ValueError("emergency control")


def slot_reading(pack):
    # Defaults from an empty proto cannot establish a disconnected or healthy pack.
    connected = pack.get("bms_state") == "BatteryStatus_Connected"
    pct, current = pack.get("charge"), pack.get("current")
    return {
        "connected": True if connected else None,
        "pct": pct if connected and type(pct) is int and 0 < pct <= 100 else None,
        "ma": current if connected and type(current) is int and 0 < abs(current) <= 1000000 else None,
        "plug": True if pack.get("charger_state") == "ChargerConnected" else None,
        "charging": True if pack.get("power_supply_status") == "PowerSupplyStatus_CHARGING" else None,
        "fault": True if pack.get("abnormal_state") not in (None, "PowerAbnormalStatus_NORMAL") else None,
    }


def minimize(battery, emergency, stop_flags, alarm_flags):
    packs, flags = battery["bms_datas"], emergency["data"]
    if type(packs) is not list or len(packs) != 2 or not all(type(p) is dict for p in packs):
        raise ValueError("dual battery")
    for key in ("active", *stop_flags, *alarm_flags):
        if type(flags.get(key)) is not bool:
            raise ValueError("missing or invalid flag")
    stop = flags["active"] or any(flags[k] for k in stop_flags)
    reason = flags.get("reason")
    if not isinstance(reason, str) or not reason:
        raise ValueError("missing reason")
    stop |= reason in ("Reason_ESTOP", "Reason_WIRELESS_ESTOP", "Reason_SOFTWARE_ESTOP")
    return {"slots": [slot_reading(p) for p in packs], "stop": True if stop else None,
            "alarm": True if any(flags[k] for k in alarm_flags) or reason != "Reason_UNDEFINED" else None}


def decode(stop_flags, alarm_flags, stream=False):
    bms, emergency = (load(name) for name in LIBRARIES)
    controls(bms, emergency)

    def reading(pair):
        b, e = pair
        return minimize(convert(bms, bytes.fromhex(b)), convert(emergency, bytes.fromhex(e)),
                        stop_flags, alarm_flags)

    if stream:
        print("READY", flush=True)
        for _ in range(20):
            print(json.dumps(reading(json.loads(sys.stdin.readline(4 * LIMIT + 32)))), flush=True)
        return
    frames = json.load(sys.stdin)
    if len(frames) != 20:
        raise ValueError("incomplete window")
    print(json.dumps([reading(pair) for pair in frames]))
