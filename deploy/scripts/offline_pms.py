"""Local-only adapters for the rehearsal process and its temporary PMS."""

from contextlib import asynccontextmanager
from unittest.mock import patch


def loopback_only(event, args):
    """Python audit hook installed only in standalone simulator/rehearsal processes."""
    if event in {"socket.connect", "socket.bind", "socket.sendto"}:
        address = args[1]
        if not isinstance(address, tuple):
            return  # AF_UNIX, e.g. an asyncio wakeup socket
        host = address[0]
    elif event in {"socket.getaddrinfo", "socket.gethostbyname", "socket.gethostbyaddr"}:
        host = args[0]
    else:
        return
    if host not in ("127.0.0.1", "::1", "localhost", b"127.0.0.1", b"::1", b"localhost"):
        raise PermissionError("Offline rehearsal permits loopback only")


def create_offline_pms(path):
    """Use B's real lifespan and routes, with no public calendar provider in this process."""
    from hotel_b import activities, sources
    from hotel_b.app import create_app

    if path.exists():
        raise ValueError("Offline PMS requires a new temporary database")
    app = create_app(path)
    original = app.router.lifespan_context

    def no_public_calendar(_source):
        raise OSError("Public activity feeds are offline")

    @asynccontextmanager
    async def lifespan(instance):
        settings = activities.DEFAULTS.model_copy(update={"auto_query": False})
        with patch.object(activities, "DEFAULTS", settings), patch.object(sources, "listings", no_public_calendar):
            async with original(instance) as state:
                yield state

    app.router.lifespan_context = lifespan
    return app
