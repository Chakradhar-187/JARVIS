"""
Windows-Compatible MCP Transports (InProcess, Hardened Stdio, SSRF-Gated Streamable HTTP).

Adapted in pure Python from OpenJarvis `mcp/transport.py` (Apache License 2.0)
with JARVIS security enhancements:
  - Credential-stripped environment on stdio child servers
  - Cancellable request wait loop (`cancel_event`) and daemon Windows pipe readers
  - SSRF check enforcement on HTTP transport unless explicitly exempted
"""

from __future__ import annotations

import logging
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
from abc import ABC, abstractmethod
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, List, Optional
from urllib.parse import urlparse

import httpx

from ..phase6.sandbox import SandboxHandle, windows_sandbox
from ..security.ssrf import check_ssrf
from .mcp_protocol import MCPRequest, MCPResponse

if TYPE_CHECKING:
    from .mcp_server import MCPServer

logger = logging.getLogger("jarvis.phase7.mcp_transport")

_SECRET_ENV_SUBSTRINGS = (
    "KEY",
    "TOKEN",
    "SECRET",
    "PASS",
    "AUTH",
    "CRED",
    "GEMINI",
    "GROQ",
    "FISH",
    "GMAIL",
    "GOOGLE",
    "OAUTH",
    "COOKIE",
    "SESSION",
)

_SHELL_META_RE = re.compile(r"[|&;<>`$\n\r]")


