/**
 * JARVIS Speech Output (TTS)
 *
 * Utilizes high-performance Web SpeechSynthesis with sentence streaming,
 * lip-sync level analysis, and queue management.
 * Modular design ready for Fish Audio / ElevenLabs integration in future phases.
 */

import { TTS_ENGINE } from '../config'
import { fishAudioServiceInstance, type TtsFetchResult, type TtsOptions } from '../services/audioService'

export type Speaker = {
  push: (delta: string) => void
  say: (text: string) => void
  end: () => Promise<void>
  cancel: () => void
  level: () => number
}

let speaking = ''
let speakingAt = 0
let recent = ''
let recentUntil = 0
const ECHO_TAIL_MS = 1800

export function speakingSince(): number {
  return speaking ? speakingAt : 0
}

function setSpeaking(text: string) {
  if (text) {
    speaking = text
    speakingAt = Date.now()
    return
  }
  if (speaking) {
    recent = speaking
    recentUntil = Date.now() + ECHO_TAIL_MS
  }
  speaking = ''
}

export function speakingNow(): string {
  const tail = Date.now() < recentUntil ? recent : ''
  return `${speaking} ${tail}`.trim()
}

export const diag = {
  engine: 'system' as 'system' | 'fish-audio' | 'elevenlabs',
  spoken: 0,
  started: 0,
  failures: 0,
  lastError: '',
  nativeBroken: false,
  rescued: 0,
  voice: 'Standard British',
  lastText: '',
}

if (typeof window !== 'undefined') {
  ;(window as unknown as Record<string, unknown>).__tts = diag
}

