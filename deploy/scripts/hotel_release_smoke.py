"""Internal subprocess for hotel_release. Run against a newly materialized local candidate only."""

import asyncio
from contextlib import closing
from datetime import datetime
from hashlib import sha256
from pathlib import Path
import site
import sqlite3
import sys
import tempfile


def seed(path, sql):
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.executescript(sql)
        conn.execute("INSERT INTO floor_whitelist VALUES (1,7,'[1]','[1,2]',1,'prior',?,?)", (STAMP, STAMP))
        conn.execute("""INSERT INTO dialogue_metrics
            (event_id,lang,wakeup_to_first_audio_ms,route,demand_category,timestamp,created_at)
            VALUES ('prior','zh',725,'fixture','fixture',?,?)""", (STAMP, STAMP))


STAMP = "2099-01-01T00:00:00+08:00"  # Simulate clock rollback across a legacy second-resolution update.


async def probe(path):
    import httpx
    from hub.config import HubConfig, load_poi_catalog
    from modules.module_c_dashboard.backend.main import create_app, DEFAULT_FRONTEND_DIST

    root = Path.cwd().resolve()  # Resolve Windows short TEMP names before comparing import locations.
    for key, module in tuple(sys.modules.items()):
        if (key == "hub" or key.startswith(("hub.", "modules.module_"))) and getattr(module, "__file__", None):
            assert Path(module.__file__).resolve().is_relative_to(root), f"Non-candidate import: {key}"
    assert len(load_poi_catalog()) == 9 and DEFAULT_FRONTEND_DIST.is_relative_to(root)
    cfg = HubConfig(hub_db_path=path, public_base_url="https://127.0.0.1/hotel",
                    pms_public_view_url="https://127.0.0.1/hotel/pms/")
    app = create_app(cfg, start_background_tasks=False)
    async with app.router.lifespan_context(app), httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1", trust_env=False,
    ) as client:
        health = (await client.get("/api/health")).raise_for_status().json()
        assert health["status"] == "ok" and health["db_ok"] and health["mock_robot_enabled"] is False
        assert app.state.mock_robot is None and not health["robot"]["online"]
        index = (DEFAULT_FRONTEND_DIST / "index.html").read_bytes()
        assert b"/hotel/assets/" in index
        for url in ("/", "/lobby", "/dispatch"):
            assert (await client.get(url)).raise_for_status().content == index
        for asset in (DEFAULT_FRONTEND_DIST / "assets").iterdir():
            assert (await client.get("/assets/" + asset.name)).raise_for_status().content == asset.read_bytes()
        assert (await client.get("/api/nonexistent")).status_code == 404
        db = app.state.db
        old = db.get_floor_whitelist()
        assert old == dict(version=7, guest_floors=[1], staff_floors=[1, 2], synced_to_robot=True,
                           last_sync_cmd_id="prior", last_synced_at=STAMP, updated_at=STAMP)
        updated = db.update_floor_whitelist([2], [1, 2])
        assert updated["version"] == 8 and not updated["synced_to_robot"]
        assert updated["last_sync_cmd_id"] is None and updated["last_synced_at"] is None
        assert datetime.fromisoformat(updated["updated_at"]) > datetime.fromisoformat(STAMP)
        assert db.mark_floor_whitelist_synced("late", expected_version=7) == updated
        synced = db.mark_floor_whitelist_synced("new", expected_version=8)
        assert synced["synced_to_robot"] and synced["last_sync_cmd_id"] == "new"
        assert db.insert_dialogue_metric({"event_id": "new", "timestamp": STAMP, "payload": {"lang": "zh"}})
    with closing(sqlite3.connect(path)) as conn:
        assert conn.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        assert conn.execute("SELECT event_id,wakeup_to_first_audio_ms FROM dialogue_metrics ORDER BY id").fetchall() == [
            ("prior", 725), ("new", None)]
        assert conn.execute("SELECT version,last_sync_cmd_id FROM floor_whitelist").fetchall() == [(8, "new")]


if __name__ == "__main__":
    if not __debug__ or not sys.flags.isolated:
        raise SystemExit("Use hotelctl release with the isolated, unoptimized interpreter.")
    # Some Windows installations put httpx and dotenv in the user's package directory.
    # Add its files without running .pth hooks or restoring PYTHONPATH / the source checkout.
    if sys.argv[1:] == ["--user-dependencies"]:
        sys.path.append(site.getusersitepackages())
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from offline_pms import loopback_only
    from hotel_release import SCHEMA_SHA

    sys.addaudithook(loopback_only)
    schema = sys.stdin.buffer.read(65536)
    assert sha256(schema).hexdigest() == SCHEMA_SHA
    sys.path.insert(0, str(Path.cwd()))
    with tempfile.TemporaryDirectory(prefix="nanhu-legacy-") as temp:
        database = Path(temp) / "synthetic.sqlite3"
        seed(database, schema.decode())
        asyncio.run(probe(database))
    print("[PASS] isolated Hub+C, SPA, all assets, synthetic legacy SQLite, versioned ACK, nullable first audio")
