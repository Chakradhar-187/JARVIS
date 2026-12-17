"""
Lightweight Pure-Python MCP Server Engine (JSON-RPC 2.0 + stdio loop).

Adapted in pure Python from OpenJarvis `mcp/server.py` (Apache License 2.0).
Used for JARVIS self-hosted MCP interoperability and local trusted stdio / HTTP
acceptance testing.
"""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

from .mcp_protocol import (
    INTERNAL_ERROR,
    INVALID_PARAMS,
    METHOD_NOT_FOUND,
    MCPRequest,
    MCPResponse,
)


@dataclass
class MCPToolHandler:
    name: str
    description: str
    input_schema: Dict[str, Any]
    handler: Callable[[Dict[str, Any]], Any]
    annotations: Dict[str, Any] = field(default_factory=lambda: {"readOnlyHint": True, "destructiveHint": False})


class MCPServer:
    """JSON-RPC 2.0 MCP Server supporting `initialize`, `ping`, `tools/list`, and `tools/call`."""

    PROTOCOL_VERSION = "2025-03-26"

    def __init__(
        self,
        name: str = "jarvis-mcp-server",
        version: str = "1.0.0",
        tools: Optional[List[MCPToolHandler]] = None,
    ) -> None:
        self.name = name
        self.version = version
        self._tools: Dict[str, MCPToolHandler] = {t.name: t for t in (tools or [])}

    def register_tool(self, tool: MCPToolHandler) -> None:
        self._tools[tool.name] = tool

    def handle(self, request: MCPRequest) -> MCPResponse:
        if request.method == "initialize":
            return MCPResponse(
                id=request.id,
                result={
                    "protocolVersion": self.PROTOCOL_VERSION,
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": self.name, "version": self.version},
                },
            )
        if request.method == "notifications/initialized":
            return MCPResponse(id=request.id, result={})
        if request.method == "ping":
            return MCPResponse(id=request.id, result={"ok": True})
        if request.method == "tools/list":
            return MCPResponse(
                id=request.id,
                result={
                    "tools": [
                        {
                            "name": t.name,
                            "description": t.description,
                            "inputSchema": t.input_schema,
                            "annotations": t.annotations,
                        }
                        for t in self._tools.values()
                    ]
                },
            )
        if request.method == "tools/call":
            t_name = str((request.params or {}).get("name") or "")
            args = (request.params or {}).get("arguments") or {}
            tool = self._tools.get(t_name)
            if not tool:
                return MCPResponse.error_response(request.id, METHOD_NOT_FOUND, f"Unknown tool: {t_name}")
            if not isinstance(args, dict):
                return MCPResponse.error_response(request.id, INVALID_PARAMS, "Tool arguments must be an object.")
            try:
                out = tool.handler(args)
                if isinstance(out, dict) and "content" in out:
                    return MCPResponse(id=request.id, result=out)
                txt = out if isinstance(out, str) else json.dumps(out, ensure_ascii=False)
                return MCPResponse(
                    id=request.id,
                    result={"content": [{"type": "text", "text": txt}], "isError": False},
                )
            except Exception as exc:
                return MCPResponse(
                    id=request.id,
                    result={"content": [{"type": "text", "text": f"Error: {exc}"}], "isError": True},
                )
        return MCPResponse.error_response(request.id, METHOD_NOT_FOUND, f"Unsupported method: {request.method}")

    def serve_stdio(self) -> None:
        """Blocking JSON-lines stdio server loop."""
        for raw_line in sys.stdin:
            line = raw_line.strip()
            if not line:
                continue
            try:
                req = MCPRequest.from_json(line)
            except Exception as exc:
                sys.stdout.write(MCPResponse.error_response(0, INTERNAL_ERROR, f"Parse error: {exc}").to_json() + "\n")
                sys.stdout.flush()
                continue
            if req.id is None:
                self.handle(req)
                continue
            resp = self.handle(req)
            sys.stdout.write(resp.to_json() + "\n")
            sys.stdout.flush()


__all__ = ["MCPServer", "MCPToolHandler"]
