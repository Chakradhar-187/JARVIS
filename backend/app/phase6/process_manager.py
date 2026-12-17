"""
Managed Local Server & Subprocess Lifecycle Manager for JARVIS Phase 6.

Tracks finite sandboxed commands and long-lived development servers inside
Zero-Capability Windows AppContainer + Job Object isolation.

For sandboxed Node.js servers (`dev_start_server`), host <-> AppContainer
HTTP loopback traffic is bridged safely over the AppContainer's own Session
Named Object pipe via `Win32PipeTcpProxy`, keeping the sandboxed server at ZERO
network capabilities (`Capabilities=None`, zero outbound internet, zero egress
to JARVIS 127.0.0.1:8000) and `CHILD_PROCESS_ALWAYS_OFF`.
"""

from __future__ import annotations

import json
import logging
import os
import socket
import threading
import time
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import pywintypes
import win32con
import win32event
import win32file

from ..security.gateway import security_gateway
from ..security.ssrf import check_ssrf
from .sandbox import IsolatedCommandResult, SandboxHandle, WindowsProcessSandbox, windows_sandbox

logger = logging.getLogger("jarvis.phase6.process")


class Win32PipeTcpProxy:
    """Host-side 127.0.0.1 TCP listener tunneling duplex bytes into an AppContainer LOCAL Named Pipe."""

    def __init__(self, port: int, pipe_path: str) -> None:
        self.port = int(port)
        self.pipe_path = pipe_path
        self._stop_event = threading.Event()
        self._srv_sock: Optional[socket.socket] = None
        self._thread: Optional[threading.Thread] = None

    def start(self) -> None:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("127.0.0.1", self.port))
        self.port = int(sock.getsockname()[1])
        sock.listen(32)
        sock.settimeout(0.4)
        self._srv_sock = sock
        self._thread = threading.Thread(
            target=self._accept_loop,
            name=f"jarvis-pipe-proxy-{self.port}",
            daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._srv_sock is not None:
            try:
                self._srv_sock.shutdown(socket.SHUT_RDWR)
            except Exception:
                pass
            try:
                self._srv_sock.close()
            except Exception:
                pass
            self._srv_sock = None
        if self._thread is not None and self._thread.is_alive():
            try:
                self._thread.join(timeout=0.6)
            except Exception:
                pass

    def _accept_loop(self) -> None:
        while not self._stop_event.is_set() and self._srv_sock is not None:
            try:
                client_sock, _ = self._srv_sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            th = threading.Thread(target=self._relay_connection, args=(client_sock,), daemon=True)
            th.start()

    def _open_pipe_overlapped(self):
        deadline = time.monotonic() + 3.0
        while not self._stop_event.is_set():
            try:
                return win32file.CreateFile(
                    self.pipe_path,
                    win32con.GENERIC_READ | win32con.GENERIC_WRITE,
                    0,
                    None,
                    win32con.OPEN_EXISTING,
                    win32con.FILE_FLAG_OVERLAPPED,
                    None,
                )
            except pywintypes.error as exc:
                # ERROR_PIPE_BUSY (231) or pipe initializing briefly (2)
                if exc.winerror in (2, 231) and time.monotonic() < deadline:
                    time.sleep(0.05)
                    continue
                raise
        raise OSError("Proxy stopped")

    def _relay_connection(self, sock: socket.socket) -> None:
        pipe_h = None
        done = threading.Event()
        try:
            sock.settimeout(30.0)
            pipe_h = self._open_pipe_overlapped()

            def pipe_to_sock() -> None:
                ev = win32event.CreateEvent(None, True, False, None)
                rbuf = win32file.AllocateReadBuffer(65536)
                try:
                    while not done.is_set() and not self._stop_event.is_set():
                        ov = pywintypes.OVERLAPPED()
                        ov.hEvent = ev
                        win32event.ResetEvent(ev)
                        try:
                            rc, _ = win32file.ReadFile(pipe_h, rbuf, ov)
                            if rc == 0:
                                n = win32file.GetOverlappedResult(pipe_h, ov, True)
                            else:
                                n = win32file.GetOverlappedResult(pipe_h, ov, True)
                            data = bytes(memoryview(rbuf)[:n])
                        except pywintypes.error as e:
                            if e.winerror == 997:  # ERROR_IO_PENDING
                                try:
                                    n = win32file.GetOverlappedResult(pipe_h, ov, True)
                                    data = bytes(memoryview(rbuf)[:n])
                                except pywintypes.error:
                                    break
                            elif e.winerror in (109, 232, 233, 6):  # BROKEN_PIPE / NO_DATA
                                break
                            else:
                                break
                        if not data:
                            break
                        try:
                            sock.sendall(data)
                        except OSError:
                            break
                finally:
                    done.set()
                    try:
                        win32event.CloseHandle(ev)
                    except Exception:
                        pass

            def sock_to_pipe() -> None:
                ev = win32event.CreateEvent(None, True, False, None)
                try:
                    while not done.is_set() and not self._stop_event.is_set():
                        try:
                            chunk = sock.recv(65536)
                        except OSError:
                            break
                        if not chunk:
                            break
                        ov = pywintypes.OVERLAPPED()
                        ov.hEvent = ev
                        win32event.ResetEvent(ev)
                        try:
                            rc, _ = win32file.WriteFile(pipe_h, chunk, ov)
                            if rc != 0:
                                win32file.GetOverlappedResult(pipe_h, ov, True)
                        except pywintypes.error as e:
                            if e.winerror == 997:
                                win32file.GetOverlappedResult(pipe_h, ov, True)
                            else:
                                break
                finally:
                    done.set()
                    try:
                        win32event.CloseHandle(ev)
                    except Exception:
                        pass

            t_r = threading.Thread(target=pipe_to_sock, daemon=True)
            t_w = threading.Thread(target=sock_to_pipe, daemon=True)
            t_r.start()
            t_w.start()
            while not done.is_set() and not self._stop_event.is_set():
                done.wait(timeout=0.2)
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except Exception:
                pass
        except Exception:
            try:
                sock.sendall(
                    b"HTTP/1.1 502 Bad Gateway\r\nConnection: close\r\nContent-Length: 26\r\n\r\nAppContainer pipe offline."
                )
            except Exception:
                pass
        finally:
            done.set()
            try:
                sock.close()
            except Exception:
                pass
            if pipe_h is not None:
                try:
                    win32file.CloseHandle(pipe_h)
                except Exception:
                    pass


@dataclass
class ManagedServer:
    id: str
    name: str
    runner: str
    args: List[str]
    cwd: Path
    port: int
    url: str
    health_path: str
    handle: SandboxHandle
    project_root: Optional[Path] = None
    owner_task_id: str = ""
    started_at: float = field(default_factory=time.time)
    status: str = "running"

    def is_alive(self) -> bool:
        if self.status != "running" or not self.handle.process_handle:
            return False
        try:
            rc = win32event.WaitForSingleObject(self.handle.process_handle, 0)
            if rc == win32event.WAIT_OBJECT_0:
                self.status = "exited"
                return False
            return True
        except Exception:
            return False

    def to_dict(self) -> Dict[str, Any]:
        alive = self.is_alive()
        return {
            "id": self.id,
            "name": self.name,
            "runner": self.runner,
            "url": self.url,
            "port": self.port,
            "cwd": str(self.cwd),
            "pid": self.handle.pid,
            "alive": alive,
            "status": "running" if alive else self.status,
            "started_at": self.started_at,
            "isolation_mode": self.handle.isolation_mode,
        }


class ManagedProcessManager:
    """Singleton registry managing isolated Phase 6 commands & Node AppContainer servers."""

    def __init__(self, sandbox: Optional[WindowsProcessSandbox] = None) -> None:
        self._sandbox = sandbox or windows_sandbox
        self._lock = threading.RLock()
        self._servers: Dict[str, ManagedServer] = {}
        security_gateway.register_cancel_hook("phase6_servers", self.stop_all)

    def run_command(
        self,
        runner: str,
        args: List[str],
        cwd: Path,
        *,
        timeout_sec: int = 120,
        project_root: Optional[Path] = None,
        extra_env: Optional[Dict[str, str]] = None,
        cancel_fn: Optional[Callable[[], bool]] = None,
        allow_internet: bool = False,
    ) -> Dict[str, Any]:
        """Execute a finite allowlisted command inside Windows AppContainer."""
        if cancel_fn and cancel_fn():
            return {
                "success": False,
                "returncode": -1,
                "stdout": "",
                "stderr": "Cancelled before execution.",
                "timed_out": False,
                "cancelled": True,
                "isolation_mode": "win32_appcontainer_job1",
                "error": "Cancelled before execution.",
            }
        res = self._sandbox.run_blocking(
            runner,
            args,
            cwd,
            project_root=project_root,
            timeout_sec=timeout_sec,
            extra_env=extra_env,
            allow_internet=allow_internet,
        )
        return {
            "success": res.success,
            "returncode": res.returncode,
            "stdout": res.stdout,
            "stderr": res.stderr,
            "timed_out": res.timed_out,
            "cancelled": res.cancelled,
            "isolation_mode": res.isolation_mode,
            "error": res.error,
        }

    @staticmethod
    def find_free_port(preferred: int = 5180) -> int:
        for port in [preferred] + list(range(5180, 5240)):
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                s.settimeout(0.2)
                if s.connect_ex(("127.0.0.1", port)) != 0:
                    return port
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", 0))
            return int(s.getsockname()[1])

    def start_server(
        self,
        name: str,
        runner: str,
        args: List[str],
        cwd: Path,
        *,
        port: int = 0,
        health_path: str = "/",
        project_root: Optional[Path] = None,
        owner_task_id: str = "",
        extra_env: Optional[Dict[str, str]] = None,
        ready_timeout_sec: float = 15.0,
    ) -> Dict[str, Any]:
        """Start an isolated Node.js dev server inside Zero-Cap AppContainer bridged via Win32 Named Pipe."""
        if security_gateway.is_emergency_stopped():
            return {"success": False, "error": "Blocked: Emergency Stop is active."}

        r_low = (runner or "").strip().lower()
        if r_low not in ("node", "python"):
            return {
                "success": False,
                "error": (
                    f"Blocked: Only 'node' and 'python' managed servers run under Zero-Capability AppContainer isolation "
                    f"('{runner}' is disabled)."
                ),
            }

        ok_argv, reason_argv, argv = self._sandbox.resolve_allowlisted_argv(
            r_low, args, cwd, project_root=project_root
        )
        if not ok_argv:
            return {"success": False, "error": reason_argv}

        actual_port = int(port) if port and 1024 <= int(port) <= 65535 else self.find_free_port()
        hpath = health_path if health_path.startswith("/") else f"/{health_path}"

        server_id = uuid.uuid4().hex[:10]
        pipe_name = f"jarvis_ac_srv_{server_id}"

        env_vars = dict(extra_env or {})
        env_vars["PORT"] = str(actual_port)
        env_vars["HOST"] = "127.0.0.1"

        handle, msg = self._sandbox.spawn_isolated(
            argv,
            cwd,
            project_root=project_root,
            extra_env=env_vars,
            log_prefix=f"srv_{name}",
            allow_internet=False,
            preload_pipe_name=pipe_name,
            max_processes=(16 if r_low == "python" else 1),
            python_asgi_pipe=(r_low == "python"),
        )
        if not handle:
            return {"success": False, "error": msg}

        if not handle.appcontainer_named_obj:
            self._sandbox.terminate_handle(handle)
            return {
                "success": False,
                "error": "Blocked fail-closed: GetAppContainerNamedObjectPath unavailable for pipe bridge.",
            }

        host_pipe_path = f"\\\\.\\pipe\\Sessions\\{handle.session_id}\\{handle.appcontainer_named_obj}\\{pipe_name}"
        proxy = Win32PipeTcpProxy(actual_port, host_pipe_path)
        try:
            proxy.start()
            handle.pipe_proxy = proxy
        except Exception as exc:
            self._sandbox.terminate_handle(handle)
            return {"success": False, "error": f"Failed starting host loopback pipe proxy: {exc}"}

        actual_port = proxy.port
        url = f"http://127.0.0.1:{actual_port}"
        srv = ManagedServer(
            id=server_id,
            name=name or f"server-{actual_port}",
            runner=runner,
            args=list(args),
            cwd=cwd,
            port=actual_port,
            url=url,
            health_path=hpath,
            handle=handle,
            project_root=project_root.resolve(strict=False) if project_root else cwd.resolve(strict=False),
            owner_task_id=owner_task_id,
        )

        with self._lock:
            self._servers[srv.id] = srv

        check_url = f"{url}{hpath}"
        deadline = time.monotonic() + max(2.0, min(ready_timeout_sec, 45.0))
        healthy = False
        last_err = ""
        while time.monotonic() < deadline:
            if security_gateway.is_emergency_stopped():
                self.stop_server(srv.id)
                return {"success": False, "error": "Cancelled: Emergency Stop activated during startup."}
            if not srv.is_alive():
                break
            hc = self.check_health(check_url, timeout_sec=1.5)
            if hc.get("success"):
                healthy = True
                break
            last_err = str(hc.get("error") or "")
            time.sleep(0.35)

        stdout_tail = self._sandbox.read_tail(handle.stdout_path, max_bytes=16384)
        stderr_tail = self._sandbox.read_tail(handle.stderr_path, max_bytes=16384)

        if not srv.is_alive():
            self.stop_server(srv.id)
            return {
                "success": False,
                "error": f"Server '{name}' exited immediately during startup.",
                "stdout": stdout_tail,
                "stderr": stderr_tail,
            }

        return {
            "success": True,
            "server_id": srv.id,
            "name": srv.name,
            "url": url,
            "port": actual_port,
            "healthy": healthy,
            "health_check_url": check_url,
            "health_error": "" if healthy else last_err,
            "pid": handle.pid,
            "isolation_mode": handle.isolation_mode,
            "stdout": stdout_tail,
            "stderr": stderr_tail,
            "message": (
                f"Server '{srv.name}' is running at {url} inside Zero-Cap AppContainer (pid={handle.pid})."
                if healthy
                else f"Server '{srv.name}' process running in AppContainer (pid={handle.pid}) but {check_url} did not respond within {ready_timeout_sec}s."
            ),
        }

    def check_health(
        self,
        url: str,
        *,
        timeout_sec: float = 5.0,
        method: str = "GET",
        json_body: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Verify local managed server health/API response cleanly."""
        raw = str(url or "").strip()
        is_local_managed = self.is_managed_url(raw) or raw.startswith(("http://127.0.0.1:", "http://localhost:"))
        if not is_local_managed:
            err = check_ssrf(raw)
            if err:
                return {"success": False, "error": err}

        try:
            body_bytes = None
            headers = {}
            if json_body is not None:
                body_bytes = json.dumps(json_body).encode("utf-8")
                headers["Content-Type"] = "application/json"
            req = urllib.request.Request(raw, data=body_bytes, headers=headers, method=method.upper())
            with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
                text = resp.read(32768).decode("utf-8", errors="replace")
                return {
                    "success": 200 <= resp.status < 400,
                    "status": resp.status,
                    "status_code": resp.status,
                    "url": raw,
                    "body": text,
                    "body_preview": text,
                }
        except urllib.error.HTTPError as he:
            err_body = he.read(8192).decode("utf-8", errors="replace") if he.fp else ""
            return {
                "success": False,
                "status": he.code,
                "status_code": he.code,
                "url": raw,
                "body_preview": err_body[:400],
                "error": f"HTTP {he.code}: {err_body[:400]}",
            }
        except Exception as exc:
            return {"success": False, "url": raw, "error": str(exc)}

    def stop_server(self, server_id: str) -> Dict[str, Any]:
        with self._lock:
            srv = self._servers.pop(server_id, None)
        if not srv:
            return {"success": False, "error": f"Managed server '{server_id}' was not found."}
        self._sandbox.terminate_handle(srv.handle)
        srv.status = "stopped"
        return {"success": True, "server_id": server_id, "message": f"Stopped server '{srv.name}'."}

    def get_logs(self, server_id: str) -> Dict[str, Any]:
        with self._lock:
            srv = self._servers.get(server_id)
        if not srv:
            return {"success": False, "error": f"Managed server '{server_id}' not found."}
        return {
            "success": True,
            "server_id": server_id,
            "alive": srv.is_alive(),
            "stdout": self._sandbox.read_tail(srv.handle.stdout_path, max_bytes=32768),
            "stderr": self._sandbox.read_tail(srv.handle.stderr_path, max_bytes=32768),
        }

    def list_servers(self) -> List[Dict[str, Any]]:
        with self._lock:
            return [s.to_dict() for s in self._servers.values()]

    def is_managed_url(self, url: str) -> bool:
        raw = (url or "").strip().lower().rstrip("/")
        with self._lock:
            for s in self._servers.values():
                if raw.startswith(s.url.lower()):
                    return True
        return False

    def stop_servers_for_owner(
        self,
        *,
        task_id: str = "",
        project_root: Optional[Path] = None,
    ) -> int:
        """Stop all managed servers belonging to *task_id* or *project_root* reliably."""
        norm_root = os.path.normcase(str(project_root.resolve(strict=False))) if project_root else ""
        with self._lock:
            victims: List[ManagedServer] = []
            keep: Dict[str, ManagedServer] = {}
            for sid, srv in self._servers.items():
                by_task = bool(task_id and srv.owner_task_id == task_id)
                srv_root = os.path.normcase(str(srv.project_root or srv.cwd))
                by_root = bool(norm_root and (srv_root == norm_root or srv_root.startswith(norm_root + os.sep)))
                if by_task or by_root:
                    victims.append(srv)
                else:
                    keep[sid] = srv
            self._servers = keep
        stopped = 0
        for srv in victims:
            try:
                self._sandbox.terminate_handle(srv.handle)
            finally:
                srv.status = "stopped"
                stopped += 1
        return stopped

    def stop_all(self) -> int:
        with self._lock:
            items = list(self._servers.values())
            self._servers.clear()
        count = 0
        for srv in items:
            try:
                self._sandbox.terminate_handle(srv.handle)
            finally:
                srv.status = "stopped"
                count += 1
        return count


managed_process_manager = ManagedProcessManager()

__all__ = [
    "Win32PipeTcpProxy",
    "ManagedServer",
    "ManagedProcessManager",
    "managed_process_manager",
]
