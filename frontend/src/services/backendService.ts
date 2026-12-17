/**
 * JARVIS Python FastAPI Backend Service
 *
 * Provides typed HTTP communication with the future FastAPI backend.
 * Reserved for Phase 2: Python server, Gemini/Groq orchestration, and Windows automation.
 */

import type { BackendService } from './types'
import { BACKEND_URL } from '../config'

export class FastApiBackendService implements BackendService {
  readonly baseUrl = BACKEND_URL

  async checkHealth(): Promise<{ status: string; version: string; services: Record<string, boolean> }> {
    try {
      const res = await fetch(`${this.baseUrl}/health`, {
        signal: AbortSignal.timeout(2000),
      })
      if (res.ok) {
        return (await res.json()) as { status: string; version: string; services: Record<string, boolean> }
      }
    } catch {
      // Backend not running in Phase 1 (expected)
    }
    return {
      status: 'offline',
      version: '1.0.0-phase1-standalone',
      services: {
        fastapi: false,
        gemini: false,
        groq: false,
        fishAudio: false,
        automation: false,
      },
    }
  }

  async callEndpoint<T = unknown>(endpoint: string, options?: RequestInit): Promise<T> {
    const url = `${this.baseUrl}${endpoint.startsWith('/') ? '' : '/'}${endpoint}`
    const res = await fetch(url, options)
    if (!res.ok) {
      throw new Error(`Backend call to ${endpoint} failed with status ${res.status}`)
    }
    return (await res.json()) as T
  }
}

export const backendService = new FastApiBackendService()
