"""A3 Ultra 3.3 read-only HTTP JSON RPC with no redirects or implicit retries."""

import json
from http.client import HTTPConnection, HTTPException
from io import BytesIO
from time import monotonic_ns

from ...aimdk import _identifier
from ...mapcheck import _read
from ...telemetry import ACTION_RPC, MAP_RPC
from ..model import require


WHOLE = "/rpc/aimdk.protocol.MappingService/Get2DWholeMap"
TOPOLOGY = "/rpc/aimdk.protocol.LocalizationService/GetTopoMsgs"
MAP_REQUEST = {"command": "MappingCommand_GET_CURRENT_WORKING_MAP"}
ADU = ("10.42.10.11", 50807)
ENDPOINTS = {MAP_RPC: ADU, ACTION_RPC: ("10.42.10.12", 56322), WHOLE: ADU, TOPOLOGY: ADU}


def millis():
    return monotonic_ns() // 1_000_000


def request_data(path, identifier=None):
    if path == MAP_RPC:
        return MAP_REQUEST.copy()
    if path == ACTION_RPC:
        return {}
    number = _identifier(identifier)
    if path == WHOLE:
        return {"command": "MappingCommand_GET_2D_WHOLE_MAP", "map_id": str(number)}
    require(path == TOPOLOGY, "仅读取地图、拓扑和运控状态")
    return {"command": "TopoCommand_GET_TOPO_MSG", "map_id": number}


class Reader:
    def __init__(self, connect=HTTPConnection, clock=millis):
        self.connect, self.clock = connect, clock
        self.next = {}

    def __call__(self, path, payload):
        require(type(path) is str and path in ENDPOINTS and type(payload) is dict
                and payload == request_data(path, payload.get("map_id")), "不允许此读取请求")
        start = self.clock()
        require(start >= self.next.get(path, 0), "读取频率过高")
        self.next[path] = start + 5000
        large = path in (WHOLE, TOPOLOGY)
        limit, timeout = (8 * 1024 * 1024, 4) if large else (65536, 1)
        connection = self.connect(*ENDPOINTS[path], timeout=timeout)
        try:
            connection.request("POST", path, json.dumps(payload).encode(), {"Content-Type": "application/json"})
            reply = connection.getresponse()
            require(reply.status == 200, "设备未返回成功状态")
            raw = reply.read(limit + 1)
            require(len(raw) <= limit and 0 <= self.clock() - start < timeout * 1000, "设备回执过大或超时")
            return parse(raw)
        except (OSError, HTTPException, RecursionError) as error:
            raise ValueError("设备只读接口不可用") from error
        finally:
            connection.close()


def parse(raw):
    data = _read(BytesIO(raw))
    require(type(data) is dict, "设备 JSON 格式异常")
    return data
