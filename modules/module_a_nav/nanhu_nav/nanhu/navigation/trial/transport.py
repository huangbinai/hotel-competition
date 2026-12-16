"""Only the current approved leg may use the V3.3 planning and control endpoints."""

from http.client import HTTPConnection, HTTPException

from ...aimdk import _PNC, _identifier
from ..bridge import navigation_request
from ..hdu.wire import millis, parse
from ..model import require
from .plan import canonical


CONTROLS = {_PNC + name for name in ("ActionGetState", "ActionPause", "ActionResume", "ActionCancel")}


class PncTransport:
    def __init__(self, plan, connect, *, clock=millis):
        require(plan.live or connect is not HTTPConnection, "演练单不能绑定设备通信")
        self.connect, self.clock = connect, clock
        self.targets = plan.points
        self.map_id = plan.doc["map"]["id"]
        self.index = self.next_query = 0
        self.pending = self.active = None
        self.used = set()
        self.locked = False

    def stage(self, point, ticket):
        number = _identifier(ticket)
        require(not self.locked and self.active is None and self.pending is None and number not in self.used
                and self.index < len(self.targets) and self.targets[self.index] == point, "试行单与下发目标不一致")
        self.used.add(number)
        self.pending = navigation_request(self.map_id, self.targets[self.index], number)

    def release(self, ticket):
        require(not self.locked and self.active == _identifier(ticket), "任务归属不明")
        self.active = None
        self.index += 1

    def __call__(self, path, payload):
        require(not self.locked and type(payload) is dict and type(path) is str, "执行通道已锁定")
        if path in CONTROLS:
            require(self.active and canonical(payload) == canonical({"task_id": self.active}), "票号不属于当前任务")
            if path == _PNC + "ActionGetState":
                now = self.clock()
                require(now >= self.next_query, "查询过于频繁")
                self.next_query = now + 5000
            if path == _PNC + "ActionCancel":
                self.locked = True
        else:
            require(self.pending is not None, "没有待发目标")
            goal, approved_path, approved = self.pending
            require(path == approved_path and canonical(payload) == canonical(approved), "偏离已批准的规划请求")
            self.pending, self.active = None, goal.task_id
        started = self.clock()
        connection = self.connect("10.42.10.11", 53176, timeout=.4)
        try:
            connection.request("POST", path, canonical(payload), {"Content-Type": "application/json"})
            reply = connection.getresponse()
            require(reply.status == 200, "导航接口返回异常")
            body = reply.read(65537)
            require(len(body) <= 65536 and 0 <= self.clock() - started < 500, "导航回执过大或超时")
            return parse(body)
        except (HTTPException, OSError, RecursionError) as error:
            raise ValueError("导航接口通信未确认") from error
        finally:
            connection.close()
