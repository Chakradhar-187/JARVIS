"""Win32 Named Pipe <-> Python ASGI v3 bridge for Zero-Cap AppContainer FastAPI/ASGI servers.

Launched inside a Zero-Capability Windows AppContainer where ``socket.bind`` is
blocked by kernel policy. Bridges ``\\\\.\\pipe\\LOCAL\\<JARVIS_AC_PIPE_NAME>`` to the
host ``Win32PipeTcpProxy`` so workspace FastAPI / Starlette / ASGI apps run cleanly at
``http://127.0.0.1:<port>`` without relaxing any network or filesystem isolation.
"""

from __future__ import annotations

import asyncio
import ctypes
from ctypes import wintypes
import importlib
import os
import runpy
import sys
import threading
import types
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple
from urllib.parse import unquote

_PIPE_ACCESS_DUPLEX = 0x00000003
_PIPE_TYPE_BYTE = 0x00000000
_PIPE_READMODE_BYTE = 0x00000000
_PIPE_WAIT = 0x00000000
_PIPE_UNLIMITED_INSTANCES = 255
_INVALID_HANDLE_VALUE = wintypes.HANDLE(-1).value
_ERROR_PIPE_CONNECTED = 535

_KERNEL32 = ctypes.WinDLL("kernel32", use_last_error=True)

_KERNEL32.CreateNamedPipeW.argtypes = [
    wintypes.LPCWSTR,
    wintypes.DWORD,
    wintypes.DWORD,
    wintypes.DWORD,
    wintypes.DWORD,
    wintypes.DWORD,
    wintypes.DWORD,
    wintypes.LPVOID,
]
_KERNEL32.CreateNamedPipeW.restype = wintypes.HANDLE

_KERNEL32.ConnectNamedPipe.argtypes = [wintypes.HANDLE, wintypes.LPVOID]
_KERNEL32.ConnectNamedPipe.restype = wintypes.BOOL

_KERNEL32.DisconnectNamedPipe.argtypes = [wintypes.HANDLE]
_KERNEL32.DisconnectNamedPipe.restype = wintypes.BOOL

_KERNEL32.ReadFile.argtypes = [
    wintypes.HANDLE,
    wintypes.LPVOID,
    wintypes.DWORD,
    ctypes.POINTER(wintypes.DWORD),
    wintypes.LPVOID,
]
_KERNEL32.ReadFile.restype = wintypes.BOOL

_KERNEL32.WriteFile.argtypes = [
    wintypes.HANDLE,
    wintypes.LPCVOID,
    wintypes.DWORD,
    ctypes.POINTER(wintypes.DWORD),
    wintypes.LPVOID,
]
_KERNEL32.WriteFile.restype = wintypes.BOOL

_KERNEL32.FlushFileBuffers.argtypes = [wintypes.HANDLE]
_KERNEL32.FlushFileBuffers.restype = wintypes.BOOL

_KERNEL32.CloseHandle.argtypes = [wintypes.HANDLE]
_KERNEL32.CloseHandle.restype = wintypes.BOOL


_HTTP_STATUS_REASONS: Dict[int, str] = {
    200: "OK",
    201: "Created",
    202: "Accepted",
    204: "No Content",
    301: "Moved Permanently",
    302: "Found",
    304: "Not Modified",
    307: "Temporary Redirect",
    400: "Bad Request",
    401: "Unauthorized",
    403: "Forbidden",
    404: "Not Found",
    405: "Method Not Allowed",
    409: "Conflict",
    422: "Unprocessable Content",
    429: "Too Many Requests",
    500: "Internal Server Error",
    502: "Bad Gateway",
    503: "Service Unavailable",
}


def _resolve_target_from_argv(args: List[str], cwd: Path) -> Tuple[Optional[str], Optional[Path]]:
    """Extract either `module:attr` or script `Path` from Python/Uvicorn launch args."""
    cleaned = [str(a).strip() for a in args if str(a).strip()]
    if "-m" in cleaned:
        idx = cleaned.index("-m")
        if idx + 1 < len(cleaned) and cleaned[idx + 1].lower() == "uvicorn":
            for tok in cleaned[idx + 2 :]:
                if not tok.startswith("-") and ":" in tok:
                    return tok, None
    for tok in cleaned:
        if tok.startswith("-"):
            continue
        if ":" in tok and not (len(tok) > 1 and tok[1] == ":"):
            return tok, None
        cand = Path(tok)
        if not cand.is_absolute():
            cand = cwd / cand
        if cand.exists() and cand.suffix.lower() == ".py":
            return None, cand.resolve(strict=False)
    return None, None


