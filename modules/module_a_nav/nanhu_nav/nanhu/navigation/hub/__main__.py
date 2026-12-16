"""Explicitly selected Hub mode with a dedicated, device-local journal."""

import argparse
import asyncio
import os
import sqlite3
from pathlib import Path

from ...mapcheck import _load
from .. import model
from ..field import FieldClient
from . import Controller, Observer, Simulation
from .client import endpoint, run


def main(argv=None):
    parser = argparse.ArgumentParser(description="南湖 A 模块 · Hub 联调", allow_abbrev=False)
    parser.add_argument("--mode", required=True, choices=("simulation", "observe"))
    parser.add_argument("--base", required=True, help="Hub 根地址，不含路径和查询参数")
    parser.add_argument("--map", type=Path, required=True, help="本机导出的导航配置")
    parser.add_argument("--clearance-m", type=float, help="仅模拟，指定合成的最近障碍物距离")
    args = parser.parse_args(argv)
    device = os.environ.get("ROBOT_DEVICE_ID", "")
    token = os.environ.get("ROBOT_DEVICE_TOKEN", "")
    if not device or not token:
        parser.error("请设置 ROBOT_DEVICE_ID 和 ROBOT_DEVICE_TOKEN。")
    simulation = args.mode == "simulation"
    if args.clearance_m is not None and (not simulation or not model.number(args.clearance_m)
                                         or args.clearance_m < 0):
        parser.error("仅本机模拟可提供非负合成距离。")
    try:
        endpoint(args.base, device, simulation)
        doc = model.validate(_load(args.map))
        if not simulation:
            model.require(doc["map"]["image"], "只读接入不接受示例地图。")
        folder = Path(".local/navigation/hub")
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / (args.mode + ".sqlite")
        backend = (Simulation(doc, measure=lambda: args.clearance_m) if simulation
                   else Observer(doc, FieldClient().report))
        print("本机模拟 · 无真实设备" if simulation else "只读联调 · 无执行权限", flush=True)
        with Controller(device, path, backend) as hub:
            asyncio.run(run(hub, args.base, token))
    except KeyboardInterrupt:
        return 0
    except (ValueError, OSError, sqlite3.Error, RecursionError, OverflowError):
        parser.error("请检查 Hub 根地址、地图配置、设备凭据与独占存档。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
