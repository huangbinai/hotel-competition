#!/usr/bin/env python3
"""Daily 17:00 hotel exit cleanup & baseline restoration tool.

Stops local D / A-Live processes, kills any lingering bridge processes on the
hotel robot, deletes our temporary directories and head-screen assets (leaving
hotel's own `/agibot/data/resources/custom` untouched), and audits `/home/agi`
against the initial baseline manifest captured on arrival.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shlex
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_BACKUP_DIR = ROOT / "runtime" / "hotel_robot_backup" / "20261226-initial"
DEFAULT_SSH_HOST = "a3u-hotel"
MANAGED_PATHS = (
    "/tmp/nanhu-m10-bridge",
    "/home/agi/Desktop/hotel-head-screen",
)


def _run(cmd: list[str], *, input_bytes: bytes | None = None, timeout: int = 30) -> subprocess.CompletedProcess:
    return subprocess.run(
        cmd,
        cwd=ROOT,
        input=input_bytes,
        capture_output=True,
        timeout=timeout,
        check=False,
    )


def _load_manifest(backup_dir: Path) -> dict:
    path = backup_dir / "baseline_manifest.json"
    if not path.is_file():
        raise FileNotFoundError(f"Baseline manifest missing: {path}")
    return json.loads(path.read_text(encoding="utf-8"))


def _build_remote_cleanup_script(manifest: dict) -> str:
    expected_home = sorted(manifest.get("home_top_entries") or [])
    desktop_existed = bool(manifest.get("desktop_existed", False))
    expected_json = json.dumps(expected_home, ensure_ascii=False)
    lines = [
        "set -eu",
        # 1) Stop any user-owned bridge processes started from /tmp/nanhu-m10-bridge
        "pkill -f 'hdu-live-bridge.pyz' >/dev/null 2>&1 || true",
        "pkill -f '/tmp/nanhu-m10-bridge' >/dev/null 2>&1 || true",
        "sleep 0.5",
        # 2) Remove our staged bridge and head-screen asset directories
        "rm -rf -- /tmp/nanhu-m10-bridge /tmp/nanhu-* /home/agi/Desktop/hotel-head-screen",
    ]
    if not desktop_existed:
        lines.append(
            "if [ -d /home/agi/Desktop ] && [ -z \"$(ls -A /home/agi/Desktop)\" ]; then rmdir /home/agi/Desktop; fi"
        )
    # 3) Post-cleanup read-only audit against initial arrival baseline
    audit_py = (
        "import json, os, pathlib, subprocess\n"
        f"expected = {expected_json!r}\n"
        "expected_list = json.loads(expected)\n"
        "home = pathlib.Path('/home/agi')\n"
        "actual = sorted(p.name for p in home.iterdir())\n"
        "extra = [n for n in actual if n not in expected_list]\n"
        "missing = [n for n in expected_list if n not in actual]\n"
        "ps = subprocess.run(['pgrep', '-af', 'hdu-live-bridge.pyz|/tmp/nanhu-'], capture_output=True, text=True).stdout.strip()\n"
        "emoticon_dir = pathlib.Path('/agibot/data/resources/custom/emoticon')\n"
        "emoticon_items = sorted(p.name for p in emoticon_dir.iterdir()) if emoticon_dir.is_dir() else []\n"
        "leftover = [p for p in ('/tmp/nanhu-m10-bridge', '/home/agi/Desktop/hotel-head-screen') if os.path.exists(p)]\n"
        "report = {\n"
        "  'bridge_procs': ps.splitlines() if ps else [],\n"
        "  'leftover_paths': leftover,\n"
        "  'home_extra': extra,\n"
        "  'home_missing': missing,\n"
        "  'custom_emoticon_entries': emoticon_items,\n"
        "}\n"
        "print(json.dumps(report, ensure_ascii=False))\n"
    )
    lines.append(f"python3 - <<'PY'\n{audit_py}PY")
    return "\n".join(lines) + "\n"


def _revoke_key(ssh_host: str, backup_dir: Path) -> bool:
    orig = backup_dir / "authorized_keys.orig"
    if not orig.is_file():
        print(f"[warn] 未找到原始 authorized_keys.orig，跳过撤销公钥：{orig}", file=sys.stderr)
        return False
    raw = orig.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    cmd = (
        "set -eu; umask 077; cat > ~/.ssh/authorized_keys.restore; "
        f"echo '{digest}  '\"$HOME\"'/.ssh/authorized_keys.restore' | sha256sum -c -; "
        "chmod 600 ~/.ssh/authorized_keys.restore; "
        "mv -f ~/.ssh/authorized_keys.restore ~/.ssh/authorized_keys"
    )
    res = _run(["ssh", "-T", "-o", "BatchMode=yes", ssh_host, cmd], input_bytes=raw, timeout=20)
    if res.returncode != 0:
        print(f"[fail] 还原 authorized_keys 失败：{res.stderr.decode('utf-8', 'replace').strip()}", file=sys.stderr)
        return False
    print(f"[ok] 已还原机器人原始 authorized_keys（SHA-256: {digest[:16]}...）")
    return True


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Daily 17:00 hotel exit cleanup & baseline restoration.")
    p.add_argument("--ssh-host", default=DEFAULT_SSH_HOST, help="SSH host alias (default: a3u-hotel).")
    p.add_argument("--backup-dir", type=Path, default=DEFAULT_BACKUP_DIR, help="Initial baseline backup directory.")
    p.add_argument("--dry-run", action="store_true", help="Print planned actions without stopping/deleting anything.")
    p.add_argument("--revoke-ssh-key", action="store_true", help="Also restore original authorized_keys on final exit.")
    p.add_argument("--keep-custom-maps", action="store_true", help="Skip exporting/deleting custom maps on exit.")
    p.add_argument("--skip-map-export", action="store_true", help="Do not export custom maps before deleting them.")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    backup_dir = args.backup_dir.resolve()
    manifest = _load_manifest(backup_dir)
    py = sys.executable

    stop_cmds = [
        [py, "-B", "deploy/scripts/live_robot.py", "stop", "--stop-remote-bridge"],
        [py, "-B", "deploy/scripts/local_dialogue.py", "stop"],
    ]
    map_cmd = [py, "-B", "deploy/scripts/hotel_map_manager.py", "exit-restore", "--ssh-host", args.ssh_host]
    if args.skip_map_export:
        map_cmd.append("--skip-export")
    if args.dry_run:
        map_cmd.append("--dry-run")
    remote_script = _build_remote_cleanup_script(manifest)
    ssh_cmd = ["ssh", "-T", "-o", "BatchMode=yes", "-o", "ConnectTimeout=6", args.ssh_host, "sh -s"]

    print(f"=== 酒店离场一键清场与基线恢复（目标：{args.ssh_host}）===")
    print(f"基线目录：{backup_dir}")
    print(f"基线时间：{manifest.get('captured_at', 'unknown')}")

    if args.dry_run:
        print("[dry-run] 将执行本机停止命令：")
        for c in stop_cmds:
            print("  ", shlex.join(c))
        if args.keep_custom_maps:
            print("[dry-run] --keep-custom-maps：保留机器人自定义地图，跳过地图恢复步骤。")
        else:
            print("[dry-run] 将执行地图离场恢复（先备份自定义地图 -> 切回官方图 雷迪森一层(10) -> 删除自定义地图）：")
            print("  ", shlex.join(map_cmd))
        print(f"[dry-run] 将通过 SSH 在 {args.ssh_host} 执行清理与基线比对（删除：{', '.join(MANAGED_PATHS)} 及 /tmp/nanhu-*）")
        if not manifest.get("desktop_existed", False):
            print("[dry-run] 若 /home/agi/Desktop 为空将一并移除，恢复到进场前无 Desktop 状态。")
        if args.revoke_ssh_key:
            print("[dry-run] 最后将还原原始 authorized_keys.orig（撤销免密登录公钥）。")
        else:
            print("[dry-run] 默认保留免密登录公钥（次日继续使用；最终撤场请加 --revoke-ssh-key）。")
        return 0

    for label, cmd in (("停止 A-Live 与远端桥接", stop_cmds[0]), ("停止本机语音 D", stop_cmds[1])):
        res = _run(cmd, timeout=30)
        if res.returncode == 0:
            print(f"[ok] {label}")
        else:
            print(f"[warn] {label} 返回 {res.returncode}（可能已停止或锁丢失，继续清理）")

    # Fallback: clear stale local A-Live state if lock was lost
    _run([py, "-B", "deploy/scripts/live_robot.py", "stop", "--clear-stale"], timeout=15)

    map_ok = True
    map_report: dict = {}
    if not args.keep_custom_maps:
        map_res = _run([*map_cmd, "--json"], timeout=300)
        raw_out = map_res.stdout.decode("utf-8", "replace").strip()
        try:
            map_report = json.loads(raw_out.splitlines()[-1]) if raw_out else {}
        except ValueError:
            map_report = {}
        map_ok = map_res.returncode == 0 and bool(map_report.get("ok"))
        if map_ok:
            print(
                f"[ok] 地图离场恢复完成：导出 {len(map_report.get('exported') or [])} 张，"
                f"删除 {len(map_report.get('deleted') or [])} 张，"
                f"当前工作图={map_report.get('after_current_map_id')}"
            )
        else:
            err = map_report.get("error") or map_res.stderr.decode("utf-8", "replace").strip()
            print(f"[fail] 地图离场恢复失败：{err}", file=sys.stderr)

    res = _run(ssh_cmd, input_bytes=remote_script.encode("utf-8"), timeout=30)
    if res.returncode != 0:
        err = res.stderr.decode("utf-8", "replace").strip()
        print(f"[fail] 远端清场失败（rc={res.returncode}）：{err}", file=sys.stderr)
        return 1

    stdout_lines = [ln for ln in res.stdout.decode("utf-8", "replace").splitlines() if ln.strip()]
    audit = json.loads(stdout_lines[-1]) if stdout_lines else {}
    clean = (
        not audit.get("bridge_procs")
        and not audit.get("leftover_paths")
        and not audit.get("home_extra")
        and not audit.get("home_missing")
    )

    print("\n--- 清场后远端审计报告 ---")
    print(f"残留桥接进程：{audit.get('bridge_procs') or '无'}")
    print(f"残留临时/素材路径：{audit.get('leftover_paths') or '无'}")
    print(f"/home/agi 相比基线新增：{audit.get('home_extra') or '无'}")
    print(f"/home/agi 相比基线缺失：{audit.get('home_missing') or '无'}")
    print(f"custom/emoticon 当前内容：{audit.get('custom_emoticon_entries') or '空（同基线）'}")
    if not args.keep_custom_maps:
        print(f"当前工作图：{map_report.get('after_current_map_id') or '未核实'}")
        print(f"残留自定义地图：{map_report.get('remaining_custom_maps') or '无'}")

    revoked_ok = True
    if args.revoke_ssh_key:
        revoked_ok = _revoke_key(args.ssh_host, backup_dir)

    print("\n[提醒] 若今天需恢复酒店原智能体，别忘了在灵心后台将机器人切换回酒店原智能体。")
    if clean and revoked_ok and map_ok:
        print("[PASS] 机器人已恢复至进场前干净状态，无我方代码、素材或自定义地图遗留。")
        return 0
    print("[WARN] 审计发现差异项，请人工复核上述报告。", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
