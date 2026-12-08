"""MCP server (stdio, JSON-RPC) exposing the meeting memory read-only.

Minimal, spec-shaped: initialize / tools/list / tools/call. All handlers
open the DB read-only through memory.* helpers; no write tool exists.
Wire into Hermes (or any MCP client) as:  rem mcp
"""
from __future__ import annotations

import json
import sys

from . import memory
from .config import load_config

TOOLS = [
    {"name": "search_meetings",
     "description": "Full-text search over speaker turns of all recorded "
                    "meetings. Returns quotes with client/date/speaker "
                    "provenance.",
     "inputSchema": {"type": "object", "properties": {
         "query": {"type": "string"},
         "client": {"type": "string", "description": "optional filter"},
         "limit": {"type": "integer", "default": 10}},
         "required": ["query"]}},
    {"name": "get_meeting",
     "description": "Fetch one meeting: final memo + extracted facts. "
                    "Ref = job id or (partial) client name (latest match).",
     "inputSchema": {"type": "object",
                     "properties": {"ref": {"type": "string"}},
                     "required": ["ref"]}},
    {"name": "list_clients",
     "description": "All clients with meeting counts and date ranges.",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "ask",
     "description": "Answer a question strictly from indexed meetings, "
                    "with numbered citations.",
     "inputSchema": {"type": "object", "properties": {
         "question": {"type": "string"},
         "client": {"type": "string"}}, "required": ["question"]}},
]


def _call(name: str, args: dict) -> dict:
    cfg = load_config()
    if name == "search_meetings":
        return {"hits": memory.search(cfg, args["query"],
                                      client=args.get("client"),
                                      limit=int(args.get("limit") or 10))}
    if name == "get_meeting":
        mt = memory.meeting(cfg, args["ref"])
        return mt or {"error": "no matching meeting"}
    if name == "list_clients":
        return {"clients": memory.clients(cfg)}
    if name == "ask":
        return memory.ask(cfg, args["question"], client=args.get("client"))
    raise ValueError(f"unknown tool {name}")


def serve() -> None:
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError:
            continue
        rid, method = req.get("id"), req.get("method", "")
        params = req.get("params") or {}
        try:
            if method == "initialize":
                res = {"protocolVersion": "2024-11-05",
                       "capabilities": {"tools": {}},
                       "serverInfo": {"name": "remembrancer-memory",
                                      "version": "1.0"}}
            elif method in ("notifications/initialized", "ping"):
                res = {}
            elif method == "tools/list":
                res = {"tools": TOOLS}
            elif method == "tools/call":
                out = _call(params.get("name", ""), params.get("arguments")
                            or {})
                res = {"content": [{"type": "text",
                                    "text": json.dumps(out, indent=1)}],
                       "isError": False}
            else:
                print(json.dumps({"jsonrpc": "2.0", "id": rid,
                                  "error": {"code": -32601,
                                            "message": method}}),
                      flush=True)
                continue
            print(json.dumps({"jsonrpc": "2.0", "id": rid, "result": res}),
                  flush=True)
        except Exception as e:                       # noqa: BLE001
            print(json.dumps({"jsonrpc": "2.0", "id": rid,
                              "result": {"content": [{"type": "text",
                                                      "text": f"error: {e}"}],
                                         "isError": True}}), flush=True)


if __name__ == "__main__":
    serve()
