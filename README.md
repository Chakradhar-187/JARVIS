# J.A.R.V.I.S. — Personal AI Desktop Assistant

A local-first Windows 11 desktop AI assistant combining an interactive Three.js holographic HUD, dual **JARVIS / ULTRON** identities, fast multi-provider AI routing with offline fallback, English voice interaction, native OS & browser automation, sandboxed autonomous software engineering, persistent memory, and optional local Telegram control.

**Developed and maintained by Chakradhar Atmakuru.**  
Open-source foundations, adapted patterns, and third-party graphics/shaders retain their respective licenses and attributions in [LICENSE](LICENSE) and [NOTICE](NOTICE).

---

## Screenshots

| JARVIS Holographic HUD (Docked Chat) | Live Streamed English Conversation |
|---|---|
| ![JARVIS HUD](docs/screenshots/jarvis_hud.png) | ![JARVIS Chat](docs/screenshots/jarvis_chat.png) |

| ULTRON Dual Identity (Crimson Theme) |
|---|
| ![ULTRON HUD](docs/screenshots/ultron_hud.png) |

---

## Dual Identity System (JARVIS & ULTRON)

Switch anytime from the HUD toggle button or by voice (`"switch to ultron"` / `"switch to jarvis"`). Both identities share the same backend intelligence, memory, tools, and security controls.

| Identity | Internet | Floating Desktop Orb | Main HUD | Wake Words | Voice Routing (English) |
|---|---|---|---|---|---|
| **JARVIS** | Online | Blue | Blue | `"Hey JARVIS"` | Male SAPI5 intro (`David`) / Fish Audio responses (`Sarah` female; SAPI5 `Zira` fallback) |
| **JARVIS** | Offline | Red | Blue | `"Hey JARVIS"` | Male SAPI5 (`David`) |
| **ULTRON** | Online | Red | Red | `"Hey ULTRON"` | Edge TTS `en-US-ChristopherNeural` + metallic FX DSP (SAPI5 `David` + FX fallback) |
| **ULTRON** | Offline | Red | Red | `"Hey ULTRON"` | Male SAPI5 (`David`) + metallic FX DSP |

---

## Key Features

* **Adaptive Holographic HUD (`frontend/`):** Three.js / React Three Fiber 3D Arc Reactor with adaptive frame pacing (`26 FPS` idle, `50 FPS` active, `0 FPS` hidden), scrollable right-side conversation panel with docked text input, `MIC`, `+ PDF`, `TRANSMIT`, `ABORT`, and `PURGE`, plus a collapsible **Advanced Settings** drawer (`Audio & BT`, `Performance`, `AI Providers`, `Systems`, `Logs`).
* **English Voice & Streaming Audio Pipeline:** Push-to-talk (`Space` or `MIC`), wake-word detection, real-time interruption (`Esc` or spoken `"stop"`), sentence-by-sentence streaming TTS prefetch, sequential FIFO Web Audio playback queue, `setSinkId()` device selection with disconnect recovery, Bluetooth A2DP mic-pausing protection, and WASAPI audio session unmute/boost.
* **Fast Intelligent Model Routing & Failover:** Zero-LLM fast commands (`<10 ms` for time, date, volume, brightness, media) → deterministic OS/app dispatcher → smart router selecting fast Groq models (`qwen/qwen3.8-27b`, `openai/gpt-oss-20b`, `openai/gpt-oss-120b`) for everyday queries, Gemini (`gemini-3-flash-preview`, `gemini-3.5-flash-lite`, `gemini-3.1-flash-lite`) for complex coding and vision, optional free-only NVIDIA Nemotron and OpenRouter `:free` models, and local offline `Qwen2.5-1.5B-Instruct`.
* **Windows & Browser Automation:** Dynamic Start Menu app launching, Win32 window management and UI Automation (`UIA` + `RapidOCR` with sensitive-window masking), Chrome profile persistence, YouTube controls & ad skipping, Notepad buffer editing, WhatsApp messaging/calling, optional Gmail OAuth reading, and Playwright autonomous web navigation.
* **Sandboxed Autonomous Software Engineering:** Multi-turn coding orchestrator with AppContainer isolation on Windows, LoopGuard, SQLite/Git (`dulwich`) tools, managed dev-server tracking, and automated build/test verification.
* **Memory, RAG, PDF Intelligence & Scheduling:** Local SQLite `FTS5/BM25` memory and document retrieval, uploaded PDF Q&A with page citations and prompt-injection isolation, persistent task scheduler, deep web research, and quiet-hour proactive alerts.
* **MCP & Reusable Skills:** Windows-compatible MCP stdio/HTTP client, dynamic tool discovery, and `SKILL.md` skill loader gated by `SecurityGateway`.
* **Security & Privacy First:** Fail-closed `SecurityGateway`, per-boot `X-Jarvis-Control-Token` auth, action-bound expiring `ApprovalStore`, hash-chained SQLite `AuditLogger`, SSRF blocking, NTFS workspace containment, credential redaction, and global **Emergency Stop**.
* **Local Personal Voice ID (Optional):** Offline WeSpeaker ResNet34-LM (`onnxruntime`) speaker verification to reject background voices/TV noise.
* **Local Telegram Long Polling (Optional):** Outbound-only `getUpdates` bridge (`backend/app/phase19/telegram_bridge.py`) restricted strictly to your paired private user/chat ID, supporting English text & voice notes, `/status`, `/identity`, and remote `/stop` Emergency Stop. No public server, webhook hosting, or port forwarding required.
* **Tuned for 8 GB RAM Laptops:** Lazy model loading with mutual exclusion (never loads Qwen and Whisper simultaneously), cached OCR singleton with low-RAM skip guard, LRU desktop orb asset caching (`~62 MB` RSS), and one-click **Reclaim RAM**.

