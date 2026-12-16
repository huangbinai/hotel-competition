"""Single-loop resident with no web framework or network transport dependency."""

import asyncio
from contextlib import asynccontextmanager
from pathlib import Path

from . import model
from .agent import Agent, Conflict


def dispatch(agent, data):
    model.fields(data, "token action value")
    agent._owner()
    if data["token"] != agent.token:
        raise Conflict("任务状态已变化，请确认后重试。")
    operation, value = data["action"], data["value"]
    model.require(type(operation) is str, "操作无效。")
    if operation == "publish":
        if type(value) is not int or agent.version != value:
            raise Conflict("发布版本已变化，请重新载入。")
        agent.publish(agent.draft())
    elif operation == "start":
        model.fields(value, "route point station")
        agent.start(value["route"], value["point"], value["station"])
    else:
        agent.command(operation, value)
    return agent.status()


@asynccontextmanager
async def resident(path: Path, *, port=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    with Agent(path, port=port) as agent:
        async def run():
            while True:
                await asyncio.sleep(.1)
                agent.tick()

        worker = asyncio.create_task(run())
        try:
            yield agent
        finally:
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)


async def serve(path: Path, incoming: asyncio.Queue, *, port):
    """Receive (request, reply_future) pairs from a trusted host, one per turn. None ends the host."""
    async with resident(path, port=port) as agent:
        while True:
            entry = await incoming.get()
            if entry is None:
                return
            request, reply = entry
            if reply.done():
                continue
            try:
                model.fields(request, "operation data")
                operation, data = request["operation"], request["data"]
                if operation == "workspace":
                    model.require(data is None or type(data) is str, "存档编号无效。")
                    result = agent.workspace(data)
                elif operation == "save":
                    model.fields(data, "doc version")
                    result = agent.save(data["doc"], data["version"])
                elif operation == "action":
                    result = dispatch(agent, data)
                elif operation == "status":
                    result = agent.status()
                elif operation == "map" and port:
                    model.require(agent.phase == "idle", "任务中不可换图。")
                    doc = model.read_map(port.rpc)
                    key = model.fingerprint(doc)
                    result = agent.draft(key) if any(item["key"] == key for item in agent.workspace()["maps"]) else doc
                else:
                    raise ValueError("不支持的机端请求。")
            except (ValueError, OSError) as error:
                reply.set_exception(error)
            else:
                reply.set_result(result)
            await asyncio.sleep(0)
