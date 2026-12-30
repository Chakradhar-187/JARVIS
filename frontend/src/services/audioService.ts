/**
 * JARVIS & ULTRON Audio & TTS Playback Service
 *
 * - Single Web Audio API playback pipeline with compressor/limiter + gain boost
 * - Stale Bluetooth sink detection & automatic OS-default recovery (`setSinkId` + `devicechange`)
 * - Detached-safe `decodeAudioData(buffer.slice(0))` & bounded `AudioContext.resume()`
 * - Sequential FIFO queue (`enqueueBase64`) so streamed sentence audio never overlaps or cuts off
 * - Single-shot TTS fetch with control-token wait (prevents startup HTTP 403 silent replies)
 * - Last-resort browser English SpeechSynthesis fallback ONLY if backend TTS fails completely
 */

import type { AudioService } from './types'
import { BACKEND_URL, TTS_ENGINE, AUDIO_VOLUME } from '../config'
import { createSpeaker } from '../lib/tts'
import { getLastMicReleaseAt } from '../lib/audio'
import { authHeaders, getControlToken, waitForControlToken } from './controlAuth'

export type TtsOptions = {
  purpose?: 'intro' | 'response'
  identity?: 'jarvis' | 'ultron'
  onFirstAudio?: () => void
}

export type TtsFetchResult = {
  buffer: ArrayBuffer | null
  status: number
  error?: string
}

type QueueEntry = {
  buffer: ArrayBuffer
  dedupKey?: string
  onStart?: () => void
  onEnd?: () => void
}

export class FishAudioService implements AudioService {
  readonly name = 'Fish Audio Personal Voice'
  readonly isReady = true

  private audioCtx: AudioContext | null = null
  private analyserNode: AnalyserNode | null = null
  private compressorNode: DynamicsCompressorNode | null = null
  private gainNode: GainNode | null = null
  private currentSource: AudioBufferSourceNode | null = null
  private freqData: Uint8Array | null = null
  private volume =
    typeof localStorage !== 'undefined'
      ? Math.max(0.05, Math.min(1, Number(localStorage.getItem('jarvis.outputVolume')) || AUDIO_VOLUME))
      : AUDIO_VOLUME
  private outputDeviceId =
    typeof localStorage !== 'undefined' ? localStorage.getItem('jarvis.speakerDeviceId') || 'default' : 'default'
  private deviceChangeBound = false
  private playbackGeneration = 0
  private lastPlaybackEndedAt = 0
  private lastAudioKey = ''
  private lastAudioKeyAt = 0
  private bluetoothActiveHint = false
  private onPlaybackStartHook: (() => void) | null = null
  private onPlaybackEndHook: (() => void) | null = null
  private fifoQueue: QueueEntry[] = []
  private drainingQueue = false
  private onQueueDrainHook: (() => void) | null = null

  setBluetoothActiveHint(active: boolean): void {
    this.bluetoothActiveHint = Boolean(active)
  }

  getOutputDeviceId(): string {
    return this.outputDeviceId
  }

  isPlayingOrQueued(): boolean {
    return this.currentSource !== null || this.drainingQueue || this.fifoQueue.length > 0
  }

  /** Must be called inside user interaction handlers (click / keydown / mic) to unlock Web Audio. */
  async unlock(): Promise<void> {
    this.initAudio()
    if (!this.audioCtx) return
    if (this.audioCtx.state === 'suspended') {
      try {
        await Promise.race([
          this.audioCtx.resume(),
          new Promise<void>((resolve) => setTimeout(resolve, 600)),
        ])
      } catch (err) {
        console.warn('[Audio] AudioContext resume deferred:', err)
      }
    }
  }

  private async verifyAndApplySink(): Promise<void> {
    if (!this.audioCtx) return
    const sinkFn = (this.audioCtx as unknown as { setSinkId?: (id: string) => Promise<void> }).setSinkId
    if (typeof sinkFn !== 'function') return
    let targetId = this.outputDeviceId || 'default'
    if (targetId !== 'default' && navigator.mediaDevices?.enumerateDevices) {
      try {
        const list = await navigator.mediaDevices.enumerateDevices()
        const outputs = list.filter((d) => d.kind === 'audiooutput')
        if (outputs.length > 0 && !outputs.some((d) => d.deviceId === targetId)) {
          console.info('[Audio] Saved output sink unavailable; reverting to OS default.')
          targetId = 'default'
          this.outputDeviceId = 'default'
          if (typeof localStorage !== 'undefined') {
            localStorage.setItem('jarvis.speakerDeviceId', 'default')
          }
        }
      } catch {
        // proceed with best effort
      }
    }
    try {
      await sinkFn.call(this.audioCtx, targetId === 'default' ? '' : targetId)
    } catch (err) {
      console.warn('[Audio] setSinkId failed, resetting to system default:', err)
      this.outputDeviceId = 'default'
      if (typeof localStorage !== 'undefined') {
        localStorage.setItem('jarvis.speakerDeviceId', 'default')
      }
      try {
        await sinkFn.call(this.audioCtx, '')
      } catch {
        // ignore
      }
    }
  }