---

## Technology Stack

* **Frontend:** React 19, TypeScript, Vite 8, Zustand, Framer Motion, Three.js, `@react-three/fiber`, `@react-three/postprocessing`
* **Backend:** Python 3.13, FastAPI, Uvicorn, WebSockets, `httpx`, SQLite (`FTS5`), `pydantic`
* **AI & Speech:** Google GenAI (`gemini`), Groq (`openai`/`qwen` & `whisper-large-v3-turbo`), NVIDIA Build & OpenRouter (`:free` allowlist), `llama-cpp-python` (`Qwen2.5-1.5B-Instruct`), `faster-whisper`, Fish Audio, Microsoft `edge-tts`, Windows `SAPI5` (`pyttsx3`), `onnxruntime`
* **Windows Automation & Security:** `pywin32`, `pycaw`, `uiautomation`, `pywinauto`, Playwright, `mss`, `RapidOCR`, `PyQt6`, `dulwich`

---

## Online & Offline Functionality

Use the top-bar **`AUTO | ON | OFF`** control anytime:

| Mode | Behavior |
|---|---|
| **AUTO** | Smart routing across fast free cloud providers with automatic failover; drops cleanly to local offline intelligence if internet access disappears. |
| **ON** | Prefers free cloud providers with local fallback on quota or network failures. |
| **OFF** | Strictly zero cloud calls. Uses local `Qwen2.5-1.5B-Instruct` (`GGUF`), cached English `faster-whisper`, Windows `SAPI5`, local `FTS5` memory/PDF RAG, and native Windows controls. (JARVIS floating orb turns **red** while HUD remains **blue**.) |

---

## Installation & Configuration (Windows 11)

### Prerequisites
* Windows 11 (8 GB RAM or higher recommended)
* Python 3.10+ (tested on Python 3.13)
* Node.js 20+ & npm 10+
* Google Chrome or Microsoft Edge

### 1. Clone & Install Dependencies
```powershell
git clone https://github.com/Chakradhar-187/JARVIS.git
cd JARVIS

# Backend
cd backend
pip install -r requirements.txt

# Frontend
cd ..\frontend
npm install
```

### 2. Configure Local Environment Variables
Copy the template and add your own keys locally (**never commit `backend/.env`**):

```powershell
cd ..\backend
copy .env.example .env
```

All credentials in `backend/.env.example` are placeholders. Configure only the providers you want:
* `GEMINI_API_KEY`, `GROQ_API_KEY` (primary fast & coding cloud LLMs + Groq Whisper STT)
* `NVIDIA_API_KEY`, `OPENROUTER_API_KEY` (optional free-only failover providers)
* `FISH_API_KEY`, `FISH_VOICE_ID` (optional personal Fish Audio voice; falls back cleanly to Windows SAPI5)
* `TELEGRAM_BOT_TOKEN`, `TELEGRAM_USER_ID`, `TELEGRAM_CHAT_ID` (optional local long-polling Telegram bot)
* **Gmail OAuth (optional):** Place your own client JSON locally at `backend/credentials/gmail_credentials.json` (git-ignored).
* **Offline Models (optional):** Store `qwen2.5-1.5b-instruct-q4_k_m.gguf` inside `backend/data/models/` and local Voice ID weights inside `backend/data/voiceid/` (both git-ignored).

### 3. Run the Application

**Terminal 1 — FastAPI Backend (`http://127.0.0.1:8000`):**
```powershell
cd backend
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```
*(Or use the single-instance launcher: `.\deploy\windows\jarvis-startup.ps1`, `-Background`, or `-Stop`.)*

**Terminal 2 — Holographic Frontend (`http://localhost:5173`):**
```powershell
cd frontend
npm run dev
```

Open **`http://localhost:5173`**, click **INITIALISE**, and allow microphone access if prompted.

### Keyboard Shortcuts
* `Space` — Hold for push-to-talk (tap to wake)
* `G` — Toggle live webcam vision
* `D` — Diagnostics & telemetry drawer
* `V` / `T` — Cycle fallback voice / play voice test
* `Esc` — Interrupt active speech immediately
* `Enter` — Send typed command in the docked chat panel

---

## Verification & Production Build

```powershell
# Backend security & regression checks
cd backend
python -m pytest test_phase5_security.py tests/test_phase22_complete.py -v

# Frontend TypeScript check & production build
cd ..\frontend
npm run build
```

---

## Privacy & Security

Local `.env` files, API keys, Google OAuth credentials, Telegram tokens/pairing data, SQLite databases, uploaded PDFs, voiceprints, recordings, local model weights, and runtime logs are excluded via `.gitignore` and never tracked in this repository.

---

## License & Attribution

* Original contributions: **Copyright (c) 2026 Chakradhar Atmakuru** ([MIT License](LICENSE)).
* Original holographic UI template: **Copyright (c) 2026 Aditya Dewaskar** ([MIT License](LICENSE)).
* Full third-party code, shader, asset, and model attributions are documented in [NOTICE](NOTICE) and `backend/app/phase17/assets/openultron_src/LICENSE`.
