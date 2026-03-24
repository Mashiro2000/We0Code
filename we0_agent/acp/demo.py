"""Backward-compatible ACP demo entrypoint."""

from .server import ACPServer, DemoACPServer, run_server

__all__ = ["ACPServer", "DemoACPServer", "run_server"]
