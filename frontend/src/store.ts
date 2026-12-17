import { create } from 'zustand'

export type Phase =
  | 'offline'   // waiting for the click that unlocks audio
  | 'boot'      // startup sequence
  | 'dormant'   // powered down, waiting for the wake word
  | 'waking'    // wake word hit, spin-up animation
  | 'listening' // capturing speech
  | 'thinking'  // model is generating
  | 'tooling'   // an MCP/system tool is running
  | 'speaking'  // reading the answer back

export type Panel = {
  id: string
  title: string
  html: string
  anim: 'materialise' | 'sweep' | 'unfold' | 'stagger' | 'snap'
  slot: 'right' | 'left' | 'wide'
  accent: 'default' | 'amber' | 'violet' | 'green' | 'red'
  hold: 'turn' | 'sticky'
}

export type Blade = {
  id: string
  title: string
  kind: 'article' | 'image' | 'gallery' | 'video' | 'embed' | 'markup' | 'camera'
  url?: string
  images?: string[]
  html?: string
  mode?: 'reader' | 'live'
  size: 'compact' | 'tall' | 'wide' | 'full'
  hold: 'turn' | 'sticky'
}

export type ChromeProfileOption = {
  index: number
  name: string
  email?: string
  folder: string
  is_default?: boolean
}

export type PendingApprovalItem = {
  id: string
  action_type: string
  description: string
  payload: Record<string, unknown>
  tier: string
  can_remember?: boolean
  source?: string
  expires_at: string
  status?: string
}

export type DevTaskTelemetry = {
  id: string
  goal: string
  workspace: string
  status: string
  step: string
  turn: number
  max_turns: number
  tokens_used: number
  token_budget: number
  changed_files: string[]
  terminal_tail: string[]
  servers: {
    id: string
    name: string
    url: string
    port: number
    alive: boolean
    status: string
  }[]
  final_summary?: string
  error?: string
  provider?: string
}

export type Phase7ServerItem = {
  name: string
  transport: string
  url?: string
  connected: boolean
  enabled: boolean
  tool_count: number
  last_error?: string
}

export type Phase7ToolItem = {
  server_name: string
  tool_name: string
  canonical_name: string
  description: string
  read_only: boolean
  destructive: boolean
}

export type Phase7SkillItem = {
  name: string
  version: string
  description: string
  trust_tier: string
  enabled: boolean
  scripts_disabled: boolean
  tags?: string[]
}

export type Phase7State = {
  servers: Phase7ServerItem[]
  mcp_tools: Phase7ToolItem[]
  skills: Phase7SkillItem[]
}

export type Phase8MemoryItem = {
  id: number
  category: string
  key: string
  value: string
  timestamp: string
  last_accessed: string
  access_count: number
  trust?: string
  confidence?: number
  source?: string
}

export type Phase8RagDoc = {
  doc_id: number
  path: string
  name: string
  sha256: string
  chunk_count: number
  indexed_at: string
}

export type Phase8RagHit = {
  id: number
  doc_id: number
  path: string
  name: string
  start_line: number
  end_line: number
  citation: string
  content: string
  score: number
}

export type Phase8TraceItem = {
  trace_id: string
  source: string
  query: string
  model: string
  provider: string
  status: string
  total_tokens: number
  latency_ms: number
  step_count: number
  retries: number
  created_at: string
}

export type Phase8TelemetrySummary = {
  totals: {
    traces: number
    completed: number
    failed: number
    error_rate: number
    prompt_tokens: number
    completion_tokens: number
    total_tokens: number
    retries: number
    avg_latency_ms: number
  }
  models: {
    model_name: string
    provider: string
    calls: number
    prompt_tokens: number
    completion_tokens: number
    total_tokens: number
    avg_latency_ms: number
  }[]
  tools: {
    name: string
    step_type: string
    calls: number
    ok_count: number
    fail_count: number
    avg_latency_ms: number
  }[]
  recent_traces: Phase8TraceItem[]
  sandbox?: Record<string, unknown>
}

export type Phase8Stats = {
  memoryCount: number
  docCount: number
  totalTokens: number
  traces: number
  avgLatencyMs: number
}

export type Phase9Job = {
  id: string
  name: string
  job_type: string
  schedule_kind: string
  schedule_expr: string
  status: string
  last_status: string
  run_count: number
  next_run_at?: number | null
  last_error?: string
}

export type Phase9Checkpoint = {
  task_id: string
  task_type: string
  title: string
  status: string
  current_step_index: number
  total_steps: number
  tokens_used: number
  token_budget: number
}

export type Phase9ResearchReport = {
  report_id: string
  topic: string
  status: string
  summary: string
  source_count: number
  markdown_path: string
  pdf_path: string
  created_at: number
}

