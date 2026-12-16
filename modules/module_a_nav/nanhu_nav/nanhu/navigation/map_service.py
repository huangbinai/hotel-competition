"""Separate loopback companion to the map-tf observer, with explicit map-only write permission."""

import argparse
from http.client import HTTPConnection, HTTPException
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import re
from threading import Event, Thread

from . import model
from .field import FieldClient
from .hdu.feed import projection
from .hdu.ros import doctor
from .hdu.wire import millis, parse
from .mapdesk import MapDesk, MapRpc, Odom


PORT = 18738
READS = ("list", "progress")
WRITES = ("prepare", "commit", "review")


def relay(operation, data):
    model.require(operation in READS + WRITES, "未知地图操作。")
    client = HTTPConnection("127.0.0.1", PORT, timeout=10)
    try:
        path = "/v1/maps/" + operation
        if operation in READS:
            model.fields(data, "")
            client.request("GET", path)
        else:
            client.request("POST", path, json.dumps(data, allow_nan=False).encode(), {"Content-Type": "application/json"})
        response = client.getresponse()
        result = parse(response.read(524289))
        model.require(response.status == 200, result.get("detail", "机端地图请求失败，请核对实际状态。"))
        return result
    except (OSError, HTTPException, RecursionError) as error:
        raise ValueError("地图服务未接通或请求超时。请检查 18738 转发并核对机端状态，勿重复提交。") from error
    finally:
        client.close()


def handler(desk):
    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            self.request.settimeout(2)
            super().setup()

        def log_message(self, *args):
            pass

        def respond(self, code, data):
            encoded = json.dumps(data, ensure_ascii=False, allow_nan=False).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

        def handle_map(self):
            host = f"127.0.0.1:{self.server.server_port}"
            if (self.headers.get_all("Host") != [host] or "Origin" in self.headers or "Sec-Fetch-Site" in self.headers
                    or "Transfer-Encoding" in self.headers):
                self.respond(403, dict(detail="仅接受本机控制台。"))
                return
            routes = {"list": desk.maps, "progress": desk.progress, "prepare": desk.prepare,
                      "commit": desk.commit, "review": desk.review}
            allowed = READS if self.command == "GET" else WRITES
            operation = next((item for item in allowed if self.path == "/v1/maps/" + item), None)
            if not operation:
                self.respond(404, dict(detail="无此地图接口。"))
                return
            try:
                if operation in READS:
                    result = routes[operation]()
                else:
                    length = self.headers.get("Content-Length", "")
                    model.require(self.headers.get_all("Content-Type") == ["application/json"]
                                  and self.headers.get_all("Content-Length") == [length]
                                  and re.fullmatch("[1-9][0-9]{0,3}", length), "请求格式无效。")
                    raw = self.rfile.read(int(length))
                    model.require(len(raw) == int(length), "请求不完整。")
                    result = routes[operation](parse(raw))
            except (ValueError, TypeError, OSError, KeyError, RecursionError, OverflowError) as error:
                message = str(error) if type(error) is ValueError and not str(error).isascii() else "地图数据异常，请核实机端。"
                self.respond(409, dict(detail=message))
                return
            self.respond(200, result)

        do_GET = do_POST = handle_map

    return Handler


def observe(odom, stop, ready):
    import rclpy
    from nav_msgs.msg import Odometry
    from rclpy.qos import qos_profile_sensor_data

    rclpy.init(args=[])
    node = rclpy.create_node("nanhu_map_verification")

    def receive(message):
        try:
            model.require(message.header.frame_id == "map", "定位坐标系不匹配。")
            stamp = message.header.stamp.sec * 1000 + message.header.stamp.nanosec // 1_000_000
            now = node.get_clock().now().nanoseconds // 1_000_000
            pose = message.pose.pose
            rotation = pose.orientation
            east, north, yaw = projection(pose.position.x, pose.position.y,
                                           (rotation.x, rotation.y, rotation.z, rotation.w), stamp, now)
            odom.put(millis() - (now - stamp), dict(x=east, y=north, yaw=yaw), pose.position.z)
        except (ValueError, OverflowError):
            odom.clear()

    try:
        node.create_subscription(Odometry, "/slam/localization/odometry", receive, qos_profile_sensor_data)
        ready.set()
        while rclpy.ok() and not stop.is_set():
            rclpy.spin_once(node, timeout_sec=.1)
    finally:
        stop.set()
        odom.clear()
        node.destroy_node()
        if rclpy.ok():
            rclpy.shutdown()


def main():
    parser = argparse.ArgumentParser(description="HDU 地图与重定位服务", allow_abbrev=False)
    parser.add_argument("--verified-hdu-devkit", action="store_true")
    parser.add_argument("--software")
    parser.add_argument("--allow-map-changes", action="store_true")
    args = parser.parse_args()
    if not args.verified_hdu_devkit or not re.fullmatch(r"3\.3\.(0|[1-9][0-9]*)", args.software or ""):
        parser.error("请先核实开发版 HDU 及 3.3.x 软件版本。")
    if not doctor(scope="map-tf")["passed"]:
        parser.error("请核对 ROS 2 Jazzy 与地图定位环境。")
    desk = MapDesk(FieldClient(), MapRpc(), Odom(), writable=args.allow_map_changes)
    stop, ready = Event(), Event()
    with HTTPServer(("127.0.0.1", PORT), handler(desk)) as server:
        worker = Thread(target=observe, args=(desk.odom, stop, ready), daemon=True)
        worker.start()
        try:
            if not ready.wait(6) or stop.is_set():
                parser.error("里程计订阅没有启动。")
            print("HDU MAP 127.0.0.1", PORT, "CONFIRM" if desk.writable else "READ ONLY", flush=True)
            server.timeout = .25
            while not stop.is_set():
                server.handle_request()
        except KeyboardInterrupt:
            pass
        finally:
            stop.set()
            worker.join(2)


if __name__ == "__main__":
    main()
