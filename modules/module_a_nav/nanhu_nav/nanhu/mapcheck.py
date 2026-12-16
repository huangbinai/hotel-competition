"""A3 Ultra 3.3.x map and point inventory check. Never authorizes motion."""

import argparse
import http.client
import ipaddress
import json
import sys
from pathlib import Path

from .aimdk import PncError, _identifier


_REQUIRED = {"home", "front", "lift", "wc", "bags", "food", "meeting", "kiosk"}
_CURRENT = "/rpc/aimdk.protocol.MappingService/GetCurrentWorkingMap"
_TOPOLOGY = "/rpc/aimdk.protocol.LocalizationService/GetTopoMsgs"
_TOPO_COMMAND = "TopoCommand_GET_TOPO_MSG"
_MAX_BYTES = 8 * 1024 * 1024


def _record(value: object) -> dict:
    if not isinstance(value, dict):
        raise ValueError("需要 JSON 对象")
    return value


def _id(value: object, *, point: bool = False) -> str:
    try:
        return str(_identifier(value, allow_zero=point))
    except PncError:
        raise ValueError("点位 ID 无效" if point else "地图 ID 无效") from None


def validate_config(config: object) -> dict:
    config = _record(config)
    if config.keys() != {"map_id", "targets"}:
        raise ValueError("配置仅允许 map_id 与 targets")
    targets = _record(config["targets"])
    if not _REQUIRED <= targets.keys() <= _REQUIRED | {"dock"}:
        raise ValueError("须配置原点、六个引导点和自助区，仅 dock 可选")
    normalized = {name: _id(value, point=True) for name, value in targets.items()}
    if len(set(normalized.values())) != len(targets):
        raise ValueError("不同目的地不可共用点位 ID")
    return {"map_id": _id(config["map_id"]), "targets": normalized}


def _data(reply: object, fields: set[str]) -> dict:
    reply = _record(reply)
    if reply.keys() != {"data"}:
        raise ValueError("只接受官方示例的 data 回执，拒绝错误或未知状态")
    data = _record(reply["data"])
    if data.keys() - fields:
        raise ValueError("回执包含未知字段，需核对固件契约")
    return data


def _check_current(current: object, map_id: str) -> None:
    if _id(_data(current, {"map_id"}).get("map_id")) != map_id:
        raise ValueError("当前工作地图与配置不一致")


def _topology_request(map_id: str) -> dict:
    return {"command": _TOPO_COMMAND, "map_id": int(map_id)}


def check_snapshot(config: object, snapshot: object) -> dict:
    result = validate_config(config)
    map_id = result["map_id"]
    snapshot = _record(snapshot)
    if snapshot.keys() != {"current", "topology_request", "topology"}:
        raise ValueError("快照须包含 current、topology_request、topology")
    _check_current(snapshot["current"], map_id)
    request = _record(snapshot["topology_request"])
    if type(request.get("map_id")) is not int or request != _topology_request(map_id):
        raise ValueError("拓扑请求命令或地图 ID 与配置不一致")
    data = _data(snapshot["topology"], {"map_id", "points", "paths", "regions"})
    if _id(data.get("map_id", map_id)) != map_id or not isinstance(data.get("points"), list):
        raise ValueError("拓扑地图不匹配或缺少点位列表")
    point_types = {}
    for point in data["points"]:
        point_id = _id(_record(point).get("point_id"), point=True)
        if _id(point.get("map_id", map_id)) != map_id or point_id in point_types:
            raise ValueError("拓扑存在跨图或重复点位 ID")
        point_types[point_id] = point.get("point_type")
    for name, point_id in result["targets"].items():
        if point_types.get(point_id) != "NaviPointType_NAVI_POINT":
            raise ValueError(f"{name} 缺少对应导航点")
    return {**result, "map_match": True, "localization_verified": False, "motion_authorized": False}


def _unique(pairs: list) -> dict:
    record = dict(pairs)
    if len(record) != len(pairs):
        raise ValueError("JSON 含重复键")
    return record


def _invalid_number(value: str):
    raise ValueError("JSON 包含非有限数值")


def _read(stream) -> object:
    raw = stream.read(_MAX_BYTES + 1)
    if len(raw) > _MAX_BYTES:
        raise ValueError("输入超过 8 MiB")
    return json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_unique, parse_constant=_invalid_number)


def _load(path: Path) -> object:
    with path.open("rb") as stream:
        return _read(stream)


def _read_adu(address: str, map_id: str) -> dict:
    host = ipaddress.IPv4Address(address)
    networks = ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
    if str(host) != address or not any(host in ipaddress.IPv4Network(net) for net in networks):
        raise ValueError("只允许单个 RFC 1918 局域网 IPv4 地址")

    def query(path: str, payload: dict) -> object:
        connection = http.client.HTTPConnection(address, 50807, timeout=3)
        try:
            connection.request("POST", path, json.dumps(payload), {"Content-Type": "application/json"})
            response = connection.getresponse()
            if response.status != 200:
                raise ValueError(f"ADU HTTP {response.status}，停止核验")
            return _read(response)
        finally:
            connection.close()

    current = query(_CURRENT, {"command": "MappingCommand_GET_CURRENT_WORKING_MAP"})
    _check_current(current, map_id)
    request = _topology_request(map_id)
    return {"current": current, "topology_request": request, "topology": query(_TOPOLOGY, request)}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="只读核验地图和点位，不授权运动", allow_abbrev=False)
    parser.add_argument("config", type=Path)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--snapshot", type=Path, help="本地 JSON 导出文件，零 RPC")
    source.add_argument("--read-adu", action="append", metavar="IP", help="指定已获授权的 ADU 局域网 IPv4 地址")
    parser.add_argument("--confirm-read-only", action="store_true", help="确认已获授权发起两项只读查询")
    args = parser.parse_args(argv)
    if (args.read_adu is not None) != args.confirm_read_only:
        parser.error("--read-adu 和 --confirm-read-only 必须成对使用")
    if args.read_adu and len(args.read_adu) != 1:
        parser.error("只能指定一台 ADU")
    try:
        config = validate_config(_load(args.config))
        snapshot = _load(args.snapshot) if args.snapshot else _read_adu(args.read_adu[0], config["map_id"])
        result = check_snapshot(config, snapshot)
    except (ValueError, OSError, RecursionError, http.client.HTTPException) as error:
        print(f"核验失败：{error}", file=sys.stderr)
        return 1
    result["source"] = "snapshot" if args.snapshot else "adu"
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
