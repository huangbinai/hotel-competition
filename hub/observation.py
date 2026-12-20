"""Single-window HDU read model. No command transport, DB or event bus."""

from copy import deepcopy
import time

from .config import now_iso_ms


ERROR_CODES = {"kit", "before", "window", "decoder", "environment", "transport", "invalid"}
TF_FRAMES = ("base_link", "pelvis_link")


def integer(value, low, high):
    if type(value) is not int or not low <= value <= high:
        raise ValueError("number")
    return value


def signal(value):
    # A printed default false cannot be used as evidence of a clear condition.
    if value is not None and value is not True:
        raise ValueError("signal")
    return value is True


def guard_summary(value):
    if type(value["passive_running"]) is not bool:
        raise ValueError("guard")
    total = value["alerts"]
    return {"passive_running": value["passive_running"],
            "alerts": None if total is None else integer(total, 0, 65536)}


def slot_summary(records, index, issues):
    charges, currents = [], []
    connections = plugs = status = charging = faults = 0
    for item in records:
        connected = signal(item["connected"])
        connections += connected
        pct, ma = item["pct"], item["ma"]
        if pct is not None:
            charges.append(integer(pct, 1, 100))
        if ma is not None:
            currents.append(integer(ma, -1000000, 1000000))
        if not connected and (pct is not None or ma is not None):
            raise ValueError("unconnected readings")
        plug, active = signal(item["plug"]), signal(item["charging"])
        plugs += plug
        status += active
        charging += bool(connected and plug and active and ma is not None and ma > 0)
        faults += signal(item["fault"])
    if charges and min(charges) <= 20:
        issues.append(f"bms.{index}.low")
    if len(charges) != len(records):
        issues.append(f"bms.{index}.incomplete")
    if faults:
        issues.append(f"bms.{index}.abnormal")
    direction = "unknown"
    if charging == 20:
        direction = "charging"
    elif not status and len(currents) == 20 and max(currents) < 0:
        direction = "discharging"
    if status != charging or (currents and max(currents) > 0 and charging != len(records)):
        issues.append(f"bms.{index}.charging_unconfirmed")
    return {"index": index, "charge_pct": [min(charges), max(charges)] if charges else None,
            "current_ma": [min(currents), max(currents)] if currents else None,
            "connected_samples": connections, "charge_samples": len(charges), "current_samples": len(currents),
            "plug_samples": plugs, "charging_status_samples": status, "charging_samples": charging,
            "direction": direction, "abnormal_observed": True if faults else None}


def summarize(data, *, partial=False):
    report = {"motion_authorized": False, "field_accepted": False, "estop_clear_confirmed": False,
              "capture_complete": False}
    if type(data) is not dict:
        raise ValueError("window")
    for name in ("before", "after"):
        if name in data:
            report[name] = guard_summary(data[name])
    if "error" in data:
        error = data["error"]
        return {**report, "error": error if error in ERROR_CODES else "invalid"}
    if report["before"] != {"passive_running": True, "alerts": 0}:
        raise ValueError("precondition")
    issues = []
    if not partial and report["after"] != report["before"]:
        issues.append("after.unconfirmed")
    frames, times, ages, counts = (data[k] for k in ("frames", "ticks", "ages", "counts"))
    if not all(type(v) is list for v in (frames, times, ages, counts)):
        raise ValueError("shape")
    n = len(frames)
    if not (1 <= n <= 20 if partial else n == 20) or len(times) != n or len(ages) != 2 or len(counts) != 2:
        raise ValueError("length")
    ticks = [integer(t, 0, 2**63 - 1) for t in times]
    steps = [integer(b - a, 400, 750) for a, b in zip(ticks, ticks[1:])]
    for row in ages:
        if type(row) is not list or len(row) != n:
            raise ValueError("age")
        received = [t - integer(age, 0, 1000) for t, age in zip(ticks, row)]
        if received[0] < 0 or any(a >= b for a, b in zip(received, received[1:])):
            raise ValueError("receipt time")
    if any(type(f["slots"]) is not list or len(f["slots"]) != 2 for f in frames):
        raise ValueError("slots")
    slots = [slot_summary([f["slots"][i] for f in frames], i, issues) for i in range(2)]
    if partial:
        for slot in slots:
            slot["direction"] = "unknown"
    stops = sum(signal(f["stop"]) for f in frames)
    alarms = sum(signal(f["alarm"]) for f in frames)
    if stops:
        issues.append("emergency.observed")
    if alarms:
        issues.append("alarm_or_reason.observed")
    return {**report, "capture_complete": not partial, "samples": len(frames), "issues": issues,
            "messages": [integer(count, n, 1000000) for count in counts],
            "max_receipt_age_ms": [max(row) for row in ages], "interval_ms": [min(steps), max(steps)] if steps else None,
            "slots": slots, "estop_observed": True if stops else None,
            "alarm_or_reason_observed": True if alarms else None}


