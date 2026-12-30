/**
 * JARVIS Universal Desktop & Browser Automation Service (Phase 3)
 *
 * Communicates with the FastAPI automation backend to execute real Windows
 * application controls, window management, browser profile actions, and emergency stops.
 */

import type { AutomationAction, AutomationService } from './types'
import { BACKEND_URL } from '../config'
import { authHeaders } from './controlAuth'

export class WindowsDesktopAutomationService implements AutomationService {
  readonly baseUrl = `${BACKEND_URL}/api/automation`

  async execute(action: AutomationAction): Promise<{ success: boolean; result?: unknown; error?: string }> {
    try {
      const res = await fetch(`${this.baseUrl}/desktop/action`, {
        method: 'POST',
        headers: authHeaders({ 'Content-Type': 'application/json' }),
        body: JSON.stringify({
          action: action.type,
          params: {
            target: action.target,
            ...(action.parameters || {}),
          },
        }),
      })

      if (!res.ok) {
        const errData = await res.json().catch(() => ({}))
        return {
          success: false,
          error: errData.detail || `Automation request failed with status ${res.status}`,
        }
      }

      const data = await res.json()
      return {
        success: data.success ?? true,
        result: data,
      }
    } catch (err) {
      return {
        success: false,
        error: err instanceof Error ? err.message : 'Unknown automation error',
      }
    }
  }

  async getInstalledApps(): Promise<any[]> {
    try {
      const res = await fetch(`${this.baseUrl}/apps`, { headers: authHeaders() })
      if (res.ok) {
        const data = await res.json()
        return data.apps || []
      }
    } catch (err) {
      console.warn('[Automation] Failed to fetch apps:', err)
    }
    return []
  }

  async getActiveWindows(): Promise<any[]> {
    try {
      const res = await fetch(`${this.baseUrl}/windows`, { headers: authHeaders() })
      if (res.ok) {
        const data = await res.json()
        return data.windows || []
      }
    } catch (err) {
      console.warn('[Automation] Failed to fetch windows:', err)
    }
    return []
  }

  async emergencyStop(): Promise<{ success: boolean; active?: boolean; message?: string }> {
    try {
      const res = await fetch(`${this.baseUrl}/emergency-stop`, { method: 'POST', headers: authHeaders() })
      return await res.json()
    } catch (err) {
      return { success: false, message: 'Emergency stop network error' }
    }
  }

  async resetEmergencyStop(): Promise<{ success: boolean; active?: boolean; message?: string }> {
    try {
      const res = await fetch(`${this.baseUrl}/reset-emergency-stop`, { method: 'POST', headers: authHeaders() })
      return await res.json()
    } catch (err) {
      return { success: false, message: 'Reset emergency stop network error' }
    }
  }

  async decideApproval(
    approvalId: string,
    decision: 'approve' | 'deny',
    always = false,
  ): Promise<{ success: boolean; status?: string; blocked?: boolean; speech_response?: string; reason?: string }> {
    try {
      const res = await fetch(`${this.baseUrl}/approvals/${encodeURIComponent(approvalId)}/decide`, {
        method: 'POST',
        headers: authHeaders({ 'Content-Type': 'application/json' }),
        body: JSON.stringify({ decision, always }),
      })
      const data = await res.json().catch(() => ({}))
      if (!res.ok) {
        return {
          success: false,
          blocked: res.status === 403,
          speech_response: data.detail || data.reason || 'Approval blocked or failed.',
        }
      }
      return data
    } catch (err) {
      return {
        success: false,
        speech_response: err instanceof Error ? err.message : 'Network error resolving approval.',
      }
    }
  }

  async cancelDevTask(taskId?: string): Promise<{ success: boolean; message?: string }> {
    try {
      const res = await fetch(`${BACKEND_URL}/api/phase6/dev/cancel`, {
        method: 'POST',
        headers: authHeaders({ 'Content-Type': 'application/json' }),
        body: JSON.stringify({ task_id: taskId ?? null }),
      })
      return await res.json()
    } catch {
      return { success: false, message: 'Failed to cancel engineering task' }
    }
  }

  async stopDevServer(serverId: string): Promise<{ success: boolean }> {
    try {
      const res = await fetch(`${BACKEND_URL}/api/phase6/dev/servers/${encodeURIComponent(serverId)}/stop`, {
        method: 'POST',
        headers: authHeaders(),
      })
      return await res.json()
    } catch {
      return { success: false }
    }
  }

