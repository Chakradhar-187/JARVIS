/**
 * JARVIS AI Service Module
 *
 * Provides a modular AI brain layer connecting to the Python FastAPI backend:
 * - GeminiAiService: Primary bilingual AI brain running Gemini 3.5 Flash.
 * - GroqAiService: Secondary fallback AI brain running Groq Qwen 3.8 27B.
 * - MockAiService: Standalone offline mock for interface testing.
 */

import type { AiService, ChatMessage, StreamHandlers } from './types'
import { AI_ENGINE, BACKEND_URL } from '../config'
import { authHeaders } from './controlAuth'

export class BackendAiService implements AiService {
  readonly name: string
  readonly isConfigured = true
  private provider: 'gemini' | 'groq'
  private abortController: AbortController | null = null

  constructor(provider: 'gemini' | 'groq' = 'gemini') {
    this.provider = provider
    this.name = provider === 'gemini' ? 'Google Gemini 3.5 Flash' : 'Groq LPU (Qwen 3.8 27B)'
  }

  async ask(prompt: string, history: ChatMessage[] = [], handlers?: StreamHandlers, cameraFrameB64?: string | null, docIds?: string[]): Promise<string> {
    let fullText = ''
    await this.streamAsk(prompt, history, {
      onDelta: (chunk) => {
        fullText += chunk
        handlers?.onDelta?.(chunk)
      },
      onToolCall: handlers?.onToolCall,
      onMetrics: handlers?.onMetrics,
      onComplete: handlers?.onComplete,
      onError: handlers?.onError,
    }, cameraFrameB64, docIds)
    return fullText
  }

  async streamAsk(prompt: string, history: ChatMessage[] = [], handlers: StreamHandlers, cameraFrameB64?: string | null, docIds?: string[]): Promise<void> {
    this.abortController = new AbortController()
    const signal = this.abortController.signal

    const formattedHistory = history.map((m) => ({
      role: m.role === 'assistant' ? 'assistant' : m.role === 'user' ? 'user' : 'user',
      content: m.content,
    }))

    try {
      const response = await fetch(`${BACKEND_URL}/api/chat/stream`, {
        method: 'POST',
        headers: authHeaders({
          'Content-Type': 'application/json',
          Accept: 'text/event-stream',
        }),
        body: JSON.stringify({
          prompt,
          history: formattedHistory,
          provider: this.provider,
          ...(cameraFrameB64 ? { camera_frame_b64: cameraFrameB64 } : {}),
          ...(docIds && docIds.length > 0 ? { doc_ids: docIds } : {}),
        }),
        signal,
      })

      if (!response.ok) {
        throw new Error(`AI backend returned status ${response.status}: ${response.statusText}`)
      }

      const reader = response.body?.getReader()
      if (!reader) {
        throw new Error('Response body is not readable.')
      }

      const decoder = new TextDecoder()
      let fullResponse = ''
      let buffer = ''

      const extractChunk = (rawLine: string): string | null => {
        const withoutCR = rawLine.replace(/\r$/, '')
        if (!withoutCR.startsWith('data:')) return null
        let payload = withoutCR.slice(5)
        if (payload.startsWith(' ')) {
          payload = payload.slice(1)
        }
        if (payload.startsWith('{') && payload.endsWith('}')) {
          try {
            const parsed = JSON.parse(payload)
            if (parsed && typeof parsed.delta === 'string') {
              return parsed.delta
            }
            if (parsed && parsed.meta && typeof parsed.meta === 'object') {
              handlers.onMetrics?.(parsed.meta as { provider?: string; ttft_ms?: number; total_ms?: number })
              return null
            }
          } catch {
            // fallback to raw payload
          }
        }
        return payload
      }

      while (true) {
        const { done, value } = await reader.read()
        if (done) break

        buffer += decoder.decode(value, { stream: true })
        const lines = buffer.split('\n')
        buffer = lines.pop() ?? ''

        for (const line of lines) {
          const chunk = extractChunk(line)
          if (chunk === null) continue

          if (chunk.startsWith('Error:')) {
            throw new Error(chunk)
          }

          fullResponse += chunk
          handlers.onDelta?.(chunk)
        }
      }

      // Flush remainder
      const lastChunk = extractChunk(buffer)
      if (lastChunk !== null && !lastChunk.startsWith('Error:')) {
        fullResponse += lastChunk
        handlers.onDelta?.(lastChunk)
      }

      handlers.onComplete?.(fullResponse)
    } catch (err: unknown) {
      if (signal.aborted) {
        console.info('[jarvis-ai] Request aborted by user.')
        return
      }

      const errorMsg =
        err instanceof Error ? err.message : 'Unknown AI connection error'
      console.error(`[jarvis-ai] ${this.name} stream error:`, err)
      handlers.onError?.(new Error(errorMsg))
      throw err
    } finally {
      this.abortController = null
    }
  }

