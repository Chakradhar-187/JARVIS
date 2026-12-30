import { BACKEND_URL } from '../config'
import { authHeaders } from './controlAuth'

export type ConnectivityMode = 'auto' | 'online' | 'offline'

export interface Phase21PerfStatus {
  mode_override: 'auto' | 'balanced' | 'lightweight'
  active_profile: 'balanced' | 'lightweight' | 'critical'
  cpu: { physical_cores?: number; logical_cores?: number; percent?: number; freq_mhz?: number | null }
  ram: { total_gb: number; available_gb: number; used_pct: number; swap_used_mb: number }
  disk: { free_gb: number; used_pct: number }
  gpu: { name: string; driver?: string | null; vram_mb?: number | null }
  jarvis_process: {
    pid: number
    rss_mb: number
    orb?: { running: boolean; pid?: number | null; rss_mb?: number }
    models_loaded?: { local_qwen: boolean; whisper: boolean }
  }
  top_processes?: { name: string; pid: number; rss_mb: number }[]
  last_reclaim?: { at: number; freed_mb: number }
}

export interface Phase21AudioInfo {
  inputs: { index: number; name: string; kind: string; is_bluetooth: boolean; is_default: boolean }[]
  outputs: { index: number; name: string; kind: string; is_bluetooth: boolean; is_default: boolean }[]
  active_default_input: string
  active_default_output: string
  windows_volume_pct?: number | null
  windows_muted?: boolean | null
  bluetooth_connected_now: boolean
  paired_bluetooth_headsets: string[]
  diagnosis: string
  preferences: {
    input_device_id: string
    input_device_label: string
    output_device_id: string
    output_device_label: string
    output_volume: number
    prefer_a2dp_output: boolean
  }
}

export interface Phase21ProvidersStatus {
  connectivity: { internet_online: boolean; override: ConnectivityMode; source: string }
  providers: Record<
    string,
    {
      configured?: boolean
      available?: boolean
      model?: string
      default_model?: string
      model_ready?: boolean
      loaded?: boolean
      breaker?: { state: string; cooldown_remaining_sec?: number; avg_latency_ms?: number }
    }
  >
  free_only_enforced: boolean
  secrets_exposed: boolean
}

export const phase21Service = {
  async setConnectivityMode(mode: ConnectivityMode): Promise<{ connectivity?: { internet_online: boolean; override: ConnectivityMode } } | null> {
    try {
      const res = await fetch(`${BACKEND_URL}/api/phase16/connectivity/override`, {
        method: 'POST',
        headers: authHeaders({ 'Content-Type': 'application/json' }),
        body: JSON.stringify({ mode }),
      })
      return res.ok ? res.json() : null
    } catch {
      return null
    }
  },

  async getPerfStatus(): Promise<Phase21PerfStatus | null> {
    try {
      const res = await fetch(`${BACKEND_URL}/api/phase21/perf/status?include_processes=false`, {
        headers: authHeaders(),
      })
      return res.ok ? res.json() : null
    } catch {
      return null
    }
  },

  async setPerfMode(mode: 'auto' | 'balanced' | 'lightweight'): Promise<Phase21PerfStatus | null> {
    try {
      const res = await fetch(`${BACKEND_URL}/api/phase21/perf/mode`, {
        method: 'POST',
        headers: authHeaders({ 'Content-Type': 'application/json' }),
        body: JSON.stringify({ mode }),
      })
      return res.ok ? res.json() : null
    } catch {
      return null
    }
  },

  async reclaimMemory(aggressive = false): Promise<{ freed_mb: number; after_free_mb: number; actions: string[] } | null> {
    try {
      const res = await fetch(`${BACKEND_URL}/api/phase21/perf/reclaim`, {
        method: 'POST',
        headers: authHeaders({ 'Content-Type': 'application/json' }),
        body: JSON.stringify({ aggressive, reason: 'hud_advanced_settings' }),
      })
      return res.ok ? res.json() : null
    } catch {
      return null
    }
  },

  async getAudioDevices(): Promise<Phase21AudioInfo | null> {
    try {
      const res = await fetch(`${BACKEND_URL}/api/phase21/audio/devices`, {
        headers: authHeaders(),
      })
      return res.ok ? res.json() : null
    } catch {
      return null
    }
  },

  async saveAudioPrefs(prefs: Record<string, unknown>): Promise<boolean> {
    try {
      const res = await fetch(`${BACKEND_URL}/api/phase21/audio/preferences`, {
        method: 'POST',
        headers: authHeaders({ 'Content-Type': 'application/json' }),
        body: JSON.stringify(prefs),
      })
      return res.ok
    } catch {
      return false
    }
  },

  async getProvidersStatus(): Promise<Phase21ProvidersStatus | null> {
    try {
      const res = await fetch(`${BACKEND_URL}/api/phase21/providers/status`, {
        headers: authHeaders(),
      })
      return res.ok ? res.json() : null
    } catch {
      return null
    }
  },

  async getSafeLogs(): Promise<Record<string, unknown> | null> {
    try {
      const res = await fetch(`${BACKEND_URL}/api/phase21/logs/safe`, {
        headers: authHeaders(),
      })
      return res.ok ? res.json() : null
    } catch {
      return null
    }
  },

  async boostAudioSessions(minMasterPct = 75): Promise<{
    success?: boolean
    speaker?: string
    was_muted?: boolean
    master_volume_before_pct?: number
    master_volume_after_pct?: number
    repaired_sessions?: string[]
    error?: string
  } | null> {
    try {
      const res = await fetch(`${BACKEND_URL}/api/phase22/audio/boost-session`, {
        method: 'POST',
        headers: authHeaders({ 'Content-Type': 'application/json' }),
        body: JSON.stringify({ min_master_pct: minMasterPct }),
      })
      return res.ok ? res.json() : null
    } catch {
      return null
    }
  },

  async getPhase22Metrics(): Promise<Record<string, unknown> | null> {
    try {
      const res = await fetch(`${BACKEND_URL}/api/phase22/metrics`, {
        headers: authHeaders(),
      })
      return res.ok ? res.json() : null
    } catch {
      return null
    }
  },
}