  async getPhase7Status(): Promise<import('../store').Phase7State | null> {
    try {
      const res = await fetch(`${BACKEND_URL}/api/phase7/status`, { headers: authHeaders() })
      if (!res.ok) return null
      const data = await res.json()
      return {
        servers: Array.isArray(data?.servers) ? data.servers : [],
        mcp_tools: Array.isArray(data?.mcp_tools) ? data.mcp_tools : [],
        skills: Array.isArray(data?.skills) ? data.skills : [],
      }
    } catch {
      return null
    }
  }

  async disconnectMcpServer(name: string): Promise<{ success: boolean }> {
    try {
      const res = await fetch(`${BACKEND_URL}/api/phase7/mcp/servers/${encodeURIComponent(name)}/disconnect`, {
        method: 'POST',
        headers: authHeaders(),
      })
      return await res.json()
    } catch {
      return { success: false }
    }
  }

  async toggleSkill(name: string, enabled: boolean): Promise<{ success: boolean }> {
    try {
      const res = await fetch(`${BACKEND_URL}/api/phase7/skills/${encodeURIComponent(name)}/toggle`, {
        method: 'POST',
        headers: authHeaders({ 'Content-Type': 'application/json' }),
        body: JSON.stringify({ enabled }),
      })
      return await res.json()
    } catch {
      return { success: false }
    }
  }

  async runSkill(name: string, task = ''): Promise<{ success: boolean; speech_response?: string; error?: string }> {
    try {
      const res = await fetch(`${BACKEND_URL}/api/phase7/skills/${encodeURIComponent(name)}/run`, {
        method: 'POST',
        headers: authHeaders({ 'Content-Type': 'application/json' }),
        body: JSON.stringify({ arguments: task ? { task } : {} }),
      })
      return await res.json()
    } catch {
      return { success: false, error: 'Failed running skill' }
    }
  }

  async getPhase8Memory(q = ''): Promise<{ count: number; memories: import('../store').Phase8MemoryItem[] } | null> {
    try {
      const url = q.trim()
        ? `${BACKEND_URL}/api/phase8/memory/search?q=${encodeURIComponent(q.trim())}&limit=50`
        : `${BACKEND_URL}/api/phase8/memory?limit=100`
      const res = await fetch(url, { headers: authHeaders() })
      if (!res.ok) return null
      const data = await res.json()
      const rows = q.trim() ? data?.results : data?.memories
      return { count: Number(data?.count ?? 0), memories: Array.isArray(rows) ? rows : [] }
    } catch {
      return null
    }
  }

  async savePhase8Memory(category: string, key: string, value: string): Promise<{ success?: boolean; detail?: string }> {
    try {
      const res = await fetch(`${BACKEND_URL}/api/phase8/memory`, {
        method: 'POST',
        headers: authHeaders({ 'Content-Type': 'application/json' }),
        body: JSON.stringify({ category, key, value }),
      })
      return await res.json()
    } catch {
      return { success: false }
    }
  }

  async updatePhase8Memory(id: number, value: string): Promise<{ success?: boolean }> {
    try {
      const res = await fetch(`${BACKEND_URL}/api/phase8/memory/${id}`, {
        method: 'PUT',
        headers: authHeaders({ 'Content-Type': 'application/json' }),
        body: JSON.stringify({ value }),
      })
      return await res.json()
    } catch {
      return { success: false }
    }
  }

  async deletePhase8Memory(id: number): Promise<{ success?: boolean }> {
    try {
      const res = await fetch(`${BACKEND_URL}/api/phase8/memory/${id}`, {
        method: 'DELETE',
        headers: authHeaders(),
      })
      return await res.json()
    } catch {
      return { success: false }
    }
  }

  async listPhase8RagDocs(): Promise<import('../store').Phase8RagDoc[]> {
    try {
      const res = await fetch(`${BACKEND_URL}/api/phase8/rag/docs`, { headers: authHeaders() })
      if (!res.ok) return []
      const data = await res.json()
      return Array.isArray(data?.docs) ? data.docs : []
    } catch {
      return []
    }
  }

  async indexPhase8Rag(
    path: string,
    approvedForCloudEmbedding = false,
  ): Promise<{ success?: boolean; indexed_docs?: number; retrieval_mode?: string; error?: string; detail?: string }> {
    try {
      const res = await fetch(`${BACKEND_URL}/api/phase8/rag/index`, {
        method: 'POST',
        headers: authHeaders({ 'Content-Type': 'application/json' }),
        body: JSON.stringify({
          path,
          compute_embeddings: approvedForCloudEmbedding,
          approved_for_cloud_embedding: approvedForCloudEmbedding,
        }),
      })
      return await res.json()
    } catch {
      return { success: false, error: 'Failed indexing RAG path' }
    }
  }

