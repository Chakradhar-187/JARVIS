/**
 * JARVIS Audio & TTS Service Module
 *
 * Implements audio playback and speech synthesis interfaces:
 * - FishAudioService: Personal voice model via Python FastAPI backend.
 *   Provides real-time Web Audio API waveform analysis for Three.js Arc Reactor pulsing.
 * - SystemAudioService: Fallback browser Web Speech API.
 */

import type { AudioService } from './types'
import { BACKEND_URL, TTS_ENGINE, AUDIO_VOLUME } from '../config'
import { createSpeaker } from '../lib/tts'
import { getLastMicReleaseAt } from '../lib/audio'
import { authHeaders } from './controlAuth'

export class FishAudioService implements AudioService {
  readonly name = 'Fish Audio Personal Voice'
  readonly isReady = true

  private audioCtx: AudioContext | null = null
  private analyserNode: AnalyserNode | null = null
  private compressorNode: DynamicsCompressorNode | null = null
  private gainNode: GainNode | null = null
  private currentSource: AudioBufferSourceNode | null = null
  private freqData: Uint8Array | null = null
  private volume = AUDIO_VOLUME
  private playbackGeneration = 0
  private lastPlaybackEndedAt = 0
  private onPlaybackStartHook: (() => void) | null = null
  private onPlaybackEndHook: (() => void) | null = null

  setPlaybackHooks(hooks: { onStart?: () => void; onEnd?: () => void }): void {
    this.onPlaybackStartHook = hooks.onStart ?? null
    this.onPlaybackEndHook = hooks.onEnd ?? null
  }

  private initAudio(): void {
    if (this.audioCtx) return
    const AudioContextClass = window.AudioContext || (window as unknown as { webkitAudioContext: typeof AudioContext }).webkitAudioContext
    // Request 'playback' latencyHint so OS Bluetooth A2DP output allocates larger jitter buffers (no tearing/underruns)
    try {
      this.audioCtx = new AudioContextClass({ latencyHint: 'playback' })
    } catch {
      this.audioCtx = new AudioContextClass()
    }
    this.analyserNode = this.audioCtx.createAnalyser()
    this.analyserNode.fftSize = 512
    this.analyserNode.smoothingTimeConstant = 0.75

    // Limiter/compressor + boost gain so Fish Audio TTS is loud & clear over Bluetooth without clipping
    this.compressorNode = this.audioCtx.createDynamicsCompressor()
    this.compressorNode.threshold.value = -16
    this.compressorNode.knee.value = 18
    this.compressorNode.ratio.value = 6
    this.compressorNode.attack.value = 0.003
    this.compressorNode.release.value = 0.15

    this.gainNode = this.audioCtx.createGain()
    this.gainNode.gain.value = Math.min(2.0, this.volume * 1.45)

    this.analyserNode.connect(this.compressorNode)
    this.compressorNode.connect(this.gainNode)
    this.gainNode.connect(this.audioCtx.destination)

    this.freqData = new Uint8Array(this.analyserNode.frequencyBinCount)
  }

  /** Fetches raw TTS MP3 bytes from backend (used for prefetching zero-gap multi-sentence replies). */
  async fetchAudioArrayBuffer(text: string): Promise<ArrayBuffer> {
    const res = await fetch(`${BACKEND_URL}/api/audio/tts`, {
      method: 'POST',
      headers: authHeaders({ 'Content-Type': 'application/json' }),
      body: JSON.stringify({ text: text.trim(), format: 'mp3' }),
    })
    if (!res.ok) {
      throw new Error(`TTS failed with status ${res.status}: ${res.statusText}`)
    }
    return res.arrayBuffer()
  }

