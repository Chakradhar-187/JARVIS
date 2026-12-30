/**
 * Phase 13 Real-Time Microphone PCM16 Streaming Client (Freefall EarlyTranscriber integration).
 *
 * Captures 16 kHz mono Int16 PCM frames via the shared WebRTC MediaStream (`lib/audio.ts`)
 * and streams them over WebSocket (`audio_stream_start` / `audio_stream_chunk` / `audio_stream_end`)
 * for incremental EarlyTranscriber partial recognition and automatic utterance completion.
 *
 * Reuses `getMic()` so `setMicTrackPaused(true)` cleanly stops streaming during TTS playback
 * to preserve Windows Bluetooth A2DP stereo audio quality.
 */

import { getMic } from './audio'
import { wsService } from '../services/websocketService'

export interface StreamStartOptions {
  language?: string
  mode?: 'ptt' | 'wake' | 'stream'
  autoRespond?: boolean
  history?: { role: string; content: string }[]
  docIds?: string[]
  onLevel?: (rms: number) => void
  onError?: (err: string) => void
}

const TARGET_SAMPLE_RATE = 16000
const CHUNK_SAMPLES = 1600 // 100 ms @ 16 kHz

function downsampleToInt16(input: Float32Array, inputRate: number): Int16Array {
  if (inputRate === TARGET_SAMPLE_RATE) {
    const out = new Int16Array(input.length)
    for (let i = 0; i < input.length; i++) {
      const s = Math.max(-1, Math.min(1, input[i]))
      out[i] = s < 0 ? s * 0x8000 : s * 0x7fff
    }
    return out
  }
  const ratio = inputRate / TARGET_SAMPLE_RATE
  const outLen = Math.max(1, Math.floor(input.length / ratio))
  const out = new Int16Array(outLen)
  for (let i = 0; i < outLen; i++) {
    const start = Math.floor(i * ratio)
    const end = Math.min(input.length, Math.floor((i + 1) * ratio))
    let sum = 0
    let count = 0
    for (let j = start; j < end; j++) {
      sum += input[j]
      count++
    }
    const avg = count > 0 ? sum / count : 0
    const s = Math.max(-1, Math.min(1, avg))
    out[i] = s < 0 ? s * 0x8000 : s * 0x7fff
  }
  return out
}

function int16ToBase64(pcm: Int16Array): string {
  const bytes = new Uint8Array(pcm.buffer, pcm.byteOffset, pcm.byteLength)
  let binary = ''
  const step = 4096
  for (let i = 0; i < bytes.length; i += step) {
    binary += String.fromCharCode.apply(null, Array.from(bytes.subarray(i, i + step)))
  }
  return btoa(binary)
}

export class StreamingAudioClient {
  private ctx: AudioContext | null = null
  private source: MediaStreamAudioSourceNode | null = null
  private processor: ScriptProcessorNode | null = null
  private active = false
  private utteranceId = ''
  private seq = 0
  private pending: Int16Array[] = []
  private pendingSamples = 0
  private opts: StreamStartOptions = {}

  get streaming(): boolean {
    return this.active
  }

  get currentUtteranceId(): string {
    return this.utteranceId
  }

  async start(opts: StreamStartOptions = {}): Promise<boolean> {
    if (this.active) return true
    if (!wsService.isConnected) return false
    this.opts = opts
    this.utteranceId =
      globalThis.crypto?.randomUUID?.().slice(0, 12) ??
      `u${Date.now().toString(36)}${Math.random().toString(36).slice(2, 6)}`
    this.seq = 0
    this.pending = []
    this.pendingSamples = 0

    try {
      const stream = await getMic()
      const AudioCtx =
        window.AudioContext ||
        (window as unknown as { webkitAudioContext: typeof AudioContext }).webkitAudioContext
      this.ctx = new AudioCtx()
      this.source = this.ctx.createMediaStreamSource(stream)
      // 4096 buffer keeps callback overhead low on 7.6 GB RAM laptops (~85ms @ 48kHz)
      this.processor = this.ctx.createScriptProcessor(4096, 1, 1)
      this.active = true

      wsService.send('audio_stream_start', {
        utterance_id: this.utteranceId,
        sample_rate: TARGET_SAMPLE_RATE,
        language: opts.language ?? 'en',
        mode: opts.mode ?? 'ptt',
      })

      this.processor.onaudioprocess = (ev) => {
        if (!this.active) return
        if (!wsService.isConnected) {
          this.cancel()
          return
        }
        const raw = ev.inputBuffer.getChannelData(0)
        const pcm16 = downsampleToInt16(raw, this.ctx?.sampleRate ?? 48000)

        let sq = 0
        for (let i = 0; i < pcm16.length; i++) {
          const v = pcm16[i] / 32768
          sq += v * v
        }
        const rms = Math.sqrt(sq / Math.max(1, pcm16.length))
        this.opts.onLevel?.(rms)

        this.pending.push(pcm16)
        this.pendingSamples += pcm16.length
        if (this.pendingSamples >= CHUNK_SAMPLES) {
          this.flushChunks()
        }
      }

      this.source.connect(this.processor)
      this.processor.connect(this.ctx.destination)
      return true
    } catch (err) {
      this.teardown()
      opts.onError?.(err instanceof Error ? err.message : 'Streaming mic unavailable')
      return false
    }
  }

  private flushChunks(): void {
    if (this.pendingSamples === 0 || !this.active) return
    const merged = new Int16Array(this.pendingSamples)
    let offset = 0
    for (const chunk of this.pending) {
      merged.set(chunk, offset)
      offset += chunk.length
    }
    this.pending = []
    this.pendingSamples = 0
    this.seq += 1

    wsService.send('audio_stream_chunk', {
      utterance_id: this.utteranceId,
      seq: this.seq,
      sample_rate: TARGET_SAMPLE_RATE,
      pcm16_b64: int16ToBase64(merged),
      language: this.opts.language ?? 'auto',
      auto_respond: this.opts.autoRespond ?? true,
      history: this.opts.history ?? [],
      doc_ids: this.opts.docIds ?? [],
    })
  }

  finish(extra?: { history?: { role: string; content: string }[]; docIds?: string[]; autoRespond?: boolean }): string {
    if (!this.active) return ''
    const utt = this.utteranceId
    this.flushChunks()
    this.teardown()
    if (wsService.isConnected) {
      wsService.send('audio_stream_end', {
        utterance_id: utt,
        auto_respond: extra?.autoRespond ?? this.opts.autoRespond ?? true,
        history: extra?.history ?? this.opts.history ?? [],
        doc_ids: extra?.docIds ?? this.opts.docIds ?? [],
      })
    }
    return utt
  }

  cancel(): void {
    if (!this.active) return
    const utt = this.utteranceId
    this.teardown()
    if (wsService.isConnected) {
      wsService.send('audio_stream_cancel', { utterance_id: utt })
    }
  }

  private teardown(): void {
    this.active = false
    this.pending = []
    this.pendingSamples = 0
    if (this.processor) {
      try {
        this.processor.onaudioprocess = null
        this.processor.disconnect()
      } catch {
        /* ignore */
      }
      this.processor = null
    }
    if (this.source) {
      try {
        this.source.disconnect()
      } catch {
        /* ignore */
      }
      this.source = null
    }
    if (this.ctx) {
      try {
        if (this.ctx.state !== 'closed') void this.ctx.close()
      } catch {
        /* ignore */
      }
      this.ctx = null
    }
  }
}

export const streamAudio = new StreamingAudioClient()