  async setOutputDeviceId(deviceId: string): Promise<{ applied: boolean; sinkSupported: boolean; deviceId: string }> {
    const next = (deviceId || 'default').trim() || 'default'
    this.outputDeviceId = next
    if (typeof localStorage !== 'undefined') {
      localStorage.setItem('jarvis.speakerDeviceId', next)
    }
    this.initAudio()
    const sinkSupported =
      this.audioCtx !== null && typeof (this.audioCtx as unknown as { setSinkId?: unknown }).setSinkId === 'function'
    if (sinkSupported && this.audioCtx) {
      await this.verifyAndApplySink()
      return { applied: this.outputDeviceId === next, sinkSupported: true, deviceId: this.outputDeviceId }
    }
    return { applied: false, sinkSupported: false, deviceId: next }
  }

  private bindDeviceChangeRecovery(): void {
    if (this.deviceChangeBound || typeof navigator === 'undefined' || !navigator.mediaDevices?.addEventListener) return
    this.deviceChangeBound = true
    navigator.mediaDevices.addEventListener('devicechange', async () => {
      try {
        await this.verifyAndApplySink()
      } catch {
        // ignore transient enumeration errors
      }
    })
  }

  async playChimeTest(): Promise<void> {
    await this.unlock()
    if (!getControlToken()) {
      await waitForControlToken(1500)
    }
    const res = await fetch(`${BACKEND_URL}/api/phase21/audio/test-tone`, {
      headers: authHeaders(),
    })
    if (!res.ok) {
      throw new Error(`Test chime failed: ${res.status}`)
    }
    const buf = await res.arrayBuffer()
    await this.playArrayBuffer(buf)
  }

  setPlaybackHooks(hooks: { onStart?: () => void; onEnd?: () => void; onQueueDrain?: () => void }): void {
    this.onPlaybackStartHook = hooks.onStart ?? null
    this.onPlaybackEndHook = hooks.onEnd ?? null
    this.onQueueDrainHook = hooks.onQueueDrain ?? null
  }

  private initAudio(): void {
    if (this.audioCtx) return
    const AudioContextClass =
      window.AudioContext || (window as unknown as { webkitAudioContext: typeof AudioContext }).webkitAudioContext
    if (!AudioContextClass) return
    try {
      this.audioCtx = new AudioContextClass({ latencyHint: 'playback' })
    } catch {
      this.audioCtx = new AudioContextClass()
    }
    this.analyserNode = this.audioCtx.createAnalyser()
    this.analyserNode.fftSize = 512
    this.analyserNode.smoothingTimeConstant = 0.75

    // Limiter/compressor + boost gain so speech is loud and clear over speakers and Bluetooth without clipping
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
    this.bindDeviceChangeRecovery()
    void this.verifyAndApplySink()
  }

  /** Single-shot fetch from backend DualVoiceEngine, waiting briefly for WebSocket control_token on startup. */
  async fetchAudioResult(text: string, opts?: TtsOptions): Promise<TtsFetchResult> {
    const trimmed = text.trim()
    if (!trimmed) return { buffer: null, status: 400, error: 'Empty TTS text' }
    if (!getControlToken()) {
      await waitForControlToken(1800)
    }
    try {
      const controller = new AbortController()
      const timer = setTimeout(() => controller.abort(), 11000)
      try {
        const res = await fetch(`${BACKEND_URL}/api/audio/tts`, {
          method: 'POST',
          headers: authHeaders({ 'Content-Type': 'application/json' }),
          body: JSON.stringify({
            text: trimmed,
            format: 'mp3',
            purpose: opts?.purpose ?? 'response',
            ...(opts?.identity ? { identity: opts.identity } : {}),
          }),
          signal: controller.signal,
        })
        if (!res.ok) {
          return { buffer: null, status: res.status, error: `HTTP ${res.status}` }
        }
        const buf = await res.arrayBuffer()
        if (!buf || buf.byteLength < 64) {
          return { buffer: null, status: 502, error: 'Empty audio payload' }
        }
        return { buffer: buf, status: res.status }
      } finally {
        clearTimeout(timer)
      }
    } catch (err) {
      return {
        buffer: null,
        status: 0,
        error: err instanceof Error ? err.message : String(err),
      }
    }
  }