export type Phase9Monitor = {
  id: string
  name: string
  url: string
  enabled: boolean
  change_count: number
  last_diff?: string
  last_checked_at?: number | null
}

export type Phase9Notification = {
  id: string
  category: string
  title: string
  message: string
  announce_voice: boolean
  status: string
  priority: string
  created_at: number
}

export type Phase9ProactiveConfig = {
  enabled: boolean
  opt_in: Record<string, boolean>
  quiet_hours: { enabled: boolean; start: string; end: string }
  speech_busy?: boolean
  in_quiet_hours_now?: boolean
}

export type Phase9State = {
  active_agents: { id: string; specialist: string; goal: string; status: string }[]
  recent_agents: { id: string; specialist: string; goal: string; status: string }[]
  scheduler: {
    jobs: Phase9Job[]
    checkpoints: Phase9Checkpoint[]
    active_run_ids: string[]
    max_concurrent: number
  }
  research_reports: Phase9ResearchReport[]
  proactive_config: Phase9ProactiveConfig
  monitors: Phase9Monitor[]
  notifications: Phase9Notification[]
}

export type Phase10State = {
  router?: {
    availability?: {
      gemini_ready?: boolean
      groq_ready?: boolean
      ollama_ready?: boolean
      free_ram_gb?: number
    }
    route_counts?: Record<string, number>
    dedup_cache_hits?: number
  }
  offline?: {
    hardware?: {
      ram_total_gb?: number
      ram_available_gb?: number
      ram_used_percent?: number
      disk_free_gb?: number
      cached_whisper_models?: string[]
      loaded_whisper_model?: string | null
      ollama_binary_installed?: boolean
      sapi5_available?: boolean
    }
    offline_stt_ready?: boolean
    offline_tts_ready?: boolean
    ollama_ready?: boolean
    local_coding_policy?: string
  }
  learning?: {
    model_scorecard?: Record<
      string,
      {
        samples: number
        failures: number
        success_rate: number
        avg_latency_ms: number
        total_tokens: number
        avg_eval_score?: number | null
      }
    >
    failure_patterns?: { pattern: string; count: number; sample?: string }[]
    strategies?: { task_category: string; strategy_key: string; hint_text: string; success_count: number }[]
    evaluations?: { count: number; avg_quality_score: number }
  }
  lifecycle?: {
    pid?: number
    uptime_sec?: number
    process_rss_mb?: number
    system_ram_available_gb?: number
    system_ram_total_gb?: number
    duplicate_instance_detected?: boolean
    startup?: { enabled?: boolean; script_exists?: boolean; error?: string }
  }
}

export type Phase11State = {
  local_llm?: {
    engine?: string
    model_ready?: boolean
    loaded?: boolean
    loaded_model?: string | null
    load_time_sec?: number
    force_offline?: boolean | null
    effectively_offline?: boolean
    internet_reachable?: boolean
    ram_available_gb?: number
    ram_total_gb?: number
    last_metrics?: {
      model?: string
      latency_sec?: number
      tokens_per_sec?: number
      total_tokens?: number
      process_rss_mb?: number
    }
  }
  browser_agent?: {
    active?: boolean
    has_live_page?: boolean
    last_url?: string
  }
  computer_agent?: {
    active?: boolean
    ocr_engine?: string
  }
}

export type Turn = {
  id: string
  role: 'user' | 'jarvis'
  text: string
  tools?: string[]
}

export type OrbitObject = {
  id: string
  src: string
  radius: number
  speed: number
  size: number
  tilt: number
  opacity: number
  phase: number
}

export type UiEffect = {
  kind: 'glitch' | 'pulse' | 'scan' | 'shake' | 'flash'
  at: number
}

export type UiState = {
  accent: string | null
  background: string | null
  palette: Partial<Record<Phase, string>>
  reactor: {
    color: string | null
    scale: number
    intensity: number
    spin: number
    style: 'ring' | 'sphere' | 'wire'
    visible: boolean
  }
  orbits: OrbitObject[]
  chrome: {
    systems: boolean
    transcript: boolean
    toolBadge: boolean
    suggestions: boolean
    brand: boolean
  }
  effect: UiEffect | null
}

export const UI_DEFAULTS: UiState = {
  accent: null,
  background: null,
  palette: {},
  reactor: { color: null, scale: 1, intensity: 1, spin: 1, style: 'ring', visible: true },
  orbits: [],
  chrome: { systems: true, transcript: true, toolBadge: true, suggestions: true, brand: true },
  effect: null,
}

