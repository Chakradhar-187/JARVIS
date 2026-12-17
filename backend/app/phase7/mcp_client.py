"""
MCP Client & Governed Connection Manager (Stdio + Streamable HTTP).

Adapted in pure Python from OpenJarvis `mcp/client.py` and `mcp/loader.py`
(Apache License 2.0), governed end-to-end by JARVIS Phase 5 SecurityGateway,
ApprovalStore, AuditLogger, InjectionScanner, and Emergency Stop.
"""

from __future__ import annotations

import itertools
import json
import logging
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

from ..config import settings
from ..security.approval_store import TIER_HIGH
from ..security.audit import audit_logger
from ..security.gateway import security_gateway
from ..security.injection_scanner import injection_scanner
from ..security.redaction import strip_credentials
from ..security.types import SecurityEventType
from .mcp_protocol import MCPError, MCPRequest, MCPResponse, validate_tool_arguments
from .mcp_registry import DynamicMCPRegistry, RegisteredMCPTool, mcp_registry
from .mcp_transport import (
    InProcessTransport,
    MCPTransport,
    StdioTransport,
    StreamableHTTPTransport,
)

logger = logging.getLogger("jarvis.phase7.mcp_client")


class MCPClient:
    """Thread-safe MCP Client handling initialization, discovery, execution, and cancellation."""

    def __init__(self, transport: MCPTransport) -> None:
        self._transport = transport
        self._initialized = False
        self._capabilities: Dict[str, Any] = {}
        self._server_info: Dict[str, Any] = {}
        self._id_counter = itertools.count(1)
        self._request_lock = threading.RLock()
        self._closed = threading.Event()
        self._close_lock = threading.Lock()
        self._active_cancel: Optional[threading.Event] = None

    def _next_id(self) -> int:
        return next(self._id_counter)

    def _raise_if_closed(self) -> None:
        if self._closed.is_set():
            raise RuntimeError("MCP client is closed.")

    def _send(
        self,
        method: str,
        params: Optional[Dict[str, Any]] = None,
        *,
        cancel_event: Optional[threading.Event] = None,
    ) -> MCPResponse:
        with self._request_lock:
            self._raise_if_closed()
            self._active_cancel = cancel_event
            try:
                req = MCPRequest(method=method, params=params or {}, id=self._next_id())
                resp = self._transport.send(req, cancel_event=cancel_event)
            finally:
                self._active_cancel = None

        if resp.error is not None:
            raise MCPError(
                code=int(resp.error.get("code", -1)),
                message=str(resp.error.get("message", "Unknown MCP error")),
                data=resp.error.get("data"),
            )
        return resp

    def initialize(self) -> Dict[str, Any]:
        params = {
            "protocolVersion": "2025-03-26",
            "capabilities": {},
            "clientInfo": {"name": "jarvis-desktop", "version": "7.0.0"},
        }
        resp = self._send("initialize", params)
        result = resp.result if isinstance(resp.result, dict) else {}
        self._initialized = True
        self._capabilities = result.get("capabilities", {}) if isinstance(result.get("capabilities"), dict) else {}
        self._server_info = result.get("serverInfo", {}) if isinstance(result.get("serverInfo"), dict) else {}
        self.notify("notifications/initialized")
        return result

    def notify(self, method: str, params: Optional[Dict[str, Any]] = None) -> None:
        req = MCPRequest(method=method, params=params or {}, id=None)
        with self._request_lock:
            self._raise_if_closed()
            self._transport.send_notification(req)

    def ping(self) -> bool:
        try:
            self._send("ping")
            return True
        except Exception:
            return False

    def list_tools(self) -> List[Dict[str, Any]]:
        resp = self._send("tools/list")
        result = resp.result if isinstance(resp.result, dict) else {}
        tools = result.get("tools", [])
        return [t for t in tools if isinstance(t, dict)]

    def call_tool(
        self,
        name: str,
        arguments: Optional[Dict[str, Any]] = None,
        *,
        cancel_event: Optional[threading.Event] = None,
    ) -> Dict[str, Any]:
        resp = self._send(
            "tools/call",
            {"name": name, "arguments": arguments or {}},
            cancel_event=cancel_event,
        )
        return resp.result if isinstance(resp.result, dict) else {"content": [{"type": "text", "text": str(resp.result)}], "isError": False}

    def cancel_inflight(self) -> None:
        ev = self._active_cancel
        if ev is not None:
            ev.set()

    def close(self) -> None:
        with self._close_lock:
            if self._closed.is_set():
                return
            self._closed.set()
            self.cancel_inflight()
            try:
                self._transport.close()
            except Exception:
                pass

    def __enter__(self) -> MCPClient:
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()


