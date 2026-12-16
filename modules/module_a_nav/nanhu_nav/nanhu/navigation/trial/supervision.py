"""Local handoff for an independently verified supervisor. No default observations."""

import json
import os
import re

from .. import model
from ..hdu.wire import millis
from ..model import require


def check_sample(values, now):
    model.fields(values, "at_ms map_key order_digest localized permitted clearance_m motion_free stationary")
    require(type(values["at_ms"]) is int and 0 <= values["at_ms"] <= now <= values["at_ms"] + 500,
            "现场监督数据过期")
    require(all(type(values[key]) is bool for key in ("localized", "permitted", "motion_free", "stationary"))
            and model.number(values["clearance_m"]) and values["clearance_m"] >= 0,
            "现场监督数据无效")
    require(all(type(values[key]) is str and re.fullmatch("[0-9a-f]{64}", values[key])
                for key in ("map_key", "order_digest")), "现场监督摘要无效")


class ObservationWriter:
    def __init__(self, directory, *, clock=millis):
        directory.mkdir(mode=0o700, exist_ok=False)
        self.path = directory / "observation.json"
        self.clock = clock
        self.last = -1

    def withdraw(self):
        self.path.unlink(missing_ok=True)

    def publish(self, values):
        pending = self.path.with_suffix(".pending")
        try:
            check_sample(values, self.clock())
            require(values["at_ms"] > self.last, "监督数据不得重复或倒序")
            raw = json.dumps(values, allow_nan=False, separators=(",", ":")).encode()
            handle = os.open(pending, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(handle, "wb") as stream:
                stream.write(raw)
            os.replace(pending, self.path)
            self.last = values["at_ms"]
        except BaseException:
            self.withdraw()
            pending.unlink(missing_ok=True)
            raise
