"""Offline authoring tool. No robot/API access and no dependency on the HDU.

python -m tools.build_robot_preview <A3-A3U-robot-model> <motion directory>
The second directory contains only the five selected .mcap recordings. Install
trimesh, fast-simplification, numpy, mcap and mcap-protobuf-support locally.
"""

from pathlib import Path
import json
import sys
import xml.etree.ElementTree as ET

from mcap.reader import make_reader
from mcap_protobuf.decoder import DecoderFactory
import numpy as np
import trimesh


ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "frontend/public/robot-preview"
TRACKS = {
    "bow_welcome": "jugongzhixie2_Skeleton1.mcap",
    "hand_heart": "heart_pose.mcap",
    "point_left": "youqing_Skeleton0.mcap",
    "point_right": "zuoqing_Skeleton0.mcap",
    "point_front": "wbc.mcap",
}


def origin(node):
    transform = np.eye(4)
    if (pose := node.find("origin")) is not None:
        transform = trimesh.transformations.euler_matrix(*map(float, pose.get("rpy", "0 0 0").split()))
        transform[:3, 3] = np.fromstring(pose.get("xyz", "0 0 0"), sep=" ")
    return transform


def model(repo: Path):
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
        scene.graph.update(frame_from=names[joint.find("parent").get("link")],
                           frame_to=names[joint.find("child").get("link")],
                           matrix=origin(joint), metadata=metadata)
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
                budget = 180 if fingers and "palm" not in name else 2200 if name in (
                    "torso_shell", "ultra_head_pitch", "waist_pitch", "pelvis") else 1050
                if len(mesh.faces) > budget:
                    mesh = mesh.simplify_quadric_decimation(face_count=budget)
                dark = fingers or any(key in name for key in ("ankle_roll", "mid360"))
                color = visual.find("material/color")
                dark = dark or (color is not None and float(color.get("rgba").split()[0]) < .3)
                mesh.visual = trimesh.visual.TextureVisuals(material=trimesh.visual.material.PBRMaterial(
                    name="graphite" if dark else "ceramic", metallicFactor=.24, roughnessFactor=.42,
                    baseColorFactor=[44, 56, 69, 255] if dark else [224, 233, 240, 255]))
                meshes[file] = mesh
            scene.add_geometry(meshes[file], geom_name=file, node_name=name + "_mesh",
                               parent_node_name=name, transform=origin(visual))
    glb = trimesh.exchange.gltf.export_glb(scene, include_normals=True)
    (OUTPUT / "a3-ultra.glb").write_bytes(glb)
    for source, dest in [(repo / "LICENSE.txt", "MulanPSL-2.0.txt"),
                         (ROOT / "frontend/node_modules/three/LICENSE", "three-LICENSE.txt")]:
        (OUTPUT / dest).write_text(source.read_text(encoding="utf-8"), encoding="utf-8", newline="\n")
    print(f"{len(glb)} bytes, {len(meshes)} visual meshes")


def samples(file: Path):
    # Keep upper-body radians only. Exclude command headers, hands, raw
    # timestamps, motor parameters and any other data from the recording.
    with file.open("rb") as stream:
        reader = make_reader(stream, decoder_factories=[DecoderFactory()])
        times = []
        if file.name == "wbc.mcap":
            frames = []
            for _, _, msg, decoded in reader.iter_decoded_messages(topics=["/ta/whole_body_command"]):
                times.append(msg.log_time)
                data = decoded.data
                frames.append([*data.waist_command.angles_rad, *data.head_command.angles_rad,
                               *data.arm_command.angles_rad])
            a = np.array(frames)
        else:
            rows = []
            for _, _, msg in reader.iter_messages(topics=["trajectory"]):
                times.append(msg.log_time)
                rows.append(np.frombuffer(msg.data, dtype="<f8"))
            if not rows or any(len(row) != 39 for row in rows):
                raise ValueError(f"Unknown trajectory layout in {file.name}")
            a = np.array(rows)[:, 1:20]
    if a.ndim != 2 or a.shape[1] != 19 or len(a) < 2 or not np.isfinite(a).all() or np.abs(a).max() > np.pi:
        raise ValueError(f"Invalid preview samples in {file.name}")
    # The whole-body stream has a variable sampling period. Preserve its
    # timing and both endpoints when building uniformly spaced display frames.
    clock = np.array([ts - times[0] for ts in times])
    if (np.diff(clock) <= 0).any():
        raise ValueError(f"Unordered timestamps in {file.name}")
    ticks = np.linspace(0, clock[-1], min(len(a), 121))
    values = np.column_stack([np.interp(ticks, clock, joint) for joint in a.T])
    return (values * 1000).round().astype(int).tolist()


if __name__ == "__main__":
    repo, motion_dir = map(Path, sys.argv[1:])
    OUTPUT.mkdir(parents=True, exist_ok=True)
    model(repo)
    poses = {key: samples(next(motion_dir.rglob(file))) for key, file in TRACKS.items()}
    path = ROOT / "frontend/src/components/programs/previewPoses.json"
    path.write_text(json.dumps(poses, separators=(",", ":")) + "\n", encoding="utf-8", newline="\n")
