from contextlib import ExitStack

import uvicorn

from .app import create_app
from .config import bind_server, server_addresses, server_urls, show_addresses


if __name__ == "__main__":
    with ExitStack() as stack:
        try:
            hosts, port, lan = server_addresses()
            sockets = bind_server(stack, hosts, port)
        except ValueError as exc:
            raise SystemExit(str(exc)) from None
        app = create_app(lan=lan)
        config = uvicorn.Config(app, port=port, access_log=False, proxy_headers=False)
        show_addresses(server_urls(hosts, port))
        uvicorn.Server(config).run(sockets=sockets)
