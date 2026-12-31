"""Offline authoring tool. No robot/API access and no dependency on the HDU.

python -m tools.build_robot_preview <A3-A3U-robot-model> <motion directory>
python -m tools.build_robot_preview --poses-only --urdf <model.urdf> <motion directory>

Supports native A3 Ultra recordings (.mcap / .npy / .csv) and A2 Ultra
motion_player SQLite databases (.db, retargeted via FK to A3 Ultra URDF).
Install trimesh, fast-simplification, numpy, scipy locally (mcap optional;
uncompressed/zlib .mcap files also have a pure-Python fallback).
"""

import argparse
import json
from pathlib import Path
import sqlite3
import struct
import xml.etree.ElementTree as ET
import zlib

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "frontend/public/robot-preview"
POSES_PATH = ROOT / "frontend/src/components/programs/previewPoses.json"

MCAP_TRACKS = {
    "bow_welcome": ("jugongzhixie2_Skeleton1.mcap", 121),
    "hand_heart": ("heart_pose.mcap", 121),
    "point_left": ("youqing_Skeleton0.mcap", 121),
    "point_right": ("zuoqing_Skeleton0.mcap", 121),
    "point_front": ("wbc.mcap", 121),
    "wave_hands": ("v32_danhui_Skeleton0_ta.mcap", 121),
}
NPY_BFS29_TRACKS = {
    "welcome_dance_01": ("export_data_locking_0310.npy", 201),
    "wedding_celebration_01": ("babyshark_ft_52500.npy", 161),
}
CSV_DOF25_TRACKS = {
    "festival_dance_01": ("motion2.csv", 201),
    "simple_action_dance": ("简单动作.csv", 121),
}
CSV_DOF29_TRACKS = {
    "solo_dance_01": ("duwu.csv", 161),
}
DB_A2_TRACKS = {
    "greet_wave": ("见面招手.db", 121),
    "taiji_pose": ("打太极拳.db", 201),
    "shrug_apology": ("摊手.db", 121),
    "look_around": ("观望.db", 121),
}

IDLE_LEFT = np.array([0.25, 0.14, 0.0, 1.0, 0.0, 0.0, 0.0])
IDLE_RIGHT = np.array([0.25, -0.14, 0.0, 1.0, 0.0, 0.0, 0.0])
# Verified orthogonal alignments from A2 link07 -> A3U wrist_yaw_Link (det = +1)
A2_TO_A3U_WRIST = {
    "right": np.array([[1.0, 0.0, 0.0], [0.0, 0.0, 1.0], [0.0, -1.0, 0.0]]),
    "left": np.array([[-1.0, 0.0, 0.0], [0.0, 0.0, 1.0], [0.0, 1.0, 0.0]]),
}


def origin(node):
    import trimesh

    transform = np.eye(4)
    if (pose := node.find("origin")) is not None:
        transform = trimesh.transformations.euler_matrix(*map(float, pose.get("rpy", "0 0 0").split()))
        transform[:3, 3] = np.fromstring(pose.get("xyz", "0 0 0"), sep=" ")
    return transform