const SENTENCE_END = /([.!?]["'')\]”’]?\s)|(\n\n)/
const ABBREVIATION =
  /(?:^|\s)(mr|mrs|ms|dr|prof|sr|jr|st|vs|etc|e\.g|i\.e|approx|inc|ltd|co|no|vol|fig|dept|est|min|max|hr|hrs|a\.m|p\.m|u\.s|u\.k|no)\.$/i
const MAX_UNSPOKEN = 220

const VOICE_PREF_KEY = 'jarvis.voice'

function score(v: SpeechSynthesisVoice): number {
  const n = v.name.toLowerCase()
  let s = 0
  if (n.startsWith('daniel') || n.includes('george') || n.includes('brian')) s += 100
  else if (n.includes('google uk english male') || n.includes('natural') || n.includes('online')) s += 85
  else if (/\b(oliver|arthur|jamie|malcolm)\b/.test(n)) s += 80
  if (/en[-_]gb/i.test(v.lang)) s += 30
  else if (/^en/i.test(v.lang)) s += 10
  if (/grandma|grandpa|bells|whisper|zarvox/.test(n)) s -= 200
  return s
}

export function candidateVoices(): SpeechSynthesisVoice[] {
  if (typeof window === 'undefined' || !window.speechSynthesis) return []
  return speechSynthesis
    .getVoices()
    .filter((v) => /^en/i.test(v.lang))
    .map((v) => ({ v, s: score(v) }))
    .sort((a, b) => b.s - a.s)
    .map((x) => x.v)
}

let cachedVoice: SpeechSynthesisVoice | null | undefined

function pickVoice(): SpeechSynthesisVoice | null {
  if (typeof window === 'undefined' || !window.speechSynthesis) return null
  if (cachedVoice !== undefined) return cachedVoice
  const all = speechSynthesis.getVoices()
  if (!all.length) return null

  const saved = localStorage.getItem(VOICE_PREF_KEY)
  if (saved) {
    const hit = all.find((v) => v.name === saved)
    if (hit) return (cachedVoice = hit)
  }

  const candidates = candidateVoices()
  cachedVoice = candidates[0] ?? all.find((v) => /^en/i.test(v.lang)) ?? all[0] ?? null
  return cachedVoice
}

export function currentVoiceName(): string {
  if (TTS_ENGINE === 'fish-audio') return 'Personal Voice (Fish Audio)'
  if (TTS_ENGINE === 'elevenlabs') return 'ElevenLabs'
  const v = pickVoice()
  return v?.name || 'British English (System)'
}

export function cycleVoice(): string {
  if (typeof window === 'undefined' || !window.speechSynthesis) return 'System'
  const candidates = candidateVoices()
  if (!candidates.length) return 'System'
  const current = pickVoice()
  const idx = current ? candidates.findIndex((v) => v.name === current.name) : -1
  const next = candidates[(idx + 1) % candidates.length]
  cachedVoice = next
  localStorage.setItem(VOICE_PREF_KEY, next.name)
  return next.name
}

export function createSpeaker(opts?: TtsOptions): Speaker {
  let cancelled = false
  let buffer = ''
  let flushTimer: ReturnType<typeof setTimeout> | null = null
  const queue: { text: string; urgent: boolean; prefetch?: Promise<TtsFetchResult> }[] = []
  let pumping = false
  let outLevel = 0
  let currentUtterance: SpeechSynthesisUtterance | null = null
  const drained: (() => void)[] = []
  let firstAudioSignalled = false
  const signalFirstAudio = () => {
    if (!firstAudioSignalled) {
      firstAudioSignalled = true
      opts?.onFirstAudio?.()
    }
  }

  const clearFlushTimer = () => {
    if (flushTimer !== null) {
      clearTimeout(flushTimer)
      flushTimer = null
    }
  }

  const settleDrained = () => {
    while (drained.length) drained.shift()?.()
  }

  const startPrefetch = (text: string): Promise<TtsFetchResult> | undefined => {
    if (TTS_ENGINE !== 'fish-audio') return undefined
    return fishAudioServiceInstance.fetchAudioResult(text, opts)
  }

  const enqueue = (text: string, urgent = false) => {
    const clean = text.trim()
    if (!clean || cancelled) return
    const item = { text: clean, urgent, prefetch: startPrefetch(clean) }
    if (urgent) queue.unshift(item)
    else queue.push(item)
    void pump()
  }

  const pump = async () => {
    if (pumping || cancelled) return
    pumping = true

    while (queue.length && !cancelled) {
      const item = queue.shift()!
      await speakItem(item)
    }

    pumping = false
    if (!queue.length) settleDrained()
  }

  const speakItem = (item: { text: string; urgent: boolean; prefetch?: Promise<TtsFetchResult> }) =>
    new Promise<void>((resolve) => {
      if (cancelled) {
        resolve()
        return
      }

      setSpeaking(item.text)
      diag.spoken++
      diag.lastText = item.text

      if (TTS_ENGINE === 'fish-audio') {
        const playSingleShot = async () => {
          const fetched = item.prefetch ? await item.prefetch : await fishAudioServiceInstance.fetchAudioResult(item.text, opts)
          if (cancelled) return
          if (fetched.buffer) {
            await fishAudioServiceInstance.playArrayBuffer(fetched.buffer, signalFirstAudio, () => {}, true)
          } else {
            // Honest single fallback: never retry a failed prefetch twice, never stay silent!
            console.warn(`[tts] backend TTS unavailable (${fetched.error ?? fetched.status}); using English fallback.`)
            await fishAudioServiceInstance.speakBrowserFallback(item.text, signalFirstAudio, () => {})
          }
        }
        playSingleShot()
          .then(() => {
            if (speaking === item.text) setSpeaking('')
            resolve()
          })
          .catch((err) => {
            console.warn('[tts] audio playback issue, resolving:', err)
            if (speaking === item.text) setSpeaking('')
            resolve()
          })
        return
      }

      if (typeof window === 'undefined' || !window.speechSynthesis) {
        setSpeaking('')
        resolve()
        return
      }

      speechSynthesis.resume()
      const u = new SpeechSynthesisUtterance(item.text)
      currentUtterance = u
      const voice = pickVoice()
      if (voice) u.voice = voice
      u.lang = voice?.lang ?? 'en-GB'
      u.rate = 0.95
      u.pitch = 0.95

      let raf = 0
      let t = 0
      const tick = () => {
        t += 0.08
        outLevel = 0.35 + Math.abs(Math.sin(t * 2.1)) * 0.3 + Math.abs(Math.sin(t * 5.7)) * 0.2
        raf = requestAnimationFrame(tick)
      }
      tick()

      let done = false
      const finish = () => {
        if (done) return
        done = true
        cancelAnimationFrame(raf)
        outLevel = 0.12
        currentUtterance = null
        if (speaking === item.text) setSpeaking('')
        resolve()
      }

      u.onstart = () => {
        diag.started++
        diag.lastError = ''
        signalFirstAudio()
      }
      u.onend = finish
      u.onerror = (e) => {
        diag.lastError = String((e as SpeechSynthesisErrorEvent).error ?? 'unknown')
        finish()
      }

      speechSynthesis.speak(u)
    })

  return {
    say(text: string) {
      enqueue(text, true)
    },
    push(delta: string) {
      if (cancelled) return
      buffer += delta
      for (;;) {
        const m = SENTENCE_END.exec(buffer)
        if (!m) break
        const cut = m.index + m[0].length
        const candidate = buffer.slice(0, cut)
        if (ABBREVIATION.test(candidate.trimEnd())) {
          const rest = buffer.slice(cut)
          if (!SENTENCE_END.test(rest)) break
          const next = SENTENCE_END.exec(rest)!
          const wider = cut + next.index + next[0].length
          enqueue(buffer.slice(0, wider))
          buffer = buffer.slice(wider)
          continue
        }
        enqueue(candidate)
        buffer = buffer.slice(cut)
      }

      if (buffer.length > MAX_UNSPOKEN) {
        const cut = buffer.lastIndexOf(' ', MAX_UNSPOKEN)
        if (cut > 40) {
          enqueue(buffer.slice(0, cut))
          buffer = buffer.slice(cut)
        }
      }

      // If stream ended a complete sentence without trailing whitespace yet, flush quickly (140ms)
      clearFlushTimer()
      const trimmedEnd = buffer.trimEnd()
      if (/[.!?]["'')\]”’]?$/.test(trimmedEnd) && trimmedEnd.length >= 6 && !ABBREVIATION.test(trimmedEnd)) {
        flushTimer = setTimeout(() => {
          flushTimer = null
          if (!cancelled && buffer.trim()) {
            const chunk = buffer
            buffer = ''
            enqueue(chunk)
          }
        }, 140)
      }
    },
    async end() {
      clearFlushTimer()
      if (buffer.trim()) {
        enqueue(buffer)
        buffer = ''
      }
      if (cancelled) return
      if (!pumping && !queue.length) return
      await new Promise<void>((resolve) => drained.push(resolve))
    },
    cancel() {
      if (cancelled) return
      cancelled = true
      clearFlushTimer()
      buffer = ''
      queue.length = 0
      setSpeaking('')
      if (TTS_ENGINE === 'fish-audio') {
        fishAudioServiceInstance.stop()
      }
      if (typeof window !== 'undefined' && window.speechSynthesis) {
        speechSynthesis.cancel()
        speechSynthesis.resume()
      }
      outLevel = 0
      settleDrained()
    },
    level: () => {
      if (TTS_ENGINE === 'fish-audio') {
        const lvl = fishAudioServiceInstance.getAudioLevel()
        if (lvl > 0) return lvl
      }
      return outLevel
    },
  }
}
