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
  live: () => boolean
}

const WAKE =
  /\b(?:hey|hi|ok|okay|yo)?\s*(?:jarvis|jarvys|jervis|jarvis's|travis|jarviss|java's|jarv)\b(?!'s)/i

function afterWake(text: string): string {
  const m = WAKE.exec(text)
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

  const createRecognizer = () => {
    if (!active || paused) return
    const rec = new SpeechRecognition()
    rec.continuous = true
    rec.interimResults = true
    rec.lang = 'en-US'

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
        if (WAKE.test(heard)) {
          const trailing = afterWake(heard)
          if (final) {
            flushWake(trailing)
          } else {
            // Wait briefly for trailing command after "Hey Jarvis ..." before greeting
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
        // In guard mode (thinking/tooling), only interrupt on FINAL real user utterances,
        // never on brief interim noise or Bluetooth profile clicks.
        if (final && final.trim().length > 2) {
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
    live() {
      return diag.running
    },
  }
}
