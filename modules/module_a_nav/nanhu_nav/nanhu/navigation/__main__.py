import argparse
import json
import threading
import time
import webbrowser
from http.client import HTTPConnection, HTTPException

import uvicorn

from .app import DATABASE, create_app


def existing(port, mode="simulation"):
    connection = HTTPConnection("127.0.0.1", port, timeout=.5)
    try:
        connection.request("GET", "/api/status")
        reply = connection.getresponse()
        data = json.loads(reply.read(1024 * 1024))
        if not (reply.status == 200 and isinstance(data, dict) and data.get("motion_authorized") is False
                and "mapKey" in data and "phase" in data):
            return False
        if mode == "simulation":
            return data.get("simulation") is True
        if (mode == "manage") != (data.get("map_management") is True):
            return False
        return isinstance(data.get("field"), dict) and data["field"].get("demo") is (mode == "field-demo")
    except (ValueError, HTTPException, OSError):
        return False
    finally:
        connection.close()


def launch(port, mode):
    for _ in range(30):
        if existing(port, mode):
            webbrowser.open(f"http://127.0.0.1:{port}/")
            return
        time.sleep(.25)


def main():
    parser = argparse.ArgumentParser(description="南湖礼宾 · 独立导航控制台", allow_abbrev=False)
    parser.add_argument("--port", type=int)
    parser.add_argument("--mode", choices=("simulation", "field", "field-demo", "manage"), default="simulation")
    parser.add_argument("--open", action="store_true", help="就绪后在本机浏览器打开控制台")
    parser.add_argument("--db", type=type(DATABASE))
    args = parser.parse_args()
    field = None
    manager = None
    if args.mode == "manage":
        from .map_service import relay
        manager = relay
    if args.mode != "simulation":
        from .field import FieldClient
        field = FieldClient(demo=args.mode == "field-demo")
    if args.port is None:
        args.port = {"simulation": 8732, "field": 8734, "field-demo": 8735, "manage": 8737}[args.mode]
    if not args.db:
        args.db = DATABASE if field is None else DATABASE.with_name(args.mode + ".sqlite")
    if not 1 <= args.port <= 65535:
        parser.error("端口须在 1 至 65535 之间")
    if args.open:
        if existing(args.port, args.mode):
            launch(args.port, args.mode)
            return
        threading.Thread(target=launch, args=(args.port, args.mode), daemon=True).start()
    uvicorn.run(create_app(args.db, field=field, manager=manager), host="127.0.0.1", port=args.port,
                proxy_headers=False, ws="none", access_log=False)


if __name__ == "__main__":
    main()
