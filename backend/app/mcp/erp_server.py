"""A simulated ERP exposed as an MCP server. ProcuraAI consumes it through MCPERPAdapter,
so the system is both an MCP server (tool layer) and an MCP client (ERP integration).
create_purchase_order is idempotent on idempotency_key."""
from __future__ import annotations

import json

import mcp.types as types
from mcp.server.lowlevel import Server


def build_erp_server(store: dict | None = None) -> tuple[Server, dict]:
    store = store if store is not None else {}
    server = Server("erp-sim")

    @server.list_tools()
    async def _list():
        return [types.Tool(
            name="create_purchase_order", description="Create a purchase order in the ERP (idempotent).",
            inputSchema={"type": "object", "required": ["org_id", "idempotency_key", "payload"],
                         "properties": {"org_id": {"type": "string"}, "idempotency_key": {"type": "string"},
                                        "payload": {"type": "object"}}})]

    @server.call_tool()
    async def _call(name: str, arguments: dict):
        if name != "create_purchase_order":
            raise ValueError("unknown tool")
        k = (arguments["org_id"], arguments["idempotency_key"])
        dup = k in store
        if not dup:
            store[k] = dict(payload=arguments["payload"], erp_ref=f"ERP-{len(store) + 1:05d}")
        return [types.TextContent(type="text", text=json.dumps(dict(erp_ref=store[k]["erp_ref"], duplicate=dup)))]

    return server, store
