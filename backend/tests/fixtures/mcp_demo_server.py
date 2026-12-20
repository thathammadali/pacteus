"""A tiny MCP server over stdio for the tests (what Firefox Control or any other server looks like from the outside)."""
import os
import sys
import time

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

server = MCPServer("demo")


@server.tool(annotations=ToolAnnotations(read_only_hint=True))
def echo(text: str) -> str:
    """Return the text it was given."""
    return f"echo:{text}"


@server.tool()
def shout(text: str) -> str:
    """Upper-case the text. (No hints: a client should ask first.)"""
    return text.upper()


@server.tool(annotations=ToolAnnotations(read_only_hint=True))
def secret_env() -> str:
    """Report whether the environment variable DEMO_SECRET reached the server (never its value)."""
    return "set" if os.environ.get("DEMO_SECRET") else "missing"


@server.tool(annotations=ToolAnnotations(read_only_hint=True))
def boom() -> str:
    """Always fails."""
    raise ValueError("this tool always fails")


@server.tool(annotations=ToolAnnotations(read_only_hint=True))
def slow(seconds: float = 5) -> str:
    """Wait, then answer."""
    time.sleep(seconds)
    return "done"


if __name__ == "__main__":
    if "--crash" in sys.argv:
        sys.stderr.write("demo server cannot start: missing configuration\n")
        sys.exit(3)
    server.run()
