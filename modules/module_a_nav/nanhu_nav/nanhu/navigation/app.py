"""Local navigation studio. Only the simulator accepts motion commands."""

from contextlib import asynccontextmanager
import math
from pathlib import Path
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from ..local_http import body, protect
from . import model
from .agent import Agent, Conflict
from .resident import dispatch, resident


UI = Path(__file__).with_name("ui")
DATABASE = Path(".local/navigation/station.sqlite")


def create_app(path: Path = DATABASE, *, map_rpc=None, field=None, manager=None):
    model.require(manager is None or field is not None and field.demo is False, "地图管理须使用真机数据源。")

    def field_status(agent):
        result = field.status(agent)
        if manager is not None:
            result["map_management"] = True
        return result

    @asynccontextmanager
    async def lifespan(app):
        if field is not None:
            path.parent.mkdir(parents=True, exist_ok=True)
            with Agent(path, readonly_editor=True) as agent:
                app.state.agent = agent
                yield
            return
        async with resident(path) as agent:
            app.state.agent = agent
            yield

    app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None, lifespan=lifespan)
    protect(app, live_updates=True)

    @app.exception_handler(ValueError)
    async def invalid(request, exc):
        return JSONResponse({"detail": str(exc)}, status_code=409 if isinstance(exc, Conflict) else 422)

    @app.get("/")
    async def page():
        return FileResponse(UI / "index.html")

    app.mount("/studio", StaticFiles(directory=UI, check_dir=False))

    @app.get("/api/workspace")
    async def workspace(key: str = ""):
        result = app.state.agent.workspace(key)
        if field is not None:
            result["status"] = field_status(app.state.agent)
        return result

    @app.get("/api/poi-catalog")
    async def poi_catalog():
        return model.catalog()

    @app.get("/api/example")
    async def example():
        doc = model.example()
        return {"doc": doc, "key": model.fingerprint(doc)}

    @app.get("/api/status")
    async def status():
        agent = app.state.agent
        agent._owner()
        return field_status(agent) if field is not None else agent.status()

    @app.post("/api/maps/{operation}")
    async def management(operation: str, request: Request):
        if manager is None:
            raise HTTPException(403, "此控制台没有地图管理权限。")
        data = await body(request)
        agent = app.state.agent
        agent._owner()
        model.require(agent.phase == "idle", "请先结束任务。")
        if operation == "prepare":
            report = field.report()
            model.require(report.get("scope") == "map-tf" and report["map_key"]
                          and report["map_key"] == data.get("key") and report["generation"] == data.get("generation"),
                          "机端地图已切换，请刷新后再试。")
        return manager(operation, data)

    @app.post("/api/single-rehearsal")
    async def single_rehearsal(request: Request):
        from .trial.plan import compile_plan
        from .trial.replay import rehearse

        if field is None or field.demo:
            raise HTTPException(403, "请在现场控制台选择已保存的地图。")
        data = await body(request, "version", "key", "point")
        agent = app.state.agent
        agent._owner()
        model.require(type(data["version"]) is int and data["version"] == agent.version
                      and type(data["key"]) is str and data["key"], "请刷新并保存当前草稿。")
        doc = agent.draft(data["key"])
        report = field.report()
        model.require(doc["map"]["image"] and model.fingerprint(doc) == report["map_key"]
                      and report["map_id"] == doc["map"]["id"], "请先读取并保存当前工作图。")
        point = next((item for item in doc["points"] if item["id"] == data["point"]), None)
        model.require(point is not None, "请从已保存的点位库选取单站。")
        doc.pop("poi", None)
        doc["routes"] = [dict(id="single", name="单点核验", stops=[model.stop(point["id"])])]
        order = dict(schema=1, id=str(uuid4()), source="demo", kind="single", route="single", station=0, doc=doc)
        result = rehearse(compile_plan(order))
        latest = field.report()
        model.require(latest["map_key"] == report["map_key"] and latest["generation"] == report["generation"],
                      "演练期间工作图发生变化，请重新核对。")
        pose = latest["position"]
        distance = math.hypot(pose["x"] - point["x"], pose["y"] - point["y"]) if pose else None
        return dict(result=result, point=point, distance=distance, warn=doc["energy"]["warn"], order=order)

    def imported(doc, reuse):
        agent = app.state.agent
        agent._owner()
        key = model.fingerprint(doc)
        existing = reuse and agent.db.execute("SELECT 1 FROM maps WHERE key=?", (key,)).fetchone() is not None
        return {"doc": agent.draft(key) if existing else doc, "key": key, "reused": existing, "version": agent.version}

    @app.post("/api/read-map")
    async def read_map(request: Request):
        model.fields(await body(request), "")
        if app.state.agent.phase != "idle":
            raise Conflict("请先结束当前任务。")
        if field is not None:
            return imported(field.layout(), True)
        if map_rpc is None:
            raise Conflict("未连接只读地图源。可先选取示例点位，或导入智元地图 JSON 快照。")
        return imported(model.read_map(map_rpc), True)

    @app.post("/api/import")
    async def parse(request: Request):
        data = await body(request, limit=8388608)
        try:
            doc = model.validate(data) if "map" in data else model.from_aimdk(data)
        except (TypeError, UnicodeError, OverflowError):
            raise HTTPException(422, "地图文件无效。") from None
        return imported(doc, "map" not in data)

    @app.put("/api/draft")
    async def save(request: Request):
        data = await body(request, "version", "doc", limit=8388608)
        return app.state.agent.save(data["doc"], data["version"])

    @app.post("/api/action")
    async def action(request: Request):
        if field is not None:
            raise HTTPException(403, "只读联调模式不接受执行请求。")
        data = await body(request, "token", "action", "value")
        return dispatch(app.state.agent, data)

    return app