export type UiPatch = {
  accent?: string | null
  background?: string | null
  palette?: Partial<Record<Phase, string>>
  reactor?: Partial<UiState['reactor']>
  chrome?: Partial<UiState['chrome']>
}

function defaultUi(): UiState {
  return {
    ...UI_DEFAULTS,
    palette: { ...UI_DEFAULTS.palette },
    reactor: { ...UI_DEFAULTS.reactor },
    orbits: [],
    chrome: { ...UI_DEFAULTS.chrome },
  }
}

function defined<T extends object>(patch: T | undefined): Partial<T> {
  if (!patch) return {}
  const out: Record<string, unknown> = {}
  for (const [key, value] of Object.entries(patch)) {
    if (value !== undefined) out[key] = value
  }
  return out as Partial<T>
}

const MAX_ORBITS = 8

type State = {
  phase: Phase
  level: number
  caption: string
  turns: Turn[]
  activeTool: string | null
  error: string | null
  connected: string[]
  voice: string
  gestures: boolean
  looking: string | null
  bootNote: string
  panels: Panel[]
  blades: Blade[]
  focusedBlade: string | null
  expandedBlade: string | null
  backendOnline: boolean
  pendingProfiles: ChromeProfileOption[] | null
  pendingApproval: PendingApprovalItem | null
  emergencyStopped: boolean
  devTask: DevTaskTelemetry | null
  phase7: Phase7State
  phase8Stats: Phase8Stats | null
  phase9: Phase9State | null
  phase10: Phase10State | null
  phase11: Phase11State | null
  ui: UiState

  setVoice: (v: string) => void
  setPendingProfiles: (p: ChromeProfileOption[] | null) => void
  setPendingApproval: (a: PendingApprovalItem | null) => void
  setEmergencyStopped: (active: boolean) => void
  setDevTask: (t: DevTaskTelemetry | null) => void
  setPhase7: (p7: Phase7State) => void
  setPhase8Stats: (p8: Phase8Stats | null) => void
  setPhase9: (p9: Phase9State | null) => void
  setPhase10: (p10: Phase10State | null) => void
  setPhase11: (p11: Phase11State | null) => void
  setBackendOnline: (on: boolean) => void
  setGestures: (on: boolean) => void
  setLooking: (why: string | null) => void
  setBootNote: (n: string) => void
  pushPanel: (p: Panel) => void
  clearPanels: () => void
  pushBlade: (b: Blade) => void
  closeBlade: (id: string) => void
  clearBlades: () => void
  focusBlade: (id: string | null) => void
  expandBlade: (id: string | null) => void
  setPhase: (p: Phase) => void
  setLevel: (l: number) => void
  setCaption: (c: string) => void
  setActiveTool: (t: string | null) => void
  setError: (e: string | null) => void
  setConnected: (c: string[]) => void
  pushTurn: (t: Turn) => void
  appendToLastTurn: (text: string) => void
  clearTurns: () => void

  applyUi: (patch: UiPatch) => void
  addOrbit: (o: OrbitObject) => void
  removeOrbit: (id: string) => void
  clearOrbits: () => void
  fireEffect: (kind: UiEffect['kind']) => void
  resetUi: () => void
  clearScreen: (what: 'all' | 'panels' | 'transcript') => void
}

