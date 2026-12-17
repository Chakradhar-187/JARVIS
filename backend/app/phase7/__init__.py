"""
JARVIS Phase 7 — Model Context Protocol (MCP) & Dynamic Reusable Skills Engine.

Adapted in pure Python from OpenJarvis (Apache License 2.0):
  - mcp/{protocol, transport, server, client, loader}.py + tools/mcp_adapter.py
  - skills/{types, parser, security, tool_translator, importer, loader, manager, executor}.py

All MCP transports, dynamic tool discovery, skill imports, and executions are
strictly governed by Phase 5 SecurityGateway, ApprovalStore, AuditLogger, SSRF,
file policy, InjectionScanner, and Emergency Stop.
"""

from .mcp_client import MCPClient, MCPConnectionManager, MCPServerConfig, mcp_manager
from .mcp_protocol import (
    INTERNAL_ERROR,
    INVALID_PARAMS,
    INVALID_REQUEST,
    MCPError,
    MCPNotification,
    MCPRequest,
    MCPResponse,
    METHOD_NOT_FOUND,
    PARSE_ERROR,
)
from .mcp_registry import DynamicMCPRegistry, RegisteredMCPTool, mcp_registry
from .mcp_server import MCPServer, MCPToolHandler
from .mcp_transport import (
    InProcessTransport,
    MCPTransport,
    StdioTransport,
    StreamableHTTPTransport,
)
from .skills import (
    SkillImportResult,
    SkillImporter,
    SkillManifest,
    SkillParser,
    SkillRegistryManager,
    SkillStep,
    TrustTier,
    skill_manager,
)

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
    "MCPTransport",
    "InProcessTransport",
    "StdioTransport",
    "StreamableHTTPTransport",
    "MCPServer",
    "MCPToolHandler",
    "MCPClient",
    "MCPServerConfig",
    "MCPConnectionManager",
    "mcp_manager",
    "DynamicMCPRegistry",
    "RegisteredMCPTool",
    "mcp_registry",
    "TrustTier",
    "SkillStep",
    "SkillManifest",
    "SkillParser",
    "SkillImporter",
    "SkillImportResult",
    "SkillRegistryManager",
    "skill_manager",
]