def _load_asgi_app(args: List[str], cwd: Path) -> Callable[..., Awaitable[Any]]:
    """Import FastAPI/ASGI app cleanly, intercepting uvicorn.run(...) calls in workspace scripts."""
    cwd_str = str(cwd)
    if cwd_str not in sys.path:
        sys.path.insert(0, cwd_str)

    captured: Dict[str, Any] = {"app": None}

    class _CapturedAppSignal(BaseException):
        pass

    def _intercept_uvicorn_run(app_obj: Any, *a: Any, **kw: Any) -> None:
        captured["app"] = app_obj
        raise _CapturedAppSignal()

    try:
        uv_mod = importlib.import_module("uvicorn")
        uv_mod.run = _intercept_uvicorn_run  # type: ignore[attr-defined]
    except Exception:
        shim = types.ModuleType("uvicorn")
        shim.run = _intercept_uvicorn_run  # type: ignore[attr-defined]
        sys.modules["uvicorn"] = shim

    target_str, script_path = _resolve_target_from_argv(args, cwd)
    if target_str:
        mod_name, _, attr_name = target_str.partition(":")
        mod = importlib.import_module(mod_name)
        app_obj = getattr(mod, attr_name or "app")
        return app_obj

    if script_path is None:
        raise RuntimeError(f"Could not resolve Python ASGI target or script from args={args!r}")

    ns: Dict[str, Any] = {}
    try:
        ns = runpy.run_path(str(script_path), run_name="__main__")
    except _CapturedAppSignal:
        pass
    except SystemExit as syse:
        if syse.code not in (None, 0):
            raise RuntimeError(f"{script_path.name} exited with SystemExit({syse.code}) before serving.") from syse

    app_obj = captured.get("app")
    if isinstance(app_obj, str) and ":" in app_obj:
        mod_name, _, attr_name = app_obj.partition(":")
        mod = importlib.import_module(mod_name)
        return getattr(mod, attr_name)
    if callable(app_obj):
        return app_obj

    for cand_name in ("app", "application", "api", "fastapi_app"):
        obj = ns.get(cand_name)
        if callable(obj):
            return obj

    for val in ns.values():
        if callable(val) and hasattr(val, "router") and hasattr(val, "routes"):
            return val

    raise RuntimeError(f"No FastAPI/ASGI app found in {script_path.name}.")


