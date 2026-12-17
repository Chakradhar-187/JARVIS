import asyncio
import sys
from pathlib import Path

# Add backend to sys.path
BASE_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE_DIR))

from app.config import settings
from app.services.gemini_service import gemini_service
from app.services.groq_service import groq_service
from app.services.fish_audio_service import fish_audio_service
from app.services.speech_service import speech_service

async def run_tests():
    print("=" * 60)
    print("JARVIS DESKTOP - PHASE 2 BACKEND TEST SUITE")
    print("=" * 60)

    # 1. Config check
    print(f"\n[1] Configuration Check:")
    print(f"    - Host/Port: {settings.HOST}:{settings.PORT}")
    print(f"    - Gemini Model: {settings.GEMINI_MODEL} (Key set: {bool(settings.GEMINI_API_KEY)})")
    print(f"    - Groq Model: {settings.GROQ_MODEL} (Key set: {bool(settings.GROQ_API_KEY)})")
    print(f"    - Fish Voice ID: {settings.FISH_VOICE_ID} (Key set: {bool(settings.FISH_API_KEY)})")
    assert gemini_service.is_available, "Gemini service should be available"
    assert groq_service.is_available, "Groq service should be available"
    assert fish_audio_service.is_available, "Fish Audio service should be available"
    print("    -> Config Check: PASSED")

    # 2. Gemini English Chat
    print(f"\n[2] Testing Gemini English Chat:")
    en_query = "What is the status of the arc reactor?"
    en_res = await gemini_service.generate_response(en_query)
    print(f"    User: {en_query}")
    print(f"    JARVIS: {en_res}")
    assert len(en_res) > 5, "Response should not be empty"
    print("    -> Gemini English Chat: PASSED")

    # 3. Gemini Telugu Chat
    print(f"\n[3] Testing Gemini Telugu Chat:")
    te_query = "నమస్కారం జార్విస్, సిస్టమ్స్ అన్నీ సరిగ్గా పనిచేస్తున్నాయా?"
    te_res = await gemini_service.generate_response(te_query)
    print(f"    User: {te_query}")
    print(f"    JARVIS: {te_res}")
    lang_detected = speech_service.detect_language(te_res)
    assert lang_detected == "te", "JARVIS should respond in Telugu"
    print("    -> Gemini Telugu Chat: PASSED")

    # 4. Groq Fallback Chat
    print(f"\n[4] Testing Groq Secondary AI:")
    gr_res = await groq_service.generate_response("Report diagnostic telemetry in one short sentence.")
    print(f"    Groq Output: {gr_res}")
    assert len(gr_res) > 5, "Groq response should not be empty"
    print("    -> Groq Secondary AI: PASSED")

    # 5. Fish Audio Personal Voice - English Test Sentence
    print(f"\n[5] Testing Fish Audio Personal Voice (English):")
    en_sentence = "Hello! I am JARVIS, your personal AI assistant. How may I help you today?"
    en_audio = await fish_audio_service.generate_speech(en_sentence)
    print(f"    Generated {len(en_audio)} bytes of audio using voice ID: {settings.FISH_VOICE_ID}")
    assert len(en_audio) > 5000, "Audio bytes should be generated"
    print("    -> Fish Audio English: PASSED")

    # 6. Fish Audio Personal Voice - Telugu Test Sentence
    print(f"\n[6] Testing Fish Audio Personal Voice (Telugu):")
    te_sentence = "నమస్కారం! నేను మీ జార్విస్ వ్యక్తిగత AI సహాయకుడిని. మీకు ఎలా సహాయం చేయగలను?"
    te_audio = await fish_audio_service.generate_speech(te_sentence)
    print(f"    Generated {len(te_audio)} bytes of audio using voice ID: {settings.FISH_VOICE_ID}")
    assert len(te_audio) > 5000, "Telugu audio bytes should be generated"
    print("    -> Fish Audio Telugu: PASSED")

    # 7. Gemini Speech Input / Audio Transcription (Testing with generated audio)
    print(f"\n[7] Testing Gemini Audio Speech Input (Transcription):")
    trans_res = await speech_service.transcribe_audio(te_audio, "audio/mp3")
    print(f"    Transcribed Text: {trans_res.get('text')}")
    print(f"    Detected Language: {trans_res.get('language')}")
    assert trans_res.get("success"), "Transcription should succeed"
    print("    -> Gemini Speech Input: PASSED")

    print("\n" + "=" * 60)
    print("ALL PHASE 2 BACKEND SERVICE TESTS PASSED SUCCESSFULLY!")
    print("=" * 60)

if __name__ == "__main__":
    asyncio.run(run_tests())