  /** Legacy helper retained for compatibility. */
  async fetchAudioArrayBuffer(text: string, opts?: TtsOptions): Promise<ArrayBuffer> {
    const r = await this.fetchAudioResult(text, opts)
    if (!r.buffer) {
      throw new Error(r.error || `TTS failed (${r.status})`)
    }
    return r.buffer
  }

  /** Last-resort English browser SpeechSynthesis fallback (ONLY called when backend TTS failed). */
  speakBrowserFallback(text: string, onStart?: () => void, onEnd?: () => void): Promise<void> {
    return new Promise((resolve) => {
      if (typeof window === 'undefined' || !window.speechSynthesis || !text.trim()) {
        onEnd?.()
        resolve()
        return
      }
      try {
        window.speechSynthesis.resume()
        const u = new SpeechSynthesisUtterance(text.trim())
        u.lang = 'en-US'
        u.rate = 1.0
        u.volume = this.volume
        const finish = () => {
          this.onPlaybackEndHook?.()
          onEnd?.()
          resolve()
        }
        u.onstart = () => {
          this.onPlaybackStartHook?.()
          onStart?.()
        }
        u.onend = finish
        u.onerror = finish
        window.speechSynthesis.speak(u)
      } catch {
        onEnd?.()
        resolve()
      }
    })
  }

  async speak(text: string, onStart?: () => void, onEnd?: () => void, opts?: TtsOptions): Promise<void> {
    const trimmed = text.trim()
    if (!trimmed) {
      onEnd?.()
      return
    }
    const r = await this.fetchAudioResult(trimmed, opts)
    if (r.buffer) {
      await this.playArrayBuffer(r.buffer, onStart, onEnd)
      return
    }
    console.warn(`[Audio] Backend TTS unavailable (${r.error ?? r.status}); using English SpeechSynthesis fallback.`)
    await this.speakBrowserFallback(trimmed, onStart, onEnd)
  }

  private decodeBase64ToBuffer(b64: string): ArrayBuffer {
    const binary = atob(b64)
    const len = binary.length
    const bytes = new Uint8Array(len)
    for (let i = 0; i < len; i++) {
      bytes[i] = binary.charCodeAt(i)
    }
    return bytes.buffer
  }

  /** Sequentially queue streamed WebSocket audio chunks so sentence 2 never cuts off sentence 1. */
  enqueueBase64(b64: string, onStart?: () => void, onEnd?: () => void, dedupKey?: string): void {
    if (!b64) return
    const now = Date.now()
    const key = dedupKey ? dedupKey.trim().toLowerCase() : ''
    if (key && key === this.lastAudioKey && now - this.lastAudioKeyAt < 2500) {
      onEnd?.()
      return
    }
    if (key) {
      this.lastAudioKey = key
      this.lastAudioKeyAt = now
    }
    try {
      const buffer = this.decodeBase64ToBuffer(b64)
      this.fifoQueue.push({ buffer, dedupKey: key, onStart, onEnd })
      void this.drainQueue()
    } catch (err) {
      console.warn('[Audio] Invalid base64 audio payload:', err)
      onEnd?.()
    }
  }

  private async drainQueue(): Promise<void> {
    if (this.drainingQueue) return
    this.drainingQueue = true
    try {
      while (this.fifoQueue.length > 0) {
        const entry = this.fifoQueue.shift()!
        await this.playArrayBuffer(entry.buffer, entry.onStart, entry.onEnd, /* preserveQueue */ true)
      }
    } finally {
      this.drainingQueue = false
      if (this.fifoQueue.length === 0) {
        this.onQueueDrainHook?.()
      }
    }
  }

  async playBase64(b64: string, onStart?: () => void, onEnd?: () => void, dedupKey?: string): Promise<void> {
    this.enqueueBase64(b64, onStart, onEnd, dedupKey)
  }