  async speak(text: string, onStart?: () => void, onEnd?: () => void): Promise<void> {
    const trimmed = text.trim()
    if (!trimmed) {
      onEnd?.()
      return
    }

    try {
      const res = await fetch(`${BACKEND_URL}/api/audio/tts`, {
        method: 'POST',
        headers: authHeaders({ 'Content-Type': 'application/json' }),
        body: JSON.stringify({ text: trimmed, format: 'mp3' }),
      })

      if (!res.ok) {
        throw new Error(`TTS failed with status ${res.status}: ${res.statusText}`)
      }

      const arrayBuffer = await res.arrayBuffer()
      await this.playArrayBuffer(arrayBuffer, onStart, onEnd)
    } catch (err) {
      console.warn('[FishAudio] Synthesis error, falling back to system speech:', err)
      // Fallback to system speaker
      const fallback = createSpeaker()
      onStart?.()
      fallback.say(trimmed)
      await fallback.end()
      onEnd?.()
    }
  }

  async playBase64(b64: string, onStart?: () => void, onEnd?: () => void): Promise<void> {
    const binary = atob(b64)
    const len = binary.length
    const bytes = new Uint8Array(len)
    for (let i = 0; i < len; i++) {
      bytes[i] = binary.charCodeAt(i)
    }
    await this.playArrayBuffer(bytes.buffer, onStart, onEnd)
  }

  async playTestSentence(lang: 'en' | 'te', onStart?: () => void, onEnd?: () => void): Promise<void> {
    const res = await fetch(`${BACKEND_URL}/api/audio/test-voice?lang=${lang}`, {
      headers: authHeaders(),
    })
    if (!res.ok) {
      throw new Error(`Voice test endpoint failed: ${res.statusText}`)
    }
    const arrayBuffer = await res.arrayBuffer()
    await this.playArrayBuffer(arrayBuffer, onStart, onEnd)
  }

  async playArrayBuffer(buffer: ArrayBuffer, onStart?: () => void, onEnd?: () => void): Promise<void> {
    this.stop(true)
    this.initAudio()

    if (!this.audioCtx || !this.analyserNode) {
      onEnd?.()
      return
    }

    if (this.audioCtx.state === 'suspended') {
      await this.audioCtx.resume()
    }

    const gen = ++this.playbackGeneration

    try {
      this.onPlaybackStartHook?.()
      // Allow Windows Bluetooth HFP -> A2DP endpoint renegotiation only when transitioning from mic or >1.5s idle
      const nowPerf = performance.now()
      const a2dpAlreadyActive = this.lastPlaybackEndedAt > 0 && nowPerf - this.lastPlaybackEndedAt < 1500
      const releasedAt = getLastMicReleaseAt()
      const sinceRelease = releasedAt > 0 ? nowPerf - releasedAt : 1000
      if (!a2dpAlreadyActive && sinceRelease < 460) {
        await new Promise((r) => setTimeout(r, Math.min(350, 460 - sinceRelease)))
        if (gen !== this.playbackGeneration) return
      }

      const decoded = await this.audioCtx.decodeAudioData(buffer)
      if (gen !== this.playbackGeneration) {
        this.onPlaybackEndHook?.()
        return
      }

      // Dynamic lead-in silence buffer (15ms on back-to-back sentences, warmup padding only on first A2DP frame)
      // + 10ms fade-in / 8ms fade-out ramp to eliminate DAC clicks and syllable clipping
      const remainingBtWarmupMs = a2dpAlreadyActive
        ? 15
        : releasedAt > 0
          ? Math.max(40, Math.min(240, 560 - (performance.now() - releasedAt)))
          : 45
      const leadInFrames = Math.round((decoded.sampleRate * remainingBtWarmupMs) / 1000)
      const fadeInSamples = Math.min(decoded.length, Math.round(decoded.sampleRate * 0.01))
      const fadeOutSamples = Math.min(decoded.length, Math.round(decoded.sampleRate * 0.008))

      let peak = 0
      for (let ch = 0; ch < decoded.numberOfChannels; ch++) {
        const data = decoded.getChannelData(ch)
        for (let i = 0; i < data.length; i++) {
          const abs = Math.abs(data[i])
          if (abs > peak) peak = abs
        }
      }
      const normGain = peak > 0.01 && peak < 0.75 ? Math.min(2.2, 0.88 / peak) : 1.0

      const padded = this.audioCtx.createBuffer(
        decoded.numberOfChannels,
        decoded.length + leadInFrames,
        decoded.sampleRate,
      )
      for (let ch = 0; ch < decoded.numberOfChannels; ch++) {
        const src = decoded.getChannelData(ch)
        const dst = padded.getChannelData(ch)
        for (let i = 0; i < src.length; i++) {
          let env = 1.0
          if (i < fadeInSamples) env = i / Math.max(1, fadeInSamples)
          else if (i >= src.length - fadeOutSamples) env = (src.length - 1 - i) / Math.max(1, fadeOutSamples)
          dst[leadInFrames + i] = Math.max(-1, Math.min(1, src[i] * normGain * env))
        }
      }

      const source = this.audioCtx.createBufferSource()
      source.buffer = padded
      source.connect(this.analyserNode)
      this.currentSource = source

      source.onended = () => {
        if (gen === this.playbackGeneration) {
          this.currentSource = null
          this.lastPlaybackEndedAt = performance.now()
          this.onPlaybackEndHook?.()
          onEnd?.()
        }
      }

      onStart?.()
      source.start(0)
    } catch (err) {
      console.error('[FishAudio] Audio decode/playback failed:', err)
      this.onPlaybackEndHook?.()
      onEnd?.()
    }
  }

