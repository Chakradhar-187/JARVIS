# J.A.R.V.I.S. — Personal AI Desktop Assistant

A local-first Windows 11 desktop AI assistant I built to combine an interactive Three.js holographic HUD with a FastAPI multi-model orchestration backend, native OS and browser automation, isolated autonomous software engineering, persistent memory, and offline inference.

---

## What I Built

### 1. Interactive Holographic Interface (`frontend/`)
- **3D Arc Reactor & HUD:** Built with React 19, TypeScript, Vite, Zustand, and `@react-three/fiber` / Three.js featuring a GLSL polar core shader, volumetric particle field, audio waveform telemetry, and dark HUD drawers (`Diagnostics`, memory/RAG inspector, engineering task monitor, MCP/skills status, and approval cards).
- **Voice & Bluetooth Audio Protection:** Pauses active microphone acquisition cleanly during TTS synthesis and waits briefly before re-arming so Windows Bluetooth headsets remain in high-quality A2DP mode instead of dropping into hands-free telephony.
- **On-Demand Vision (`[G]` key):** Toggles webcam frame capture alongside desktop screenshot compression (JPEG) for real-time multimodal inspection.

### 2. Multi-Stage Routing & Resilient AI Brain (`backend/app/`)
Every command sent over REST (`/api/chat`, `/api/chat/stream`) or WebSocket (`/ws`) passes through a fast-path-first pipeline:
1. **Emergency Stop & Pending Action Check:** Immediate global kill-switch validation and multi-turn prompt resolution (such as Chrome profile disambiguation or WhatsApp confirmation).
2. **Autonomous Engineering Router (`phase6/`):** Routes multi-file build/debug requests to an iterative orchestrator that plans architectures, edits files, runs builds/tests, repairs compiler/runtime errors, and starts verified local servers.
3. **Persistent Tasks & Research (`phase9/`):** Handles scheduled reminders, recurring background jobs, website monitors, multi-step research with citations, and quiet-hour non-interrupting alerts.
4. **Tier-1 Deterministic Dispatcher (< 1 ms):** Executes math evaluation, Open-Meteo weather/time lookups, Windows screen brightness & Core Audio volume control, dynamic Start Menu app launching, Chrome profile & YouTube media control, Notepad editing, Gmail OAuth actions, WhatsApp messaging/calling, and local file search without waiting on an LLM round trip.
5. **Tier-2 Native Function Calling & General-Purpose Agents (`phase11/`):**
   - **Computer Control Agent:** Combines Microsoft UI Automation (`UIA`), `pywinauto`, Win32 window management, live screenshots, and `RapidOCR` to interact with arbitrary Windows applications.
   - **Autonomous Browser Agent:** Uses Playwright (`Chromium`) with DOM/ARIA observation, tab management, download handling, and CAPTCHA/payment safety stops.
6. **Smart Model Routing, Circuit Breakers & Offline Fallback (`phase10/`, `services/`):** Routes across Google Gemini models, Groq models (with automatic schema/history compaction for tight TPM budgets and hard-skipping on daily quota/504 errors), or completely offline local inference.

### 3. Sandboxed Autonomous Coding (`phase6/`)
- **Windows AppContainer Isolation:** Runs `npm`, `node`, `python`, `pytest`, and generated dev servers inside zero-capability AppContainer processes with script-install protections (`--ignore-scripts`, wheel-only installs) and Win32 Named Pipe HTTP bridges (`_ac_asgi_pipe_bridge.py`).
- **Task-Owned Resource Cleanup:** Tracks child servers by `owner_task_id` and workspace root so timed-out, failed, or cancelled runs always terminate owned processes and free bound ports.
- **Empirical Verification Gates:** Requires builds/tests and live HTTP endpoint checks (including root `/` HTML for full-stack apps) before a task can report completion.

### 4. Security Architecture (`security/`)
- **Fail-Closed Perimeter:** `SecurityGateway` enforces per-session `X-Jarvis-Control-Token` checks on REST endpoints, origin validation on `/ws`, SSRF IP/metadata blocking, prompt-injection scanning, and NTFS symlink/junction/ADS workspace containment.
- **Tiered Approvals & Audit Trail:** Consequential operations (dependency installs, file deletions, form submissions, memory erasure) prompt for explicit expiring approval in the HUD and record credential-redacted entries in a hash-chained SQLite `AuditLogger`.
- **Emergency Stop:** Cancels active WebSocket speech, coding tasks, browser sessions, desktop actions, and managed servers simultaneously.

### 5. Offline Intelligence & Memory (`phase8/`, `phase10/`, `phase11/`)
- **Zero-Cloud Offline Mode:** Runs quantized `Qwen2.5-1.5B-Instruct` (`GGUF`) via `llama-cpp-python`, cached `faster-whisper` speech recognition, Windows `SAPI5` TTS fallback, and local SQLite `FTS5/BM25` document RAG within an 8 GB RAM budget.
- **Persistent Memory & Telemetry:** Stores extracted facts, conflict resolutions, document chunks, and execution traces (`TraceStore`) locally in SQLite.

---

## Project Structure

