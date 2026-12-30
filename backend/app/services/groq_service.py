import logging
import re
import asyncio
from typing import AsyncGenerator, List, Dict, Any, Optional
from groq import Groq
from ..config import settings

logger = logging.getLogger("jarvis.groq")

GROQ_FAST_MODEL = "openai/gpt-oss-20b"
GROQ_FALLBACK_MODELS = [
    "openai/gpt-oss-20b",
    "openai/gpt-oss-120b",
]


class GroqService:
    def __init__(self):
        self.api_key = settings.GROQ_API_KEY
        self.model = settings.GROQ_MODEL
        self.client: Optional[Groq] = None
        self._simulate_failure: bool = False
        self._last_error: Optional[str] = None
        self.last_usage: Dict[str, Any] = {"model": self.model, "prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}

        if self.api_key:
            try:
                self.client = Groq(api_key=self.api_key, timeout=12.0, max_retries=1)
                logger.info(f"Groq client initialized with model: {self.model}")
            except Exception as e:
                logger.error(f"Failed to initialize Groq client: {e}")

    def _candidate_models(self, preferred_model: Optional[str] = None) -> List[str]:
        models: List[str] = []
        for m in [preferred_model, self.model, *GROQ_FALLBACK_MODELS]:
            if m and m not in models:
                models.append(m)
        return models

    @staticmethod
    def _clean_output(raw: Optional[str]) -> str:
        if not raw:
            return ""
        # Strip reasoning blocks if a reasoning model emits <think>...</think>
        cleaned = re.sub(r"<think>.*?</think>", "", raw, flags=re.DOTALL).strip()
        return cleaned

    @property
    def is_available(self) -> bool:
        if self._simulate_failure:
            return False
        return self.client is not None and bool(self.api_key)

    def get_status(self) -> Dict[str, Any]:
        return {
            "configured": bool(self.api_key),
            "available": self.is_available,
            "model": self.model,
            "simulated_failure": self._simulate_failure,
            "last_error": self._last_error,
        }

    def simulate_failure(self, enabled: bool = True):
        self._simulate_failure = enabled
        if enabled:
            self._last_error = "Simulated network timeout/failure on Groq."
            logger.warning("Groq failure simulation enabled.")
        else:
            self._last_error = None
            logger.info("Groq failure simulation cleared.")

    def _build_messages(self, prompt: str, history: Optional[List[Dict[str, str]]] = None) -> List[Dict[str, str]]:
        from ..phase16.identity import identity_manager
        from ..security.redaction import redact_for_cloud

        messages = [{"role": "system", "content": identity_manager.get_system_prompt(offline=False)}]
        if history:
            for msg in history:
                role = "user" if msg.get("role") == "user" else "assistant"
                content = msg.get("content", "").strip()
                if content:
                    clean_hist, _ = redact_for_cloud(content, mode="cloud_history")
                    messages.append({"role": role, "content": clean_hist})
        clean_prompt, _ = redact_for_cloud(prompt, mode="cloud_prompt")
        messages.append({"role": "user", "content": clean_prompt})
        return messages

    async def generate_response(
        self,
        prompt: str,
        history: Optional[List[Dict[str, str]]] = None,
        preferred_model: Optional[str] = None,
    ) -> str:
        if not self.is_available:
            raise RuntimeError("Groq API key is not configured or client failed to initialize.")

        messages = self._build_messages(prompt, history)
        last_err: Optional[Exception] = None
        for model_name in self._candidate_models(preferred_model=preferred_model):
            try:
                res = await asyncio.to_thread(
                    self.client.chat.completions.create,
                    messages=messages,
                    model=model_name,
                    temperature=0.7,
                    max_tokens=1024,
                )
                text = self._clean_output(res.choices[0].message.content)
                if text:
                    u = getattr(res, "usage", None)
                    self.last_usage = {
                        "model": model_name,
                        "prompt_tokens": int(getattr(u, "prompt_tokens", 0) or 0),
                        "completion_tokens": int(getattr(u, "completion_tokens", 0) or 0),
                        "total_tokens": int(getattr(u, "total_tokens", 0) or 0),
                    }
                    return text
                logger.warning(f"Groq model '{model_name}' returned empty content; trying fallback.")
            except Exception as e:
                last_err = e
                logger.warning(f"Groq generation error on '{model_name}': {e}")

        if last_err is not None:
            raise last_err
        raise RuntimeError("Groq returned empty output across all candidate models.")

    async def generate_response_stream(
        self,
        prompt: str,
        history: Optional[List[Dict[str, str]]] = None,
        preferred_model: Optional[str] = None,
    ) -> AsyncGenerator[str, None]:
        if not self.is_available:
            raise RuntimeError("Groq API key is not configured or client failed to initialize.")

        messages = self._build_messages(prompt, history)
        last_err: Optional[Exception] = None
        for model_name in self._candidate_models(preferred_model=preferred_model):
            try:
                queue: asyncio.Queue[Optional[str]] = asyncio.Queue()
                loop = asyncio.get_running_loop()

                def _pump_groq(m_name: str = model_name) -> Optional[Exception]:
                    try:
                        stream = self.client.chat.completions.create(
                            messages=messages,
                            model=m_name,
                            temperature=0.7,
                            max_tokens=1024,
                            stream=True,
                        )
                        in_think = False
                        for chunk in stream:
                            u_chunk = getattr(chunk, "usage", None)
                            if u_chunk:
                                self.last_usage = {
                                    "model": m_name,
                                    "prompt_tokens": int(getattr(u_chunk, "prompt_tokens", 0) or 0),
                                    "completion_tokens": int(getattr(u_chunk, "completion_tokens", 0) or 0),
                                    "total_tokens": int(getattr(u_chunk, "total_tokens", 0) or 0),
                                }
                            content = chunk.choices[0].delta.content
                            if not content:
                                continue
                            if "<think>" in content:
                                in_think = True
                                content = content.split("<think>", 1)[0]
                            if in_think:
                                if "</think>" in content:
                                    in_think = False
                                    content = content.split("</think>", 1)[1]
                                else:
                                    continue
                            if content:
                                loop.call_soon_threadsafe(queue.put_nowait, content)
                        return None
                    except Exception as exc:
                        return exc
                    finally:
                        loop.call_soon_threadsafe(queue.put_nowait, None)

                worker = asyncio.create_task(asyncio.to_thread(_pump_groq))
                emitted_any = False
                while True:
                    piece = await queue.get()
                    if piece is None:
                        break
                    emitted_any = True
                    yield piece

                err_res = await worker
                if err_res is not None:
                    raise err_res
                if emitted_any:
                    return
            except Exception as e:
                last_err = e
                logger.warning(f"Groq streaming error on '{model_name}': {e}")

        if last_err is not None:
            raise last_err
        raise RuntimeError("Groq streaming returned empty content across candidate models.")


groq_service = GroqService()