  interrupt(): void {
    if (this.abortController) {
      this.abortController.abort()
      this.abortController = null
    }
  }
}

export class GeminiAiService extends BackendAiService {
  constructor() {
    super('gemini')
  }
}

export class GroqAiService extends BackendAiService {
  constructor() {
    super('groq')
  }
}

const MOCK_RESPONSES = [
  "Systems online and fully operational, sir. All core diagnostics indicate nominal parameters across the holographic matrix.",
  "At your service, sir. Power levels are optimal, and reactor stabilization routines are maintaining 98.4% efficiency.",
  "Running diagnostic scan... Arc reactor containment field is secure. Interface telemetry is streaming across all channels.",
  "Understood, sir. I have logged that query into local memory banks. Holographic projection array is standing by for further instructions.",
  "Diagnostic protocol complete. All local background processes are operating within designated thermal thresholds.",
  "Right away, sir. Desktop subsystems are primed and ready for Phase 2 automation protocols whenever you give the command.",
  "I am monitoring telemetry, sir. Spectral analysis of the audio feed confirms voice recognition channels are active.",
]

export class MockAiService implements AiService {
  readonly name = 'Mock JARVIS Engine (Phase 1)'
  readonly isConfigured = true
  private aborted = false

  async ask(prompt: string, _history: ChatMessage[], handlers?: StreamHandlers): Promise<string> {
    this.aborted = false
    let answer = ''

    const p = prompt.toLowerCase()
    if (p.includes('status') || p.includes('system') || p.includes('diagnostic')) {
      answer = "Systems operational, sir. Three.js holographic reactor active at 60 FPS. All diagnostic nodes reporting nominal."
    } else if (p.includes('who are you') || p.includes('name')) {
      answer = "I am J.A.R.V.I.S. — Just A Rather Very Intelligent System. Your personal AI desktop assistant."
    } else if (p.includes('power') || p.includes('reactor') || p.includes('core')) {
      answer = "Arc reactor output is stabilized at 3.2 gigawatts. Holographic containment field is at peak coherence."
    } else {
      const idx = Math.floor(Math.random() * MOCK_RESPONSES.length)
      answer = MOCK_RESPONSES[idx]
    }

    const words = answer.split(' ')
    for (let i = 0; i < words.length; i++) {
      if (this.aborted) break
      const delta = (i === 0 ? '' : ' ') + words[i]
      handlers?.onDelta?.(delta)
      await new Promise((r) => setTimeout(r, 45))
    }

    if (!this.aborted) {
      handlers?.onComplete?.(answer)
    }
    return answer
  }

  async streamAsk(prompt: string, history: ChatMessage[], handlers: StreamHandlers): Promise<void> {
    await this.ask(prompt, history, handlers)
  }

  interrupt(): void {
    this.aborted = true
  }
}

export function getAiService(): AiService {
  switch (AI_ENGINE) {
    case 'gemini':
      return new GeminiAiService()
    case 'groq':
      return new GroqAiService()
    case 'mock':
    default:
      return new MockAiService()
  }
}

export const aiService = getAiService()