class _PipeAsgiServer:
    """Persistent asyncio ASGI runtime handling HTTP/1.1 connections from Win32 Named Pipes."""

    def __init__(self, app: Any, pipe_name: str, virtual_port: int) -> None:
        self.app = app
        self.pipe_path = f"\\\\.\\pipe\\LOCAL\\{pipe_name}"
        self.virtual_port = int(virtual_port or 8000)
        self._loop = asyncio.new_event_loop()
        self._lifespan_in: Optional[asyncio.Queue] = None
        self._lifespan_out: Optional[asyncio.Queue] = None
        self._lifespan_task: Optional[asyncio.Task] = None
        self._ready = threading.Event()
        self._loop_thread = threading.Thread(target=self._run_loop, name="ac-asgi-loop", daemon=True)
        self._executor = ThreadPoolExecutor(max_workers=8, thread_name_prefix="ac-pipe-req")

    def _run_loop(self) -> None:
        asyncio.set_event_loop(self._loop)
        self._loop.run_until_complete(self._startup_lifespan())
        self._ready.set()
        self._loop.run_forever()

    async def _startup_lifespan(self) -> None:
        self._lifespan_in = asyncio.Queue()
        self._lifespan_out = asyncio.Queue()

        async def _recv() -> Dict[str, Any]:
            assert self._lifespan_in is not None
            return await self._lifespan_in.get()

        async def _send(msg: Dict[str, Any]) -> None:
            assert self._lifespan_out is not None
            await self._lifespan_out.put(msg)

        scope = {"type": "lifespan", "asgi": {"version": "3.0", "spec_version": "2.0"}}

        async def _run_ls() -> None:
            try:
                await self.app(scope, _recv, _send)
            except Exception as exc:
                assert self._lifespan_out is not None
                await self._lifespan_out.put({"type": "lifespan.startup.failed", "message": str(exc)})

        self._lifespan_task = self._loop.create_task(_run_ls())
        await self._lifespan_in.put({"type": "lifespan.startup"})
        try:
            msg = await asyncio.wait_for(self._lifespan_out.get(), timeout=15.0)
            if msg.get("type") == "lifespan.startup.failed":
                raise RuntimeError(f"ASGI lifespan startup failed: {msg.get('message', '')}")
        except asyncio.TimeoutError:
            pass

    async def _dispatch_http(self, raw_req: bytes) -> bytes:
        hdr_end = raw_req.find(b"\r\n\r\n")
        if hdr_end < 0:
            return b"HTTP/1.1 400 Bad Request\r\nConnection: close\r\nContent-Length: 0\r\n\r\n"

        head_bytes = raw_req[:hdr_end]
        body_bytes = raw_req[hdr_end + 4 :]
        lines = head_bytes.split(b"\r\n")
        req_line = lines[0].decode("latin-1", errors="replace").split(" ")
        if len(req_line) < 2:
            return b"HTTP/1.1 400 Bad Request\r\nConnection: close\r\nContent-Length: 0\r\n\r\n"

        method = req_line[0].upper()
        target = req_line[1]
        raw_path_s, _, query_s = target.partition("?")
        decoded_path = unquote(raw_path_s) or "/"

        asgi_headers: List[Tuple[bytes, bytes]] = []
        for hline in lines[1:]:
            if b":" not in hline:
                continue
            k, _, v = hline.partition(b":")
            asgi_headers.append((k.strip().lower(), v.strip()))

        scope: Dict[str, Any] = {
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": "2.3"},
            "http_version": "1.1",
            "method": method,
            "scheme": "http",
            "path": decoded_path,
            "raw_path": raw_path_s.encode("ascii", errors="ignore"),
            "query_string": query_s.encode("ascii", errors="ignore"),
            "root_path": "",
            "headers": asgi_headers,
            "client": ("127.0.0.1", 0),
            "server": ("127.0.0.1", self.virtual_port),
        }

        body_sent = False

        async def _recv() -> Dict[str, Any]:
            nonlocal body_sent
            if not body_sent:
                body_sent = True
                return {"type": "http.request", "body": body_bytes, "more_body": False}
            await asyncio.sleep(0.05)
            return {"type": "http.disconnect"}

        status_code = 500
        resp_headers: List[Tuple[bytes, bytes]] = []
        resp_chunks: List[bytes] = []

        async def _send(msg: Dict[str, Any]) -> None:
            nonlocal status_code, resp_headers
            mtype = msg.get("type")
            if mtype == "http.response.start":
                status_code = int(msg.get("status", 200))
                resp_headers = list(msg.get("headers") or [])
            elif mtype == "http.response.body":
                part = msg.get("body") or b""
                if part:
                    resp_chunks.append(bytes(part))

        try:
            await self.app(scope, _recv, _send)
        except Exception as exc:
            err_body = f"Internal Server Error: {exc}".encode("utf-8", errors="replace")
            status_code = 500
            resp_headers = [(b"content-type", b"text/plain; charset=utf-8")]
            resp_chunks = [err_body]

        body_out = b"".join(resp_chunks)
        reason = _HTTP_STATUS_REASONS.get(status_code, "OK")
        out_lines = [f"HTTP/1.1 {status_code} {reason}".encode("ascii")]

        has_cl = False
        has_conn = False
        for k, v in resp_headers:
            kl = k.lower()
            if kl == b"transfer-encoding":
                continue
            if kl == b"content-length":
                has_cl = True
            if kl == b"connection":
                has_conn = True
            out_lines.append(k + b": " + v)
        if not has_cl:
            out_lines.append(f"content-length: {len(body_out)}".encode("ascii"))
        if not has_conn:
            out_lines.append(b"connection: close")

        return b"\r\n".join(out_lines) + b"\r\n\r\n" + body_out

    @staticmethod
    def _read_http_from_pipe(h_pipe: int) -> bytes:
        buf = ctypes.create_string_buffer(65536)
        n_read = wintypes.DWORD(0)
        chunks: List[bytes] = []
        hdr_end = -1
        expected_total: Optional[int] = None

        while True:
            ok = _KERNEL32.ReadFile(h_pipe, buf, 65536, ctypes.byref(n_read), None)
            if not ok or n_read.value == 0:
                break
            chunks.append(buf.raw[: n_read.value])
            joined = b"".join(chunks)
            if hdr_end < 0:
                hdr_end = joined.find(b"\r\n\r\n")
                if hdr_end >= 0:
                    head_txt = joined[:hdr_end].decode("latin-1", errors="replace")
                    cl = 0
                    for line in head_txt.split("\r\n")[1:]:
                        if line.lower().startswith("content-length:"):
                            try:
                                cl = max(0, int(line.split(":", 1)[1].strip()))
                            except ValueError:
                                cl = 0
                            break
                    expected_total = hdr_end + 4 + cl
            if expected_total is not None and len(joined) >= expected_total:
                return joined[:expected_total]
        return b"".join(chunks)

    @staticmethod
    def _write_all_pipe(h_pipe: int, data: bytes) -> None:
        mv = memoryview(data)
        sent = 0
        n_written = wintypes.DWORD(0)
        while sent < len(data):
            chunk = bytes(mv[sent : sent + 65536])
            ok = _KERNEL32.WriteFile(h_pipe, chunk, len(chunk), ctypes.byref(n_written), None)
            if not ok or n_written.value == 0:
                break
            sent += int(n_written.value)
        _KERNEL32.FlushFileBuffers(h_pipe)

    def _handle_client(self, h_pipe: int) -> None:
        try:
            raw_req = self._read_http_from_pipe(h_pipe)
            if raw_req:
                fut = asyncio.run_coroutine_threadsafe(self._dispatch_http(raw_req), self._loop)
                raw_resp = fut.result(timeout=60.0)
                self._write_all_pipe(h_pipe, raw_resp)
        except Exception as exc:
            try:
                err_b = f"Pipe bridge error: {exc}".encode("utf-8", errors="replace")
                msg = (
                    b"HTTP/1.1 500 Internal Server Error\r\n"
                    + f"Content-Length: {len(err_b)}\r\nConnection: close\r\n\r\n".encode("ascii")
                    + err_b
                )
                self._write_all_pipe(h_pipe, msg)
            except Exception:
                pass
        finally:
            _KERNEL32.DisconnectNamedPipe(h_pipe)
            _KERNEL32.CloseHandle(h_pipe)

    def serve_forever(self) -> None:
        self._loop_thread.start()
        if not self._ready.wait(timeout=20.0):
            raise RuntimeError("ASGI lifespan did not initialize within 20s.")
        while True:
            h_pipe = _KERNEL32.CreateNamedPipeW(
                self.pipe_path,
                _PIPE_ACCESS_DUPLEX,
                _PIPE_TYPE_BYTE | _PIPE_READMODE_BYTE | _PIPE_WAIT,
                _PIPE_UNLIMITED_INSTANCES,
                65536,
                65536,
                0,
                None,
            )
            if h_pipe == _INVALID_HANDLE_VALUE or not h_pipe:
                raise ctypes.WinError(ctypes.get_last_error())
            connected = _KERNEL32.ConnectNamedPipe(h_pipe, None)
            err = ctypes.get_last_error()
            if not connected and err != _ERROR_PIPE_CONNECTED:
                _KERNEL32.CloseHandle(h_pipe)
                continue
            self._executor.submit(self._handle_client, int(h_pipe))


def main(argv: List[str]) -> int:
    pipe_name = os.environ.get("JARVIS_AC_PIPE_NAME", "").strip()
    if not pipe_name:
        print("Missing JARVIS_AC_PIPE_NAME for AppContainer ASGI pipe bridge.", file=sys.stderr)
        return 2
    virtual_port = int(os.environ.get("PORT", "8000") or 8000)
    cwd = Path.cwd().resolve(strict=False)
    app = _load_asgi_app(argv, cwd)
    srv = _PipeAsgiServer(app, pipe_name, virtual_port)
    srv.serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