  async deletePhase8RagDoc(docId: number): Promise<{ success?: boolean }> {
    try {
      const res = await fetch(`${BACKEND_URL}/api/phase8/rag/docs/${docId}`, {
        method: 'DELETE',
        headers: authHeaders(),
      })
      return await res.json()
    } catch {
      return { success: false }
    }
  }

  async searchPhase8Rag(q: string): Promise<import('../store').Phase8RagHit[]> {
    try {
      const res = await fetch(`${BACKEND_URL}/api/phase8/rag/search?q=${encodeURIComponent(q)}&limit=5`, {
        headers: authHeaders(),
      })
      if (!res.ok) return []
      const data = await res.json()
      return Array.isArray(data?.results) ? data.results : []
    } catch {
      return []
    }
  }

  async getPhase8Telemetry(): Promise<import('../store').Phase8TelemetrySummary | null> {
    try {
      const res = await fetch(`${BACKEND_URL}/api/phase8/telemetry/summary`, { headers: authHeaders() })
      if (!res.ok) return null
      return await res.json()
    } catch {
      return null
    }
  }

  async getPhase9Status(): Promise<import('../store').Phase9State | null> {
    try {
      const res = await fetch(`${BACKEND_URL}/api/phase9/status`, { headers: authHeaders() })
      if (!res.ok) return null
      return await res.json()
    } catch {
      return null
    }
  }

  async schedulePhase9Job(
    name: string,
    scheduleText: string,
    jobType = 'reminder',
    payload: Record<string, unknown> = {},
  ): Promise<{ success?: boolean; speech_response?: string; error?: string; detail?: string }> {
    try {
      const res = await fetch(`${BACKEND_URL}/api/phase9/jobs`, {
        method: 'POST',
        headers: authHeaders({ 'Content-Type': 'application/json' }),
        body: JSON.stringify({ name, schedule_text: scheduleText, job_type: jobType, payload }),
      })
      return await res.json()
    } catch {
      return { success: false, error: 'Failed scheduling task' }
    }
  }

  async controlPhase9Job(jobId: string, action: 'pause' | 'resume' | 'cancel' | 'retry'): Promise<{ success?: boolean }> {
    try {
      const res = await fetch(`${BACKEND_URL}/api/phase9/jobs/${encodeURIComponent(jobId)}/${action}`, {
        method: 'POST',
        headers: authHeaders(),
      })
      return await res.json()
    } catch {
      return { success: false }
    }
  }

  async controlPhase9Checkpoint(taskId: string, action: 'pause' | 'resume' | 'cancel'): Promise<{ success?: boolean }> {
    try {
      const res = await fetch(`${BACKEND_URL}/api/phase9/checkpoints/${encodeURIComponent(taskId)}/${action}`, {
        method: 'POST',
        headers: authHeaders(),
      })
      return await res.json()
    } catch {
      return { success: false }
    }
  }

  async runPhase9Research(topic: string, generatePdf = false): Promise<{ success?: boolean; report_id?: string; summary?: string; detail?: string }> {
    try {
      const res = await fetch(`${BACKEND_URL}/api/phase9/research`, {
        method: 'POST',
        headers: authHeaders({ 'Content-Type': 'application/json' }),
        body: JSON.stringify({ topic, generate_pdf: generatePdf }),
      })
      return await res.json()
    } catch {
      return { success: false, summary: 'Research failed' }
    }
  }

  async exportPhase9ResearchPdf(reportId: string): Promise<{ success?: boolean; pdf_path?: string }> {
    try {
      const res = await fetch(`${BACKEND_URL}/api/phase9/research/reports/${encodeURIComponent(reportId)}/pdf`, {
        method: 'POST',
        headers: authHeaders(),
      })
      return await res.json()
    } catch {
      return { success: false }
    }
  }

  async triggerPhase9Briefing(): Promise<{ success?: boolean; speech_response?: string }> {
    try {
      const res = await fetch(`${BACKEND_URL}/api/phase9/proactive/briefing`, {
        method: 'POST',
        headers: authHeaders(),
      })
      return await res.json()
    } catch {
      return { success: false }
    }
  }

