"""
JARVIS Image Generation Service
Generates images from natural language prompts using the Gemini API (Imagen 3).
Saves images locally and opens them in the default Windows image viewer.
Falls back to a descriptive error if the API is unavailable.
"""

import os
import time
import logging
from pathlib import Path
from typing import Dict, Any, Optional

logger = logging.getLogger("jarvis.image_gen")

from ..config import settings

# Save directory for generated images (configurable via JARVIS_GENERATED_IMAGES_DIR)
SAVE_DIR = settings.GENERATED_IMAGES_DIR


class ImageGenerationService:
    def __init__(self):
        self._client = None
        self._api_available: Optional[bool] = None

    def _ensure_client(self) -> bool:
        """Lazily initialise the Gemini client. Returns True if available."""
        if self._api_available is not None:
            return self._api_available

        try:
            from google import genai  # type: ignore
            api_key = os.environ.get("GEMINI_API_KEY", "")
            if not api_key:
                # Try to read from app config
                try:
                    from ..config import settings
                    api_key = getattr(settings, "GEMINI_API_KEY", "")
                except Exception:
                    pass

            if not api_key:
                logger.warning("GEMINI_API_KEY not set — image generation unavailable.")
                self._api_available = False
                return False

            self._client = genai.Client(api_key=api_key)
            self._api_available = True
            return True
        except ImportError:
            logger.warning("google-genai package not installed — image generation unavailable.")
            self._api_available = False
            return False
        except Exception as e:
            logger.error(f"Failed to initialise Gemini client: {e}")
            self._api_available = False
            return False

    def generate(self, prompt: str) -> Dict[str, Any]:
        """
        Generates an image from the given prompt.
        Returns a dict with keys: success, path, speech_response.
        """
        if not prompt or not prompt.strip():
            return {
                "success": False,
                "speech_response": "Please provide a description of the image you would like me to generate, sir."
            }

        prompt = prompt.strip()

        if not self._ensure_client():
            return {
                "success": False,
                "speech_response": (
                    f"Image generation is not available right now, sir. "
                    "Please ensure the Gemini API key is configured."
                )
            }

        try:
            logger.info(f"Generating image with prompt: '{prompt}'")
            response = self._client.models.generate_images(
                model="imagen-3.0-generate-002",
                prompt=prompt,
                config={
                    "number_of_images": 1,
                    "aspect_ratio": "1:1",
                    "safety_filter_level": "block_some",
                    "person_generation": "allow_adult",
                }
            )

            if not response.generated_images:
                return {
                    "success": False,
                    "speech_response": f"The image could not be generated for '{prompt}', sir. The model returned no images."
                }

            # Save image
            SAVE_DIR.mkdir(parents=True, exist_ok=True)
            timestamp = time.strftime("%Y%m%d_%H%M%S")
            safe_name = "".join(c if c.isalnum() or c in " _-" else "_" for c in prompt[:40]).strip().replace(" ", "_")
            filename = SAVE_DIR / f"jarvis_{timestamp}_{safe_name}.png"

            image_data = response.generated_images[0].image
            with open(filename, "wb") as f:
                f.write(image_data._pil_image.tobytes() if hasattr(image_data, "_pil_image") else image_data.image_bytes)

            # Open in default Windows image viewer (Photos app)
            os.startfile(str(filename))
            logger.info(f"Image saved and opened: {filename}")

            return {
                "success": True,
                "path": str(filename),
                "speech_response": f"I have generated an image of '{prompt}' and displayed it on your screen, sir."
            }

        except AttributeError:
            # Different genai SDK version — try alternative save method
            try:
                img = response.generated_images[0].image
                SAVE_DIR.mkdir(parents=True, exist_ok=True)
                timestamp = time.strftime("%Y%m%d_%H%M%S")
                safe_name = "".join(c if c.isalnum() or c in " _-" else "_" for c in prompt[:40]).strip().replace(" ", "_")
                filename = SAVE_DIR / f"jarvis_{timestamp}_{safe_name}.png"
                img.save(str(filename))
                os.startfile(str(filename))
                return {
                    "success": True,
                    "path": str(filename),
                    "speech_response": f"I have generated an image of '{prompt}' and displayed it on your screen, sir."
                }
            except Exception as save_e:
                logger.error(f"Image save failed: {save_e}")
                return {
                    "success": False,
                    "speech_response": f"I generated the image but could not save it to disk, sir. Error: {save_e}"
                }

        except Exception as e:
            logger.error(f"Image generation failed: {e}")
            return {
                "success": False,
                "speech_response": (
                    f"I attempted to generate an image of '{prompt}', but encountered an error, sir: {str(e)}"
                )
            }


image_generation_service = ImageGenerationService()
