<#
.SYNOPSIS
    JARVIS-DESKTOP Single-Instance Windows Startup Helper (Phase 10)
.DESCRIPTION
    Opt-in per-user Windows login launcher for JARVIS Desktop AI Brain.
    Checks `backend/data/jarvis_backend.pid` via Get-Process to prevent duplicate
    backend instances, enforces local 127.0.0.1 binding, and cleanly frees memory
    on exit. Remains DISABLED until explicitly enabled by the user.
#>
param(
    [switch]$Background,
    [switch]$Stop
)

$ErrorActionPreference = "Stop"
$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$RepoRoot = Resolve-Path (Join-Path $ScriptDir "..\..")
$BackendDir = Join-Path $RepoRoot "backend"
$PidFile = Join-Path $BackendDir "data\jarvis_backend.pid"

if ($Stop) {
    if (Test-Path $PidFile) {
        $targetPid = (Get-Content $PidFile -ErrorAction SilentlyContinue | Select-Object -First 1).Trim()
        if ($targetPid -match '^\d+$') {
            $proc = Get-Process -Id ([int]$targetPid) -ErrorAction SilentlyContinue
            if ($proc) {
                Stop-Process -Id ([int]$targetPid) -Force -ErrorAction SilentlyContinue
                Write-Host "[JARVIS] Stopped backend PID $targetPid."
            }
        }
        Remove-Item $PidFile -Force -ErrorAction SilentlyContinue
    }
    exit 0
}

# Single-instance guard: exit cleanly if backend PID is already alive
if (Test-Path $PidFile) {
    $existingPid = (Get-Content $PidFile -ErrorAction SilentlyContinue | Select-Object -First 1).Trim()
    if ($existingPid -match '^\d+$') {
        $alive = Get-Process -Id ([int]$existingPid) -ErrorAction SilentlyContinue
        if ($alive) {
            Write-Host "[JARVIS] Backend already running cleanly under PID $existingPid. Avoiding duplicate instance."
            exit 0
        }
    }
}

Push-Location $BackendDir
try {
    $uvicornArgs = @("-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "8000")
    if ($Background) {
        Start-Process -FilePath "python" -ArgumentList $uvicornArgs -WorkingDirectory $BackendDir -WindowStyle Hidden
    } else {
        & python @uvicornArgs
    }
} finally {
    Pop-Location
}