class Observation:
    """Owned by one asyncio loop. A failed or finished window can never restart."""

    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.phase = "waiting"
        self.updated_at = self.received = self.first = None
        self._window = {"frames": [], "ticks": [], "ages": [[], []], "counts": [0, 0]}
        self._tf = {name: [] for name in TF_FRAMES}
        self._report = {"capture_complete": False, "samples": 0, "issues": [],
                        "motion_authorized": False, "field_accepted": False, "estop_clear_confirmed": False}

    def snapshot(self):
        age = None if self.received is None else int((self.clock() - self.received) * 1000)
        if self.phase == "collecting" and (age < 0 or age >= 1500):
            self.fail("transport")
        return {"source": "hdu_readonly", "phase": self.phase, "updated_at": self.updated_at,
                "age_ms": age, "report": deepcopy(self._report)}

    def fail(self, error, guards=None):
        if self.phase in ("ended", "failed"):
            return
        details = summarize({**(guards or {}), "error": error})
        self.phase = "failed"
        self._report.update(details)

    def accept(self, event, *, final=False):
        if self.snapshot()["phase"] not in ("waiting", "collecting"):
            raise ValueError("closed")
        try:
            if type(event) is not dict:
                raise ValueError("invalid event")
            if final:
                self._finish(event)
            else:
                self._append(event)
        except (ValueError, TypeError, KeyError, IndexError, OverflowError):
            self.fail("invalid")
            raise ValueError("invalid observation") from None

    def _append(self, event):
        now, data = self.clock(), self._window
        n = len(data["frames"]) + 1
        if integer(event["seq"], 1, 20) != n or type(event["ages"]) is not list or len(event["ages"]) != 2:
            raise ValueError("order")
        if n == 1:
            self.first = now
        else:
            elapsed = (now - self.first) * 1000
            if abs(elapsed - (event["tick"] - data["ticks"][0])) >= 1000:
                raise ValueError("delayed stream")
        if type(event["counts"]) is not list or len(event["counts"]) != 2 or any(
                a >= b for a, b in zip(data["counts"], event["counts"])):
            raise ValueError("message counts")
        data.update(before=guard_summary(event["before"]), counts=event["counts"].copy())
        data["frames"].append(deepcopy(event["frame"]))
        data["ticks"].append(event["tick"])
        for row, age in zip(data["ages"], event["ages"]):
            row.append(age)
        report = summarize(data, partial=True)
        for name, readings in self._tf.items():
            value = event["tf"][name]
            if value is not None:
                readings.append(integer(value, 0, 500))
        report["tf"] = {name: {"valid": len(values), "age_ms": [min(values), max(values)] if values else None}
                        for name, values in self._tf.items()}
        self._report, self.phase = report, "collecting"
        self.received, self.updated_at = now, now_iso_ms()

    def _finish(self, event):
        if "error" in event:
            self.fail(event["error"], event)
            return
        data = self._window
        if guard_summary(event["before"]) != data["before"] or event["counts"] != data["counts"]:
            raise ValueError("window mismatch")
        report = summarize({**data, "after": event["after"], "counts": event["counts"]})
        report["tf"] = self._report["tf"]
        self._report, self.phase = report, "ended"