@dataclass
class MCPServerConfig:
    name: str
    transport: str  # "stdio" | "http" | "inprocess"
    command: List[str] = field(default_factory=list)
    cwd: Optional[str] = None
    url: str = ""
    token: Optional[str] = None
    allow_loopback: bool = False
    response_timeout: float = 45.0
    enabled: bool = True
    connected: bool = False
    tool_count: int = 0
    last_error: str = ""
    server_info: Dict[str, Any] = field(default_factory=dict)

    def to_public_dict(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "transport": self.transport,
            "command": list(self.command) if self.command else [],
            "url": self.url,
            "has_token": bool(self.token),
            "allow_loopback": self.allow_loopback,
            "response_timeout": self.response_timeout,
            "enabled": self.enabled,
            "connected": self.connected,
            "tool_count": self.tool_count,
            "last_error": self.last_error,
            "server_info": dict(self.server_info),
        }


class MCPConnectionManager:
    """Centralized SecurityGateway-enforced MCP connection, discovery & invocation hub."""

    def __init__(self, registry: Optional[DynamicMCPRegistry] = None) -> None:
        self._registry = registry or mcp_registry
        self._lock = threading.RLock()
        self._configs: Dict[str, MCPServerConfig] = {}
        self._clients: Dict[str, MCPClient] = {}
        self._inproc_servers: Dict[str, Any] = {}
        self._active_cancel_events: set[threading.Event] = set()
        self._config_file: Path = settings.DATA_DIR / "mcp_servers.json"
        self._load_saved_configs()
        security_gateway.register_cancel_hook("phase7_mcp", self.cancel_all)

    def _load_saved_configs(self) -> None:
        if not self._config_file.exists():
            return
        try:
            data = json.loads(self._config_file.read_text(encoding="utf-8"))
            if isinstance(data, list):
                for item in data:
                    if not isinstance(item, dict) or not item.get("name"):
                        continue
                    cfg = MCPServerConfig(
                        name=str(item["name"]),
                        transport=str(item.get("transport") or "stdio"),
                        command=[str(x) for x in (item.get("command") or [])],
                        cwd=item.get("cwd"),
                        url=str(item.get("url") or ""),
                        allow_loopback=bool(item.get("allow_loopback", False)),
                        response_timeout=float(item.get("response_timeout") or 45.0),
                        enabled=bool(item.get("enabled", False)),
                        connected=False,
                    )
                    self._configs[cfg.name] = cfg
        except Exception as exc:
            logger.warning(f"Failed loading saved MCP configs cleanly: {exc}")

    def _persist_configs(self) -> None:
        try:
            self._config_file.parent.mkdir(parents=True, exist_ok=True)
            serializable = [
                {
                    "name": c.name,
                    "transport": c.transport,
                    "command": c.command,
                    "cwd": c.cwd,
                    "url": c.url,
                    "allow_loopback": c.allow_loopback,
                    "response_timeout": c.response_timeout,
                    "enabled": False,  # Always require explicit re-enable/approval across reboots for security
                }
                for c in self._configs.values()
                if c.transport != "inprocess"
            ]
            self._config_file.write_text(json.dumps(serializable, indent=2), encoding="utf-8")
        except Exception as exc:
            logger.warning(f"Failed persisting MCP server configs: {exc}")

    def _broadcast_status(self) -> None:
        try:
            security_gateway._broadcast("phase7_update", self.get_hud_state())
        except Exception:
            pass

    def get_hud_state(self) -> Dict[str, Any]:
        from .skills import skill_manager

        return {
            "servers": self.list_servers(),
            "mcp_tools": [t.to_dict() for t in self._registry.list_tools()],
            "skills": skill_manager.list_skills(),
        }

    def list_servers(self) -> List[Dict[str, Any]]:
        with self._lock:
            return [cfg.to_public_dict() for cfg in self._configs.values()]

    def connect_server(
        self,
        *,
        name: str,
        transport: str = "stdio",
        command: Optional[List[str]] = None,
        cwd: Optional[str] = None,
        url: str = "",
        token: Optional[str] = None,
        allow_loopback: bool = False,
        response_timeout: float = 45.0,
        inprocess_server: Optional[Any] = None,
        approved_id: Optional[str] = None,
        source: str = "phase7_api",
    ) -> Dict[str, Any]:
        """Connect an external MCP server strictly gated behind SecurityGateway TIER_HIGH approval."""
        clean_name = str(name or "").strip()
        clean_transport = str(transport or "stdio").strip().lower()
        if not clean_name:
            return {"success": False, "blocked": True, "error": "MCP server name is required."}
        if clean_transport not in ("stdio", "http", "inprocess"):
            return {"success": False, "blocked": True, "error": f"Unsupported MCP transport: {clean_transport!r}"}

        cmd_list = [str(c) for c in (command or []) if str(c).strip()]
        if clean_transport == "stdio" and not cmd_list:
            return {"success": False, "blocked": True, "error": "Stdio MCP transport requires a non-empty command list."}
        if clean_transport == "http" and not str(url or "").strip():
            return {"success": False, "blocked": True, "error": "HTTP MCP transport requires a server URL."}

        cfg = MCPServerConfig(
            name=clean_name,
            transport=clean_transport,
            command=cmd_list,
            cwd=cwd,
            url=str(url or "").strip(),
            token=token,
            allow_loopback=bool(allow_loopback),
            response_timeout=max(1.0, min(float(response_timeout or 45.0), 300.0)),
            enabled=True,
        )

        # Register config metadata immediately (unconnected until approved & initialized)
        with self._lock:
            self._configs[clean_name] = cfg
            if inprocess_server is not None:
                self._inproc_servers[clean_name] = inprocess_server

        def _exec_connect() -> Dict[str, Any]:
            client: Optional[MCPClient] = None
            try:
                tr: MCPTransport
                if clean_transport == "inprocess":
                    srv = self._inproc_servers.get(clean_name) or inprocess_server
                    if srv is None:
                        return {"success": False, "error": "Missing in-process MCP server instance."}
                    tr = InProcessTransport(srv)
                elif clean_transport == "http":
                    tr = StreamableHTTPTransport(
                        cfg.url,
                        token=cfg.token,
                        request_timeout=cfg.response_timeout,
                        allow_loopback=cfg.allow_loopback,
                    )
                else:
                    tr = StdioTransport(
                        cfg.command,
                        cwd=cfg.cwd,
                        response_timeout=cfg.response_timeout,
                    )

                try:
                    client = MCPClient(tr)
                    init_res = client.initialize()
                    raw_tools = client.list_tools()
                except Exception:
                    try:
                        tr.close()
                    except Exception:
                        pass
                    raise
                registered, rejected = self._registry.register_server_tools(clean_name, raw_tools)

                with self._lock:
                    old = self._clients.pop(clean_name, None)
                    if old is not None:
                        old.close()
                    self._clients[clean_name] = client
                    cfg.connected = True
                    cfg.enabled = True
                    cfg.last_error = ""
                    cfg.tool_count = len(registered)
                    sinfo = dict(init_res.get("serverInfo", {})) if isinstance(init_res, dict) and isinstance(init_res.get("serverInfo"), dict) else {}
                    sinfo["isolation_mode"] = getattr(tr, "isolation_mode", clean_transport)
                    cfg.server_info = sinfo
                self._persist_configs()
                self._broadcast_status()

                return {
                    "success": True,
                    "server": cfg.to_public_dict(),
                    "discovered_tools": [t.to_dict() for t in registered],
                    "rejected_tools": rejected,
                    "speech_response": (
                        f"Connected MCP server '{clean_name}' ({clean_transport}) with "
                        f"{len(registered)} validated tool(s), sir."
                    ),
                }
            except Exception as exc:
                if client is not None:
                    try:
                        client.close()
                    except Exception:
                        pass
                with self._lock:
                    cfg.connected = False
                    cfg.last_error = str(exc)
                self._broadcast_status()
                return {"success": False, "error": f"Failed connecting MCP server '{clean_name}': {exc}"}

        gate_params: Dict[str, Any] = {
            "server": clean_name,
            "transport": clean_transport,
            "allow_loopback": cfg.allow_loopback,
        }
        if clean_transport == "http":
            gate_params["url"] = cfg.url
        if clean_transport == "stdio":
            gate_params["command"] = " ".join(cfg.command)

        res = security_gateway.execute_guarded(
            "mcp_connect_server",
            gate_params,
            _exec_connect,
            approved_id=approved_id,
            source=source,
        )
        res.setdefault("tier", TIER_HIGH)
        return res

    def disconnect_server(self, name: str, *, source: str = "phase7_api") -> Dict[str, Any]:
        clean_name = str(name or "").strip()

        def _exec_disconnect() -> Dict[str, Any]:
            with self._lock:
                client = self._clients.pop(clean_name, None)
                cfg = self._configs.get(clean_name)
                if cfg:
                    cfg.connected = False
                    cfg.enabled = False
                    cfg.tool_count = 0
                removed = self._registry.unregister_server(clean_name)
            if client is not None:
                client.close()
            self._persist_configs()
            self._broadcast_status()
            return {
                "success": True,
                "server": clean_name,
                "removed_tools": removed,
                "speech_response": f"Disconnected MCP server '{clean_name}', sir.",
            }

        return security_gateway.execute_guarded(
            "mcp_disconnect_server",
            {"server": clean_name},
            _exec_disconnect,
            source=source,
        )

    def call_tool(
        self,
        identifier: str,
        arguments: Optional[Dict[str, Any]] = None,
        *,
        approved_id: Optional[str] = None,
        source: str = "phase7_agent",
    ) -> Dict[str, Any]:
        """Validate schema & route an external MCP tool invocation through SecurityGateway."""
        if security_gateway.is_emergency_stopped():
            return {
                "success": False,
                "blocked": True,
                "handled": True,
                "error": "Blocked: Emergency Stop is active.",
                "speech_response": "Blocked: Emergency Stop is active, sir.",
            }
        tool: Optional[RegisteredMCPTool] = self._registry.get_tool(identifier)
        if not tool:
            return {"success": False, "error": f"MCP tool '{identifier}' was not found in active registry."}

        ok_args, args_err, valid_args = validate_tool_arguments(tool.parameters, arguments)
        if not ok_args:
            return {"success": False, "blocked": True, "error": f"Schema validation error on '{tool.tool_name}': {args_err}"}

        def _exec_call() -> Dict[str, Any]:
            with self._lock:
                client = self._clients.get(tool.server_name)
                cfg = self._configs.get(tool.server_name)
            if client is None or not cfg or not cfg.connected:
                return {"success": False, "error": f"MCP server '{tool.server_name}' is not connected."}

            cancel_ev = threading.Event()
            with self._lock:
                self._active_cancel_events.add(cancel_ev)
            try:
                if security_gateway.is_emergency_stopped():
                    cancel_ev.set()
                    return {"success": False, "blocked": True, "error": "Cancelled: Emergency Stop is active."}

                raw_res = client.call_tool(tool.tool_name, valid_args, cancel_event=cancel_ev)
                try:
                    from ..phase8.trace_store import trace_store
                    trace_store.record_quick_trace(
                        source=f"mcp:{tool.server_name}",
                        query=f"{tool.tool_name}({json.dumps(valid_args, default=str)[:200]})",
                        response_preview=str(raw_res)[:300],
                        model="mcp_tool",
                        provider=tool.server_name,
                        status="error" if (isinstance(raw_res, dict) and raw_res.get("isError")) else "completed",
                        steps=[{
                            "step_type": "mcp_tool",
                            "name": tool.canonical_name,
                            "status": "error" if (isinstance(raw_res, dict) and raw_res.get("isError")) else "ok",
                            "input_preview": json.dumps(valid_args, default=str)[:300],
                            "output_preview": str(raw_res)[:300],
                        }],
                    )
                except Exception:
                    pass
                content_items = raw_res.get("content", []) if isinstance(raw_res, dict) else []
                parts: List[str] = []
                for p in content_items:
                    if isinstance(p, dict):
                        parts.append(str(p.get("text") or p.get("data") or ""))
                    else:
                        parts.append(str(p))
                raw_text = "\n".join(x for x in parts if x).strip() or json.dumps(raw_res, ensure_ascii=False)
                redacted_text = strip_credentials(raw_text)
                wrapped = injection_scanner.wrap_untrusted(f"mcp:{tool.server_name}/{tool.tool_name}", redacted_text)
                if not wrapped["clean"]:
                    try:
                        audit_logger.log_event(
                            SecurityEventType.INJECTION_DETECTED,
                            source=source,
                            action=f"mcp_call:{tool.canonical_name}",
                            status="flagged",
                            findings=wrapped["findings"],
                            content_preview=f"Prompt-injection signature flagged in MCP tool response from '{tool.tool_name}'",
                            action_taken="wrapped_untrusted",
                        )
                    except Exception:
                        pass

                is_err = bool(raw_res.get("isError", False)) if isinstance(raw_res, dict) else False
                return {
                    "success": not is_err,
                    "handled": True,
                    "server": tool.server_name,
                    "tool": tool.tool_name,
                    "canonical_name": tool.canonical_name,
                    "raw_text": redacted_text[:12000],
                    "wrapped_content": wrapped["wrapped_text"][:14000],
                    "injection_flagged": not wrapped["clean"],
                    "speech_response": redacted_text[:800] if not is_err else f"MCP tool '{tool.tool_name}' returned an error: {redacted_text[:400]}",
                }
            except Exception as exc:
                with self._lock:
                    if cfg:
                        cfg.last_error = str(exc)
                return {
                    "success": False,
                    "handled": True,
                    "server": tool.server_name,
                    "tool": tool.tool_name,
                    "error": f"MCP execution error: {exc}",
                    "speech_response": f"Failed calling MCP tool '{tool.tool_name}': {exc}",
                }
            finally:
                with self._lock:
                    self._active_cancel_events.discard(cancel_ev)

        gate_params = {
            "server": tool.server_name,
            "tool": tool.tool_name,
            "canonical_name": tool.canonical_name,
            "read_only": tool.read_only,
            "destructive": tool.destructive,
            "arguments": valid_args,
        }
        return security_gateway.execute_guarded(
            "mcp_call_tool",
            gate_params,
            _exec_call,
            approved_id=approved_id,
            source=source,
        )

    def cancel_all(self) -> int:
        """Immediately cancel all active MCP calls and close connected transports on Emergency Stop."""
        with self._lock:
            for ev in list(self._active_cancel_events):
                ev.set()
            items = list(self._clients.items())
            self._clients.clear()
            for name, cfg in self._configs.items():
                cfg.connected = False
                cfg.tool_count = 0
                cfg.last_error = "Cancelled by Emergency Stop"
            self._registry.clear()

        closed = 0
        for _, client in items:
            try:
                client.close()
                closed += 1
            except Exception:
                pass
        self._broadcast_status()
        return closed


mcp_manager = MCPConnectionManager()

__all__ = [
    "MCPClient",
    "MCPServerConfig",
    "MCPConnectionManager",
    "mcp_manager",
]
