/**
 * JARVIS WebSocket Communication Service
 *
 * Implements bi-directional streaming socket client for real-time telemetry,
 * streaming audio chunks, and tool execution status from the Python FastAPI server.
 */

import type { WebSocketService } from './types'
import { BACKEND_WS_URL } from '../config'

type Callback = (data: unknown) => void

export class SocketClient implements WebSocketService {
  readonly url = BACKEND_WS_URL
  private ws: WebSocket | null = null
  private listeners = new Map<string, Set<Callback>>()
  private reconnectTimer: ReturnType<typeof setTimeout> | null = null
  private manualDisconnect = false

  get isConnected(): boolean {
    return this.ws !== null && this.ws.readyState === WebSocket.OPEN
  }

  connect(): void {
    this.manualDisconnect = false
    if (this.ws && (this.ws.readyState === WebSocket.OPEN || this.ws.readyState === WebSocket.CONNECTING)) {
      return
    }

    try {
      this.ws = new WebSocket(this.url)

      this.ws.onopen = () => {
        if (this.reconnectTimer) {
          clearTimeout(this.reconnectTimer)
          this.reconnectTimer = null
        }
        // Emit transport-open separately so authenticated REST calls wait for the server's
        // `connection` message containing `control_token` (prevents startup HTTP 403 races).
        this.emit('socket_state', { open: true })
      }

      this.ws.onclose = () => {
        this.emit('socket_state', { open: false })
        this.emit('connection', { status: 'disconnected' })
        this.ws = null
        // Auto-reconnect quietly if not manually disconnected
        if (!this.manualDisconnect && !this.reconnectTimer) {
          this.reconnectTimer = setTimeout(() => {
            this.reconnectTimer = null
            this.connect()
          }, 5000)
        }
      }

      this.ws.onerror = () => {
        this.emit('error', { message: 'WebSocket connection error' })
      }

      this.ws.onmessage = (event) => {
        try {
          const parsed = JSON.parse(event.data)
          if (parsed && typeof parsed === 'object' && 'type' in parsed) {
            this.emit(parsed.type, parsed.payload ?? parsed)
          } else {
            this.emit('message', parsed)
          }
        } catch {
          this.emit('message', event.data)
        }
      }
    } catch {
      // In Phase 1, server is not running; handled gracefully
    }
  }

  disconnect(): void {
    this.manualDisconnect = true
    if (this.reconnectTimer) {
      clearTimeout(this.reconnectTimer)
      this.reconnectTimer = null
    }
    if (this.ws) {
      this.ws.close()
      this.ws = null
    }
  }

  send(event: string, payload: unknown): void {
    if (this.isConnected && this.ws) {
      this.ws.send(JSON.stringify({ type: event, payload }))
    }
  }

  on(event: string, callback: Callback): () => void {
    if (!this.listeners.has(event)) {
      this.listeners.set(event, new Set())
    }
    this.listeners.get(event)!.add(callback)
    return () => {
      this.listeners.get(event)?.delete(callback)
    }
  }

  private emit(event: string, data: unknown): void {
    this.listeners.get(event)?.forEach((cb) => {
      try {
        cb(data)
      } catch (err) {
        console.error(`[WebSocket] Listener error for ${event}:`, err)
      }
    })
  }
}

export const wsService = new SocketClient()
