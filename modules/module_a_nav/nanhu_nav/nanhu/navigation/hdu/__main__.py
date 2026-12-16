"""HDU package entry. No-argument operation is an offline preflight only."""

import argparse
import json
import re

from .. import model
from .feed import MAP_TF_FRAMES, Feed
from .ros import doctor
from .station import probe, serve


def selftest():
    state = Feed(demo=True)
    state.install(model.example())
    status = state.report(1000)
    return {"passed": bool(status["blockers"]) and status["motion_authorized"] is False
            and status["position"] is None and not status["can_record"],
            "test": "offline_missing_source", "motion_authorized": False}


def main(argv=None):
    parser = argparse.ArgumentParser(description="南湖导航 · HDU 只读首检", allow_abbrev=False)
    parser.add_argument("mode", choices=["doctor", "selftest", "demo", "probe", "observe"], nargs="?", default="doctor")
    parser.add_argument("--verified-hdu-devkit", action="store_true")
    parser.add_argument("--software")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--map-only", dest="scope", action="store_const", const="map-only",
                       help="仅核对地图和原图点位，不加载 ROS 或电池、急停绑定")
    modes.add_argument("--map-tf", dest="scope", action="store_const", const="map-tf",
                       help="读取地图和 TF 定位，仅用于本地标点，不采集电池、急停或运控")
    parser.add_argument("--tf-frame", choices=MAP_TF_FRAMES, help="仅地图定位采样可选，默认 base_link")
    modes.add_argument("--verified-trial-pelvis", action="store_true",
                       help="已独立核实 pelvis_link 的完整遥测，仍要求通过电池、急停及运控检查")
    args = parser.parse_args(argv)
    if args.verified_trial_pelvis and args.mode not in ("probe", "observe"):
        parser.error("完整遥测坐标系仅用于 probe 和 observe")
    if args.tf_frame and (args.scope != "map-tf" or args.mode not in ("probe", "observe")):
        parser.error("--tf-frame 仅用于带 --map-tf 的 probe 或 observe")
    if args.scope and args.mode not in ("doctor", "probe", "observe"):
        parser.error("地图模式仅用于 doctor、probe 或 observe")
    options = {"scope": args.scope} if args.scope else {}
    if args.mode == "demo":
        serve(demo=True)
        return 0
    report = selftest() if args.mode == "selftest" else doctor(**options)
    print(json.dumps(report, ensure_ascii=False), flush=True)
    if not report["passed"]:
        return 1
    if args.mode in ("observe", "probe"):
        if args.verified_trial_pelvis:
            options["verified_trial_pelvis"] = True
        if args.tf_frame:
            options["tf_frame"] = args.tf_frame
        if not args.verified_hdu_devkit or not re.fullmatch(r"3\.3\.(0|[1-9][0-9]*)", args.software or ""):
            parser.error("须先核实 HDU 开发版、软件版本 3.3.x 和只读授权")
        try:
            if args.mode == "probe":
                result = probe(**options)
                print(json.dumps(result, ensure_ascii=False), flush=True)
                return 0 if result["passed"] else 1
            serve(demo=False, **options)
        except OSError:
            print(json.dumps({"passed": False, "blockers": ["local.port_unavailable"], "motion_authorized": False}))
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
