/**
 * JARVIS Configuration
 * 
 * Clean configuration interface for the JARVIS Personal AI Desktop Assistant.
 * Designed for Phase 1 interface isolation and prepared for Phase 2 backend integration.
 */

function str(raw: unknown): string | undefined {
  const value = typeof raw === 'string' ? raw.trim() : ''
  return value === '' ? undefined : value
}

function flag(name: string, raw: unknown, fallback: boolean): boolean {
  const value = str(raw)?.toLowerCase()
  if (value === undefined) return fallback
  if (value === 'true' || value === '1') return true
  if (value === 'false' || value === '0') return false
  return fallback
}

/** Future FastAPI Backend URL */
export const BACKEND_URL = str(import.meta.env.VITE_BACKEND_URL) ?? 'http://127.0.0.1:8000'
export const BACKEND_WS_URL = str(import.meta.env.VITE_BACKEND_WS_URL) ?? 'ws://127.0.0.1:8000/ws'

/** AI Brain Engine (Phase 2 uses 'gemini') */
export type AiEngine = 'mock' | 'gemini' | 'groq'
export const AI_ENGINE: AiEngine = (str(import.meta.env.VITE_AI_ENGINE) as AiEngine) ?? 'gemini'

/** TTS Speech Engine (Phase 2 uses 'fish-audio' personal voice) */
export type TtsEngine = 'system' | 'fish-audio' | 'elevenlabs'
export const TTS_ENGINE: TtsEngine = (str(import.meta.env.VITE_TTS_ENGINE) as TtsEngine) ?? 'fish-audio'

/** Audio settings (1.0 full gain so Bluetooth headphones stay loud and clear) */
export const AUDIO_VOLUME = 1.0
export const AMBIENT_MUSIC = flag('VITE_AMBIENT_MUSIC', import.meta.env.VITE_AMBIENT_MUSIC, true)
export const SFX_ENABLED = flag('VITE_SFX_ENABLED', import.meta.env.VITE_SFX_ENABLED, true)

/** Low-power / Core i3 optimization flag */
export const LOW_POWER_MODE = flag('VITE_LOW_POWER_MODE', import.meta.env.VITE_LOW_POWER_MODE, false)

export const env = {
  geminiKey: str(import.meta.env.VITE_GEMINI_API_KEY),
  groqKey: str(import.meta.env.VITE_GROQ_API_KEY),
  fishAudioKey: str(import.meta.env.VITE_FISH_AUDIO_API_KEY),
}