def model(repo: Path):
    import trimesh

    folder = repo / "a3_ultra_t3d0"
    robot = ET.parse(folder / "urdf/model.urdf").getroot()
    if robot.get("name") != "A3_ULTRA_T3D0":
        raise ValueError("Unexpected robot model")
    scene = trimesh.Scene(base_frame="pelvis")
    names = {"pelvis_link": "pelvis"}
    for joint in robot.findall("joint"):
        names[joint.find("child").get("link")] = joint.get("name").removesuffix("_joint")
    for joint in robot.findall("joint"):
        metadata = {}
        if joint.get("type") == "revolute":
            metadata["axis"] = list(map(float, joint.find("axis").get("xyz").split()))
        scene.graph.update(
            frame_from=names[joint.find("parent").get("link")],
            frame_to=names[joint.find("child").get("link")],
            matrix=origin(joint),
            metadata=metadata,
        )
    meshes = {}
    for link in robot.findall("link"):
        name = names[link.get("name")]
        if any(part in name for part in ("camera", "imu_", "in_torso")):
            continue
        for visual in link.findall("visual"):
            geom = visual.find("geometry/mesh")
            if geom is None:
                continue
            file = Path(geom.get("filename")).name
            if file not in meshes:
                mesh = trimesh.load_mesh(folder / "meshes" / file)
                fingers = name.startswith(("L_", "R_"))
                budget = (
                    180
                    if fingers and "palm" not in name
                    else 2200
                    if name in ("torso_shell", "ultra_head_pitch", "waist_pitch", "pelvis")
                    else 1050
                )
                if len(mesh.faces) > budget:
                    mesh = mesh.simplify_quadric_decimation(face_count=budget)
                dark = fingers or any(key in name for key in ("ankle_roll", "mid360"))
                color = visual.find("material/color")
                dark = dark or (color is not None and float(color.get("rgba").split()[0]) < 0.3)
                mesh.visual = trimesh.visual.TextureVisuals(
                    material=trimesh.visual.material.PBRMaterial(
                        name="graphite" if dark else "ceramic",
                        metallicFactor=0.24,
                        roughnessFactor=0.42,
                        baseColorFactor=[44, 56, 69, 255] if dark else [224, 233, 240, 255],
                    )
                )
                meshes[file] = mesh
            scene.add_geometry(
                meshes[file],
                geom_name=file,
                node_name=name + "_mesh",
                parent_node_name=name,
                transform=origin(visual),
            )
    glb = trimesh.exchange.gltf.export_glb(scene, include_normals=True)
    (OUTPUT / "a3-ultra.glb").write_bytes(glb)
    for source, dest in [
        (repo / "LICENSE.txt", "MulanPSL-2.0.txt"),
        (ROOT / "frontend/node_modules/three/LICENSE", "three-LICENSE.txt"),
    ]:
        (OUTPUT / dest).write_text(source.read_text(encoding="utf-8"), encoding="utf-8", newline="\n")
    print(f"{len(glb)} bytes, {len(meshes)} visual meshes")


def _validate_and_resample(a: np.ndarray, times: np.ndarray, max_frames: int, label: str, quat_xyzw: np.ndarray | None = None):
    if a.ndim != 2 or a.shape[1] not in (19, 31) or len(a) < 2 or not np.isfinite(a).all() or np.abs(a).max() > np.pi:
        raise ValueError(f"Invalid preview samples in {label}")
    clock = np.asarray(times, dtype=np.float64) - float(times[0])
    if (np.diff(clock) <= 0).any():
        raise ValueError(f"Unordered timestamps in {label}")
    ticks = np.linspace(0.0, clock[-1], min(len(a), max_frames))
    values = np.column_stack([np.interp(ticks, clock, joint) for joint in a.T])
    if quat_xyzw is not None:
        from scipy.spatial.transform import Rotation as R, Slerp

        q = np.asarray(quat_xyzw, dtype=np.float64)
        if q.shape != (len(a), 4) or not np.isfinite(q).all():
            raise ValueError(f"Invalid pelvis quaternions in {label}")
        q = q / np.linalg.norm(q, axis=1, keepdims=True)
        rot_all = R.from_quat(q)
        yaw0 = rot_all[0].as_euler("zyx")[0]
        rot_norm = R.from_euler("z", -yaw0) * rot_all
        q_rs = Slerp(clock, rot_norm)(ticks).as_quat()
        for k in range(1, len(q_rs)):
            if float(np.dot(q_rs[k], q_rs[k - 1])) < 0.0:
                q_rs[k] = -q_rs[k]
        if q_rs[0, 3] < 0.0:
            q_rs = -q_rs
        values = np.hstack([values, q_rs])
    return (values * 1000).round().astype(int).tolist()


def _read_str(buf: bytes, off: int):
    n = struct.unpack_from("<I", buf, off)[0]
    return buf[off + 4 : off + 4 + n].decode("utf-8", "replace"), off + 4 + n