  async addPhase9Monitor(name: string, url: string): Promise<{ success?: boolean; error?: string; detail?: string }> {
    try {
      const res = await fetch(`${BACKEND_URL}/api/phase9/monitors`, {
        method: 'POST',
        headers: authHeaders({ 'Content-Type': 'application/json' }),
        body: JSON.stringify({ name, url, interval_sec: 300, schedule_job: true }),
      })
      return await res.json()
    } catch {
      return { success: false, error: 'Monitor setup failed' }
    }
  }

  async dismissPhase9Notification(notifId: string): Promise<void> {
    try {
      await fetch(`${BACKEND_URL}/api/phase9/proactive/notifications/${encodeURIComponent(notifId)}/dismiss`, {
        method: 'POST',
        headers: authHeaders(),
      })
    } catch {
      // ignore
    }
  }

  async updateProactiveConfig(patch: {
    enabled?: boolean
    opt_in?: Record<string, boolean>
    quiet_hours?: { enabled?: boolean; start?: string; end?: string }
  }): Promise<import('../store').Phase9ProactiveConfig | null> {
    try {
      const res = await fetch(`${BACKEND_URL}/api/phase9/proactive/config`, {
        method: 'POST',
        headers: authHeaders({ 'Content-Type': 'application/json' }),
        body: JSON.stringify(patch),
      })
      if (!res.ok) return null
      return await res.json()
    } catch {
      return null
    }
  }

  async getPhase10Status(): Promise<import('../store').Phase10State | null> {
    try {
      const res = await fetch(`${BACKEND_URL}/api/phase10/status`, { headers: authHeaders() })
      if (!res.ok) return null
      return await res.json()
    } catch {
      return null
    }
  }

  async analyzePhase10Route(query: string): Promise<Record<string, unknown> | null> {
    try {
      const res = await fetch(`${BACKEND_URL}/api/phase10/route/analyze`, {
        method: 'POST',
        headers: authHeaders({ 'Content-Type': 'application/json' }),
        body: JSON.stringify({ query }),
      })
      if (!res.ok) return null
      return await res.json()
    } catch {
      return null
    }
  }

  async submitPhase10Feedback(
    rating: number,
    query = '',
    responsePreview = '',
    provider = '',
    model = '',
  ): Promise<{ success?: boolean }> {
    try {
      const res = await fetch(`${BACKEND_URL}/api/phase10/feedback`, {
        method: 'POST',
        headers: authHeaders({ 'Content-Type': 'application/json' }),
        body: JSON.stringify({ rating, query, response_preview: responsePreview, provider, model }),
      })
      return await res.json()
    } catch {
      return { success: false }
    }
  }

  async refreshPhase10Learning(): Promise<{ insights?: string[] } | null> {
    try {
      const res = await fetch(`${BACKEND_URL}/api/phase10/learning/refresh`, {
        method: 'POST',
        headers: authHeaders(),
      })
      if (!res.ok) return null
      return await res.json()
    } catch {
      return null
    }
  }

  async unloadPhase10Models(): Promise<{ success?: boolean; ram_available_gb?: number }> {
    try {
      const res = await fetch(`${BACKEND_URL}/api/phase10/offline/unload`, {
        method: 'POST',
        headers: authHeaders(),
      })
      return await res.json()
    } catch {
      return { success: false }
    }
  }

  async togglePhase10Startup(enabled: boolean): Promise<{ success?: boolean; enabled?: boolean; error?: string; detail?: string }> {
    try {
      const res = await fetch(`${BACKEND_URL}/api/phase10/startup/toggle`, {
        method: 'POST',
        headers: authHeaders({ 'Content-Type': 'application/json' }),
        body: JSON.stringify({ enabled }),
      })
      return await res.json()
    } catch {
      return { success: false, error: 'Startup toggle failed' }
    }
  }

  async getPhase11Status(): Promise<any | null> {
    try {
      const res = await fetch(`${BACKEND_URL}/api/phase11/status`, {
        headers: authHeaders(),
      })
      if (!res.ok) return null
      return await res.json()
    } catch {
      return null
    }
  }

  async setPhase11OfflineMode(mode: 'auto' | 'offline' | 'online'): Promise<{ effectively_offline?: boolean; force_offline?: boolean | null }> {
    try {
      const res = await fetch(`${BACKEND_URL}/api/phase11/offline/mode`, {
        method: 'POST',
        headers: authHeaders({ 'Content-Type': 'application/json' }),
        body: JSON.stringify({ mode }),
      })
      return await res.json()
    } catch {
      return {}
    }
  }

