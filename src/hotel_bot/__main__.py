"""Single CLI entry point for Hotel Bot V2."""

from __future__ import annotations

import argparse
import os
import sys

import uvicorn

from .config import Settings
from .web.app import create_app


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="hotel_bot",
        description="Hotel Bot V2 single-process runtime (PC dev or ARM64 HDU standalone).",
    )
    parser.add_argument("--mock", action="store_true", help="Use minimal in-memory mock robot backend.")
    parser.add_argument("--host", default=None, help="Bind host (default from .env or 0.0.0.0).")
    parser.add_argument("--port", type=int, default=None, help="Bind port (default from .env or 8080).")
    parser.add_argument("--no-voice", action="store_true", help="Disable LinkSoul voice adapter.")
    parser.add_argument("--legacy-env", action="store_true", help="Fallback to legacy V1 .env files if present.")
    parser.add_argument("--reload", action="store_true", help="Enable uvicorn auto-reload for local dev.")
    return parser


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8")

    args = build_parser().parse_args(argv)
    settings = Settings.load(legacy_env=args.legacy_env)
    host = args.host or settings.host
    port = args.port if args.port is not None else settings.port
    use_mock = bool(args.mock or settings.mock)
    use_voice = False if (args.no_voice or use_mock) else settings.voice_enabled

    mode_label = "MOCK" if use_mock else f"REAL HDU ({settings.bridge_url})"
    display_host = "127.0.0.1" if host == "0.0.0.0" else host
    print(f"=== Hotel Bot V2 ===")
    print(f"  Mode       : {mode_label}")
    print(f"  Voice      : {'ENABLED' if use_voice else 'DISABLED'}")
    print(f"  Dashboard  : http://{display_host}:{port}/")
    print(f"  OpenAPI    : http://{display_host}:{port}/docs")
    print(f"  Debug logs : http://{display_host}:{port}/api/debug/logs")
    print(f"  State      : http://{display_host}:{port}/api/state")

    if args.reload:
        os.environ["HOTEL_MOCK"] = "true" if use_mock else "false"
        os.environ["HOTEL_VOICE_ENABLED"] = "true" if use_voice else "false"
        uvicorn.run("hotel_bot.web.app:create_app", factory=True, host=host, port=port, reload=True)
        return 0

    app = create_app(settings, mock=use_mock, enable_voice=use_voice)
    uvicorn.run(app, host=host, port=port, log_level=settings.log_level.lower())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