def build_safe_mcp_env(extra_env: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    """Construct a credential-free subprocess environment for local stdio MCP servers."""
    env: Dict[str, str] = {}
    for k, v in os.environ.items():
        up = k.upper()
        if any(s in up for s in _SECRET_ENV_SUBSTRINGS):
            continue
        env[k] = v
    env["PYTHONUNBUFFERED"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    if extra_env:
        for k, v in extra_env.items():
            up = str(k).upper()
            if any(s in up for s in _SECRET_ENV_SUBSTRINGS):
                continue
            env[str(k)] = str(v)
    return env


class MCPTransport(ABC):
    """Abstract transport layer for MCP JSON-RPC 2.0 communication."""

    @abstractmethod
    def send(self, request: MCPRequest, *, cancel_event: Optional[threading.Event] = None) -> MCPResponse:
        """Send a JSON-RPC request and return the matching response."""

    def send_notification(self, request: MCPRequest) -> None:
        self.send(request)

    @abstractmethod
    def close(self) -> None:
        """Release underlying transport handles/connections."""


class InProcessTransport(MCPTransport):
    """Direct zero-overhead in-process transport routed to a local MCPServer."""

    def __init__(self, server: MCPServer) -> None:
        self._server = server
        self._closed = False

    def send(self, request: MCPRequest, *, cancel_event: Optional[threading.Event] = None) -> MCPResponse:
        if self._closed:
            raise RuntimeError("InProcessTransport is closed.")
        if cancel_event and cancel_event.is_set():
            raise RuntimeError("MCP request cancelled before execution.")
        return self._server.handle(request)

    def send_notification(self, request: MCPRequest) -> None:
        if not self._closed:
            self._server.handle(request)

    def close(self) -> None:
        self._closed = True


class StdioTransport(MCPTransport):
    """Windows-safe JSON-RPC over stdin/stdout subprocess transport."""

    _STDOUT_QUEUE_SIZE = 1024
    _STDOUT_EOF = object()

    def __init__(
        self,
        command: List[str],
        *,
        cwd: Optional[str | Path] = None,
        env: Optional[Dict[str, str]] = None,
        response_timeout: float = 45.0,
        allow_internet: bool = False,
    ) -> None:
        if not command or not isinstance(command, list):
            raise ValueError("StdioTransport command must be a non-empty argument list.")
        if response_timeout <= 0:
            raise ValueError("response_timeout must be positive.")

        clean_cmd: List[str] = []
        for tok in command:
            s = str(tok or "").strip()
            if not s or _SHELL_META_RE.search(s) or "\x00" in s:
                raise ValueError(f"Unsafe token in MCP command: {tok!r}")
            clean_cmd.append(s)

        exe_low = Path(clean_cmd[0]).name.lower()
        if exe_low in ("cmd", "cmd.exe", "powershell", "powershell.exe", "pwsh", "pwsh.exe", "sh", "bash"):
            raise ValueError(f"Shell interpreter '{exe_low}' is forbidden as direct MCP transport binary.")

        resolved_exe = clean_cmd[0]
        if not Path(resolved_exe).exists():
            which_exe = shutil.which(resolved_exe)
            if not which_exe:
                raise FileNotFoundError(f"MCP server executable not found: {clean_cmd[0]!r}")
            resolved_exe = which_exe
        clean_cmd[0] = resolved_exe

        self._command = clean_cmd
        self._cwd = str(Path(cwd).resolve()) if cwd else None
        self._env = build_safe_mcp_env(env)
        self._response_timeout = float(response_timeout)
        self._allow_internet = bool(allow_internet)
        self._process: Optional[subprocess.Popen[str]] = None
        self._sandbox_handle: Optional[SandboxHandle] = None
        self._stdin_stream: Optional[Any] = None
        self._stdout_stream: Optional[Any] = None
        self._stderr_stream: Optional[Any] = None
        self.isolation_mode: str = "unstarted"
        self._stdout_queue: queue.Queue[Any] = queue.Queue(maxsize=self._STDOUT_QUEUE_SIZE)
        self._reader_stop = threading.Event()
        self._reader_thread: Optional[threading.Thread] = None
        self._stderr_thread: Optional[threading.Thread] = None
        self._request_lock = threading.Lock()
        self._start()

    def _start(self) -> None:
        if sys.platform == "win32":
            cwd_p = Path(self._cwd) if self._cwd else None
            handle, stdin_f, stdout_f, stderr_f, msg = windows_sandbox.spawn_stdio_isolated(
                self._command,
                cwd=cwd_p,
                extra_env=self._env,
                allow_internet=self._allow_internet,
                max_processes=8,
            )
            if not handle or stdin_f is None or stdout_f is None:
                raise RuntimeError(f"Blocked fail-closed: MCP stdio AppContainer launch failed ({msg}).")
            self._sandbox_handle = handle
            self._stdin_stream = stdin_f
            self._stdout_stream = stdout_f
            self._stderr_stream = stderr_f
            self.isolation_mode = handle.isolation_mode
        else:
            self._process = subprocess.Popen(
                self._command,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                cwd=self._cwd,
                env=self._env,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                shell=False,
            )
            self._stdin_stream = self._process.stdin
            self._stdout_stream = self._process.stdout
            self._stderr_stream = self._process.stderr
            self.isolation_mode = "posix_subprocess"

        self._reader_thread = threading.Thread(
            target=self._read_stdout,
            name="jarvis-mcp-stdout",
            daemon=True,
        )
        self._reader_thread.start()
        self._stderr_thread = threading.Thread(
            target=self._drain_stderr,
            args=(self._stderr_stream,),
            name="jarvis-mcp-stderr",
            daemon=True,
        )
        self._stderr_thread.start()

    def _is_alive(self) -> bool:
        if self._sandbox_handle is not None:
            try:
                import win32event
                return win32event.WaitForSingleObject(self._sandbox_handle.process_handle, 0) != win32event.WAIT_OBJECT_0
            except Exception:
                return False
        if self._process is not None:
            return self._process.poll() is None
        return False

    def _read_stdout(self) -> None:
        stdout = self._stdout_stream
        if stdout is None:
            return
        try:
            while not self._reader_stop.is_set():
                line = stdout.readline()
                if not line:
                    break
                while not self._reader_stop.is_set():
                    try:
                        self._stdout_queue.put(line, timeout=0.1)
                        break
                    except queue.Full:
                        continue
        except Exception:
            pass
        finally:
            try:
                self._stdout_queue.put_nowait(self._STDOUT_EOF)
            except queue.Full:
                pass

    def _drain_stderr(self, stderr_stream: Optional[Any]) -> None:
        if stderr_stream is None:
            return
        try:
            for line in stderr_stream:
                line = line.rstrip("\r\n")
                if line:
                    logger.debug("[MCP stderr] %s", line[:300])
        except Exception:
            pass

    def _next_stdout_line(
        self,
        deadline: float,
        request_id: Any,
        cancel_event: Optional[threading.Event] = None,
    ) -> str:
        while True:
            if self._reader_stop.is_set():
                raise RuntimeError("MCP stdio transport closed.")
            if cancel_event and cancel_event.is_set():
                raise RuntimeError("MCP request cancelled.")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(f"Timed out waiting for MCP response id {request_id!r}")
            try:
                item = self._stdout_queue.get(timeout=min(0.15, remaining))
            except queue.Empty:
                continue
            if item is self._STDOUT_EOF:
                raise RuntimeError("MCP server closed stdout without replying.")
            return str(item)

    def send(self, request: MCPRequest, *, cancel_event: Optional[threading.Event] = None) -> MCPResponse:
        import json as _json

        with self._request_lock:
            if self._stdin_stream is None or self._stdout_stream is None or not self._is_alive():
                raise RuntimeError("MCP stdio transport process is not running.")
            if cancel_event and cancel_event.is_set():
                raise RuntimeError("MCP request cancelled before write.")

            self._stdin_stream.write(request.to_json() + "\n")
            self._stdin_stream.flush()

            deadline = time.monotonic() + self._response_timeout
            while True:
                line = self._next_stdout_line(deadline, request.id, cancel_event=cancel_event).strip()
                if not line:
                    continue
                try:
                    parsed = _json.loads(line)
                except ValueError:
                    continue
                if (
                    isinstance(parsed, dict)
                    and "id" in parsed
                    and ("result" in parsed or "error" in parsed)
                    and parsed["id"] == request.id
                ):
                    return MCPResponse.from_json(line)

    def send_notification(self, request: MCPRequest) -> None:
        with self._request_lock:
            if self._stdin_stream is None or not self._is_alive():
                raise RuntimeError("MCP stdio transport process is not running.")
            self._stdin_stream.write(request.to_json() + "\n")
            self._stdin_stream.flush()

    def close(self) -> None:
        self._reader_stop.set()
        try:
            self._stdout_queue.put_nowait(self._STDOUT_EOF)
        except queue.Full:
            pass
        for st in (self._stdin_stream, self._stdout_stream, self._stderr_stream):
            if st is not None:
                try:
                    st.close()
                except Exception:
                    pass
        self._stdin_stream = self._stdout_stream = self._stderr_stream = None
        sh = self._sandbox_handle
        self._sandbox_handle = None
        if sh is not None:
            windows_sandbox.terminate_handle(sh)
        proc = self._process
        self._process = None
        if proc is not None:
            try:
                proc.terminate()
                proc.wait(timeout=2.5)
            except Exception:
                try:
                    proc.kill()
                    proc.wait(timeout=2.0)
                except Exception:
                    pass


class StreamableHTTPTransport(MCPTransport):
    """MCP Streamable HTTP transport (`application/json` & `text/event-stream`)."""

    def __init__(
        self,
        url: str,
        *,
        token: Optional[str] = None,
        connect_timeout: float = 10.0,
        request_timeout: float = 45.0,
        allow_loopback: bool = False,
    ) -> None:
        clean_url = str(url or "").strip()
        if not allow_loopback:
            ssrf_err = check_ssrf(clean_url)
            if ssrf_err:
                raise ValueError(f"Blocked by SSRF policy: {ssrf_err}")
        else:
            pu = urlparse(clean_url)
            if (pu.scheme or "").lower() not in ("http", "https") or (pu.hostname or "").lower() not in ("127.0.0.1", "localhost"):
                ssrf_err = check_ssrf(clean_url)
                if ssrf_err:
                    raise ValueError(f"Blocked by SSRF policy: {ssrf_err}")

        self._url = clean_url
        self._token = token
        self._session_id: Optional[str] = None
        self._closed = False
        self._request_lock = threading.Lock()
        self._client = httpx.Client(
            timeout=httpx.Timeout(
                connect=connect_timeout,
                read=request_timeout,
                write=request_timeout,
                pool=connect_timeout,
            ),
            follow_redirects=False,
        )

    def _safe_url(self) -> str:
        parsed = urlparse(self._url)
        return f"{parsed.scheme}://{parsed.netloc}"

    def _build_headers(self) -> Dict[str, str]:
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        if self._session_id:
            headers["Mcp-Session-Id"] = self._session_id
        return headers

    def _post(self, request: MCPRequest) -> httpx.Response:
        if self._closed:
            raise RuntimeError("StreamableHTTPTransport is closed.")
        headers = self._build_headers()
        try:
            response = self._client.post(
                self._url,
                json=request.to_dict(),
                headers=headers,
            )
            response.raise_for_status()
        except httpx.ConnectError as exc:
            raise RuntimeError(f"Failed to connect to MCP server at {self._safe_url()}: {exc}") from exc
        except httpx.TimeoutException as exc:
            raise TimeoutError(f"Timeout communicating with MCP server at {self._safe_url()}: {exc}") from exc
        except httpx.HTTPStatusError as exc:
            raise RuntimeError(f"MCP server at {self._safe_url()} returned HTTP {exc.response.status_code}") from exc

        sid = response.headers.get("mcp-session-id")
        if sid:
            self._session_id = sid
        return response

    @staticmethod
    def _extract_json_from_sse(text: str) -> str:
        last_data = ""
        for line in text.splitlines():
            if line.startswith("data:"):
                last_data = line[len("data:") :].strip()
        if not last_data:
            raise RuntimeError("SSE response contained no 'data:' JSON-RPC payload.")
        return last_data

    def send(self, request: MCPRequest, *, cancel_event: Optional[threading.Event] = None) -> MCPResponse:
        with self._request_lock:
            if cancel_event and cancel_event.is_set():
                raise RuntimeError("MCP HTTP request cancelled before dispatch.")
            response = self._post(request)
            if cancel_event and cancel_event.is_set():
                raise RuntimeError("MCP HTTP request cancelled.")
            ctype = response.headers.get("content-type", "")
            body = response.text
            if "text/event-stream" in ctype or body.lstrip().startswith("event:"):
                body = self._extract_json_from_sse(body)
            return MCPResponse.from_json(body)

    def send_notification(self, request: MCPRequest) -> None:
        with self._request_lock:
            self._post(request)

    def close(self) -> None:
        self._closed = True
        try:
            self._client.close()
        except Exception:
            pass


__all__ = [
    "MCPTransport",
    "InProcessTransport",
    "StdioTransport",
    "StreamableHTTPTransport",
    "build_safe_mcp_env",
]
