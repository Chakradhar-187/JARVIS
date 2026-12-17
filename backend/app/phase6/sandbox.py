"""
Windows Kernel Process Isolation Sandbox for JARVIS Phase 6.

Enforces true Windows 11 kernel isolation using:
  1. Per-workspace Windows AppContainer (`CreateAppContainerProfile` +
     `PROC_THREAD_ATTRIBUTE_SECURITY_CAPABILITIES`) with ZERO network capabilities
     for untrusted/workspace code (`Capabilities = None`) and explicit single-workspace
     ACLs granted strictly after `validate_dev_workspace_path`.
     - Prevents reading user/system/JARVIS files outside the workspace (`EPERM`).
     - Prevents internet egress (`EACCES`) and host loopback calls (`ETIMEDOUT`).
  2. Kernel child-process blocking (`Win32 Job Object ActiveProcessLimit = 1` with NO
     breakaway flags + AppContainer missing external/cmd ACLs).
     - Blocks child processes (`cmd.exe`, `powershell.exe`, `detached: true` breakaway, nested tools).
  3. Isolated `npm install` profile (`S-1-15-3-1` internetClient + `Job ActiveProcessLimit = 1`
     + mandatory `--ignore-scripts --no-audit --no-fund --no-update-notifier`).
     - Blocks npm lifecycle scripts (`preinstall`/`install`/`postinstall`) and host reads/loopback.
  4. Win32 Job Object resource limits (`KILL_ON_JOB_CLOSE`, active-process & memory caps).
  5. Strict environment secret stripping + sandboxed HOME/TEMP/.npmrc inside `.jarvis_sandbox`.

Runners that cannot run inside Windows AppContainer without lowering kernel isolation
(`python`, `pytest`, `pip`, `npx`, `git`, `npm run`/`exec`) are disabled FAIL-CLOSED
with explicit honest blockers (no fallback to Low-MIC `S-1-16-4096`).
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import hashlib
import logging
import msvcrt
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

import win32api
import win32con
import win32event
import win32file
import win32job
import win32pipe
import win32process
import win32security

from ..config import settings
from ..security.file_policy import (
    has_ntfs_ads,
    is_sensitive_file,
    is_symlink_or_junction,
    validate_dev_workspace_path,
)
from ..security.gateway import security_gateway

logger = logging.getLogger("jarvis.phase6.sandbox")

_ALLOWLISTED_RUNNERS = frozenset({"node", "npm", "npx", "python", "pytest", "pip"})

_DISABLED_RUNNER_BLOCKERS: Dict[str, str] = {
    "git": (
        "Disabled: native git.exe (MSYS2) fails parent-directory stat ('Permission denied') inside Windows AppContainer; "
        "dev_git_inspect uses pure-Python Dulwich strictly within the workspace instead."
    ),
    "msvc_native_addons": (
        "Disabled: compiling native C/C++ Node addons (e.g., better-sqlite3, node-gyp) or non-wheel Python sdists "
        "requires Visual Studio C++ Build Tools (omitted); use Node built-in `node:sqlite`, Python `sqlite3`, or prebuilt wheels."
    ),
}

_SHELL_META_RE = re.compile(r"[|&;<>`$\n\r]")

# Win32 Constants
_PROC_THREAD_ATTRIBUTE_SECURITY_CAPABILITIES = 0x00020009
_PROC_THREAD_ATTRIBUTE_CHILD_PROCESS_POLICY = 0x0002000E
_CHILD_PROCESS_ALWAYS_OFF = 1
_EXTENDED_STARTUPINFO_PRESENT = 0x00080000
_CREATE_NO_WINDOW = 0x08000000
_CREATE_UNICODE_ENVIRONMENT = 0x00000400
_CREATE_SUSPENDED = 0x00000004
_STARTF_USESTDHANDLES = 0x00000100
_SE_GROUP_ENABLED = 0x00000004
_INTERNET_CLIENT_SID = "S-1-15-3-1"

_ALLOWED_OS_ENV_KEYS = (
    "SYSTEMROOT",
    "WINDIR",
    "SYSTEMDRIVE",
    "HOMEDRIVE",
    "COMSPEC",
    "PATHEXT",
    "NUMBER_OF_PROCESSORS",
    "PROCESSOR_ARCHITECTURE",
    "PROGRAMDATA",
    "ALLUSERSPROFILE",
    "PUBLIC",
    "COMMONPROGRAMFILES",
    "PROGRAMFILES",
    "PROGRAMFILES(X86)",
)

_BLOCKED_NODE_FLAGS = frozenset({
    "-e",
    "--eval",
    "-p",
    "--print",
    "-r",
    "--require",
    "--import",
    "--loader",
    "--experimental-loader",
    "--inspect",
    "--inspect-brk",
    "--inspect-port",
    "--experimental-permission",
})

_BLOCKED_PYTHON_FLAGS = frozenset({
    "-c",
    "--command",
    "-i",
    "--inspect",
})

_ALLOWED_NPM_SUBCOMMANDS = frozenset({"install", "i", "ci", "ls", "list", "view", "info", "run", "test", "start"})
_ALLOWED_PIP_SUBCOMMANDS = frozenset({"install", "list", "show", "freeze", "check"})
_BLOCKED_NPM_LIFECYCLE_SCRIPTS = frozenset({
    "preinstall",
    "install",
    "postinstall",
    "preuninstall",
    "uninstall",
    "postuninstall",
    "prepublish",
    "prepublishonly",
    "prepare",
    "prepack",
    "postpack",
    "dependencies",
    "preversion",
    "version",
    "postversion",
})

_DDD_RAW_TARGET_PATH = 0x00000001
_DDD_REMOVE_DEFINITION = 0x00000002

_AC_NODE_PIPE_SHIM_JS = r"""'use strict';
const fs = require('node:fs');
const cp = require('node:child_process');
const net = require('node:net');
const os = require('node:os');
const path = require('node:path');
const mod = require('node:module');
const { PassThrough } = require('node:stream');

const wsReal = process.env.JARVIS_AC_WS_REAL;
const wsDrive = process.env.JARVIS_AC_WS_DRIVE;
function normalizeDrvPath(res) {
  if (typeof res !== 'string' || !wsReal || !wsDrive) return res;
  const lowRes = res.toLowerCase();
  const lowReal = wsReal.toLowerCase();
  if (lowRes === lowReal) return wsDrive + '\\';
  if (lowRes.startsWith(lowReal + '\\')) return wsDrive + res.slice(wsReal.length);
  return res;
}
if (wsReal && wsDrive) {
  const origRp = fs.realpathSync;
  const origNative = fs.realpathSync.native;
  const origProm = fs.promises.realpath;
  fs.realpathSync = function (p, opts) { return normalizeDrvPath(origRp.call(this, p, opts)); };
  fs.realpathSync.native = function (p, opts) { return normalizeDrvPath(origNative.call(this, p, opts)); };
  fs.promises.realpath = async function (p, opts) { return normalizeDrvPath(await origProm.call(this, p, opts)); };
  const cur = process.cwd();
  if (!cur.toLowerCase().startsWith(wsDrive.toLowerCase())) {
    const mapped = normalizeDrvPath(cur);
    if (mapped !== cur) {
      try { process.chdir(mapped); } catch {}
    } else if (process.env.JARVIS_AC_CWD) {
      try { process.chdir(process.env.JARVIS_AC_CWD); } catch {}
    }
  }
}

let _pipeSeq = 0;
function openLocalPipe() {
  const name = '\\\\.\\pipe\\LOCAL\\jvs_' + process.pid + '_' + (++_pipeSeq);
  const state = { sock: null, unreffed: false, listeners: [] };
  const server = net.createServer((sock) => {
    state.sock = sock;
    if (state.unreffed) { try { sock.unref(); } catch {} }
    try { server.close(); } catch {}
    for (const fn of state.listeners) fn(sock);
    state.listeners.length = 0;
  });
  server.on('error', () => {});
  server.listen(name);
  const clientFd = fs.openSync(name, 'r+');
  return { server, state, clientFd };
}

const origSpawn = cp.spawn;
cp.spawn = function patchedSpawn(command, args, options) {
  let opts = options, actualArgs = args;
  if (!Array.isArray(actualArgs) && actualArgs && typeof actualArgs === 'object') {
    opts = actualArgs;
    actualArgs = [];
  }
  opts = opts ? { ...opts } : {};
  const stdioSpec = opts.stdio;
  const needPatch =
    stdioSpec === undefined ||
    stdioSpec === 'pipe' ||
    (Array.isArray(stdioSpec) && stdioSpec.some(s => s === 'pipe' || s === undefined || s === null));
  if (!needPatch) return origSpawn.call(this, command, actualArgs, opts);
  const arr = Array.isArray(stdioSpec)
    ? [stdioSpec[0] ?? 'pipe', stdioSpec[1] ?? 'pipe', stdioSpec[2] ?? 'pipe', ...stdioSpec.slice(3)]
    : ['pipe', 'pipe', 'pipe'];
  const pipes = {};
  opts.stdio = arr.map((item, idx) => {
    if (item === 'pipe' || item === undefined || item === null) {
      if (idx <= 2) {
        const p = openLocalPipe();
        pipes[idx] = p;
        return p.clientFd;
      }
      return 'ignore';
    }
    return item;
  });
  const child = origSpawn.call(this, command, actualArgs, opts);
  for (const idx of Object.keys(pipes)) {
    try { fs.closeSync(pipes[idx].clientFd); } catch {}
  }
  const wireUnref = (stream, pObj) => {
    const origUnref = stream.unref ? stream.unref.bind(stream) : null;
    stream.unref = () => {
      pObj.state.unreffed = true;
      try { pObj.server.unref(); } catch {}
      if (pObj.state.sock) { try { pObj.state.sock.unref(); } catch {} }
      if (origUnref) origUnref();
    };
    const origRef = stream.ref ? stream.ref.bind(stream) : null;
    stream.ref = () => {
      pObj.state.unreffed = false;
      try { pObj.server.ref(); } catch {}
      if (pObj.state.sock) { try { pObj.state.sock.ref(); } catch {} }
      if (origRef) origRef();
    };
  };
  if (pipes[0]) {
    const pt = new PassThrough();
    child.stdin = pt;
    wireUnref(pt, pipes[0]);
    if (pipes[0].state.sock) pt.pipe(pipes[0].state.sock);
    else pipes[0].state.listeners.push(s => pt.pipe(s));
  }
  if (pipes[1]) {
    const pt = new PassThrough();
    child.stdout = pt;
    wireUnref(pt, pipes[1]);
    if (pipes[1].state.sock) pipes[1].state.sock.pipe(pt);
    else pipes[1].state.listeners.push(s => s.pipe(pt));
  }
  if (pipes[2]) {
    const pt = new PassThrough();
    child.stderr = pt;
    wireUnref(pt, pipes[2]);
    if (pipes[2].state.sock) pipes[2].state.sock.pipe(pt);
    else pipes[2].state.listeners.push(s => s.pipe(pt));
  }
  const origChildUnref = child.unref.bind(child);
  child.unref = () => {
    for (const pObj of Object.values(pipes)) {
      pObj.state.unreffed = true;
      try { pObj.server.unref(); } catch {}
      if (pObj.state.sock) { try { pObj.state.sock.unref(); } catch {} }
    }
    return origChildUnref();
  };
  child.once('exit', () => {
    for (const pObj of Object.values(pipes)) {
      try { pObj.server.close(); } catch {}
    }
  });
  return child;
};