  stop(suppressEndHook = false): void {
    const wasPlaying = this.currentSource !== null
    this.playbackGeneration++
    if (this.currentSource) {
      try {
        this.currentSource.onended = null
        this.currentSource.stop()
      } catch {
        // Ignored
      }
      this.currentSource = null
    }
    if (wasPlaying && !suppressEndHook) {
      this.onPlaybackEndHook?.()
    }
  }

  setVolume(volume: number): void {
    this.volume = Math.max(0, Math.min(1, volume))
    if (this.gainNode) {
      this.gainNode.gain.value = Math.min(2.0, this.volume * 1.45)
    }
  }

  getAudioLevel(): number {
    if (!this.currentSource || !this.analyserNode || !this.freqData) {
      return 0
    }
    this.analyserNode.getByteFrequencyData(this.freqData as Uint8Array<ArrayBuffer>)
    let sum = 0
    for (let i = 2; i < this.freqData.length; i++) {
      sum += this.freqData[i]
    }
    const avg = sum / (this.freqData.length - 2) / 255
    return Math.min(1, avg * 3.5)
  }
}

export class SystemAudioService implements AudioService {
  readonly name = 'Browser SpeechSynthesis (Native)'
  readonly isReady = typeof window !== 'undefined' && 'speechSynthesis' in window
  private speaker: ReturnType<typeof createSpeaker> | null = null
  private volume = AUDIO_VOLUME

  async speak(text: string, onStart?: () => void, onEnd?: () => void): Promise<void> {
    this.stop()
    this.speaker = createSpeaker()
    onStart?.()
    this.speaker.say(text)
    await this.speaker.end()
    onEnd?.()
  }

  stop(): void {
    if (this.speaker) {
      this.speaker.cancel()
      this.speaker = null
    }
  }

  setVolume(volume: number): void {
    this.volume = Math.max(0, Math.min(1, volume))
  }

  getAudioLevel(): number {
    return this.speaker ? this.speaker.level() : 0
  }
}

export const fishAudioServiceInstance = new FishAudioService()
export const systemAudioServiceInstance = new SystemAudioService()

export function getAudioService(): AudioService {
  if (TTS_ENGINE === 'fish-audio') {
    return fishAudioServiceInstance
  }
  return systemAudioServiceInstance
}

export const audioService = getAudioService()
