"""Run from the repository root with python -m modules.module_a_nav.live."""

from __future__ import annotations

import argparse
import asyncio
import os
from pathlib import Path

from ..nanhu_nav.nanhu.navigation.hub import client
from .aimdk_actions import RESOURCE_MAP
from .bridge_client import DEFAULT_URL, BridgeClient
from .controller import LiveController
from .nav_executor import load_bindings


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description="M10 控制机 Hub WSS 客户端", allow_abbrev=False)
    parser.add_argument("--mode", choices=("observe", "live"), default="observe")
    parser.add_argument("--allow-live-motion", action="store_true",
                        help="仅在现场监护、可随时硬件急停时，与 --mode live 同时启用")
    parser.add_argument("--hub-url", default=os.getenv("ROBOT_HUB_URL", "ws://127.0.0.1:8080"),
                        help="Hub 根地址，跨机必须使用 wss；令牌取自 ROBOT_DEVICE_TOKEN")
    parser.add_argument("--device-id", default=os.getenv("ROBOT_DEVICE_ID", "a3u-nanhu-01"))
    parser.add_argument("--bridge-url", default=DEFAULT_URL, help="本机 HDU SSH 转发地址")
    parser.add_argument("--bindings", type=Path, help="本机 JSON，含 map_id 和 9 个 pois 绑定")
    parser.add_argument("--resource-map", type=Path, default=RESOURCE_MAP)
    parser.add_argument("--journal", type=Path, help="设备独占的本地回执及白名单 SQLite 存档")
    parser.add_argument("--return-dwell-sec", type=float, default=3.0,
                        help="到达目的地播报完成后停顿多少秒再自动返航（默认 3.0s）")
    parser.add_argument("--no-arrival-gesture", action="store_true",
                        help="禁用导航到点自动触发礼仪指引手势（默认开启，并受本机 2m 净空保护）")
    args = parser.parse_args(argv)
    if args.mode == "live" and not args.allow_live_motion:
        parser.error("--mode live 必须同时显式指定 --allow-live-motion")
    return args


def main(argv=None):
    args = parse_args(argv)
    if args.mode == "live" and not args.bindings:
        raise SystemExit("live 模式需要 --bindings 指定已验收的本机地图绑定")
    token = os.getenv("ROBOT_DEVICE_TOKEN")
    if not token:
        raise SystemExit("未配置 ROBOT_DEVICE_TOKEN")
    client.endpoint(args.hub_url, args.device_id, False)
    bridge = BridgeClient(args.bridge_url, os.getenv("HOTEL_HDU_BRIDGE_TOKEN"))
    bindings = load_bindings(args.bindings) if args.mode == "live" else None
    journal = args.journal or (Path(__file__).resolve().parents[3] / "runtime" /
                               f"m10-{args.device_id}-{args.mode}.sqlite3")
    journal.parent.mkdir(parents=True, exist_ok=True)
    with LiveController(args.device_id, journal, bridge, mode=args.mode,
                        resource_map=args.resource_map, bindings=bindings,
                        return_dwell_sec=args.return_dwell_sec,
                        arrival_gesture_enabled=not args.no_arrival_gesture) as controller:
        try:
            asyncio.run(controller.run(args.hub_url, token))
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
