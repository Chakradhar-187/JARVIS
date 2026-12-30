/**
 * JARVIS Voice Input (STT)
 *
 * Continuous browser SpeechRecognition loop with wake-word detection,
 * clean TTS mic-pause for Bluetooth A2DP stability, and echo suppression.
 */

import { speakingNow } from './tts'

export type VoiceMode = 'wake' | 'command' | 'guard' | 'deaf'

export type VoiceHandlers = {
  mode: () => VoiceMode
  lang?: () => string
  identity?: () => 'jarvis' | 'ultron'
  onWake: (trailing: string) => void
  onSpeechStart: () => void
  onPartial: (text: string) => void
  onUtterance: (text: string) => void
  onError: (message: string) => void
}

export type Voice = {
  stop: () => void
  pause: () => void
  resume: () => void
  setLang: (lang: string) => void
  live: () => boolean
}

const WAKE_JARVIS =
  /\b(?:hey|hi|ok|okay|yo)?\s*(?:jarvis|jarvys|jervis|jarvis's|travis|jarviss|java's|jarv)\b(?!'s)/i

const WAKE_ULTRON =
  /\b(?:hey|hi|ok|okay|yo)?\s*(?:ultron|altron|ultra\s*on|ultran|oltron)\b(?!'s)/i

function activeWake(identity?: () => 'jarvis' | 'ultron'): RegExp {
  return identity?.() === 'ultron' ? WAKE_ULTRON : WAKE_JARVIS
}

const TARGET_MEDIA_EXCLUSIONS =
  /\b(?:youtube|song|music|video|track|audio|spotify|vlc|netflix|movie|chrome|browser|whatsapp|notepad|app|server|reminder|alarm|timer|task|file|tab|window|email|camera|screen)\b/i

const INTERRUPT_PHRASE =
  /^(?:hey\s+|ok\s+|okay\s+)?(?:jarvis[,\s]+|ultron[,\s]+)?(?:stop|stop\s+it|stop\s+talking|stop\s+speaking|enough|hold\s+on|wait|wait\s+a\s+sec(?:ond)?|cancel|cancel\s+that|abort|never\s*mind|be\s+quiet|quiet|silence|shut\s+up)[\s.!?,]*$/i

export function detectClientInterruption(text: string): boolean {
  const raw = (text || '').trim()
  if (!raw || raw.length > 80) return false
  if (TARGET_MEDIA_EXCLUSIONS.test(raw)) return false
  return INTERRUPT_PHRASE.test(raw)
}

function afterWake(text: string, wakeRe: RegExp): string {
  const m = wakeRe.exec(text)
  if (!m) return ''
  return text.slice(m.index + m[0].length).replace(/^[\s,.:;!?-]+/, '').trim()
}

export const diag = {
  running: false,
  sessions: 0,
  heard: '',
  heardAt: 0,
  lastError: '',
  wakes: 0,
  mode: 'wake',
  dropped: '',
  accepted: 0,
  restarts: 0,
  idleMs: 0,
}

if (typeof window !== 'undefined') {
  ;(window as unknown as Record<string, unknown>).__voice = diag
}

export async function startVoice(handlers: VoiceHandlers): Promise<Voice> {
  const SpeechRecognition =
    (window as unknown as { SpeechRecognition?: any }).SpeechRecognition ||
    (window as unknown as { webkitSpeechRecognition?: any }).webkitSpeechRecognition

  if (!SpeechRecognition) {
    handlers.onError('SpeechRecognition API is not supported in this browser.')
    return {
      stop: () => {},
      pause: () => {},
      resume: () => {},
      setLang: () => {},
      live: () => false,
    }
  }

  let active = true
  let paused = false
  let recognizer: any = null
  let restarting = false
  let lastWakeAt = 0
  let wakeTimer: ReturnType<typeof setTimeout> | null = null
  let pendingWakeTrailing = ''

  const flushWake = (trailing: string) => {
    if (wakeTimer) {
      clearTimeout(wakeTimer)
      wakeTimer = null
    }
    const now = Date.now()
    if (now - lastWakeAt <= 1200) return
    lastWakeAt = now
    diag.wakes++
    pendingWakeTrailing = ''
    handlers.onWake(trailing)
  }

  const resolveRecLang = () => {
    const raw = handlers.lang ? handlers.lang() : 'en-IN'
    if (raw === 'en-US') return 'en-US'
    // English-only assistant (Phase 22): default to Indian English acoustic recognition
    return 'en-IN'
  }

  let currentLang = resolveRecLang()

  const createRecognizer = () => {
    if (!active || paused) return
    const rec = new SpeechRecognition()
    rec.continuous = true
    rec.interimResults = true
    currentLang = resolveRecLang()
    rec.lang = currentLang

    rec.onstart = () => {
      diag.running = true
      diag.sessions++
    }

    rec.onend = () => {
      diag.running = false
      if (active && !paused && !restarting) {
        restarting = true
        setTimeout(() => {
          restarting = false
          if (active && !paused) createRecognizer()
        }, 250)
      }
    }

    rec.onerror = (e: any) => {
      diag.lastError = e.error || 'recognition-error'
      if (e.error === 'not-allowed') {
        handlers.onError('Microphone permission denied.')
        active = false
      }
    }

    rec.onresult = (e: any) => {
      if (paused) return
      const mode = handlers.mode()
      diag.mode = mode
      if (mode === 'deaf') return

      let interim = ''
      let final = ''

      for (let i = e.resultIndex; i < e.results.length; i++) {
        const item = e.results[i]
        const transcript = item[0].transcript
        if (item.isFinal) final += transcript
        else interim += transcript
      }

      const heard = (final || interim).trim()
      if (!heard) return

      diag.heard = heard
      diag.heardAt = Date.now()

      // Echo prevention if JARVIS is currently speaking or just finished speaking
      const spoken = speakingNow()
      if (spoken) {
        const hl = heard.toLowerCase()
        const sl = spoken.toLowerCase()
        if (sl.includes(hl) || (sl.length >= 12 && hl.includes(sl.slice(0, 12)))) {
          diag.dropped = heard
          return
        }
      }

      if (mode === 'wake') {
        const wakeRe = activeWake(handlers.identity)
        if (wakeRe.test(heard)) {
          const trailing = afterWake(heard, wakeRe)
          if (final) {
            flushWake(trailing)
          } else {
            // Wait briefly for trailing command after wake word before greeting
            pendingWakeTrailing = trailing
            if (wakeTimer) clearTimeout(wakeTimer)
            wakeTimer = setTimeout(() => {
              flushWake(pendingWakeTrailing)
            }, trailing ? 550 : 650)
          }
        } else if (wakeTimer) {
          // Follow-up phrase right after wake word in interim stream
          pendingWakeTrailing = heard
          clearTimeout(wakeTimer)
          if (final) {
            flushWake(heard)
          } else {
            wakeTimer = setTimeout(() => flushWake(pendingWakeTrailing), 550)
          }
        }
      } else if (mode === 'command') {
        handlers.onSpeechStart()
        if (interim) handlers.onPartial(interim)
        if (final) {
          diag.accepted++
          handlers.onUtterance(final)
        }
      } else if (mode === 'guard') {
        // Phase 13/22 barge-in: interrupt immediately on clear English stop phrases
        // even in interim transcripts; ignore generic noise/clicks unless FINAL and > 2 chars.
        if (detectClientInterruption(heard)) {
          handlers.onSpeechStart()
          handlers.onUtterance(heard)
        } else if (final && final.trim().length > 2) {
          handlers.onSpeechStart()
          handlers.onUtterance(final)
        }
      }
    }

    try {
      rec.start()
      recognizer = rec
    } catch (err) {
      console.warn('[voice] start failed:', err)
    }
  }

  createRecognizer()

  return {
    stop() {
      active = false
      paused = false
      if (wakeTimer) clearTimeout(wakeTimer)
      diag.running = false
      if (recognizer) {
        try {
          recognizer.stop()
        } catch {
          /* ignore */
        }
      }
    },
    pause() {
      if (paused) return
      paused = true
      if (wakeTimer) {
        clearTimeout(wakeTimer)
        wakeTimer = null
      }
      if (recognizer) {
        try {
          recognizer.abort()
        } catch {
          /* ignore */
        }
        recognizer = null
      }
      diag.running = false
    },
    resume() {
      if (!paused) return
      paused = false
      if (active && !diag.running) {
        createRecognizer()
      }
    },
    setLang(nextLang: string) {
      const target = nextLang === 'en-US' ? 'en-US' : 'en-IN'
      if (target === currentLang) return
      currentLang = target
      if (recognizer && active && !paused) {
        try {
          recognizer.abort()
        } catch {
          /* ignore */
        }
      }
    },
    live() {
      return diag.running
    },
  }
}
