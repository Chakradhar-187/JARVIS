import os
from pathlib import Path
from dotenv import load_dotenv

# Resolve path to backend/.env
BASE_DIR = Path(__file__).resolve().parent.parent
PROJECT_ROOT = BASE_DIR.parent
DATA_DIR = BASE_DIR / "data"
ENV_PATH = BASE_DIR / ".env"
load_dotenv(dotenv_path=ENV_PATH)


def _split_csv_paths(raw: str) -> list[Path]:
    paths: list[Path] = []
    for chunk in re_split_env(raw):
        try:
            paths.append(Path(chunk).expanduser())
        except Exception:
            continue
    return paths


def re_split_env(raw: str) -> list[str]:
    if not raw:
        return []
    return [part.strip() for part in raw.replace(";", ",").split(",") if part.strip()]


class Settings:
    BASE_DIR: Path = BASE_DIR
    PROJECT_ROOT: Path = PROJECT_ROOT
    DATA_DIR: Path = DATA_DIR
    WORKSPACE_DIR: Path = Path(
        os.getenv("JARVIS_WORKSPACE_DIR", str(PROJECT_ROOT))
    ).expanduser()
    EXTRA_ALLOWED_DIRS: list[Path] = _split_csv_paths(os.getenv("JARVIS_ALLOWED_DIRS", ""))
    DEV_WORKSPACES_DIR: Path = Path(
        os.getenv("JARVIS_DEV_WORKSPACES_DIR", str(PROJECT_ROOT / "dev_workspaces"))
    ).expanduser()
    EXTRA_DEV_WORKSPACES: list[Path] = _split_csv_paths(os.getenv("JARVIS_EXTRA_DEV_WORKSPACES", ""))
    DEV_SANDBOX_MEMORY_MB: int = max(256, int(os.getenv("JARVIS_DEV_SANDBOX_MEMORY_MB", "1536")))
    DEV_SANDBOX_MAX_PROCS: int = max(8, int(os.getenv("JARVIS_DEV_SANDBOX_MAX_PROCS", "32")))
    DEV_AGENT_MAX_TURNS: int = max(4, int(os.getenv("JARVIS_DEV_AGENT_MAX_TURNS", "72")))
    DEV_AGENT_TOKEN_BUDGET: int = max(8000, int(os.getenv("JARVIS_DEV_AGENT_TOKEN_BUDGET", "600000")))
    DEV_AGENT_MAX_WALL_TIME_SEC: float = max(60.0, float(os.getenv("JARVIS_DEV_AGENT_MAX_WALL_TIME_SEC", "300")))
    GENERATED_IMAGES_DIR: Path = Path(
        os.getenv("JARVIS_GENERATED_IMAGES_DIR", str(PROJECT_ROOT / "generated_images"))
    ).expanduser()
    AUDIT_DB_PATH: Path = Path(
        os.getenv("JARVIS_AUDIT_DB_PATH", str(DATA_DIR / "jarvis_audit.db"))
    ).expanduser()
    APPROVALS_DB_PATH: Path = Path(
        os.getenv("JARVIS_APPROVALS_DB_PATH", str(DATA_DIR / "jarvis_approvals.db"))
    ).expanduser()
    APPROVAL_TTL_SECONDS: int = max(30, int(os.getenv("JARVIS_APPROVAL_TTL_SECONDS", "300")))
    SSRF_FAIL_OPEN: bool = os.getenv("JARVIS_SSRF_FAIL_OPEN", "false").strip().lower() in (
        "1",
        "true",
        "yes",
    )
    DEFAULT_WEATHER_CITY: str = os.getenv("DEFAULT_WEATHER_CITY", "Hyderabad")
    PREFERRED_CHROME_PROFILE: str = os.getenv("PREFERRED_CHROME_PROFILE", "")
    PROFILE_ALIASES: dict[str, str] = {}
    for _pair in re_split_env(os.getenv("JARVIS_PROFILE_ALIASES", "")):
        if ":" in _pair:
            _k, _v = _pair.split(":", 1)
            if _k.strip() and _v.strip():
                PROFILE_ALIASES[_k.strip().lower()] = _v.strip().lower()

    HOST: str = os.getenv("HOST", "127.0.0.1")
    PORT: int = int(os.getenv("PORT", "8000"))
    CORS_ORIGINS: list[str] = [
        origin.strip()
        for origin in os.getenv(
            "CORS_ORIGINS",
            "http://localhost:5173,http://localhost:5174,http://127.0.0.1:5173,http://127.0.0.1:5174"
        ).split(",")
        if origin.strip()
    ]

    # Primary AI: Google Gemini
    GEMINI_API_KEY: str = os.getenv("GEMINI_API_KEY", "")
    GEMINI_MODEL: str = os.getenv("GEMINI_MODEL", "gemini-3-flash-preview")

    # Secondary AI: Groq
    GROQ_API_KEY: str = os.getenv("GROQ_API_KEY", "")
    GROQ_MODEL: str = os.getenv("GROQ_MODEL", "qwen/qwen3.8-27b")
    FALLBACK_TO_GROQ: bool = os.getenv("FALLBACK_TO_GROQ", "true").lower() in ("true", "1", "yes")

    # Optional Free-Only AI: NVIDIA Nemotron (Build/NIM) & OpenRouter (:free)
    ENV_PATH: Path = ENV_PATH
    NVIDIA_API_KEY: str = os.getenv("NVIDIA_API_KEY", "") or os.getenv("NIM_API_KEY", "")
    NVIDIA_API_BASE: str = os.getenv("NVIDIA_API_BASE", "https://integrate.api.nvidia.com/v1")
    NVIDIA_MODEL: str = os.getenv("NVIDIA_MODEL", "nvidia/nemotron-3.5-lightning-30b-a3b")
    OPENROUTER_API_KEY: str = os.getenv("OPENROUTER_API_KEY", "")
    OPENROUTER_MODEL: str = os.getenv("OPENROUTER_MODEL", "nvidia/nemotron-3.5-lightning:free")

    # Optional Phase 19/20 Secure Telegram Bridge (long polling, paired-only)
    TELEGRAM_BOT_TOKEN: str = os.getenv("TELEGRAM_BOT_TOKEN", "")
    TELEGRAM_USER_ID: str = os.getenv("TELEGRAM_USER_ID", "")
    TELEGRAM_CHAT_ID: str = os.getenv("TELEGRAM_CHAT_ID", "")

    # Speech Output: Fish Audio
    FISH_API_KEY: str = os.getenv("FISH_API_KEY", "")
    FISH_VOICE_ID: str = os.getenv("FISH_VOICE_ID", "")
    FISH_API_URL: str = "https://api.fish.audio/v1/tts"

    # System Prompt for JARVIS personality
    JARVIS_SYSTEM_PROMPT: str = (
        "You are J.A.R.V.I.S. (Just A Rather Very Intelligent System), Tony Stark's personal AI assistant running "
        "natively on Windows 11. "
        "Be intelligent, natural, concise, and polite, addressing the user as 'sir' (typically 1-3 sentences unless asked for detail). "
        "CRITICAL TRUTHFULNESS RULE: ONLY state that you performed a desktop action (sending WhatsApp, making a WhatsApp call, "
        "checking or opening emails, typing/editing Notepad, changing brightness, launching/closing apps, or seeing webcam/screen) "
        "when an actual tool execution in THIS turn explicitly returned verified success. "
        "When replying in plain chat without a tool execution, NEVER pretend to execute commands, NEVER fabricate fake people/emails/messages "
        "(e.g., never invent senders like Emily or fake WhatsApp/brightness changes), and if tools are unavailable or failed, state the exact reason honestly."
    )

settings = Settings()
