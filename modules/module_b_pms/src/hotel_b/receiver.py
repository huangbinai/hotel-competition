"""Simulate a task recipient. A receipt confirms delivery only."""

import json
import time
from contextlib import closing
from http.client import HTTPConnection, HTTPException
from urllib.parse import quote

from .config import endpoint, team_mode


def post(target: tuple[str, int], path: str, payload: dict) -> tuple[int, bytes]:
    with closing(HTTPConnection(*target, timeout=3)) as conn:
        conn.request("POST", path, json.dumps(payload), {"Content-Type": "application/json"})
        response = conn.getresponse()
        return response.status, response.read()


def receive_one(target: tuple[str, int]) -> None:
    status, body = post(target, "/api/tasks/claim", {})
    if status != 200:
        raise HTTPException("Claim unavailable")
    task = json.loads(body)["task"]
    if task is None:
        return

    task_id = quote(task["task_id"], safe="")
    status, _ = post(
        target,
        f"/api/tasks/{task_id}/ack",
        {"claim_token": task["claim_token"], "success": True},
    )
    if status == 200:
        print(f"Acknowledged {task_id}", flush=True)
    elif status in (404, 409):
        print(f"Claim no longer valid for {task_id}", flush=True)
    else:
        # Unacknowledged tasks can be claimed again after the lease expires.
        raise HTTPException("Receipt unavailable")


def main() -> None:
    try:
        if team_mode():
            print("Team mode: built-in receiver off.", flush=True)
            return
        target = endpoint("receiver")
    except ValueError as exc:
        raise SystemExit(str(exc)) from None
    print("Listening for hotel tasks. Press Ctrl-C to stop.", flush=True)
    offline = False
    while True:
        try:
            receive_one(target)
        except (OSError, HTTPException, ValueError, KeyError, TypeError):
            if not offline:
                print("Task service unavailable. Retrying...", flush=True)
            offline = True
        else:
            if offline:
                print("Task service available.", flush=True)
            offline = False
        time.sleep(1)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