export const useStore = create<State>((set) => ({
  phase: 'offline',
  level: 0,
  caption: '',
  turns: [],
  activeTool: null,
  error: null,
  connected: ['Core Reactor', 'Audio Subsystem', 'Hologram Array'],
  voice: 'Standard British',
  gestures: false,
  looking: null,
  panels: [],
  blades: [],
  focusedBlade: null,
  expandedBlade: null,
  backendOnline: false,
  pendingProfiles: null,
  pendingApproval: null,
  emergencyStopped: false,
  devTask: null,
  phase7: { servers: [], mcp_tools: [], skills: [] },
  phase8Stats: null,
  phase9: null,
  phase10: null,
  phase11: null,
  bootNote: '',
  ui: defaultUi(),

  setVoice: (voice) => set({ voice }),
  setPendingProfiles: (pendingProfiles) => set({ pendingProfiles }),
  setPendingApproval: (pendingApproval) => set({ pendingApproval }),
  setEmergencyStopped: (emergencyStopped) => set({ emergencyStopped }),
  setDevTask: (devTask) => set({ devTask }),
  setPhase7: (phase7) => set({ phase7 }),
  setPhase8Stats: (phase8Stats) => set({ phase8Stats }),
  setPhase9: (phase9) => set({ phase9 }),
  setPhase10: (phase10) => set({ phase10 }),
  setPhase11: (phase11) => set({ phase11 }),
  setBackendOnline: (backendOnline) => set({ backendOnline }),
  setGestures: (gestures) => set({ gestures }),
  setLooking: (looking) => set({ looking }),
  setBootNote: (bootNote) => set({ bootNote }),
  pushPanel: (panel) =>
    set((s) => {
      const next = [...s.panels, panel]
      if (next.length <= 3) return { panels: next }
      const keep: Panel[] = []
      for (let i = next.length - 1; i >= 0; i--) {
        if (keep.length < 3 || next[i].hold === 'sticky') keep.unshift(next[i])
      }
      return { panels: keep }
    }),
  clearPanels: () =>
    set((s) => ({ panels: s.panels.filter((p) => p.hold === 'sticky') })),

  pushBlade: (blade) =>
    set((s) => {
      const next = [...s.blades.filter((b) => b.id !== blade.id), blade].slice(-6)
      return { blades: next, focusedBlade: blade.id }
    }),
  closeBlade: (id) =>
    set((s) => ({
      blades: s.blades.filter((b) => b.id !== id),
      focusedBlade: s.focusedBlade === id ? null : s.focusedBlade,
      expandedBlade: s.expandedBlade === id ? null : s.expandedBlade,
    })),
  clearBlades: () =>
    set((s) => {
      const kept = s.blades.filter((b) => b.hold === 'sticky')
      const alive = new Set(kept.map((b) => b.id))
      return {
        blades: kept,
        focusedBlade: s.focusedBlade && alive.has(s.focusedBlade) ? s.focusedBlade : null,
        expandedBlade: s.expandedBlade && alive.has(s.expandedBlade) ? s.expandedBlade : null,
      }
    }),
  focusBlade: (focusedBlade) => set({ focusedBlade }),
  expandBlade: (expandedBlade) => set({ expandedBlade }),
  setPhase: (phase) => set({ phase }),
  setLevel: (level) => set({ level }),
  setCaption: (caption) => set({ caption }),
  setActiveTool: (activeTool) => set({ activeTool }),
  setError: (error) => set({ error }),
  setConnected: (connected) => set({ connected }),
  pushTurn: (turn) => set((s) => ({ turns: [...s.turns.slice(-40), turn] })),
  appendToLastTurn: (text) =>
    set((s) => {
      const turns = [...s.turns]
      const last = turns[turns.length - 1]
      if (!last || last.role !== 'jarvis') return {}
      turns[turns.length - 1] = { ...last, text: last.text + text }
      return { turns }
    }),
  clearTurns: () => set({ turns: [] }),

  applyUi: (patch) =>
    set((s) => ({
      ui: {
        ...s.ui,
        accent: patch.accent === undefined ? s.ui.accent : patch.accent,
        background: patch.background === undefined ? s.ui.background : patch.background,
        palette: { ...s.ui.palette, ...defined(patch.palette) },
        reactor: { ...s.ui.reactor, ...defined(patch.reactor) },
        chrome: { ...s.ui.chrome, ...defined(patch.chrome) },
      },
    })),
  addOrbit: (orbit) =>
    set((s) => {
      const known = s.ui.orbits.some((o) => o.id === orbit.id)
      const next = known
        ? s.ui.orbits.map((o) => (o.id === orbit.id ? orbit : o))
        : [...s.ui.orbits, orbit]
      return { ui: { ...s.ui, orbits: next.slice(-MAX_ORBITS) } }
    }),
  removeOrbit: (id) =>
    set((s) => ({ ui: { ...s.ui, orbits: s.ui.orbits.filter((o) => o.id !== id) } })),
  clearOrbits: () => set((s) => ({ ui: { ...s.ui, orbits: [] } })),
  fireEffect: (kind) =>
    set((s) => ({ ui: { ...s.ui, effect: { kind, at: Date.now() } } })),
  resetUi: () => set({ ui: defaultUi() }),
  clearScreen: (what) =>
    set((s) => {
      const panels = what === 'transcript' ? s.panels : []
      const turns = what === 'panels' ? s.turns : []
      const blades = what === 'transcript' ? s.blades : []
      const cleared = { panels, turns, blades, focusedBlade: null, expandedBlade: null }
      return what === 'all'
        ? { ...cleared, caption: '', activeTool: null }
        : cleared
    }),
}))

export const phaseColor: Record<Phase, string> = {
  offline: '#0d4a4a',
  boot: '#17b3b3',
  dormant: '#12908f',
  waking: '#5cf2ef',
  listening: '#19d8d2',
  thinking: '#f0a93c',
  tooling: '#a97bff',
  speaking: '#3ef2a8',
}

export function accentFor(phase: Phase, ui: UiState): string {
  return ui.accent ?? ui.palette[phase] ?? phaseColor[phase]
}