```text
JARVIS-DESKTOP/
├── backend/
│   ├── app/
│   │   ├── automation/    # Deterministic dispatcher, desktop/browser/app/media/Gmail/WhatsApp tools
│   │   ├── phase4/        # Assistant scheduler, memory, file search, and screen services
│   │   ├── phase6/        # Autonomous dev orchestrator, ReAct loop, LoopGuard, AppContainer sandbox
│   │   ├── phase7/        # MCP stdio/HTTP client, dynamic tool registry, SKILL.md importer
│   │   ├── phase8/        # SQLite FTS5 memory, hybrid RAG, TraceStore telemetry
│   │   ├── phase9/        # Persistent agent scheduler, deep research, proactive notifications
│   │   ├── phase10/       # Intelligent model router, adaptive learning, offline STT/TTS & lifecycle
│   │   ├── phase11/       # Playwright browser agent, Windows UIA/OCR agent, local GGUF engine
│   │   ├── routes/        # FastAPI REST endpoints (/api/chat, /api/audio, /api/automation, /health)
│   │   ├── security/      # SecurityGateway, ApprovalStore, hash-chained AuditLogger, SSRF & injection guards
│   │   ├── services/      # Gemini, Groq, Fish Audio, AI failover circuit breakers
│   │   └── websocket/     # Duplex /ws real-time streaming & HUD event manager
│   ├── .env.example       # Environment configuration template (keep real secrets in backend/.env)
│   └── requirements.txt
├── frontend/
│   ├── src/
│   │   ├── lib/           # Mic capture, Web Audio analyser, TTS/lip-sync, camera frame grabber
│   │   ├── scene/         # Three.js GLSL arc reactor, orbits, particle field
│   │   ├── services/      # FastAPI HTTP/WS clients, control token auth helpers
│   │   └── ui/            # Holographic HUD, Diagnostics, Ignition, Blades, Approval cards
│   ├── package.json
│   └── vite.config.ts
├── deploy/windows/
│   └── jarvis-startup.ps1 # Opt-in single-instance Windows launcher
├── LICENSE
└── NOTICE
```

---

## Setup & Running on Windows 11

### Prerequisites
- Python 3.10+ (tested on Python 3.13)
- Node.js 20+ & npm 10+ (tested on Node 24)
- Chromium browser (Chrome or Edge)

### 1. Configure Local Secrets (Never Commit)
Copy `backend/.env.example` to `backend/.env` and set your own keys locally:

```powershell
cd JARVIS-DESKTOP\backend
copy .env.example .env
```

Required/optional keys inside `backend/.env`:
```env
GEMINI_API_KEY=<your_gemini_api_key>
GROQ_API_KEY=<your_groq_api_key>
FISH_API_KEY=<your_fish_audio_api_key>
FISH_VOICE_ID=<your_fish_audio_voice_id>
```

- **Gmail OAuth (Optional):** Place your own OAuth client JSON at `backend/credentials/gmail_credentials.json`. All `credentials/`, `*client_secret*.json`, `*gmail_token*.json`, `.env*`, SQLite databases, and local GGUF models are ignored by `.gitignore`.
- **Offline LLM Model (Optional):** Place `qwen2.5-1.5b-instruct-q4_k_m.gguf` inside `backend/data/models/` for zero-cloud local inference.

### 2. Install Dependencies
```powershell
# Terminal 1 — Backend
cd JARVIS-DESKTOP\backend
pip install -r requirements.txt

# Terminal 2 — Frontend
cd JARVIS-DESKTOP\frontend
npm install
```

### 3. Launch Backend & Frontend
Run two terminals:

**Terminal 1 (FastAPI Backend — `http://127.0.0.1:8000`):**
```powershell
cd JARVIS-DESKTOP\backend
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```
*(Or use the single-instance PowerShell helper: `.\deploy\windows\jarvis-startup.ps1`)*

**Terminal 2 (Vite Holographic UI — `http://localhost:5173`):**
```powershell
cd JARVIS-DESKTOP\frontend
npm run dev
```
Open `http://localhost:5173` in Chrome/Edge and click **INITIALISE**.

---

## Controls & Verification Suites

### HUD Keyboard Shortcuts
- `Space` — Voice input trigger / wake
- `G` — Toggle webcam / vision capture
- `D` — Open/close Diagnostics & Telemetry drawer
- `V` / `T` — Cycle local voices / test speech audio
- `Esc` — Interrupt active speech
- `Enter` — Submit command from chat input

### Automated Tests (`backend/`)
```powershell
cd JARVIS-DESKTOP\backend
python -u -m unittest test_phase5_security test_phase6_security
python -u test_phase11_reliability.py
python -u test_phase11_complete.py
```

---

## License & Third-Party Notices

This repository includes code under the MIT License (`LICENSE`) and Apache-2.0-licensed pure-Python adaptations detailed in `NOTICE` (including third-party UI template work from `adewaskar/jarvis` and adapted defensive/agent patterns from `OpenJarvis`). All third-party copyright and license notices are preserved verbatim in [LICENSE](LICENSE) and [NOTICE](NOTICE).