  async unloadPhase11LocalLlm(): Promise<{ success?: boolean; unloaded?: boolean; status?: any }> {
    try {
      const res = await fetch(`${BACKEND_URL}/api/phase11/offline/unload`, {
        method: 'POST',
        headers: authHeaders(),
      })
      return await res.json()
    } catch {
      return { success: false }
    }
  }

  async uploadPhase12Pdf(file: File): Promise<any> {
    try {
      const fd = new FormData()
      fd.append('file', file, file.name)
      const res = await fetch(`${BACKEND_URL}/api/phase12/documents/upload`, {
        method: 'POST',
        headers: authHeaders(),
        body: fd,
      })
      const data = await res.json().catch(() => ({}))
      if (!res.ok) {
        return { success: false, error: data.detail || `Upload failed (${res.status})` }
      }
      return data
    } catch (err) {
      return { success: false, error: err instanceof Error ? err.message : 'PDF upload network error' }
    }
  }

  async listPhase12Documents(activeOnly = false): Promise<any[]> {
    try {
      const res = await fetch(`${BACKEND_URL}/api/phase12/documents?active_only=${activeOnly ? 'true' : 'false'}`, {
        headers: authHeaders(),
      })
      if (!res.ok) return []
      const data = await res.json()
      return data.documents || []
    } catch {
      return []
    }
  }

  async deletePhase12Document(docId: string): Promise<boolean> {
    try {
      const res = await fetch(`${BACKEND_URL}/api/phase12/documents/${encodeURIComponent(docId)}`, {
        method: 'DELETE',
        headers: authHeaders(),
      })
      return res.ok
    } catch {
      return false
    }
  }

  async setPhase12ActiveDocuments(docIds: string[]): Promise<any[]> {
    try {
      const res = await fetch(`${BACKEND_URL}/api/phase12/documents/active`, {
        method: 'POST',
        headers: authHeaders({ 'Content-Type': 'application/json' }),
        body: JSON.stringify({ doc_ids: docIds }),
      })
      if (!res.ok) return []
      const data = await res.json()
      return data.active_documents || []
    } catch {
      return []
    }
  }

  async setPhase15ExecutionMode(mode: 'autonomous' | 'guide' | 'preview'): Promise<{ success?: boolean; mode?: string }> {
    try {
      const res = await fetch(`${BACKEND_URL}/api/phase15/mode`, {
        method: 'POST',
        headers: authHeaders({ 'Content-Type': 'application/json' }),
        body: JSON.stringify({ mode }),
      })
      if (!res.ok) return { success: false }
      return await res.json()
    } catch {
      return { success: false }
    }
  }

  async setPhase16Identity(identity: 'jarvis' | 'ultron', source = 'ui'): Promise<{
    success?: boolean
    identity?: 'jarvis' | 'ultron'
    internet_online?: boolean
    orb_color?: 'blue' | 'red'
    hud_color?: 'blue' | 'red'
    speech_response?: string
  }> {
    try {
      const res = await fetch(`${BACKEND_URL}/api/phase16/identity`, {
        method: 'POST',
        headers: authHeaders({ 'Content-Type': 'application/json' }),
        body: JSON.stringify({ identity, source }),
      })
      if (!res.ok) return { success: false }
      return await res.json()
    } catch {
      return { success: false }
    }
  }

  async togglePhase16Orb(start: boolean): Promise<{ running?: boolean; pid?: number | null; rss_mb?: number }> {
    try {
      const res = await fetch(`${BACKEND_URL}/api/phase16/orb/${start ? 'start' : 'stop'}`, {
        method: 'POST',
        headers: authHeaders(),
      })
      if (!res.ok) return { running: false }
      return await res.json()
    } catch {
      return { running: false }
    }
  }

  async getPhase16Status(): Promise<any | null> {
    try {
      const res = await fetch(`${BACKEND_URL}/api/phase16/status`, {
        headers: authHeaders(),
      })
      if (!res.ok) return null
      return await res.json()
    } catch {
      return null
    }
  }

  async getSystemStatus(): Promise<{ cpuPercent: number; ramPercent: number; activeWindows: string[] }> {
    const wins = await this.getActiveWindows()
    return {
      cpuPercent: 12.0,
      ramPercent: 42.0,
      activeWindows: wins.map((w: any) => w.title || w.process_name),
    }
  }
}

export const automationService = new WindowsDesktopAutomationService()
