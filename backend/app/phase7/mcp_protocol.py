"""
MCP JSON-RPC 2.0 Protocol Types & JSON Schema Validators.

Adapted in pure Python from OpenJarvis `mcp/protocol.py` (Apache License 2.0).
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603

_VALID_TOOL_NAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_\-.]{0,63}$")
_VALID_JSON_SCHEMA_TYPES = frozenset({"string", "integer", "number", "boolean", "array", "object", "null"})


@dataclass
class MCPRequest:
    """JSON-RPC 2.0 request or notification (`id=None` omits id field)."""

    method: str
    params: Dict[str, Any] = field(default_factory=dict)
    id: Optional[int | str] = 0
    jsonrpc: str = "2.0"

    def to_dict(self) -> Dict[str, Any]:
        obj: Dict[str, Any] = {
            "jsonrpc": self.jsonrpc,
            "method": self.method,
            "params": self.params,
        }
        if self.id is not None:
            obj["id"] = self.id
        return obj

    def to_json(self) -> str:
        return json.dumps(self.to_dict())

    @classmethod
    def from_json(cls, data: str) -> MCPRequest:
        parsed = json.loads(data)
        if not isinstance(parsed, dict) or "method" not in parsed:
            raise ValueError("Invalid JSON-RPC request payload.")
        return cls(
            method=str(parsed["method"]),
            params=parsed.get("params") if isinstance(parsed.get("params"), dict) else {},
            id=parsed.get("id"),
            jsonrpc=str(parsed.get("jsonrpc", "2.0")),
        )


@dataclass
class MCPResponse:
    """JSON-RPC 2.0 response message."""

    result: Any = None
    error: Optional[Dict[str, Any]] = None
    id: int | str | None = 0
    jsonrpc: str = "2.0"

    def to_dict(self) -> Dict[str, Any]:
        obj: Dict[str, Any] = {"jsonrpc": self.jsonrpc, "id": self.id}
        if self.error is not None:
            obj["error"] = self.error
        else:
            obj["result"] = self.result
        return obj

    def to_json(self) -> str:
        return json.dumps(self.to_dict())

    @classmethod
    def from_json(cls, data: str) -> MCPResponse:
        parsed = json.loads(data)
        if not isinstance(parsed, dict):
            raise ValueError("Invalid JSON-RPC response object.")
        return cls(
            result=parsed.get("result"),
            error=parsed.get("error"),
            id=parsed.get("id", 0),
            jsonrpc=str(parsed.get("jsonrpc", "2.0")),
        )

    @classmethod
    def error_response(
        cls,
        id: int | str | None,
        code: int,
        message: str,
        data: Any = None,
    ) -> MCPResponse:
        error: Dict[str, Any] = {"code": int(code), "message": str(message)}
        if data is not None:
            error["data"] = data
        return cls(error=error, id=id)


@dataclass
class MCPNotification:
    """JSON-RPC 2.0 notification."""

    method: str
    params: Dict[str, Any] = field(default_factory=dict)
    jsonrpc: str = "2.0"

    def to_json(self) -> str:
        return json.dumps(
            {
                "jsonrpc": self.jsonrpc,
                "method": self.method,
                "params": self.params,
            }
        )


@dataclass
class MCPError(Exception):
    """MCP protocol exception."""

    code: int
    message: str
    data: Any = None

    def __str__(self) -> str:
        return f"MCPError({self.code}): {self.message}"


def validate_tool_schema(tool_dict: Dict[str, Any]) -> Tuple[bool, str, Dict[str, Any]]:
    """Validate and normalize an untrusted MCP tool schema dict."""
    if not isinstance(tool_dict, dict):
        return False, "Tool definition must be a JSON object.", {}

    name = str(tool_dict.get("name") or "").strip()
    if not _VALID_TOOL_NAME_RE.match(name):
        return False, f"Invalid MCP tool name {name!r}.", {}

    raw_schema = tool_dict.get("inputSchema")
    if raw_schema is None:
        raw_schema = {"type": "object", "properties": {}, "required": []}
    if not isinstance(raw_schema, dict):
        return False, f"Tool '{name}' inputSchema must be a dict.", {}

    schema_type = str(raw_schema.get("type") or "object").strip().lower()
    if schema_type != "object":
        return False, f"Tool '{name}' inputSchema top-level type must be 'object', got {schema_type!r}.", {}

    raw_props = raw_schema.get("properties", {})
    if raw_props is None:
        raw_props = {}
    if not isinstance(raw_props, dict):
        return False, f"Tool '{name}' inputSchema.properties must be a dict.", {}

    clean_props: Dict[str, Any] = {}
    for prop_name, prop_spec in raw_props.items():
        if not isinstance(prop_name, str) or not prop_name or len(prop_name) > 64:
            return False, f"Tool '{name}' contains invalid property key {prop_name!r}.", {}
        if not isinstance(prop_spec, dict):
            return False, f"Tool '{name}' property '{prop_name}' schema must be a dict.", {}
        p_type = prop_spec.get("type", "string")
        if isinstance(p_type, list):
            p_type = next((t for t in p_type if t != "null"), "string")
        p_type_s = str(p_type).lower()
        if p_type_s not in _VALID_JSON_SCHEMA_TYPES:
            return False, f"Tool '{name}' property '{prop_name}' has invalid type {p_type!r}.", {}
        entry: Dict[str, Any] = {
            "type": p_type_s,
            "description": str(prop_spec.get("description") or "")[:400],
        }
        if isinstance(prop_spec.get("enum"), list) and prop_spec["enum"]:
            entry["enum"] = list(prop_spec["enum"])[:50]
        if p_type_s == "array" and isinstance(prop_spec.get("items"), dict):
            entry["items"] = dict(prop_spec["items"])
        if p_type_s == "object" and isinstance(prop_spec.get("properties"), dict):
            entry["properties"] = dict(prop_spec["properties"])
        clean_props[prop_name] = entry

    raw_req = raw_schema.get("required") or []
    if not isinstance(raw_req, list):
        return False, f"Tool '{name}' inputSchema.required must be a list.", {}
    clean_req = [str(r) for r in raw_req if isinstance(r, str) and r in clean_props]

    normalized = {
        "type": "object",
        "properties": clean_props,
        "required": clean_req,
        "additionalProperties": bool(raw_schema.get("additionalProperties", True)),
    }
    return True, "OK", normalized


def validate_tool_arguments(schema: Dict[str, Any], arguments: Any) -> Tuple[bool, str, Dict[str, Any]]:
    """Validate call arguments strictly against normalized JSON Schema before RPC dispatch."""
    if arguments is None:
        args: Dict[str, Any] = {}
    elif isinstance(arguments, dict):
        args = dict(arguments)
    else:
        return False, "Tool arguments must be a JSON object.", {}

    props = schema.get("properties", {}) if isinstance(schema, dict) else {}
    required = schema.get("required", []) if isinstance(schema, dict) else []

    for req_key in required:
        if req_key not in args or args[req_key] is None:
            return False, f"Missing required parameter '{req_key}'.", {}

    for k, val in args.items():
        spec = props.get(k)
        if spec is None:
            if not schema.get("additionalProperties", True):
                return False, f"Unknown parameter '{k}'.", {}
            continue
        if val is None:
            continue
        expected = spec.get("type", "string")
        if expected == "string" and not isinstance(val, str):
            return False, f"Parameter '{k}' must be a string.", {}
        if expected == "integer" and (isinstance(val, bool) or not isinstance(val, int)):
            return False, f"Parameter '{k}' must be an integer.", {}
        if expected == "number" and (isinstance(val, bool) or not isinstance(val, (int, float))):
            return False, f"Parameter '{k}' must be a number.", {}
        if expected == "boolean" and not isinstance(val, bool):
            return False, f"Parameter '{k}' must be a boolean.", {}
        if expected == "array" and not isinstance(val, list):
            return False, f"Parameter '{k}' must be an array.", {}
        if expected == "object" and not isinstance(val, dict):
            return False, f"Parameter '{k}' must be an object.", {}
        if "enum" in spec and val not in spec["enum"]:
            return False, f"Parameter '{k}' value {val!r} is not in allowed enum {spec['enum']}.", {}

    return True, "OK", args


__all__ = [
    "INTERNAL_ERROR",
    "INVALID_PARAMS",
    "INVALID_REQUEST",
    "MCPError",
    "MCPNotification",
    "MCPRequest",
    "MCPResponse",
    "METHOD_NOT_FOUND",
    "PARSE_ERROR",
    "validate_tool_schema",
    "validate_tool_arguments",
]