def _decode_varint(buf: bytes, i: int):
    val = 0
    shift = 0
    while True:
        b = buf[i]
        i += 1
        val |= (b & 0x7F) << shift
        if not (b & 0x80):
            return val, i
        shift += 7


def _pb_fields(buf: bytes):
    i = 0
    while i < len(buf):
        tag, i = _decode_varint(buf, i)
        fn, wt = tag >> 3, tag & 7
        if wt == 0:
            v, i = _decode_varint(buf, i)
            yield fn, wt, v
        elif wt == 1:
            yield fn, wt, buf[i : i + 8]
            i += 8
        elif wt == 2:
            ln, i = _decode_varint(buf, i)
            yield fn, wt, buf[i : i + ln]
            i += ln
        elif wt == 5:
            yield fn, wt, buf[i : i + 4]
            i += 4
        else:
            raise ValueError(f"Unsupported protobuf wire type {wt}")


def _extract_wbc_angles(msg_bytes: bytes):
    waist = head = arm = None
    for fn, wt, val in _pb_fields(msg_bytes):
        if fn == 2 and wt == 2:
            for dfn, dwt, dval in _pb_fields(val):
                if dwt != 2:
                    continue
                if dfn in (6, 7, 8):
                    for sfn, swt, sval in _pb_fields(dval):
                        if sfn == 1 and swt == 2:
                            floats = struct.unpack("<" + "d" * (len(sval) // 8), sval)
                            if dfn == 6:
                                waist = floats
                            elif dfn == 7:
                                head = floats
                            else:
                                arm = floats
    if waist is None or head is None or arm is None or len(waist) != 3 or len(head) != 2 or len(arm) != 14:
        raise ValueError("Invalid WholeBodyCommand protobuf payload")
    return [*waist, *head, *arm]


def _samples_mcap_pure_python(file: Path, max_frames: int):
    data = file.read_bytes()
    if data[:8] != b"\x89MCAP0\r\n":
        raise ValueError(f"Invalid MCAP header in {file.name}")
    channels = {}
    msgs = []

    def scan(buf: bytes):
        p = 0
        while p < len(buf):
            op = buf[p]
            ln = struct.unpack_from("<Q", buf, p + 1)[0]
            pl = buf[p + 9 : p + 9 + ln]
            p += 9 + ln
            if op == 0x04:
                cid, _ = struct.unpack_from("<HH", pl, 0)
                topic, _ = _read_str(pl, 4)
                channels[cid] = topic
            elif op == 0x05:
                cid, _, log_t, _ = struct.unpack_from("<HIQQ", pl, 0)
                topic = channels.get(cid, "")
                if topic in ("/ta/whole_body_command", "trajectory"):
                    msgs.append((topic, log_t, pl[22:]))
            elif op == 0x06:
                comp, off = _read_str(pl, 28)
                rlen = struct.unpack_from("<Q", pl, off)[0]
                raw = pl[off + 8 : off + 8 + rlen]
                if comp == "":
                    scan(raw)
                elif comp == "zlib":
                    scan(zlib.decompress(raw))
                else:
                    raise ValueError(f"Unsupported MCAP chunk compression {comp!r} without mcap package")

    scan(data[8:-8])
    if not msgs:
        raise ValueError(f"No supported motion messages in {file.name}")
    msgs.sort(key=lambda item: item[1])
    times = np.array([m[1] for m in msgs], dtype=np.float64)
    if msgs[0][0] == "/ta/whole_body_command":
        rows = [_extract_wbc_angles(m[2]) for m in msgs]
    else:
        rows = [np.frombuffer(m[2], dtype="<f8") for m in msgs]
        if any(len(r) != 39 for r in rows):
            raise ValueError(f"Unknown trajectory layout in {file.name}")
        rows = [r[1:20] for r in rows]
    return _validate_and_resample(np.asarray(rows, dtype=np.float64), times, max_frames, file.name)


def samples_mcap(file: Path, max_frames: int = 121):
    # Keep upper-body radians only. Exclude command headers, hands, raw
    # timestamps, motor parameters and any other data from the recording.
    try:
        from mcap.reader import make_reader
        from mcap_protobuf.decoder import DecoderFactory
    except ImportError:
        return _samples_mcap_pure_python(file, max_frames)

    with file.open("rb") as stream:
        reader = make_reader(stream, decoder_factories=[DecoderFactory()])
        times = []
        if file.name in ("wbc.mcap", "v32_danhui_Skeleton0_ta.mcap"):
            frames = []
            for _, _, msg, decoded in reader.iter_decoded_messages(topics=["/ta/whole_body_command"]):
                times.append(msg.log_time)
                data = decoded.data
                frames.append(
                    [*data.waist_command.angles_rad, *data.head_command.angles_rad, *data.arm_command.angles_rad]
                )
            a = np.array(frames)
        else:
            rows = []
            for _, _, msg in reader.iter_messages(topics=["trajectory"]):
                times.append(msg.log_time)
                rows.append(np.frombuffer(msg.data, dtype="<f8"))
            if not rows or any(len(row) != 39 for row in rows):
                raise ValueError(f"Unknown trajectory layout in {file.name}")
            a = np.array(rows)[:, 1:20]
    return _validate_and_resample(a, np.array(times), max_frames, file.name)


def samples_npy_bfs29(file: Path, max_frames: int):
    raw = np.load(file)
    arr = raw[:, :29]
    waist = arr[:, [2, 5, 8]]
    head = np.zeros((len(arr), 2), dtype=np.float64)
    left = arr[:, [11, 15, 19, 21, 23, 25, 27]]
    right = arr[:, [12, 16, 20, 22, 24, 26, 28]]
    lower = arr[:, [0, 3, 6, 9, 13, 17, 1, 4, 7, 10, 14, 18]]
    a = np.hstack([waist, head, left, right, lower])
    quat_xyzw = raw[:, [1399, 1400, 1401, 1398]] if raw.shape[1] >= 1402 else None
    return _validate_and_resample(a, np.arange(len(a)), max_frames, file.name, quat_xyzw=quat_xyzw)


def samples_csv_dof25(file: Path, max_frames: int):
    arr = np.loadtxt(file, delimiter=",")
    if arr.shape[1] != 32:
        raise ValueError(f"Expected 32 cols in {file.name}, got {arr.shape}")
    waist = arr[:, 19:22]
    head = np.zeros((len(arr), 2), dtype=np.float64)
    zeros2 = np.zeros((len(arr), 2), dtype=np.float64)
    lower = arr[:, 7:19]
    a = np.hstack([waist, head, arr[:, 22:27], zeros2, arr[:, 27:32], zeros2, lower])
    return _validate_and_resample(a, np.arange(len(a)), max_frames, file.name, quat_xyzw=arr[:, 3:7])


def samples_csv_dof29(file: Path, max_frames: int):
    arr = np.loadtxt(file, delimiter=",")
    if arr.shape[1] != 36:
        raise ValueError(f"Expected 36 cols in {file.name}, got {arr.shape}")
    waist = arr[:, 19:22]
    head = np.zeros((len(arr), 2), dtype=np.float64)
    lower = arr[:, 7:19]
    a = np.hstack([waist, head, arr[:, 22:29], arr[:, 29:36], lower])
    return _validate_and_resample(a, np.arange(len(a)), max_frames, file.name, quat_xyzw=arr[:, 3:7])


def _make_tf(pos, rot_mat):
    tf = np.eye(4)
    tf[:3, :3] = rot_mat
    tf[:3, 3] = pos
    return tf


def _parse_a3u_urdf(urdf_path: Path):
    from scipy.spatial.transform import Rotation as R

    root = ET.parse(urdf_path).getroot()
    joints = {}
    for j in root.findall("joint"):
        if j.get("type") != "revolute":
            continue
        o = j.find("origin")
        xyz = np.fromstring(o.get("xyz", "0 0 0"), sep=" ")
        rpy = np.fromstring(o.get("rpy", "0 0 0"), sep=" ")
        ax = np.fromstring(j.find("axis").get("xyz"), sep=" ")
        lim = j.find("limit")
        joints[j.get("name")] = (
            _make_tf(xyz, R.from_euler("xyz", rpy).as_matrix()),
            ax / np.linalg.norm(ax),
            float(lim.get("lower")),
            float(lim.get("upper")),
        )
    return joints


def _a3u_arm_fk(urdf_joints, side: str, q7):
    from scipy.spatial.transform import Rotation as R

    names = [
        f"{side}_{n}_joint"
        for n in (
            "shoulder_pitch",
            "shoulder_roll",
            "shoulder_yaw",
            "elbow",
            "wrist_roll",
            "wrist_pitch",
            "wrist_yaw",
        )
    ]
    tf = np.eye(4)
    chain = []
    for name, ang in zip(names, q7):
        t_pl, ax, _, _ = urdf_joints[name]
        tf = tf @ t_pl @ _make_tf([0, 0, 0], R.from_rotvec(ax * float(ang)).as_matrix())
        chain.append(tf.copy())
    return chain


def samples_a2_db(file: Path, urdf_joints, max_frames: int):
    from scipy.optimize import least_squares
    from scipy.spatial.transform import Rotation as R

    con = sqlite3.connect(file)
    jrows = con.execute(
        "SELECT JointName, ParentLink, ChildLink, ListIndex, "
        "Placement_Px, Placement_Py, Placement_Pz, "
        "Placement_Qx, Placement_Qy, Placement_Qz, Placement_Qw "
        "FROM character_humanoid ORDER BY ListIndex"
    ).fetchall()
    cols = ",".join(["Time"] + [f"Angle_{i}" for i in range(16)])
    trows = np.asarray(
        con.execute(f"SELECT {cols} FROM trajectory_sequence ORDER BY Frame").fetchall(),
        dtype=np.float64,
    )
    con.close()

    a2_joints = [
        (parent, child, idx, _make_tf([px, py, pz], R.from_quat([qx, qy, qz, qw]).as_matrix()))
        for jname, parent, child, idx, px, py, pz, qx, qy, qz, qw in jrows
        if jname != "humanoid_root"
    ]
    times = trows[:, 0]
    ticks = np.linspace(times[0], times[-1], min(len(trows), max_frames))
    q_rs = np.column_stack([np.interp(ticks, times, trows[:, j + 1]) for j in range(16)])

    def a2_fk(q16):
        frames = {"base_link": np.eye(4), "left_arm_link_base": np.eye(4), "right_arm_link_base": np.eye(4)}
        for parent, child, idx, t_pl in a2_joints:
            frames[child] = frames[parent] @ t_pl @ _make_tf([0, 0, 0], R.from_euler("z", float(q16[idx])).as_matrix())
        return frames

    def unit(vec):
        norm = np.linalg.norm(vec)
        return vec / norm if norm > 1e-9 else vec

    out = np.zeros((len(q_rs), 19), dtype=np.float64)
    hy_lo, hy_hi = urdf_joints["head_yaw_joint"][2:]
    hp_lo, hp_hi = urdf_joints["ultra_head_pitch_joint"][2:]
    out[:, 3] = np.clip(q_rs[:, 0], hy_lo, hy_hi)
    out[:, 4] = np.clip(-q_rs[:, 1], hp_lo, hp_hi)

    for side, col_off, q_idle in (("left", 5, IDLE_LEFT), ("right", 12, IDLE_RIGHT)):
        names = [
            f"{side}_{n}_joint"
            for n in (
                "shoulder_pitch",
                "shoulder_roll",
                "shoulder_yaw",
                "elbow",
                "wrist_roll",
                "wrist_pitch",
                "wrist_yaw",
            )
        ]
        lo = np.array([urdf_joints[n][2] for n in names], dtype=np.float64)
        hi = np.array([urdf_joints[n][3] for n in names], dtype=np.float64)
        wrist_map = A2_TO_A3U_WRIST[side]
        q_prev = q_idle.copy()
        for k in range(len(q_rs)):
            fa = a2_fk(q_rs[k])
            ps_a = fa[f"{side}_arm_link01"][:3, 3]
            pe_a = fa[f"{side}_arm_link04"][:3, 3]
            pw_a = fa[f"{side}_arm_link07"][:3, 3]
            u_tgt = unit(pe_a - ps_a)
            v_tgt = unit(pw_a - pe_a)
            r_tgt = fa[f"{side}_arm_link07"][:3, :3] @ wrist_map

            def residual(q):
                ch = _a3u_arm_fk(urdf_joints, side, q)
                ps, pe, pw = ch[0][:3, 3], ch[3][:3, 3], ch[6][:3, 3]
                rot_vec = R.from_matrix(r_tgt.T @ ch[6][:3, :3]).as_rotvec()
                reg_prev = 0.25 * (q - q_prev) if k > 0 else 0.05 * (q - q_idle)
                return np.concatenate(
                    [
                        15.0 * (unit(pe - ps) - u_tgt),
                        15.0 * (unit(pw - pe) - v_tgt),
                        3.0 * rot_vec,
                        reg_prev,
                        0.01 * (q - q_idle),
                    ]
                )

            sol = least_squares(
                residual,
                np.clip(q_prev, lo + 1e-4, hi - 1e-4),
                bounds=(lo, hi),
                method="trf",
                ftol=1e-7,
                xtol=1e-7,
                max_nfev=120,
            )
            out[k, col_off : col_off + 7] = sol.x
            q_prev = sol.x
    return _validate_and_resample(out, ticks, max_frames, file.name)


def build_poses(motion_dir: Path, urdf_path: Path):
    poses = {}
    for key, (fname, frames) in MCAP_TRACKS.items():
        poses[key] = samples_mcap(next(motion_dir.rglob(fname)), frames)
    for key, (fname, frames) in NPY_BFS29_TRACKS.items():
        poses[key] = samples_npy_bfs29(next(motion_dir.rglob(fname)), frames)
    for key, (fname, frames) in CSV_DOF25_TRACKS.items():
        poses[key] = samples_csv_dof25(next(motion_dir.rglob(fname)), frames)
    for key, (fname, frames) in CSV_DOF29_TRACKS.items():
        poses[key] = samples_csv_dof29(next(motion_dir.rglob(fname)), frames)
    urdf_joints = _parse_a3u_urdf(urdf_path)
    for key, (fname, frames) in DB_A2_TRACKS.items():
        poses[key] = samples_a2_db(next(motion_dir.rglob(fname)), urdf_joints, frames)
    return poses


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Build A3 Ultra preview GLB and/or upper-body pose samples.")
    parser.add_argument("args", nargs="+", help="<robot-model-repo> <motion-dir> (or <motion-dir> with --poses-only)")
    parser.add_argument("--poses-only", action="store_true", help="Regenerate previewPoses.json without rebuilding GLB")
    parser.add_argument("--urdf", type=Path, default=None, help="Path to A3 Ultra model.urdf for --poses-only")
    parsed = parser.parse_args()

    OUTPUT.mkdir(parents=True, exist_ok=True)
    if parsed.poses_only:
        motion_dir = Path(parsed.args[0])
        if parsed.urdf is None:
            raise SystemExit("--urdf is required with --poses-only")
        urdf_path = parsed.urdf
    else:
        repo, motion_dir = map(Path, parsed.args)
        model(repo)
        urdf_path = repo / "a3_ultra_t3d0/urdf/model.urdf"

    poses = build_poses(motion_dir, urdf_path)
    POSES_PATH.write_text(json.dumps(poses, separators=(",", ":")) + "\n", encoding="utf-8", newline="\n")
    print(f"Wrote {len(poses)} pose tracks to {POSES_PATH}")
