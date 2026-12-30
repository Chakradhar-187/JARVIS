/**
 * JARVIS Desktop - Service Architecture Types
 * 
 * Defines modular contracts for AI brains, TTS audio providers,
 * FastAPI backend, WebSocket streams, and Windows automation.
 */

export interface ChatMessage {
  id: string
  role: 'user' | 'assistant' | 'system'
  content: string
  timestamp: number
  metadata?: Record<string, unknown>
}

export interface StreamHandlers {
  onDelta?: (chunk: string) => void
  onToolCall?: (toolName: string, args?: Record<string, unknown>) => void
  onMetrics?: (meta: { provider?: string; ttft_ms?: number; total_ms?: number }) => void
  onComplete?: (fullText: string) => void
  onError?: (error: Error) => void
}

export interface AiService {
  readonly name: string
  readonly isConfigured: boolean
  ask(prompt: string, history: ChatMessage[], handlers?: StreamHandlers, cameraFrameB64?: string | null, docIds?: string[]): Promise<string>
  streamAsk(prompt: string, history: ChatMessage[], handlers: StreamHandlers, cameraFrameB64?: string | null, docIds?: string[]): Promise<void>
  interrupt(): void
}

export interface AudioService {
  readonly name: string
  readonly isReady: boolean
  speak(text: string, onStart?: () => void, onEnd?: () => void): Promise<void>
  stop(): void
  setVolume(volume: number): void
  getAudioLevel(): number
}

export interface BackendService {
  readonly baseUrl: string
  checkHealth(): Promise<{ status: string; version: string; services: Record<string, boolean> }>
  callEndpoint<T = unknown>(endpoint: string, options?: RequestInit): Promise<T>
}

export interface WebSocketService {
  readonly url: string
  readonly isConnected: boolean
  connect(): void
  disconnect(): void
  send(event: string, payload: unknown): void
  on(event: string, callback: (data: unknown) => void): () => void
}

export interface AutomationAction {
  id: string
  type: 'launch_app' | 'key_press' | 'mouse_click' | 'window_control' | 'sys_query'
  target?: string
  parameters?: Record<string, unknown>
}

export interface AutomationService {
  execute(action: AutomationAction): Promise<{ success: boolean; result?: unknown; error?: string }>
  getSystemStatus(): Promise<{ cpuPercent: number; ramPercent: number; activeWindows: string[] }>
}