  async playTestSentence(lang: 'en' = 'en', onStart?: () => void, onEnd?: () => void): Promise<void> {
    await this.unlock()
    if (!getControlToken()) {
      await waitForControlToken(1500)
    }
    const res = await fetch(`${BACKEND_URL}/api/audio/test-voice?lang=${lang}`, {
      headers: authHeaders(),
    })
    if (!res.ok) {
      throw new Error(`Voice test endpoint failed: ${res.statusText}`)
    }
    const arrayBuffer = await res.arrayBuffer()
    await this.playArrayBuffer(arrayBuffer, onStart, onEnd)
  }

  async playArrayBuffer(
    buffer: ArrayBuffer,
    onStart?: () => void,
    onEnd?: () => void,
    preserveQueue = false,
  ): Promise<void> {
    if (!preserveQueue) {
      this.fifoQueue.length = 0
    }
    this.stopCurrentSourceOnly()
    this.initAudio()

    if (!this.audioCtx || !this.analyserNode) {
      onEnd?.()
      return
    }

    if (this.audioCtx.state === 'suspended') {
      try {
        await Promise.race([
          this.audioCtx.resume(),
          new Promise<void>((resolve) => setTimeout(resolve, 600)),
        ])
      } catch {
        // continue to decode attempt
      }
    }

    const gen = ++this.playbackGeneration

    try {
      this.onPlaybackStartHook?.()
      // Only wait for Windows Bluetooth HFP -> A2DP renegotiation when Bluetooth is active
      const nowPerf = performance.now()
      const a2dpAlreadyActive = this.lastPlaybackEndedAt > 0 && nowPerf - this.lastPlaybackEndedAt < 1500
      const releasedAt = getLastMicReleaseAt()
      const sinceRelease = releasedAt > 0 ? nowPerf - releasedAt : 1000
      const btWaitNeeded = this.bluetoothActiveHint
      if (btWaitNeeded && !a2dpAlreadyActive && sinceRelease < 460) {
        await new Promise((r) => setTimeout(r, Math.min(350, 460 - sinceRelease)))
        if (gen !== this.playbackGeneration) {
          onEnd?.()
          return
        }
      }

      // Always slice before decodeAudioData so detached/reused buffers cannot fail
      const decoded = await this.audioCtx.decodeAudioData(buffer.slice(0))
      if (gen !== this.playbackGeneration) {
        onEnd?.()
        return
      }

      const remainingBtWarmupMs = !btWaitNeeded
        ? 8
        : a2dpAlreadyActive
          ? 15
          : releasedAt > 0
            ? Math.max(40, Math.min(240, 560 - (performance.now() - releasedAt)))
            : 45
      const leadInFrames = Math.round((decoded.sampleRate * remainingBtWarmupMs) / 1000)
      const fadeInSamples = Math.min(decoded.length, Math.round(decoded.sampleRate * 0.008))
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

      await new Promise<void>((resolve) => {
        let done = false
        const finish = () => {
          if (done) return
          done = true
          if (gen === this.playbackGeneration) {
            this.currentSource = null
            this.lastPlaybackEndedAt = performance.now()
            this.onPlaybackEndHook?.()
          }
          onEnd?.()
          resolve()
        }
        source.onended = finish
        try {
          onStart?.()
          source.start(0)
        } catch {
          finish()
        }
        // Safety bound against any stuck AudioContext on suspended tabs (duration + 2.5s)
        setTimeout(finish, Math.max(2500, Math.ceil(padded.duration * 1000) + 2500))
      })
    } catch (err) {
      console.error('[Audio] Decode/playback failed:', err)
      this.onPlaybackEndHook?.()
      onEnd?.()
    }
  }

  private stopCurrentSourceOnly(): void {
    this.playbackGeneration++
    if (this.currentSource) {
      try {
        const src = this.currentSource
        this.currentSource = null
        src.onended = null
        src.stop()
      } catch {
        // ignore
      }
    }
  }

  stop(suppressEndHook = false): void {
    this.fifoQueue.length = 0
    const wasPlaying = this.currentSource !== null
    this.stopCurrentSourceOnly()
    if (typeof window !== 'undefined' && window.speechSynthesis) {
      try {
        window.speechSynthesis.cancel()
      } catch {
        // ignore
      }
    }
    if (wasPlaying && !suppressEndHook) {
      this.onPlaybackEndHook?.()
    }
  }

  setVolume(volume: number): void {
    this.volume = Math.max(0.05, Math.min(1, volume))
    if (typeof localStorage !== 'undefined') {
      localStorage.setItem('jarvis.outputVolume', String(this.volume))
    }
    if (this.gainNode) {
      this.gainNode.gain.value = Math.min(2.0, this.volume * 1.45)
    }
  }

  getVolume(): number {
    return this.volume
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