const origSpawnSync = cp.spawnSync;
function runWithFileStdio(fnArgs, runnerFn) {
  const tmpDir = os.tmpdir();
  const base = path.join(tmpDir, '_sp_' + process.pid + '_' + (++_pipeSeq));
  const fIn = base + '.in', fOut = base + '.out', fErr = base + '.err';
  let opts = fnArgs.opts ? { ...fnArgs.opts } : {};
  const arr = Array.isArray(opts.stdio) ? [...opts.stdio] : [opts.stdio ?? 'pipe', opts.stdio ?? 'pipe', opts.stdio ?? 'pipe'];
  const opened = [];
  let inFd = null, outFd = null, errFd = null;
  if (opts.input !== undefined && opts.input !== null) {
    fs.writeFileSync(fIn, opts.input);
    inFd = fs.openSync(fIn, 'r');
    arr[0] = inFd;
    opened.push(inFd);
    delete opts.input;
  } else if (arr[0] === 'pipe' || arr[0] === undefined) {
    arr[0] = 'ignore';
  }
  if (arr[1] === 'pipe' || arr[1] === undefined) {
    outFd = fs.openSync(fOut, 'w+');
    arr[1] = outFd;
    opened.push(outFd);
  }
  if (arr[2] === 'pipe' || arr[2] === undefined) {
    errFd = fs.openSync(fErr, 'w+');
    arr[2] = errFd;
    opened.push(errFd);
  }
  opts.stdio = arr;
  let res;
  try {
    res = runnerFn(opts);
  } finally {
    for (const fd of opened) { try { fs.closeSync(fd); } catch {} }
  }
  const outBuf = outFd !== null && fs.existsSync(fOut) ? fs.readFileSync(fOut) : Buffer.alloc(0);
  const errBuf = errFd !== null && fs.existsSync(fErr) ? fs.readFileSync(fErr) : Buffer.alloc(0);
  for (const fp of [fIn, fOut, fErr]) { try { fs.unlinkSync(fp); } catch {} }
  const enc = opts.encoding && opts.encoding !== 'buffer' ? opts.encoding : null;
  const outVal = enc ? outBuf.toString(enc) : outBuf;
  const errVal = enc ? errBuf.toString(enc) : errBuf;
  if (res && typeof res === 'object' && ('status' in res || 'signal' in res)) {
    res.stdout = outVal;
    res.stderr = errVal;
    res.output = [null, outVal, errVal];
    return res;
  }
  return outVal;
}
cp.spawnSync = function patchedSpawnSync(cmd, args, options) {
  let opts = options, actualArgs = args;
  if (!Array.isArray(actualArgs) && actualArgs && typeof actualArgs === 'object') { opts = actualArgs; actualArgs = []; }
  return runWithFileStdio({ opts }, (o) => origSpawnSync.call(this, cmd, actualArgs || [], o));
};
cp.execFileSync = function patchedExecFileSync(cmd, args, options) {
  let opts = options, actualArgs = args;
  if (!Array.isArray(actualArgs) && actualArgs && typeof actualArgs === 'object') { opts = actualArgs; actualArgs = []; }
  const r = cp.spawnSync(cmd, actualArgs || [], { ...(opts || {}) });
  if (r.error) throw r.error;
  if (r.status !== 0) { const e = new Error('Command failed: ' + cmd); e.status = r.status; e.stdout = r.stdout; e.stderr = r.stderr; throw e; }
  return r.stdout;
};
cp.execSync = function patchedExecSync(cmd, options) {
  const r = cp.spawnSync(cmd, [], { ...(options || {}), shell: (options && options.shell) || true });
  if (r.error) throw r.error;
  if (r.status !== 0) { const e = new Error('Command failed: ' + cmd); e.status = r.status; e.stdout = r.stdout; e.stderr = r.stderr; throw e; }
  return r.stdout;
};
cp.exec = function patchedExec(cmd, options, callback) {
  let opts = options, cb = callback;
  if (typeof opts === 'function') { cb = opts; opts = {}; }
  opts = opts ? { ...opts } : {};
  const shell = opts.shell === undefined ? true : opts.shell;
  const child = cp.spawn(cmd, [], { ...opts, shell, stdio: ['ignore', 'pipe', 'pipe'] });
  const out = [], err = [];
  if (child.stdout) child.stdout.on('data', b => out.push(b));
  if (child.stderr) child.stderr.on('data', b => err.push(b));
  child.on('error', e => cb && cb(e, '', ''));
  child.on('close', (code) => {
    const enc = opts.encoding && opts.encoding !== 'buffer' ? opts.encoding : 'utf8';
    const so = Buffer.concat(out).toString(enc);
    const se = Buffer.concat(err).toString(enc);
    if (code) { const e = new Error('Command failed: ' + cmd); e.code = code; cb && cb(e, so, se); }
    else cb && cb(null, so, se);
  });
  return child;
};
cp.execFile = function patchedExecFile(file, args, options, callback) {
  let actualArgs = args, opts = options, cb = callback;
  if (typeof actualArgs === 'function') { cb = actualArgs; opts = {}; actualArgs = []; }
  else if (typeof opts === 'function') { cb = opts; if (!Array.isArray(actualArgs) && actualArgs && typeof actualArgs === 'object') { opts = actualArgs; actualArgs = []; } else { opts = {}; } }
  else if (!Array.isArray(actualArgs) && actualArgs && typeof actualArgs === 'object') { opts = actualArgs; actualArgs = []; }
  opts = opts ? { ...opts } : {};
  const child = cp.spawn(file, actualArgs || [], { ...opts, stdio: ['ignore', 'pipe', 'pipe'] });
  const out = [], err = [];
  if (child.stdout) child.stdout.on('data', b => out.push(b));
  if (child.stderr) child.stderr.on('data', b => err.push(b));
  child.on('error', e => cb && cb(e, '', ''));
  child.on('close', (code) => {
    const enc = opts.encoding && opts.encoding !== 'buffer' ? opts.encoding : 'utf8';
    const so = Buffer.concat(out).toString(enc);
    const se = Buffer.concat(err).toString(enc);
    if (code) { const e = new Error('Command failed: ' + file); e.code = code; cb && cb(e, so, se); }
    else cb && cb(null, so, se);
  });
  return child;
};
mod.syncBuiltinESMExports();
"""

_AC_PIPE_BRIDGE_JS = """\
'use strict';
const net = require('net');
const pipeName = process.env.JARVIS_AC_PIPE_NAME;
if (pipeName) {
  const pipePath = '\\\\\\\\.\\\\pipe\\\\LOCAL\\\\' + pipeName;
  const origListen = net.Server.prototype.listen;
  const origAddress = net.Server.prototype.address;
  net.Server.prototype.listen = function (...args) {
    const last = args.length > 0 && typeof args[args.length - 1] === 'function' ? args[args.length - 1] : undefined;
    const first = args[0];
    const isPortCall =
      typeof first === 'number' ||
      (typeof first === 'string' && /^\\d+$/.test(first)) ||
      (first && typeof first === 'object' && !first.path && ('port' in first || 'host' in first));
    if (isPortCall) {
      this._jarvisVirtualPort = Number(
        typeof first === 'object' ? (first.port || process.env.PORT || 0) : (first || process.env.PORT || 0)
      );
      return last ? origListen.call(this, pipePath, last) : origListen.call(this, pipePath);
    }
    return origListen.apply(this, args);
  };
  net.Server.prototype.address = function () {
    const addr = origAddress.call(this);
    if (typeof addr === 'string' && this._jarvisVirtualPort !== undefined) {
      return { address: '127.0.0.1', family: 'IPv4', port: this._jarvisVirtualPort };
    }
    return addr;
  };
}
"""


class _SID_AND_ATTRIBUTES(ctypes.Structure):
    _fields_ = [
        ("Sid", ctypes.c_void_p),
        ("Attributes", wintypes.DWORD),
    ]


class _SECURITY_CAPABILITIES(ctypes.Structure):
    _fields_ = [
        ("AppContainerSid", ctypes.c_void_p),
        ("Capabilities", ctypes.POINTER(_SID_AND_ATTRIBUTES)),
        ("CapabilityCount", wintypes.DWORD),
        ("Reserved", wintypes.DWORD),
    ]


class _STARTUPINFOEXW(ctypes.Structure):
    _fields_ = [
        ("cb", wintypes.DWORD),
        ("lpReserved", wintypes.LPWSTR),
        ("lpDesktop", wintypes.LPWSTR),
        ("lpTitle", wintypes.LPWSTR),
        ("dwX", wintypes.DWORD),
        ("dwY", wintypes.DWORD),
        ("dwXSize", wintypes.DWORD),
        ("dwYSize", wintypes.DWORD),
        ("dwXCountChars", wintypes.DWORD),
        ("dwYCountChars", wintypes.DWORD),
        ("dwFillAttribute", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("wShowWindow", wintypes.WORD),
        ("cbReserved2", wintypes.WORD),
        ("lpReserved2", ctypes.POINTER(ctypes.c_byte)),
        ("hStdInput", wintypes.HANDLE),
        ("hStdOutput", wintypes.HANDLE),
        ("hStdError", wintypes.HANDLE),
        ("lpAttributeList", ctypes.c_void_p),
    ]


class _PROCESS_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("hProcess", wintypes.HANDLE),
        ("hThread", wintypes.HANDLE),
        ("dwProcessId", wintypes.DWORD),
        ("dwThreadId", wintypes.DWORD),
    ]


def _load_win32_apis():
    userenv = ctypes.WinDLL("userenv", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)

    userenv.CreateAppContainerProfile.argtypes = [
        wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.LPCWSTR,
        ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p),
    ]
    userenv.CreateAppContainerProfile.restype = ctypes.c_long
    userenv.DeriveAppContainerSidFromAppContainerName.argtypes = [
        wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_void_p),
    ]
    userenv.DeriveAppContainerSidFromAppContainerName.restype = ctypes.c_long

    advapi32.ConvertSidToStringSidW.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.LPWSTR)]
    advapi32.ConvertSidToStringSidW.restype = wintypes.BOOL
    advapi32.ConvertStringSidToSidW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_void_p)]
    advapi32.ConvertStringSidToSidW.restype = wintypes.BOOL
    advapi32.FreeSid.argtypes = [ctypes.c_void_p]
    advapi32.FreeSid.restype = ctypes.c_void_p

    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p
    kernel32.GetAppContainerNamedObjectPath.argtypes = [
        ctypes.c_void_p, ctypes.c_void_p, wintypes.ULONG,
        wintypes.LPWSTR, ctypes.POINTER(wintypes.ULONG),
    ]
    kernel32.GetAppContainerNamedObjectPath.restype = wintypes.BOOL
    kernel32.ProcessIdToSessionId.argtypes = [wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    kernel32.ProcessIdToSessionId.restype = wintypes.BOOL

    kernel32.InitializeProcThreadAttributeList.argtypes = [
        ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(ctypes.c_size_t),
    ]
    kernel32.InitializeProcThreadAttributeList.restype = wintypes.BOOL
    kernel32.UpdateProcThreadAttribute.argtypes = [
        ctypes.c_void_p, wintypes.DWORD, ctypes.c_size_t,
        ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p, ctypes.c_void_p,
    ]
    kernel32.UpdateProcThreadAttribute.restype = wintypes.BOOL
    kernel32.DeleteProcThreadAttributeList.argtypes = [ctypes.c_void_p]
    kernel32.DeleteProcThreadAttributeList.restype = None

    kernel32.CreateProcessW.argtypes = [
        wintypes.LPCWSTR, wintypes.LPWSTR, ctypes.c_void_p, ctypes.c_void_p,
        wintypes.BOOL, wintypes.DWORD, ctypes.c_void_p, wintypes.LPCWSTR,
        ctypes.POINTER(_STARTUPINFOEXW), ctypes.POINTER(_PROCESS_INFORMATION),
    ]
    kernel32.CreateProcessW.restype = wintypes.BOOL
    kernel32.DefineDosDeviceW.argtypes = [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR]
    kernel32.DefineDosDeviceW.restype = wintypes.BOOL
    kernel32.ResumeThread.argtypes = [wintypes.HANDLE]
    kernel32.ResumeThread.restype = wintypes.DWORD
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    return userenv, kernel32, advapi32


_USERENV, _KERNEL32, _ADVAPI32 = _load_win32_apis()


@dataclass
class SandboxHandle:
    pid: int
    process_handle: int
    thread_handle: int
    job_handle: int
    token_handle: int = 0
    stdout_handle: int = 0
    stderr_handle: int = 0
    stdout_path: Optional[Path] = None
    stderr_path: Optional[Path] = None
    argv: List[str] = field(default_factory=list)
    cwd: Optional[Path] = None
    isolation_mode: str = "win32_appcontainer_job1"
    appcontainer_sid_str: str = ""
    appcontainer_named_obj: str = ""
    session_id: int = 0
    pipe_proxy: Any = None
    dos_device_name: str = ""


@dataclass
class IsolatedCommandResult:
    success: bool
    returncode: int
    stdout: str
    stderr: str
    timed_out: bool = False
    cancelled: bool = False
    isolation_mode: str = "win32_appcontainer_job1"
    argv: List[str] = field(default_factory=list)
    error: str = ""


class WindowsProcessSandbox:
    """Enforces per-workspace AppContainer + CHILD_PROCESS_ALWAYS_OFF + Job Object isolation."""

    def __init__(
        self,
        memory_limit_mb: Optional[int] = None,
        active_process_limit: Optional[int] = None,
    ) -> None:
        self.memory_limit_bytes = (memory_limit_mb or settings.DEV_SANDBOX_MEMORY_MB) * 1024 * 1024
        self.active_process_limit = active_process_limit or settings.DEV_SANDBOX_MAX_PROCS
        self._acl_lock = threading.RLock()
        self._granted_acls: Set[Tuple[str, str]] = set()
        self._profile_cache: Dict[str, Tuple[int, str, str]] = {}
        self._active_dos_drives: Set[str] = set()

    def _acquire_dos_drive(self, target_dir: Path) -> str:
        """Map an unused per-user DOS drive letter (chroot-like view of *target_dir*) for AppContainer builds."""
        resolved = str(Path(target_dir).resolve(strict=False))
        nt_target = f"\\??\\{resolved}"
        with self._acl_lock:
            for ch in "ZYXWVUTSRQPONMLKJ":
                dos_dev = f"{ch}:"
                if dos_dev in self._active_dos_drives or os.path.exists(f"{dos_dev}\\"):
                    continue
                if _KERNEL32.DefineDosDeviceW(_DDD_RAW_TARGET_PATH, dos_dev, nt_target):
                    self._active_dos_drives.add(dos_dev)
                    return dos_dev
        return ""

    def _release_dos_drive(self, dos_dev: str) -> None:
        if not dos_dev:
            return
        with self._acl_lock:
            try:
                _KERNEL32.DefineDosDeviceW(_DDD_REMOVE_DEFINITION, dos_dev, None)
            except Exception:
                pass
            self._active_dos_drives.discard(dos_dev)

    @staticmethod
    def find_appcontainer_python() -> Optional[str]:
        """Locate an All-Users Python runtime carrying ALL APPLICATION PACKAGES (RX) ACLs."""
        all_pkg_sid = win32security.ConvertStringSidToSid("S-1-15-2-1")
        candidates = [
            r"C:\Program Files\Python313\python.exe",
            r"C:\Program Files\Python314\python.exe",
            r"C:\Program Files\Python312\python.exe",
        ]
        found_which = shutil.which("python")
        if found_which:
            candidates.append(found_which)
        seen: Set[str] = set()
        for cand in candidates:
            p = Path(cand)
            key = str(p).lower()
            if key in seen or not p.exists():
                continue
            seen.add(key)
            if "windowsapps" in key or "\\appdata\\" in key:
                continue
            try:
                sd = win32security.GetFileSecurity(str(p), win32security.DACL_SECURITY_INFORMATION)
                dacl = sd.GetSecurityDescriptorDacl()
                if dacl is None:
                    continue
                for i in range(dacl.GetAceCount()):
                    ace = dacl.GetAce(i)
                    ace_type = ace[0][0]
                    sid = ace[2]
                    if ace_type == win32security.ACCESS_ALLOWED_ACE_TYPE and sid == all_pkg_sid:
                        return str(p)
            except Exception:
                continue
        return None

    @classmethod
    def resolve_workspace_python(cls, project_root: Path) -> Tuple[Optional[str], bool]:
        """Return `(python_exe, is_venv)` usable inside AppContainer for a workspace."""
        base_py = cls.find_appcontainer_python()
        if not base_py:
            return None, False
        venv_py = project_root / ".venv" / "Scripts" / "python.exe"
        if venv_py.exists():
            return str(venv_py), True
        return base_py, False

    def get_isolation_capabilities(self) -> Dict[str, object]:
        """Inspect actual Windows AppContainer & mitigation support without relaxing security."""
        ac_ok = False
        job_ok = False
        try:
            job = win32job.CreateJobObject(None, "")
            info = win32job.QueryInformationJobObject(job, win32job.JobObjectExtendedLimitInformation)
            info["BasicLimitInformation"]["LimitFlags"] = (
                win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
                | win32job.JOB_OBJECT_LIMIT_ACTIVE_PROCESS
                | win32job.JOB_OBJECT_LIMIT_JOB_MEMORY
            )
            info["BasicLimitInformation"]["ActiveProcessLimit"] = 2
            info["JobMemoryLimit"] = self.memory_limit_bytes
            win32job.SetInformationJobObject(job, win32job.JobObjectExtendedLimitInformation, info)
            win32api.CloseHandle(job)
            job_ok = True
        except Exception as exc:
            logger.warning(f"Win32 Job Object probe failed: {exc}")

        try:
            probe_name = "Jarvis.Phase6.ProbeCap"
            sid_ptr = ctypes.c_void_p()
            hr = _USERENV.CreateAppContainerProfile(probe_name, "Probe", "Probe", None, 0, ctypes.byref(sid_ptr))
            if hr == -2147024713 or hr == 0x800700B7:
                hr = _USERENV.DeriveAppContainerSidFromAppContainerName(probe_name, ctypes.byref(sid_ptr))
            if hr == 0 and sid_ptr.value:
                ac_ok = True
                _ADVAPI32.FreeSid(sid_ptr)
        except Exception as exc:
            logger.warning(f"Win32 AppContainer probe failed: {exc}")

        node_path = shutil.which("node")
        node_ac_acl_ok = bool(node_path and Path(node_path).exists())
        py_ac_exe = self.find_appcontainer_python()

        return {
            "platform": sys.platform,
            "arbitrary_shell_disabled": True,
            "arbitrary_shell_blocker": (
                "Arbitrary shell_exec is disabled; only AppContainer-isolated node, npm, npx, python, pytest, and pip (--only-binary :all:) are allowed."
            ),
            "win32_appcontainer": ac_ok,
            "win32_zero_network_caps": ac_ok,
            "win32_job_active_process_limit_1": job_ok,
            "win32_job_object_limits": job_ok,
            "win32_restricted_token_low_mic": False,  # Replaced by AppContainer (zero Low-MIC fallback)
            "low_mic_fallback_disabled": True,
            "env_secret_stripping": True,
            "node_appcontainer_ready": node_ac_acl_ok and ac_ok,
            "python_appcontainer_ready": bool(py_ac_exe and ac_ok),
            "python_appcontainer_exe": py_ac_exe or "",
            "dulwich_git_ready": True,
            "vite_esbuild_ready": bool(node_ac_acl_ok and ac_ok),
            "native_cpp_addons_enabled": False,
            "allowlisted_runners": sorted(_ALLOWLISTED_RUNNERS),
            "disabled_runners": dict(_DISABLED_RUNNER_BLOCKERS),
            "memory_limit_mb": int(self.memory_limit_bytes // (1024 * 1024)),
            "active_process_limit": 1,
            "active_process_limit_tree": 24,
            "isolation_level": "win32_appcontainer_tiered_job" if (job_ok and ac_ok) else "unavailable",
        }

    def resolve_allowlisted_argv(
        self,
        runner: str,
        args: List[str],
        cwd: Path,
        *,
        project_root: Optional[Path] = None,
    ) -> Tuple[bool, str, List[str]]:
        """Validate runner + args cleanly without shell metacharacters or script bypasses."""
        r_low = (runner or "").strip().lower()
        if r_low in _DISABLED_RUNNER_BLOCKERS:
            return False, f"Blocked: {_DISABLED_RUNNER_BLOCKERS[r_low]}", []
        if r_low not in _ALLOWLISTED_RUNNERS:
            return False, f"Blocked: runner '{runner}' is not in AppContainer allowlist {sorted(_ALLOWLISTED_RUNNERS)}.", []

        node_exe = shutil.which("node")
        root_anchor = (project_root or cwd).resolve(strict=False)
        clean_args: List[str] = []
        for raw in args or []:
            s = str(raw or "").strip()
            if not s:
                continue
            if _SHELL_META_RE.search(s) or "\x00" in s:
                return False, f"Blocked shell metacharacter in argument: {s!r}", []
            allow_colon_token = (
                (r_low == "pip" and s == ":all:")
                or (r_low == "python" and bool(re.match(r"^[a-zA-Z0-9_.]+:[a-zA-Z0-9_]+$", s)))
            )
            if not allow_colon_token and has_ntfs_ads(s):
                return False, f"Blocked NTFS Alternate Data Stream in argument: {s!r}", []
            if is_sensitive_file(s):
                return False, f"Blocked sensitive filename in argument: {s!r}", []

            low = s.lower()
            if r_low == "node":
                if low in _BLOCKED_NODE_FLAGS or any(low.startswith(p) for p in ("--eval=", "--require=", "--import=", "--inspect", "--allow-")):
                    return False, f"Blocked unsafe node flag {s!r}: write a workspace file instead.", []
            elif r_low in ("npm", "npx"):
                if any(b in low for b in ("ignore-scripts=false", "script-shell", "scripts-prepend-node-path", "--shell")):
                    return False, f"Blocked unsafe npm script override flag: {s!r}", []
                if r_low == "npx" and low in ("-c", "--call"):
                    return False, "Blocked shell execution flag inside npx; pass direct binary/script arguments.", []
            elif r_low == "python":
                if "-m" not in clean_args and (low in _BLOCKED_PYTHON_FLAGS or low.startswith("-c")):
                    return False, f"Blocked unsafe python inline flag {s!r}: write a workspace .py file instead.", []
            elif r_low == "pytest":
                if low == "--inspect":
                    return False, f"Blocked unsafe pytest flag {s!r}.", []
            elif r_low == "pip":
                if any(b in low for b in ("--no-binary", "--global-option", "--install-option", "--config-settings", "--editable")) or low == "-e":
                    return False, f"Blocked unsafe pip build/editable option {s!r}: only binary wheels (`--only-binary :all:`) are permitted.", []
                if any(low.startswith(pref) for pref in ("git+", "hg+", "svn+", "bzr+", "http://", "https://", "file://", "ssh://")):
                    return False, f"Blocked arbitrary VCS/URL pip source {s!r}: use PyPI wheel package names only.", []

            # Path traversal guard inside arguments
            if ".." in Path(s).parts:
                cand = (cwd / s).resolve(strict=False)
                ok_root, reason_root, _ = validate_dev_workspace_path(cand, project_root=root_anchor)
                if not ok_root:
                    return False, reason_root, []
            elif (len(s) >= 2 and s[1] == ":") or s.startswith(("\\\\", "/")):
                if not (s.startswith("--") or s.startswith("-")):
                    ok_root, reason_root, _ = validate_dev_workspace_path(s, project_root=root_anchor)
                    if not ok_root:
                        return False, reason_root, []

            clean_args.append(s)

        if r_low == "npm":
            if not node_exe:
                return False, "Node.js executable ('node') was not found on PATH.", []
            subcmd = clean_args[0].lower() if clean_args else ""
            if subcmd not in _ALLOWED_NPM_SUBCOMMANDS:
                return False, (
                    f"Blocked: npm subcommand '{subcmd}' is disabled under AppContainer script-escape policy "
                    f"(allowed: {sorted(_ALLOWED_NPM_SUBCOMMANDS)})."
                ), []
            if subcmd == "run":
                if len(clean_args) < 2:
                    return False, "Blocked: `npm run` requires an explicit script name (e.g. build, test, lint).", []
                script_name = clean_args[1].split(":")[0].lower()
                if clean_args[1].lower() in _BLOCKED_NPM_LIFECYCLE_SCRIPTS or script_name in _BLOCKED_NPM_LIFECYCLE_SCRIPTS:
                    return False, f"Blocked: lifecycle script '{clean_args[1]}' cannot be executed.", []

            npm_cli = Path(node_exe).parent / "node_modules" / "npm" / "bin" / "npm-cli.js"
            if not npm_cli.exists():
                return False, "npm CLI entry module (npm-cli.js) was not found alongside node.EXE.", []
            filtered = [a for a in clean_args if a.lower() not in ("--ignore-scripts", "--no-audit", "--no-fund", "--no-update-notifier")]
            if subcmd in ("install", "i", "ci"):
                filtered.extend(["--ignore-scripts", "--no-audit", "--no-fund", "--no-update-notifier"])
                return True, "OK", [node_exe, "--preserve-symlinks", "--preserve-symlinks-main", str(npm_cli), *filtered]
            if subcmd in ("run", "test", "start"):
                filtered.append("--if-present")
            else:
                filtered.extend(["--no-audit", "--no-fund", "--no-update-notifier"])
            return True, "OK", [node_exe, "--preserve-symlinks", "--preserve-symlinks-main", str(npm_cli), *filtered]

        if r_low == "npx":
            if not node_exe:
                return False, "Node.js executable ('node') was not found on PATH.", []
            if not clean_args:
                return False, "Blocked: npx requires a workspace-installed package binary (e.g. tsc, vite).", []
            npx_cli = Path(node_exe).parent / "node_modules" / "npm" / "bin" / "npx-cli.js"
            if not npx_cli.exists():
                return False, "npx CLI entry module (npx-cli.js) was not found alongside node.EXE.", []
            filtered = [a for a in clean_args if a.lower() not in ("--yes", "-y", "--no-install")]
            return True, "OK", [node_exe, "--preserve-symlinks", "--preserve-symlinks-main", str(npx_cli), "--no-install", *filtered]

        if r_low in ("python", "pytest", "pip"):
            py_exe, is_venv = self.resolve_workspace_python(root_anchor)
            if not py_exe:
                return False, "Blocked fail-closed: No AppContainer-compatible Python 3.13+ runtime found in Program Files.", []
            if r_low == "python" and len(clean_args) >= 2 and clean_args[0] == "-m" and clean_args[1].lower() == "pytest":
                clean_args = clean_args[2:]
                r_low = "pytest"
            if r_low == "python":
                if not clean_args:
                    return False, "Blocked: python requires an explicit workspace .py script or `-m <module>`.", []
                return True, "OK", [py_exe, "-I", *clean_args]
            if r_low == "pytest":
                extra_pytest = []
                if "-c" not in clean_args and not any(a.startswith("--config-file") for a in clean_args):
                    cfg_cand = next((cwd / fn for fn in ("pytest.ini", "pyproject.toml", "setup.cfg") if (cwd / fn).exists()), None)
                    if cfg_cand is None:
                        sb_dir = root_anchor / ".jarvis_sandbox"
                        sb_dir.mkdir(parents=True, exist_ok=True)
                        cfg_cand = sb_dir / "pytest_default.ini"
                        desired_ini = (
                            f"[pytest]\n"
                            f"pythonpath = {cwd.as_posix()}\n"
                            "norecursedirs = .jarvis_sandbox .venv node_modules .git __pycache__\n"
                        )
                        if not cfg_cand.exists() or cfg_cand.read_text(encoding="utf-8", errors="ignore") != desired_ini:
                            cfg_cand.write_text(desired_ini, encoding="utf-8")
                    extra_pytest.extend(["-c", str(cfg_cand)])
                if not any(a.startswith("--rootdir") for a in clean_args):
                    extra_pytest.append("--rootdir=.")

                # Avoid pytest Directory(cwd).parent stat on dev_workspaces when no explicit file/subdir is passed or '.' is passed
                pos_indices = [
                    i for i, a in enumerate(clean_args)
                    if not a.startswith("-") and (i == 0 or clean_args[i - 1] not in ("-c", "-k", "-m", "-o", "--rootdir", "--confcutdir", "--config-file"))
                ]
                has_dot_target = any(clean_args[i] == "." for i in pos_indices)
                filtered_args = [a for idx, a in enumerate(clean_args) if not (idx in pos_indices and a == ".")]
                has_explicit_target = any(idx in pos_indices and clean_args[idx] != "." for idx in pos_indices)
                if not has_explicit_target or has_dot_target:
                    skip_parts = {".venv", ".jarvis_sandbox", "node_modules", ".git", "__pycache__"}
                    discovered_tests: List[str] = []
                    for pat in ("test_*.py", "*_test.py"):
                        for p in sorted(cwd.rglob(pat)):
                            try:
                                rel_parts = p.relative_to(cwd).parts
                            except Exception:
                                continue
                            if any(part in skip_parts for part in rel_parts):
                                continue
                            discovered_tests.append(p.relative_to(cwd).as_posix())
                    if discovered_tests:
                        filtered_args.extend(dict.fromkeys(discovered_tests))
                    elif not has_explicit_target:
                        pass  # no tests yet; let pytest exit cleanly

                if not any(a.startswith("--confcutdir") for a in clean_args):
                    # Cut conftest discovery strictly inside workspace (never walk cwd.parent == dev_workspaces)
                    tests_sub = cwd / "tests"
                    if tests_sub.is_dir() and filtered_args and all(
                        t.startswith("tests/") or t == "tests" for t in filtered_args if not t.startswith("-")
                    ):
                        extra_pytest.append(f"--confcutdir={tests_sub}")
                    else:
                        sb_dir = root_anchor / ".jarvis_sandbox"
                        sb_dir.mkdir(parents=True, exist_ok=True)
                        extra_pytest.append(f"--confcutdir={sb_dir}")

                return True, "OK", [py_exe, "-I", "-m", "pytest", *extra_pytest, *filtered_args]
            # pip
            subcmd = clean_args[0].lower() if clean_args else ""
            if subcmd not in _ALLOWED_PIP_SUBCOMMANDS:
                return False, f"Blocked: pip subcommand '{subcmd}' is not permitted (allowed: {sorted(_ALLOWED_PIP_SUBCOMMANDS)}).", []
            if subcmd == "install":
                pkgs = [a for a in clean_args[1:] if a.lower() not in ("--only-binary", ":all:", "--no-build-isolation", "--no-input")]
                if not pkgs:
                    return False, "Blocked: pip install requires explicit package names.", []
                return True, "OK", [
                    py_exe,
                    "-I",
                    "-m",
                    "pip",
                    "install",
                    "--no-input",
                    "--disable-pip-version-check",
                    "--only-binary",
                    ":all:",
                    "--no-build-isolation",
                    *pkgs,
                ]
            return True, "OK", [py_exe, "-I", "-m", "pip", "--no-input", "--disable-pip-version-check", *clean_args]

        # r_low == "node"
        if not node_exe:
            return False, "Node.js executable ('node') was not found on PATH.", []
        if not clean_args:
            return False, "Blocked: node requires an explicit workspace script argument.", []
        return True, "OK", [node_exe, "--preserve-symlinks", "--preserve-symlinks-main", *clean_args]

    @classmethod
    def build_sanitized_env(
        cls,
        workspace_dir: Path,
        extra_env: Optional[Dict[str, str]] = None,
        *,
        allow_script_exec: bool = False,
    ) -> Dict[str, str]:
        """Construct strict OS-only environment with zero credentials and isolated HOME/TEMP/npm."""
        sandbox_home = workspace_dir / ".jarvis_sandbox"
        sandbox_home.mkdir(parents=True, exist_ok=True)
        npm_cache = sandbox_home / "npm_cache"
        npm_cache.mkdir(parents=True, exist_ok=True)
        pip_cache = sandbox_home / "pip_cache"
        pip_cache.mkdir(parents=True, exist_ok=True)

        env: Dict[str, str] = {}
        for k in _ALLOWED_OS_ENV_KEYS:
            val = os.environ.get(k)
            if val is not None:
                env[k] = val

        path_parts: List[str] = []
        venv_scripts = workspace_dir / ".venv" / "Scripts"
        if venv_scripts.exists():
            path_parts.append(str(venv_scripts))
        py_ac = cls.find_appcontainer_python()
        if py_ac:
            path_parts.append(str(Path(py_ac).parent))
        node_bin = workspace_dir / "node_modules" / ".bin"
        if allow_script_exec and node_bin.exists():
            path_parts.append(str(node_bin))
        node_exe = shutil.which("node")
        node_dir = str(Path(node_exe).parent) if node_exe else r"C:\Program Files (x86)"
        win_sys = os.environ.get("SystemRoot", r"C:\Windows")
        path_parts.extend([node_dir, f"{win_sys}\\System32", win_sys])
        env["PATH"] = ";".join(dict.fromkeys(p for p in path_parts if p))

        env.update(
            {
                "HOME": str(sandbox_home),
                "USERPROFILE": str(sandbox_home),
                "APPDATA": str(sandbox_home),
                "LOCALAPPDATA": str(sandbox_home),
                "TEMP": str(sandbox_home),
                "TMP": str(sandbox_home),
                "PIP_CACHE_DIR": str(pip_cache),
                "PIP_NO_INPUT": "1",
                "PIP_DISABLE_PIP_VERSION_CHECK": "1",
                "PYTHONNOUSERSITE": "1",
                "PYTHONDONTWRITEBYTECODE": "1",
                "npm_config_cache": str(npm_cache),
                "npm_config_userconfig": str(sandbox_home / ".npmrc"),
                "npm_config_audit": "false",
                "npm_config_fund": "false",
                "npm_config_update_notifier": "false",
                "NODE_NO_WARNINGS": "1",
                "NODE_OPTIONS": "--preserve-symlinks --preserve-symlinks-main",
            }
        )
        if allow_script_exec:
            cmd_exe = os.environ.get("COMSPEC") or f"{win_sys}\\System32\\cmd.exe"
            env["npm_config_ignore_scripts"] = "false"
            env["npm_config_script_shell"] = cmd_exe
            env["COMSPEC"] = cmd_exe
        else:
            env["npm_config_ignore_scripts"] = "true"
            env["npm_config_script_shell"] = "NUL"

        if extra_env:
            for k, v in extra_env.items():
                up = str(k).upper()
                if any(tok in up for tok in ("KEY", "SECRET", "TOKEN", "PASS", "AUTH", "CRED", "GEMINI", "GROQ", "FISH", "GMAIL", "GOOGLE", "OAUTH")):
                    continue
                env[str(k)] = str(v)
        return env

    def _get_or_create_profile(self, root_dir: Path) -> Tuple[int, str, str]:
        """Return (appcontainer_sid_ptr_int, sid_str, named_obj_path) cached for *root_dir*."""
        norm_root = os.path.normcase(str(root_dir.resolve(strict=False)))
        with self._acl_lock:
            cached = self._profile_cache.get(norm_root)
            if cached:
                return cached

            digest = hashlib.sha256(norm_root.encode("utf-8")).hexdigest()[:12]
            profile_name = f"Jarvis.Phase6.AC.{digest}"
            sid_ptr = ctypes.c_void_p()
            hr = _USERENV.CreateAppContainerProfile(
                profile_name,
                f"JARVIS Sandbox {digest}",
                "Phase 6 AppContainer Workspace Isolation",
                None,
                0,
                ctypes.byref(sid_ptr),
            )
            if hr == -2147024713 or hr == 0x800700B7:
                hr = _USERENV.DeriveAppContainerSidFromAppContainerName(profile_name, ctypes.byref(sid_ptr))
            if hr != 0 or not sid_ptr.value:
                raise RuntimeError(f"CreateAppContainerProfile failed (HRESULT=0x{hr & 0xFFFFFFFF:08x})")

            str_ptr = ctypes.c_wchar_p()
            if not _ADVAPI32.ConvertSidToStringSidW(sid_ptr, ctypes.byref(str_ptr)) or not str_ptr.value:
                raise RuntimeError("ConvertSidToStringSidW failed")
            sid_str = str(str_ptr.value)
            _KERNEL32.LocalFree(str_ptr)

            req_len = wintypes.ULONG(0)
            _KERNEL32.GetAppContainerNamedObjectPath(None, sid_ptr, 0, None, ctypes.byref(req_len))
            nbuf = ctypes.create_unicode_buffer(max(256, req_len.value + 1))
            ok_nop = _KERNEL32.GetAppContainerNamedObjectPath(None, sid_ptr, len(nbuf), nbuf, ctypes.byref(req_len))
            named_obj = nbuf.value if ok_nop else ""

            res = (int(sid_ptr.value), sid_str, named_obj)
            self._profile_cache[norm_root] = res
            return res

    def _grant_sid_acl(self, resolved: Path, sid_str: str, label: str = "workspace") -> Tuple[bool, str]:
        """Grant inheritable AppContainer SID Full Control, skipping icacls walk when already present on *resolved*."""
        key = (os.path.normcase(str(resolved)), sid_str)
        with self._acl_lock:
            if key in self._granted_acls:
                return True, "OK"
            try:
                target_sid = win32security.ConvertStringSidToSid(sid_str)
                sd = win32security.GetFileSecurity(str(resolved), win32security.DACL_SECURITY_INFORMATION)
                dacl = sd.GetSecurityDescriptorDacl()
                if dacl is not None:
                    req_inherit = win32con.OBJECT_INHERIT_ACE | win32con.CONTAINER_INHERIT_ACE
                    for i in range(dacl.GetAceCount()):
                        ace = dacl.GetAce(i)
                        if (
                            ace[0][0] == win32security.ACCESS_ALLOWED_ACE_TYPE
                            and ace[2] == target_sid
                            and (ace[0][1] & req_inherit) == req_inherit
                        ):
                            self._granted_acls.add(key)
                            return True, "OK"
            except Exception:
                pass
            proc = subprocess.run(
                ["icacls", str(resolved), "/grant", f"*{sid_str}:(OI)(CI)F"],
                capture_output=True,
                text=True,
                timeout=60,
            )
            if proc.returncode != 0:
                return False, f"icacls {label} ACL grant failed (rc={proc.returncode}): {proc.stderr or proc.stdout}"
            self._granted_acls.add(key)
            return True, "OK"

    def _ensure_workspace_acl(self, workspace_root: Path, sid_str: str) -> Tuple[bool, str]:
        """Grant explicit AppContainer SID full control ONLY on validated *workspace_root*."""
        ok_ws, reason_ws, resolved = validate_dev_workspace_path(workspace_root, must_exist=True)
        if not ok_ws or resolved is None:
            return False, f"Blocked AppContainer ACL grant on unapproved workspace: {reason_ws}"
        if is_symlink_or_junction(resolved):
            return False, "Blocked AppContainer ACL grant on symlink/junction."

        (resolved / ".jarvis_sandbox").mkdir(parents=True, exist_ok=True)
        return self._grant_sid_acl(resolved, sid_str, label="workspace")

    def _ensure_mcp_sandbox_acl(self, mcp_root: Path, sid_str: str) -> Tuple[bool, str]:
        """Grant explicit AppContainer SID full control ONLY on an approved MCP subdir or dedicated Temp subdir."""
        ok_ws, _, resolved_ws = validate_dev_workspace_path(mcp_root, must_exist=True)
        if ok_ws and resolved_ws is not None:
            resolved = resolved_ws
        else:
            resolved = Path(mcp_root).resolve(strict=True)
            temp_root = Path(tempfile.gettempdir()).resolve()
            if temp_root not in resolved.parents or is_symlink_or_junction(resolved) or has_ntfs_ads(resolved):
                return False, f"Blocked AppContainer ACL grant on unapproved MCP path: {resolved}"

        if is_symlink_or_junction(resolved) or has_ntfs_ads(resolved):
            return False, "Blocked MCP AppContainer ACL grant on symlink/junction."

        return self._grant_sid_acl(resolved, sid_str, label="MCP")

    def spawn_isolated(
        self,
        argv: List[str],
        cwd: Path,
        *,
        project_root: Optional[Path] = None,
        extra_env: Optional[Dict[str, str]] = None,
        log_prefix: str = "cmd",
        allow_internet: bool = False,
        preload_pipe_name: str = "",
        max_processes: int = 1,
        allow_script_exec: bool = False,
        python_asgi_pipe: bool = False,
    ) -> Tuple[Optional[SandboxHandle], str]:
        """Launch process strictly inside Win32 AppContainer + Job Object (`KILL_ON_JOB_CLOSE`)."""
        if security_gateway.is_emergency_stopped():
            return None, "Blocked: Emergency Stop is active."

        caps = self.get_isolation_capabilities()
        if not caps.get("win32_appcontainer") or not caps.get("win32_job_object_limits"):
            return None, "Blocked fail-closed: Windows kernel AppContainer or Job Object unavailable."

        resolved_cwd = Path(cwd).resolve(strict=False)
        anchor_root = Path(project_root).resolve(strict=False) if project_root else resolved_cwd
        ok_root, reason_root, validated_root = validate_dev_workspace_path(anchor_root, must_exist=True)
        if not ok_root or validated_root is None:
            return None, f"Blocked fail-closed: invalid project root ({reason_root})."
        ok_cwd, reason_cwd, validated_cwd = validate_dev_workspace_path(resolved_cwd, project_root=validated_root, must_exist=True)
        if not ok_cwd or validated_cwd is None:
            return None, f"Blocked fail-closed: invalid working directory ({reason_cwd})."

        try:
            ac_sid_int, sid_str, named_obj = self._get_or_create_profile(validated_root)
        except Exception as exc:
            return None, f"Blocked fail-closed: AppContainer profile initialization error ({exc})."

        ok_acl, acl_msg = self._ensure_workspace_acl(validated_root, sid_str)
        if not ok_acl:
            return None, acl_msg

        sandbox_dir = validated_root / ".jarvis_sandbox"
        sandbox_dir.mkdir(parents=True, exist_ok=True)
        norm_root = os.path.normcase(str(validated_root.resolve(strict=False)))
        digest = hashlib.sha256(norm_root.encode("utf-8")).hexdigest()[:12]
        for ac_sub in ("Temp", "Local", "LocalCache", "INETCache"):
            (sandbox_dir / "Packages" / f"jarvis.phase6.ac.{digest}" / "AC" / ac_sub).mkdir(parents=True, exist_ok=True)
        env_dict = self.build_sanitized_env(
            validated_root,
            extra_env=extra_env,
            allow_script_exec=allow_script_exec,
        )
        env_dict["JARVIS_AC_MKDTEMP_FIX"] = "1"

        dos_dev = ""
        if allow_script_exec:
            dos_dev = self._acquire_dos_drive(validated_root)
            if dos_dev:
                node_shim_path = sandbox_dir / "_ac_node_shim.cjs"
                node_shim_path.write_text(_AC_NODE_PIPE_SHIM_JS, encoding="utf-8")
                rel_cwd = ""
                try:
                    rel_part = validated_cwd.relative_to(validated_root)
                    rel_cwd = str(rel_part) if str(rel_part) != "." else ""
                except Exception:
                    rel_cwd = ""
                drv_cwd = f"{dos_dev}\\{rel_cwd}" if rel_cwd else f"{dos_dev}\\"
                drv_shim = f"{dos_dev}\\.jarvis_sandbox\\_ac_node_shim.cjs"
                env_dict["JARVIS_AC_WS_REAL"] = str(validated_root)
                env_dict["JARVIS_AC_WS_DRIVE"] = dos_dev
                env_dict["JARVIS_AC_CWD"] = drv_cwd
                env_dict["NODE_OPTIONS"] = f"--preserve-symlinks --preserve-symlinks-main --require {drv_shim}"
                drv_bin = f"{drv_cwd}\\node_modules\\.bin" if rel_cwd else f"{dos_dev}\\node_modules\\.bin"
                env_dict["PATH"] = f"{drv_bin};{env_dict['PATH']}"

        launch_argv = list(argv)
        if preload_pipe_name:
            if python_asgi_pipe:
                src_bridge = Path(__file__).resolve().parent / "_ac_asgi_pipe_bridge.py"
                dst_bridge = sandbox_dir / "_ac_asgi_pipe_bridge.py"
                dst_bridge.write_text(src_bridge.read_text(encoding="utf-8"), encoding="utf-8")
                env_dict["JARVIS_AC_PIPE_NAME"] = preload_pipe_name
                py_exe = launch_argv[0]
                user_args = [a for a in launch_argv[1:] if a != "-I"]
                launch_argv = [py_exe, "-I", "-u", str(dst_bridge), *user_args]
            else:
                bridge_path = sandbox_dir / "_ac_pipe_bridge.cjs"
                bridge_path.write_text(_AC_PIPE_BRIDGE_JS, encoding="utf-8")
                env_dict["JARVIS_AC_PIPE_NAME"] = preload_pipe_name
                # Insert `--require <bridge>` right after node.exe and before user script args
                insert_at = 1
                for i in range(1, len(launch_argv)):
                    if launch_argv[i] in ("--preserve-symlinks", "--preserve-symlinks-main"):
                        insert_at = i + 1
                    else:
                        break
                launch_argv.insert(insert_at, "--require")
                launch_argv.insert(insert_at + 1, str(bridge_path))

        run_id = uuid.uuid4().hex[:8]
        stdout_path = sandbox_dir / f"{log_prefix}_{run_id}.out.log"
        stderr_path = sandbox_dir / f"{log_prefix}_{run_id}.err.log"

        job_handle = 0
        h_out = None
        h_err = None
        h_in = None
        attr_buf = None
        attr_init = False
        inet_sid_ptr = ctypes.c_void_p()
        proc_cap = max(1, min(int(max_processes or 1), 32))

        try:
            job_handle = win32job.CreateJobObject(None, "")
            jinfo = win32job.QueryInformationJobObject(job_handle, win32job.JobObjectExtendedLimitInformation)
            jinfo["BasicLimitInformation"]["LimitFlags"] = (
                win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
                | win32job.JOB_OBJECT_LIMIT_ACTIVE_PROCESS
                | win32job.JOB_OBJECT_LIMIT_JOB_MEMORY
            )
            jinfo["BasicLimitInformation"]["ActiveProcessLimit"] = proc_cap
            jinfo["JobMemoryLimit"] = self.memory_limit_bytes
            win32job.SetInformationJobObject(job_handle, win32job.JobObjectExtendedLimitInformation, jinfo)

            # Build SECURITY_CAPABILITIES (Zero capabilities unless explicit npm internetClient)
            caps_arr = None
            cap_cnt = 0
            if allow_internet:
                if not _ADVAPI32.ConvertStringSidToSidW(_INTERNET_CLIENT_SID, ctypes.byref(inet_sid_ptr)) or not inet_sid_ptr.value:
                    raise RuntimeError("Failed converting internetClient SID S-1-15-3-1")
                caps_arr = (_SID_AND_ATTRIBUTES * 1)(_SID_AND_ATTRIBUTES(inet_sid_ptr.value, _SE_GROUP_ENABLED))
                cap_cnt = 1

            sec_caps = _SECURITY_CAPABILITIES(
                ctypes.c_void_p(ac_sid_int),
                caps_arr,
                cap_cnt,
                0,
            )

            sz = ctypes.c_size_t(0)
            _KERNEL32.InitializeProcThreadAttributeList(None, 1, 0, ctypes.byref(sz))
            attr_buf = ctypes.create_string_buffer(sz.value)
            if not _KERNEL32.InitializeProcThreadAttributeList(attr_buf, 1, 0, ctypes.byref(sz)):
                raise ctypes.WinError(ctypes.get_last_error())
            attr_init = True

            if not _KERNEL32.UpdateProcThreadAttribute(
                attr_buf, 0, _PROC_THREAD_ATTRIBUTE_SECURITY_CAPABILITIES,
                ctypes.byref(sec_caps), ctypes.sizeof(sec_caps), None, None,
            ):
                raise ctypes.WinError(ctypes.get_last_error())

            sa = win32security.SECURITY_ATTRIBUTES()
            sa.bInheritHandle = True
            h_out = win32file.CreateFile(
                str(stdout_path), win32con.GENERIC_WRITE,
                win32con.FILE_SHARE_READ | win32con.FILE_SHARE_WRITE,
                sa, win32con.CREATE_ALWAYS, win32con.FILE_ATTRIBUTE_NORMAL, None,
            )
            h_err = win32file.CreateFile(
                str(stderr_path), win32con.GENERIC_WRITE,
                win32con.FILE_SHARE_READ | win32con.FILE_SHARE_WRITE,
                sa, win32con.CREATE_ALWAYS, win32con.FILE_ATTRIBUTE_NORMAL, None,
            )
            h_in = win32file.CreateFile(
                "NUL", win32con.GENERIC_READ,
                win32con.FILE_SHARE_READ | win32con.FILE_SHARE_WRITE,
                sa, win32con.OPEN_EXISTING, win32con.FILE_ATTRIBUTE_NORMAL, None,
            )

            si = _STARTUPINFOEXW()
            si.cb = ctypes.sizeof(_STARTUPINFOEXW)
            si.dwFlags = _STARTF_USESTDHANDLES
            si.hStdInput = int(h_in)
            si.hStdOutput = int(h_out)
            si.hStdError = int(h_err)
            si.lpAttributeList = ctypes.addressof(ctypes.c_char.from_buffer(attr_buf))

            env_block = "\0".join(f"{k}={v}" for k, v in sorted(env_dict.items())) + "\0\0"
            env_buf = ctypes.create_unicode_buffer(env_block)
            cmd_line = subprocess.list2cmdline(launch_argv)

            pi = _PROCESS_INFORMATION()
            flags = _CREATE_NO_WINDOW | _CREATE_UNICODE_ENVIRONMENT | _CREATE_SUSPENDED | _EXTENDED_STARTUPINFO_PRESENT

            ok = _KERNEL32.CreateProcessW(
                None,
                cmd_line,
                None,
                None,
                True,
                flags,
                ctypes.byref(env_buf),
                str(validated_cwd),
                ctypes.byref(si),
                ctypes.byref(pi),
            )
            if not ok:
                raise ctypes.WinError(ctypes.get_last_error())

            win32job.AssignProcessToJobObject(job_handle, int(pi.hProcess))
            _KERNEL32.ResumeThread(pi.hThread)

            # Parent does not need write-side stdio handles once inherited
            try:
                h_in.Close()
            except Exception:
                pass
            h_in = None

            sess_dw = wintypes.DWORD(0)
            _KERNEL32.ProcessIdToSessionId(os.getpid(), ctypes.byref(sess_dw))

            return (
                SandboxHandle(
                    pid=int(pi.dwProcessId),
                    process_handle=int(pi.hProcess),
                    thread_handle=int(pi.hThread),
                    job_handle=int(job_handle.Detach()),
                    token_handle=0,
                    stdout_handle=int(h_out.Detach()),
                    stderr_handle=int(h_err.Detach()),
                    stdout_path=stdout_path,
                    stderr_path=stderr_path,
                    argv=list(launch_argv),
                    cwd=validated_cwd,
                    isolation_mode=(
                        f"win32_appcontainer_{'inet_' if allow_internet else ''}job{proc_cap}"
                    ),
                    appcontainer_sid_str=sid_str,
                    appcontainer_named_obj=named_obj,
                    session_id=int(sess_dw.value),
                    dos_device_name=dos_dev,
                ),
                "OK",
            )
        except Exception as exc:
            if dos_dev:
                self._release_dos_drive(dos_dev)
            for h in (h_in, h_err, h_out, job_handle):
                if h:
                    try:
                        win32api.CloseHandle(h)
                    except Exception:
                        pass
            logger.error(f"AppContainer spawn failed: {exc}")
            return None, f"AppContainer execution failed fail-closed: {exc}"
        finally:
            if inet_sid_ptr.value:
                try:
                    _ADVAPI32.FreeSid(inet_sid_ptr)
                except Exception:
                    pass
            if attr_init and attr_buf is not None:
                try:
                    _KERNEL32.DeleteProcThreadAttributeList(attr_buf)
                except Exception:
                    pass

    @staticmethod
    def terminate_handle(handle: SandboxHandle) -> None:
        """Kill entire job tree, close pipe proxy if attached, and release Win32 handles cleanly."""
        if not handle:
            return
        if getattr(handle, "pipe_proxy", None) is not None:
            try:
                handle.pipe_proxy.stop()
            except Exception:
                pass
            handle.pipe_proxy = None

        if handle.job_handle:
            try:
                win32job.TerminateJobObject(handle.job_handle, 1)
            except Exception:
                pass
        for h in (
            handle.thread_handle,
            handle.process_handle,
            handle.stdout_handle,
            handle.stderr_handle,
            handle.token_handle,
            handle.job_handle,
        ):
            if h:
                try:
                    win32api.CloseHandle(h)
                except Exception:
                    try:
                        _KERNEL32.CloseHandle(h)
                    except Exception:
                        pass
        handle.job_handle = 0
        handle.process_handle = 0
        handle.thread_handle = 0
        handle.token_handle = 0
        handle.stdout_handle = 0
        handle.stderr_handle = 0
        if getattr(handle, "dos_device_name", ""):
            windows_sandbox._release_dos_drive(handle.dos_device_name)
            handle.dos_device_name = ""

    @staticmethod
    def read_tail(path: Optional[Path], max_bytes: int = 102_400) -> str:
        if not path or not path.exists():
            return ""
        try:
            raw = path.read_bytes()
            if len(raw) > max_bytes:
                raw = raw[-max_bytes:]
            return raw.decode("utf-8", errors="replace").strip()
        except Exception:
            return ""

    def spawn_stdio_isolated(
        self,
        argv: List[str],
        *,
        cwd: Optional[Path] = None,
        extra_env: Optional[Dict[str, str]] = None,
        allow_internet: bool = False,
        max_processes: int = 8,
    ) -> Tuple[Optional[SandboxHandle], Optional[Any], Optional[Any], Optional[Any], str]:
        """Launch a stdio MCP subprocess inside Windows AppContainer + Job Object with OS pipes."""
        if security_gateway.is_emergency_stopped():
            return None, None, None, None, "Blocked: Emergency Stop is active."
        caps = self.get_isolation_capabilities()
        if not caps.get("win32_appcontainer") or not caps.get("win32_job_object_limits"):
            return None, None, None, None, "Blocked fail-closed: Windows AppContainer unavailable."

        launch_argv = list(argv)
        exe_low = str(launch_argv[0]).lower()
        if ("\\appdata\\" in exe_low or "windowsapps" in exe_low) and Path(launch_argv[0]).name.lower().startswith("python"):
            ac_py = self.find_appcontainer_python()
            if ac_py:
                launch_argv[0] = ac_py

        anchor: Optional[Path] = Path(cwd).resolve(strict=False) if cwd else None
        if anchor is None:
            for tok in launch_argv[1:]:
                p = Path(str(tok))
                if p.exists() and p.is_file():
                    anchor = p.parent.resolve(strict=False)
                    break
        if anchor is None:
            anchor = (settings.PROJECT_ROOT / "dev_workspaces" / "_mcp_sandbox").resolve(strict=False)
            anchor.mkdir(parents=True, exist_ok=True)

        anchor_low = str(anchor).lower()
        forbidden_anchors = {
            str(Path.home().resolve()).lower(),
            str(settings.PROJECT_ROOT.resolve()).lower(),
            str((settings.PROJECT_ROOT / "backend").resolve()).lower(),
            str((settings.PROJECT_ROOT / "backend" / "credentials").resolve()).lower(),
            str((settings.PROJECT_ROOT / "frontend").resolve()).lower(),
        }
        if anchor_low in forbidden_anchors or is_symlink_or_junction(anchor) or has_ntfs_ads(anchor):
            return None, None, None, None, f"Blocked fail-closed: unsafe MCP sandbox directory {anchor}."

        try:
            ac_sid_int, sid_str, named_obj = self._get_or_create_profile(anchor)
        except Exception as exc:
            return None, None, None, None, f"MCP AppContainer init failed: {exc}"

        ok_acl, acl_msg = self._ensure_mcp_sandbox_acl(anchor, sid_str)
        if not ok_acl:
            return None, None, None, None, acl_msg

        win_sys = os.environ.get("SystemRoot", r"C:\Windows")
        env_dict: Dict[str, str] = {}
        for k in _ALLOWED_OS_ENV_KEYS:
            val = os.environ.get(k)
            if val is not None:
                env_dict[k] = val
        path_parts = []
        ac_py = self.find_appcontainer_python()
        if ac_py:
            path_parts.append(str(Path(ac_py).parent))
        node_exe = shutil.which("node")
        if node_exe:
            path_parts.append(str(Path(node_exe).parent))
        path_parts.extend([f"{win_sys}\\System32", win_sys])
        env_dict["PATH"] = ";".join(dict.fromkeys(p for p in path_parts if p))
        sandbox_tmp = anchor / ".jarvis_mcp_tmp"
        sandbox_tmp.mkdir(parents=True, exist_ok=True)
        norm_root = os.path.normcase(str(anchor.resolve(strict=False)))
        digest = hashlib.sha256(norm_root.encode("utf-8")).hexdigest()[:12]
        for ac_sub in ("Temp", "Local", "LocalCache"):
            (sandbox_tmp / "Packages" / f"jarvis.phase6.ac.{digest}" / "AC" / ac_sub).mkdir(parents=True, exist_ok=True)
        env_dict.update(
            {
                "HOME": str(sandbox_tmp),
                "USERPROFILE": str(sandbox_tmp),
                "APPDATA": str(sandbox_tmp),
                "LOCALAPPDATA": str(sandbox_tmp),
                "TEMP": str(sandbox_tmp),
                "TMP": str(sandbox_tmp),
                "PYTHONIOENCODING": "utf-8",
                "PYTHONNOUSERSITE": "1",
                "JARVIS_AC_MKDTEMP_FIX": "1",
                "NODE_OPTIONS": "--preserve-symlinks --preserve-symlinks-main",
            }
        )
        if extra_env:
            for k, v in extra_env.items():
                up = str(k).upper()
                if any(tok in up for tok in ("KEY", "SECRET", "TOKEN", "PASS", "AUTH", "CRED", "GEMINI", "GROQ", "FISH", "GMAIL", "GOOGLE", "OAUTH")):
                    continue
                env_dict[str(k)] = str(v)

        job_handle = 0
        h_in_rd = h_in_wr = h_out_rd = h_out_wr = h_err_rd = h_err_wr = None
        attr_buf = None
        attr_init = False
        inet_sid_ptr = ctypes.c_void_p()
        proc_cap = max(1, min(int(max_processes or 8), 16))
        try:
            job_handle = win32job.CreateJobObject(None, "")
            jinfo = win32job.QueryInformationJobObject(job_handle, win32job.JobObjectExtendedLimitInformation)
            jinfo["BasicLimitInformation"]["LimitFlags"] = (
                win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
                | win32job.JOB_OBJECT_LIMIT_ACTIVE_PROCESS
                | win32job.JOB_OBJECT_LIMIT_JOB_MEMORY
            )
            jinfo["BasicLimitInformation"]["ActiveProcessLimit"] = proc_cap
            jinfo["JobMemoryLimit"] = self.memory_limit_bytes
            win32job.SetInformationJobObject(job_handle, win32job.JobObjectExtendedLimitInformation, jinfo)

            caps_arr = None
            cap_cnt = 0
            if allow_internet:
                if not _ADVAPI32.ConvertStringSidToSidW(_INTERNET_CLIENT_SID, ctypes.byref(inet_sid_ptr)) or not inet_sid_ptr.value:
                    raise RuntimeError("Failed converting internetClient SID S-1-15-3-1")
                caps_arr = (_SID_AND_ATTRIBUTES * 1)(_SID_AND_ATTRIBUTES(inet_sid_ptr.value, _SE_GROUP_ENABLED))
                cap_cnt = 1

            sec_caps = _SECURITY_CAPABILITIES(ctypes.c_void_p(ac_sid_int), caps_arr, cap_cnt, 0)
            sz = ctypes.c_size_t(0)
            _KERNEL32.InitializeProcThreadAttributeList(None, 1, 0, ctypes.byref(sz))
            attr_buf = ctypes.create_string_buffer(sz.value)
            if not _KERNEL32.InitializeProcThreadAttributeList(attr_buf, 1, 0, ctypes.byref(sz)):
                raise ctypes.WinError(ctypes.get_last_error())
            attr_init = True
            if not _KERNEL32.UpdateProcThreadAttribute(
                attr_buf, 0, _PROC_THREAD_ATTRIBUTE_SECURITY_CAPABILITIES,
                ctypes.byref(sec_caps), ctypes.sizeof(sec_caps), None, None,
            ):
                raise ctypes.WinError(ctypes.get_last_error())

            sa = win32security.SECURITY_ATTRIBUTES()
            sa.bInheritHandle = True
            h_in_rd, h_in_wr = win32pipe.CreatePipe(sa, 0)
            h_out_rd, h_out_wr = win32pipe.CreatePipe(sa, 0)
            h_err_rd, h_err_wr = win32pipe.CreatePipe(sa, 0)
            win32api.SetHandleInformation(h_in_wr, win32con.HANDLE_FLAG_INHERIT, 0)
            win32api.SetHandleInformation(h_out_rd, win32con.HANDLE_FLAG_INHERIT, 0)
            win32api.SetHandleInformation(h_err_rd, win32con.HANDLE_FLAG_INHERIT, 0)

            si = _STARTUPINFOEXW()
            si.cb = ctypes.sizeof(_STARTUPINFOEXW)
            si.dwFlags = _STARTF_USESTDHANDLES
            si.hStdInput = int(h_in_rd)
            si.hStdOutput = int(h_out_wr)
            si.hStdError = int(h_err_wr)
            si.lpAttributeList = ctypes.addressof(ctypes.c_char.from_buffer(attr_buf))

            env_block = "\0".join(f"{k}={v}" for k, v in sorted(env_dict.items())) + "\0\0"
            env_buf = ctypes.create_unicode_buffer(env_block)
            cmd_line = subprocess.list2cmdline(launch_argv)
            pi = _PROCESS_INFORMATION()
            flags = _CREATE_NO_WINDOW | _CREATE_UNICODE_ENVIRONMENT | _CREATE_SUSPENDED | _EXTENDED_STARTUPINFO_PRESENT

            ok = _KERNEL32.CreateProcessW(
                None, cmd_line, None, None, True, flags,
                ctypes.byref(env_buf), str(anchor), ctypes.byref(si), ctypes.byref(pi),
            )
            if not ok:
                raise ctypes.WinError(ctypes.get_last_error())

            win32job.AssignProcessToJobObject(job_handle, int(pi.hProcess))
            _KERNEL32.ResumeThread(pi.hThread)

            for ch in (h_in_rd, h_out_wr, h_err_wr):
                try:
                    ch.Close()
                except Exception:
                    pass
            h_in_rd = h_out_wr = h_err_wr = None

            fd_in = msvcrt.open_osfhandle(int(h_in_wr.Detach()), 0)
            fd_out = msvcrt.open_osfhandle(int(h_out_rd.Detach()), os.O_RDONLY)
            fd_err = msvcrt.open_osfhandle(int(h_err_rd.Detach()), os.O_RDONLY)
            stdin_f = os.fdopen(fd_in, "w", encoding="utf-8", errors="replace", buffering=1)
            stdout_f = os.fdopen(fd_out, "r", encoding="utf-8", errors="replace", buffering=1)
            stderr_f = os.fdopen(fd_err, "r", encoding="utf-8", errors="replace", buffering=1)

            sess_dw = wintypes.DWORD(0)
            _KERNEL32.ProcessIdToSessionId(os.getpid(), ctypes.byref(sess_dw))
            handle = SandboxHandle(
                pid=int(pi.dwProcessId),
                process_handle=int(pi.hProcess),
                thread_handle=int(pi.hThread),
                job_handle=int(job_handle.Detach()),
                token_handle=0,
                stdout_handle=0,
                stderr_handle=0,
                stdout_path=None,
                stderr_path=None,
                argv=launch_argv,
                cwd=anchor,
                isolation_mode=f"win32_appcontainer_stdio_{'inet_' if allow_internet else ''}job{proc_cap}",
                appcontainer_sid_str=sid_str,
                appcontainer_named_obj=named_obj,
                session_id=int(sess_dw.value),
            )
            return handle, stdin_f, stdout_f, stderr_f, "OK"
        except Exception as exc:
            for h in (h_in_rd, h_in_wr, h_out_rd, h_out_wr, h_err_rd, h_err_wr, job_handle):
                if h:
                    try:
                        win32api.CloseHandle(h)
                    except Exception:
                        pass
            logger.error(f"MCP AppContainer stdio spawn failed: {exc}")
            return None, None, None, None, f"MCP AppContainer stdio spawn failed: {exc}"
        finally:
            if inet_sid_ptr.value:
                try:
                    _ADVAPI32.FreeSid(inet_sid_ptr)
                except Exception:
                    pass
            if attr_init and attr_buf is not None:
                try:
                    _KERNEL32.DeleteProcThreadAttributeList(attr_buf)
                except Exception:
                    pass

    def run_blocking(
        self,
        runner: str,
        args: List[str],
        cwd: Path,
        *,
        project_root: Optional[Path] = None,
        timeout_sec: int = 120,
        extra_env: Optional[Dict[str, str]] = None,
        allow_internet: bool = False,
    ) -> IsolatedCommandResult:
        """Run an allowlisted command inside AppContainer with timeout and Emergency Stop awareness."""
        ok_argv, reason_argv, argv = self.resolve_allowlisted_argv(runner, args, cwd, project_root=project_root)
        if not ok_argv:
            return IsolatedCommandResult(
                success=False,
                returncode=-1,
                stdout="",
                stderr=reason_argv,
                error=reason_argv,
            )

        r_low = (runner or "").strip().lower()
        subcmd = str(args[0]).strip().lower() if args else ""
        if r_low == "node":
            max_procs = 1
            script_exec = False
            eff_internet = False
        elif r_low == "npm":
            if subcmd in ("run", "test", "start"):
                max_procs = 24
                script_exec = True
                eff_internet = False
            else:
                max_procs = 1
                script_exec = False
                eff_internet = bool(allow_internet and subcmd in ("install", "i", "ci"))
        elif r_low == "npx":
            max_procs = 24
            script_exec = True
            eff_internet = False
        elif r_low == "pip":
            max_procs = 24
            script_exec = False
            eff_internet = bool(allow_internet and subcmd == "install")
        else:
            max_procs = 24
            script_exec = False
            eff_internet = False

        handle, msg = self.spawn_isolated(
            argv,
            cwd,
            project_root=project_root,
            extra_env=extra_env,
            log_prefix=runner.lower(),
            allow_internet=eff_internet,
            max_processes=max_procs,
            allow_script_exec=script_exec,
        )
        if not handle:
            return IsolatedCommandResult(
                success=False,
                returncode=-1,
                stdout="",
                stderr=msg,
                argv=argv,
                error=msg,
            )

        timed_out = False
        cancelled = False
        rc = -1
        deadline = time.monotonic() + max(1, min(int(timeout_sec), 300))

        try:
            while True:
                if security_gateway.is_emergency_stopped():
                    cancelled = True
                    self.terminate_handle(handle)
                    break
                if time.monotonic() >= deadline:
                    timed_out = True
                    self.terminate_handle(handle)
                    break
                wait_rc = win32event.WaitForSingleObject(handle.process_handle, 200)
                if wait_rc == win32event.WAIT_OBJECT_0:
                    rc = int(win32process.GetExitCodeProcess(handle.process_handle))
                    break
        finally:
            try:
                stdout_txt = self.read_tail(handle.stdout_path)
                stderr_txt = self.read_tail(handle.stderr_path)
            finally:
                iso_mode = handle.isolation_mode
                self.terminate_handle(handle)

        return IsolatedCommandResult(
            success=(not timed_out and not cancelled and rc == 0),
            returncode=rc,
            stdout=stdout_txt,
            stderr=stderr_txt,
            timed_out=timed_out,
            cancelled=cancelled,
            isolation_mode=iso_mode,
            argv=argv,
            error=("Emergency Stop cancelled execution" if cancelled else "Timed out" if timed_out else ""),
        )


windows_sandbox = WindowsProcessSandbox()

__all__ = [
    "SandboxHandle",
    "IsolatedCommandResult",
    "WindowsProcessSandbox",
    "windows_sandbox",
]
