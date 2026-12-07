"""MCP server exposing the tool layer. Auth: a ProcuraAI JWT (tenant + role) is read from
PROCURA_TOKEN for stdio use, so every tool call runs in that tenant under RLS with that role.
Tool visibility follows the role; write tools are off unless PROCURA_MCP_WRITES=1; no approve tool exists."""
from __future__ import annotations

import json
import os
from typing import Callable

import jwt
import mcp.types as types
from mcp.server.lowlevel import Server

from app.auth import Principal
from app.config import jwt_secret
from app.tools.registry import ToolError, available, call_tool


def principal_from_token(token: str) -> Principal:
    from uuid import UUID
    c = jwt.decode(token, jwt_secret(), algorithms=["HS256"], options={"require": ["exp", "sub", "org", "role"]})
    return Principal(UUID(c["sub"]), UUID(c["org"]), c["role"])


def build_server(get_principal: Callable[[], Principal], allow_writes: bool = False) -> Server:
    server = Server("procuraai")

    @server.list_tools()
    async def _list() -> list[types.Tool]:
        p = get_principal()
        return [types.Tool(name=t.name, description=t.description, inputSchema=t.input_model.model_json_schema())
                for t in available(p, allow_writes)]

    @server.call_tool()
    async def _call(name: str, arguments: dict):
        p = get_principal()  # re-resolved per call: expired tokens stop working mid-session
        try:
            res = await call_tool(name, arguments or {}, p, allow_writes)
        except ToolError as e:
            raise ValueError(str(e))
        return [types.TextContent(type="text", text=json.dumps(res, default=str))]

    return server


async def main():  # pragma: no cover  (stdio transport)
    from mcp.server.stdio import stdio_server
    from app import config, db
    db.init_engine(config.database_url())
    token = os.environ["PROCURA_TOKEN"]
    server = build_server(lambda: principal_from_token(token), os.environ.get("PROCURA_MCP_WRITES") == "1")
    async with stdio_server() as (r, w):
        await server.run(r, w, server.create_initialization_options())


if __name__ == "__main__":  # pragma: no cover
    import asyncio
    asyncio.run(main())
