"""Inspect and rehearse offline by default. Live operation requires a separately verified field order."""

import argparse
import json
import re
import sqlite3
from pathlib import Path

from ..model import require
from .plan import load_order
from .replay import rehearse
from .terminal import precheck, run_field


def main(argv=None):
    parser = argparse.ArgumentParser(description="A3 Ultra V3.3 导航试行 · 离线检查与机端执行", allow_abbrev=False)
    parser.add_argument("action", choices=("inspect", "rehearse", "precheck", "live", "review"))
    parser.add_argument("order", type=Path)
    parser.add_argument("--verified-hdu-devkit", action="store_true")
    parser.add_argument("--software")
    parser.add_argument("--safety", type=Path)
    parser.add_argument("--approved-digest")
    parser.add_argument("--verified-trial-pelvis", action="store_true",
                        help="仅当现场已对照里程计核实 map → pelvis_link 时使用")
    args = parser.parse_args(argv)
    try:
        plan = load_order(args.order)
        if args.action == "inspect":
            print(json.dumps(plan.summary(), ensure_ascii=False, indent=2))
            return 0
        report = rehearse(plan)
        print(json.dumps(report, ensure_ascii=False), flush=True)
        if args.action == "rehearse":
            return 0 if report["passed"] else 1
        require(report["passed"] and plan.live and args.approved_digest == plan.digest,
                "仅允许先演练通过、摘要核准的现场试行单")
        require(args.verified_hdu_devkit and args.safety and re.fullmatch(r"3\.3\.(0|[1-9][0-9]*)", args.software or ""),
                "需核对 HDU 开发版、3.3.x 实际版本和独立监督来源")
        print(json.dumps(plan.summary(), ensure_ascii=False, indent=2), flush=True)
        options = {"verified_trial_pelvis": True} if args.verified_trial_pelvis else {}
        if args.action == "precheck":
            print(json.dumps(precheck(plan, args.safety, **options), ensure_ascii=False))
            return 0
        return run_field(plan, args.safety, args.action == "review", **options)
    except KeyboardInterrupt:
        print("控制端中断，请现场核实任务终止及本体停稳。")
        return 1
    except ValueError as error:
        print("未放行或已中止，请现场核实。", str(error))
        return 1
    except (OSError, TypeError, KeyError, OverflowError, RecursionError, sqlite3.Error):
        print("配置、独占通道、存档或监督数据不可用，请检查现场状态。")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
