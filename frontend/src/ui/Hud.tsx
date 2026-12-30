import { useEffect, useRef, useState, type FormEvent, type KeyboardEvent } from 'react'
import { AnimatePresence, motion, useReducedMotion } from 'framer-motion'
import {
  useStore,
  accentFor,
  type Phase,
  type ChromeProfileOption,
  type Phase8MemoryItem,
  type Phase8RagDoc,
  type Phase8RagHit,
  type Phase8TelemetrySummary,
  type Phase10State,
  type Phase11State,
} from '../store'
import { automationService } from '../services/automationService'
import { Suggestions } from './Suggestions'
import { BladeSweep, Blades } from './Blades'
import { Effects } from './Effects'
import { Pointer } from './Pointer'
import { GestureGuide } from './GestureGuide'
import { ConversationPanel } from './ConversationPanel'
import { AdvancedSettingsPanel } from './AdvancedSettingsPanel'
import { phase21Service, type ConnectivityMode } from '../services/phase21Service'

const statusText: Record<Phase, string> = {
  offline: 'OFFLINE',
  boot: 'INITIALISING',
  dormant: 'STANDBY — SAY “HEY JARVIS”',
  waking: 'ONLINE',
  listening: 'LISTENING',
  thinking: 'PROCESSING',
  tooling: 'ACCESSING SYSTEMS',
  speaking: 'RESPONDING',
}

function Corner({ at }: { at: 'tl' | 'tr' | 'bl' | 'br' }) {
  return <div className={`corner corner-${at}`} />
}

/* ------------------------------------------------------------------ decode */

const GLYPHS = '/\\|<>[]{}=+*#%&$0123456789ABCDEFGHJKLMNPQRSTUVWXYZ'
const GHOST = 22
const FRAME_MS = 42
const MIN_RATE = 110
const MAX_LAG_MS = 420

function scramble(s: string, seed: number) {
  let out = ''
  for (let i = 0; i < s.length; i++) {
    const c = s[i]
    if (c === ' ' || c === '\n' || c === '\t') {
      out += c
      continue
    }
    out += GLYPHS[(seed * 7919 + i * 104729 + c.charCodeAt(0)) % GLYPHS.length]
  }
  return out
}

function DecodeText({ text }: { text: string }) {
  const reduced = useReducedMotion()
  const settled = useRef(0)
  const raf = useRef(0)
  const latest = useRef(text)
  const [tick, bump] = useState(0)

  useEffect(() => {
    latest.current = text
    if (reduced) {
      settled.current = text.length
      return
    }
    if (raf.current || settled.current >= text.length) return

    let prev = performance.now()
    let painted = 0

    const step = (now: number) => {
      const dt = Math.min(now - prev, 120) / 1000
      prev = now

      const target = latest.current.length
      const rate = Math.max(MIN_RATE, (target - settled.current) / (MAX_LAG_MS / 1000))
      settled.current = Math.min(target, settled.current + rate * dt)

      if (now - painted >= FRAME_MS) {
        painted = now
        bump((n) => n + 1)
      }

      if (settled.current < latest.current.length) {
        raf.current = requestAnimationFrame(step)
      } else {
        raf.current = 0
        bump((n) => n + 1)
      }
    }
    raf.current = requestAnimationFrame(step)
  }, [text, reduced])

  useEffect(
    () => () => {
      if (raf.current) cancelAnimationFrame(raf.current)
      raf.current = 0
    },
    [],
  )

  const n = Math.floor(settled.current)
  if (reduced || n >= text.length) return <>{text}</>

  return (
    <>
      {text.slice(0, n)}
      <span className="decode-ghost">{scramble(text.slice(n, n + GHOST), tick)}</span>
      <span className="decode-veil">{text.slice(n + GHOST)}</span>
    </>
  )
}

/* --------------------------------------------------------------------- hud */

export interface HudProps {
  onSendMessage?: (text: string, source?: 'voice' | 'text') => void
  onInterrupt?: () => void
  onApprovalDecision?: (id: string, decision: 'approve' | 'deny', always?: boolean) => void
  onToggleEmergencyStop?: () => void
  onCancelDevTask?: (taskId?: string) => void
  onDisconnectMcp?: (name: string) => void
  onToggleSkill?: (name: string, enabled: boolean) => void
  onRunSkill?: (name: string) => void
  onCycleExecutionMode?: () => void
  onSetExecutionMode?: (mode: 'autonomous' | 'guide' | 'preview') => void
  onToggleIdentity?: () => void
  onToggleOrb?: () => void
  onToggleMic?: () => void
  onAttachPdf?: (file: File) => void
  onRemoveAttachedDoc?: (docId: string) => void
}

export function Hud({
  onSendMessage,
  onInterrupt,
  onApprovalDecision,
  onToggleEmergencyStop,
  onCancelDevTask,
  onDisconnectMcp,
  onToggleSkill,
  onRunSkill,
  onSetExecutionMode,
  onToggleIdentity,
  onToggleOrb,
  onToggleMic,
  onAttachPdf,
  onRemoveAttachedDoc,
}: HudProps) {
  const phase = useStore((s) => s.phase)
  const caption = useStore((s) => s.caption)
  const turns = useStore((s) => s.turns)
  const activeTool = useStore((s) => s.activeTool)
  const connected = useStore((s) => s.connected)
  const error = useStore((s) => s.error)
  const level = useStore((s) => s.level)
  const voice = useStore((s) => s.voice)
  const bootNote = useStore((s) => s.bootNote)
  const gestures = useStore((s) => s.gestures)
  const looking = useStore((s) => s.looking)
  const ui = useStore((s) => s.ui)
  const clearTurns = useStore((s) => s.clearTurns)
  const backendOnline = useStore((s) => s.backendOnline)
  const pendingProfiles = useStore((s) => s.pendingProfiles)
  const setPendingProfiles = useStore((s) => s.setPendingProfiles)
  const pendingApproval = useStore((s) => s.pendingApproval)
  const emergencyStopped = useStore((s) => s.emergencyStopped)
  const devTask = useStore((s) => s.devTask)
  const setDevTask = useStore((s) => s.setDevTask)
  const phase7 = useStore((s) => s.phase7)
  const phase8Stats = useStore((s) => s.phase8Stats)
  const setPhase8Stats = useStore((s) => s.setPhase8Stats)
  const phase9 = useStore((s) => s.phase9)
  const setPhase9 = useStore((s) => s.setPhase9)
  const phase10 = useStore((s) => s.phase10)
  const setPhase10 = useStore((s) => s.setPhase10)
  const phase11 = useStore((s) => s.phase11)
  const setPhase11 = useStore((s) => s.setPhase11)
  const executionMode = useStore((s) => s.executionMode)
  const identity = useStore((s) => s.identity)
  const internetOnline = useStore((s) => s.internetOnline)
  const connectivityMode = useStore((s) => s.connectivityMode)
  const setConnectivityMode = useStore((s) => s.setConnectivityMode)
  const chatOpen = useStore((s) => s.chatOpen)
  const setChatOpen = useStore((s) => s.setChatOpen)
  const orbRunning = useStore((s) => s.orbRunning)
  const attachedDocs = useStore((s) => s.attachedDocs)
  const micStreaming = useStore((s) => s.micStreaming)
  const partialTranscript = useStore((s) => s.partialTranscript)
  const speculativeBadge = useStore((s) => s.speculativeBadge)
  const btAudioWarning = useStore((s) => s.btAudioWarning)

  const [inputText, setInputText] = useState('')
  const pdfInputRef = useRef<HTMLInputElement>(null)
  const [showAdvanced, setShowAdvanced] = useState(false)
  const [showPhase7, setShowPhase7] = useState(false)
  const [showPhase8, setShowPhase8] = useState(false)
  const [showPhase9, setShowPhase9] = useState(false)
  const [showPhase10, setShowPhase10] = useState(false)
  const [p8Tab, setP8Tab] = useState<'memory' | 'rag' | 'telemetry'>('memory')
  const [p9Tab, setP9Tab] = useState<'jobs' | 'research' | 'proactive'>('jobs')
  const [p10Tab, setP10Tab] = useState<'routing' | 'offline' | 'startup'>('routing')
  const [p10TestQuery, setP10TestQuery] = useState('')
  const [p10RoutePreview, setP10RoutePreview] = useState<string>('')
  const [p10StatusMsg, setP10StatusMsg] = useState<string>('')
  const [memItems, setMemItems] = useState<Phase8MemoryItem[]>([])
  const [memQuery, setMemQuery] = useState('')
  const [newKey, setNewKey] = useState('')
  const [newVal, setNewVal] = useState('')
  const [editingMemId, setEditingMemId] = useState<number | null>(null)
  const [editingMemVal, setEditingMemVal] = useState('')
  const [ragDocs, setRagDocs] = useState<Phase8RagDoc[]>([])
  const [ragIndexInput, setRagIndexInput] = useState('')
  const [ragCloudApproved, setRagCloudApproved] = useState(false)
  const [ragSearchInput, setRagSearchInput] = useState('')
  const [ragHits, setRagHits] = useState<Phase8RagHit[]>([])
  const [ragMsg, setRagMsg] = useState('')
  const [p8Telemetry, setP8Telemetry] = useState<Phase8TelemetrySummary | null>(null)
  const [p9JobName, setP9JobName] = useState('')
  const [p9JobSchedule, setP9JobSchedule] = useState('every 30 minutes')
  const [p9ResearchTopic, setP9ResearchTopic] = useState('')
  const [p9StatusMsg, setP9StatusMsg] = useState('')
  const [p9MonName, setP9MonName] = useState('')
  const [p9MonUrl, setP9MonUrl] = useState('')
  const inputRef = useRef<HTMLInputElement>(null)

  const refreshPhase9Drawer = async () => {
    const p9 = await automationService.getPhase9Status()
    if (p9) setPhase9(p9)
  }

  useEffect(() => {
    if (!showPhase9) return
    void refreshPhase9Drawer()
  }, [showPhase9])

  const refreshPhase10Drawer = async () => {
    const [p10, p11]: [Phase10State | null, Phase11State | null] = await Promise.all([
      automationService.getPhase10Status(),
      automationService.getPhase11Status(),
    ])
    if (p10) setPhase10(p10)
    if (p11) setPhase11(p11)
  }

  useEffect(() => {
    if (!showPhase10) return
    void refreshPhase10Drawer()
  }, [showPhase10])

  const refreshPhase8Drawer = async (qOverride?: string) => {
    const q = qOverride !== undefined ? qOverride : memQuery
    const [mem, docs, tel] = await Promise.all([
      automationService.getPhase8Memory(q),
      automationService.listPhase8RagDocs(),
      automationService.getPhase8Telemetry(),
    ])
    if (mem) setMemItems(mem.memories)
    setRagDocs(docs)
    if (tel) setP8Telemetry(tel)
    setPhase8Stats({
      memoryCount: q.trim() ? (phase8Stats?.memoryCount ?? mem?.count ?? 0) : (mem?.count ?? 0),
      docCount: docs.length,
      totalTokens: tel?.totals?.total_tokens ?? phase8Stats?.totalTokens ?? 0,
      traces: tel?.totals?.traces ?? phase8Stats?.traces ?? 0,
      avgLatencyMs: tel?.totals?.avg_latency_ms ?? phase8Stats?.avgLatencyMs ?? 0,
    })
  }

  useEffect(() => {
    if (!showPhase8) return
    void refreshPhase8Drawer()
  }, [showPhase8])

  const colour = accentFor(phase, ui, identity)
  const isUltron = identity === 'ultron'

  const handleSelectProfile = (profile: ChromeProfileOption) => {
    setPendingProfiles(null)
    onSendMessage?.(profile.name)
  }

  const handleCancelProfile = () => {
    setPendingProfiles(null)
    onSendMessage?.('cancel')
  }

  const displayStatus = (): string => {
    if (phase === 'offline') return 'OFFLINE'
    if (!backendOnline) return 'DISCONNECTED — RECONNECTING'
    if (phase === 'dormant') return isUltron ? 'STANDBY — HEY ULTRON' : 'STANDBY — HEY JARVIS'
    return statusText[phase] || 'ONLINE'
  }

  useEffect(() => {
    const root = document.documentElement
    if (ui.background) root.style.setProperty('--bg', ui.background)
    else root.style.removeProperty('--bg')
  }, [ui.background])

  const handleSubmit = (e?: FormEvent) => {
    e?.preventDefault()
    const trimmed = inputText.trim()
    if (!trimmed || phase === 'offline' || phase === 'boot') return
    setInputText('')
    onSendMessage?.(trimmed, 'text')
  }

  const handleSetMode = async (mode: ConnectivityMode) => {
    setConnectivityMode(mode)
    const res = await phase21Service.setConnectivityMode(mode)
    if (res?.connectivity) {
      setConnectivityMode(res.connectivity.override)
      useStore.getState().setInternetOnline(res.connectivity.internet_online)
    }
  }

  const handleKeyDown = (e: KeyboardEvent<HTMLInputElement>) => {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault()
      handleSubmit()
    }
  }

  const isBusy = phase === 'thinking' || phase === 'speaking' || phase === 'tooling'

  return (
    <div className="hud" style={{ ['--accent' as string]: colour }}>
      <BladeSweep />

      <Corner at="tl" />
      <Corner at="tr" />
      <Corner at="bl" />
      <Corner at="br" />

      <header className="hud-top">
        {ui.chrome.brand && (
          <div className="brand">
            <span className="brand-mark">{isUltron ? 'U.L.T.R.O.N.' : 'J.A.R.V.I.S.'}</span>
            <span className="brand-sub">
              {isUltron ? 'Unified Tactical Reasoning Node' : 'Just A Rather Very Intelligent System'}
            </span>
          </div>
        )}

        <div className="status">
          <span className={`dot ${!backendOnline && phase !== 'offline' ? 'dot-disconnected' : ''}`} />
          <span className="status-text">
            {emergencyStopped ? 'EMERGENCY STOP ACTIVE' : displayStatus()}
          </span>
          {phase !== 'offline' && phase !== 'boot' && (
            <>
              <div className="mode-seg" role="group" aria-label="Intelligence Mode">
                {(
                  [
                    ['auto', 'AUTO', 'Automatic smart local/cloud routing with internet recovery'],
                    ['online', 'ON', 'Prefer free cloud providers with local fallback'],
                    ['offline', 'OFF', 'Strict local Qwen offline mode (zero cloud calls; JARVIS orb turns red)'],
                  ] as [ConnectivityMode, string, string][]
                ).map(([m, label, tip]) => (
                  <button
                    key={m}
                    type="button"
                    className={`mode-seg-btn ${connectivityMode === m ? (m === 'offline' ? 'mode-seg-off' : 'mode-seg-on') : ''}`}
                    onClick={() => void handleSetMode(m)}
                    title={tip}
                  >
                    {label}
                  </button>
                ))}
              </div>
              {onToggleIdentity && (
                <button
                  type="button"
                  className={`mcp-pill identity-pill ${isUltron ? 'identity-ultron' : 'identity-jarvis'}`}
                  onClick={onToggleIdentity}
                  title={`Switch identity (currently ${identity.toUpperCase()} — click or say 'switch to ${isUltron ? 'JARVIS' : 'ULTRON'}')`}
                >
                  {isUltron ? 'ULTRON' : 'JARVIS'}
                </button>
              )}
              {onToggleOrb && (
                <button
                  type="button"
                  className={`mcp-pill ${orbRunning ? 'mcp-pill-open' : ''}`}
                  onClick={onToggleOrb}
                  title="Toggle Floating Windows Desktop Orb (always-on-top, zero focus steal, no duplicate mic)"
                >
                  ORB
                </button>
              )}
              <button
                type="button"
                className={`mcp-pill ${chatOpen ? 'mcp-pill-open' : ''}`}
                onClick={() => setChatOpen(!chatOpen)}
                title="Show or hide the scrollable right-side Conversation Panel"
              >
                CHAT
              </button>
              <button
                type="button"
                className={`mcp-pill ${showAdvanced ? 'mcp-pill-open' : ''}`}
                onClick={() => {
                  setShowPhase7(false)
                  setShowPhase8(false)
                  setShowPhase9(false)
                  setShowPhase10(false)
                  setShowAdvanced((v) => !v)
                }}
                title="Open Advanced Settings (Audio/Bluetooth, Performance, Providers, MCP, Memory, Jobs, Routing & Logs)"
              >
                SETTINGS
              </button>
              {micStreaming && (
                <span className="mcp-pill mic-live-pill" title="Microphone is actively streaming 16kHz PCM audio">
                  MIC LIVE
                </span>
              )}
              {btAudioWarning && (
                <span className="mcp-pill bt-warn-pill" title={btAudioWarning}>
                  BT:A2DP-SAFE
                </span>
              )}
            </>
          )}
          {phase !== 'offline' && phase !== 'boot' && onToggleEmergencyStop && (
            <button
              type="button"
              className={`estop-pill ${emergencyStopped ? 'estop-active' : ''}`}
              onClick={onToggleEmergencyStop}
              title={emergencyStopped ? 'Reset Emergency Stop' : 'Engage Emergency Stop (halts all tools immediately)'}
            >
              {emergencyStopped ? 'RESET E-STOP' : 'E-STOP'}
            </button>
          )}
        </div>
      </header>

      {/* Phase 21: Collapsible Advanced Settings & Diagnostics Panel */}
      <AnimatePresence>
        {showAdvanced && phase !== 'offline' && (
          <motion.div
            initial={{ opacity: 0, y: -10 }}
            animate={{ opacity: 1, y: 0 }}
            exit={{ opacity: 0, y: -10 }}
            transition={{ duration: 0.16 }}
          >
            <AdvancedSettingsPanel
              onClose={() => setShowAdvanced(false)}
              onOpenMcp={() => {
                setShowAdvanced(false)
                setShowPhase7(true)
              }}
              onOpenMemory={() => {
                setShowAdvanced(false)
                setShowPhase8(true)
              }}
              onOpenJobs={() => {
                setShowAdvanced(false)
                setShowPhase9(true)
              }}
              onOpenRouting={() => {
                setShowAdvanced(false)
                setShowPhase10(true)
              }}
              onSetExecutionMode={onSetExecutionMode}
            />
          </motion.div>
        )}
      </AnimatePresence>

      {/* Phase 21/22: Right-Side Scrollable Conversation Panel with Docked Input & Mic */}
      {phase !== 'offline' && phase !== 'boot' && chatOpen && (
        <ConversationPanel
          onClose={() => setChatOpen(false)}
          onSendMessage={onSendMessage}
          onInterrupt={onInterrupt}
          onAttachPdf={onAttachPdf}
          onRemoveAttachedDoc={onRemoveAttachedDoc}
          onToggleMic={onToggleMic}
        />
      )}

      {/* Phase 7: Collapsible MCP Servers, Dynamic Tools & Skills Drawer */}
      <AnimatePresence>
        {showPhase7 && phase !== 'offline' && (
          <motion.div
            className="phase7-drawer"
            initial={{ opacity: 0, y: -10 }}
            animate={{ opacity: 1, y: 0 }}
            exit={{ opacity: 0, y: -10 }}
            transition={{ duration: 0.18 }}
          >
            <div className="phase7-header">
              <span>MCP &amp; DYNAMIC SKILLS MATRIX</span>
              <button type="button" className="dev-dismiss-btn" onClick={() => setShowPhase7(false)}>
                CLOSE
              </button>
            </div>

            <div className="phase7-sec">
              <div className="phase7-sec-title">MCP SERVERS ({phase7.servers.length})</div>
              {phase7.servers.length === 0 ? (
                <div className="phase7-empty">No external MCP servers connected.</div>
              ) : (
                phase7.servers.map((srv) => (
                  <div key={srv.name} className="phase7-row">
                    <div>
                      <span className={`phase7-dot ${srv.connected ? 'on' : 'off'}`} />
                      <strong>{srv.name}</strong> ({srv.transport} · {srv.tool_count} tools)
                    </div>
                    {srv.connected && (
                      <button
                        type="button"
                        className="dev-dismiss-btn"
                        onClick={() => onDisconnectMcp?.(srv.name)}
                      >
                        DISCONNECT
                      </button>
                    )}
                  </div>
                ))
              )}
            </div>

            {phase7.mcp_tools.length > 0 && (
              <div className="phase7-sec">
                <div className="phase7-sec-title">DISCOVERED MCP TOOLS ({phase7.mcp_tools.length})</div>
                <div className="dev-files-row">
                  {phase7.mcp_tools.slice(0, 10).map((t) => (
                    <span key={t.canonical_name} className="dev-file-chip" title={t.description}>
                      {t.server_name}.{t.tool_name}
                    </span>
                  ))}
                </div>
              </div>
            )}

            <div className="phase7-sec">
              <div className="phase7-sec-title">REUSABLE SKILLS ({phase7.skills.length})</div>
              {phase7.skills.length === 0 ? (
                <div className="phase7-empty">No skills loaded.</div>
              ) : (
                phase7.skills.map((sk) => (
                  <div key={sk.name} className="phase7-row">
                    <div title={sk.description}>
                      <strong>{sk.name}</strong>{' '}
                      <span className="phase7-tier">[{sk.trust_tier}{sk.scripts_disabled ? ' · scripts off' : ''}]</span>
                    </div>
                    <div className="phase7-row-btns">
                      <button
                        type="button"
                        className="dev-dismiss-btn"
                        onClick={() => onToggleSkill?.(sk.name, !sk.enabled)}
                      >
                        {sk.enabled ? 'DISABLE' : 'ENABLE'}
                      </button>
                      {sk.enabled && (
                        <button
                          type="button"
                          className="dev-dismiss-btn"
                          onClick={() => onRunSkill?.(sk.name)}
                        >
                          RUN
                        </button>
                      )}
                    </div>
                  </div>
                ))
              )}
            </div>
          </motion.div>
        )}
      </AnimatePresence>

      {/* Phase 8: Collapsible Memory, Hybrid RAG & Telemetry Matrix */}
      <AnimatePresence>
        {showPhase8 && phase !== 'offline' && (
          <motion.div
            className="phase7-drawer"
            initial={{ opacity: 0, y: -10 }}
            animate={{ opacity: 1, y: 0 }}
            exit={{ opacity: 0, y: -10 }}
            transition={{ duration: 0.18 }}
          >
            <div className="phase7-header">
              <span>MEMORY · HYBRID RAG · TELEMETRY</span>
              <div className="phase7-row-btns">
                {(['memory', 'rag', 'telemetry'] as const).map((tab) => (
                  <button
                    key={tab}
                    type="button"
                    className="dev-dismiss-btn"
                    style={p8Tab === tab ? { borderColor: colour, color: colour } : undefined}
                    onClick={() => setP8Tab(tab)}
                  >
                    {tab.toUpperCase()}
                  </button>
                ))}
                <button type="button" className="dev-dismiss-btn" onClick={() => setShowPhase8(false)}>
                  CLOSE
                </button>
              </div>
            </div>

            {p8Tab === 'memory' && (
              <div className="phase7-sec">
                <div className="phase7-row" style={{ gap: 6, marginBottom: 8 }}>
                  <input
                    className="text-input"
                    style={{ flex: 1, padding: '4px 8px', fontSize: 11 }}
                    placeholder="Search memories (FTS5 BM25)..."
                    value={memQuery}
                    onChange={(e) => {
                      const q = e.target.value
                      setMemQuery(q)
                      void refreshPhase8Drawer(q)
                    }}
                  />
                </div>
                <div className="phase7-row" style={{ gap: 6, marginBottom: 8 }}>
                  <input
                    className="text-input"
                    style={{ width: '36%', padding: '4px 8px', fontSize: 11 }}
                    placeholder="Key (e.g. stack)"
                    value={newKey}
                    onChange={(e) => setNewKey(e.target.value)}
                  />
                  <input
                    className="text-input"
                    style={{ flex: 1, padding: '4px 8px', fontSize: 11 }}
                    placeholder="Value..."
                    value={newVal}
                    onChange={(e) => setNewVal(e.target.value)}
                  />
                  <button
                    type="button"
                    className="dev-dismiss-btn"
                    onClick={() => {
                      if (!newKey.trim() || !newVal.trim()) return
                      void automationService.savePhase8Memory('info', newKey.trim(), newVal.trim()).then(() => {
                        setNewKey('')
                        setNewVal('')
                        void refreshPhase8Drawer()
                      })
                    }}
                  >
                    ADD
                  </button>
                </div>
                {memItems.length === 0 ? (
                  <div className="phase7-empty">No matching persistent memories.</div>
                ) : (
                  memItems.slice(0, 12).map((m) => (
                    <div key={m.id} className="phase7-row" style={{ alignItems: 'center' }}>
                      <div style={{ flex: 1, minWidth: 0 }}>
                        <strong>{m.key}</strong>{' '}
                        <span className="phase7-tier">[{m.category}{m.trust ? ` · ${m.trust}` : ''}]</span>
                        {editingMemId === m.id ? (
                          <div style={{ display: 'flex', gap: 4, marginTop: 4 }}>
                            <input
                              className="text-input"
                              style={{ flex: 1, padding: '2px 6px', fontSize: 11 }}
                              value={editingMemVal}
                              onChange={(e) => setEditingMemVal(e.target.value)}
                            />
                            <button
                              type="button"
                              className="dev-dismiss-btn"
                              onClick={() => {
                                void automationService.updatePhase8Memory(m.id, editingMemVal).then(() => {
                                  setEditingMemId(null)
                                  void refreshPhase8Drawer()
                                })
                              }}
                            >
                              SAVE
                            </button>
                          </div>
                        ) : (
                          <div style={{ fontSize: 11, opacity: 0.85, wordBreak: 'break-word' }}>{m.value}</div>
                        )}
                      </div>
                      <div className="phase7-row-btns">
                        <button
                          type="button"
                          className="dev-dismiss-btn"
                          onClick={() => {
                            setEditingMemId(m.id)
                            setEditingMemVal(m.value)
                          }}
                        >
                          EDIT
                        </button>
                        <button
                          type="button"
                          className="dev-dismiss-btn"
                          onClick={() => void automationService.deletePhase8Memory(m.id).then(() => refreshPhase8Drawer())}
                        >
                          DEL
                        </button>
                      </div>
                    </div>
                  ))
                )}
              </div>
            )}

            {p8Tab === 'rag' && (
              <div className="phase7-sec">
                <div className="phase7-row" style={{ gap: 6, marginBottom: 6 }}>
                  <input
                    className="text-input"
                    style={{ flex: 1, padding: '4px 8px', fontSize: 11 }}
                    placeholder="Approved folder or file path to index..."
                    value={ragIndexInput}
                    onChange={(e) => setRagIndexInput(e.target.value)}
                  />
                  <button
                    type="button"
                    className="dev-dismiss-btn"
                    onClick={() => {
                      if (!ragIndexInput.trim()) return
                      setRagMsg('Indexing...')
                      void automationService.indexPhase8Rag(ragIndexInput.trim(), ragCloudApproved).then((r) => {
                        setRagMsg(
                          r.success
                            ? `Indexed ${r.indexed_docs ?? 0} doc(s) [${r.retrieval_mode || 'fts5'}]`
                            : (r.error || r.detail || 'Blocked'),
                        )
                        void refreshPhase8Drawer()
                      })
                    }}
                  >
                    INDEX
                  </button>
                </div>
                <label className="phase7-row" style={{ gap: 6, fontSize: 10, justifyContent: 'flex-start', cursor: 'pointer', marginBottom: 6 }}>
                  <input
                    type="checkbox"
                    checked={ragCloudApproved}
                    onChange={(e) => setRagCloudApproved(e.target.checked)}
                  />
                  <span>Approve Cloud Embeddings (non-sensitive only; unchecked = Local FTS5)</span>
                </label>
                {ragMsg && <div className="phase7-empty">{ragMsg}</div>}
                <div className="phase7-row" style={{ gap: 6, marginBottom: 8 }}>
                  <input
                    className="text-input"
                    style={{ flex: 1, padding: '4px 8px', fontSize: 11 }}
                    placeholder="Search indexed knowledge (FTS5 + Vector RRF)..."
                    value={ragSearchInput}
                    onChange={(e) => setRagSearchInput(e.target.value)}
                  />
                  <button
                    type="button"
                    className="dev-dismiss-btn"
                    onClick={() => {
                      if (!ragSearchInput.trim()) return
                      void automationService.searchPhase8Rag(ragSearchInput.trim()).then(setRagHits)
                    }}
                  >
                    SEARCH
                  </button>
                </div>
                {ragHits.map((h) => (
                  <div key={h.id} className="phase7-row" style={{ flexDirection: 'column', alignItems: 'flex-start' }}>
                    <span className="phase7-tier">[{h.citation} · RRF {h.score}]</span>
                    <div style={{ fontSize: 11, opacity: 0.85 }}>{h.content.slice(0, 180)}</div>
                  </div>
                ))}
                <div className="phase7-sec-title" style={{ marginTop: 8 }}>INDEXED DOCUMENTS ({ragDocs.length})</div>
                {ragDocs.slice(0, 8).map((d) => (
                  <div key={d.doc_id} className="phase7-row">
                    <span title={d.path}>{d.name} ({d.chunk_count} chunks)</span>
                    <button
                      type="button"
                      className="dev-dismiss-btn"
                      onClick={() => void automationService.deletePhase8RagDoc(d.doc_id).then(() => refreshPhase8Drawer())}
                    >
                      REMOVE
                    </button>
                  </div>
                ))}
              </div>
            )}

            {p8Tab === 'telemetry' && (
              <div className="phase7-sec">
                <div className="phase7-sec-title">
                  TOKENS: {(p8Telemetry?.totals?.total_tokens ?? 0).toLocaleString()} (IN{' '}
                  {(p8Telemetry?.totals?.prompt_tokens ?? 0).toLocaleString()} / OUT{' '}
                  {(p8Telemetry?.totals?.completion_tokens ?? 0).toLocaleString()}) · AVG{' '}
                  {(p8Telemetry?.totals?.avg_latency_ms ?? 0).toFixed(0)}ms · RETRIES{' '}
                  {p8Telemetry?.totals?.retries ?? 0}
                </div>
                {p8Telemetry?.models?.slice(0, 5).map((m) => (
                  <div key={`${m.provider}-${m.model_name}`} className="phase7-row">
                    <span>{m.model_name} ({m.provider})</span>
                    <span>{m.calls} calls · {m.total_tokens.toLocaleString()} tok</span>
                  </div>
                ))}
                {p8Telemetry?.tools && p8Telemetry.tools.length > 0 && (
                  <>
                    <div className="phase7-sec-title" style={{ marginTop: 8 }}>TOOL EXECUTION STATS</div>
                    {p8Telemetry.tools.slice(0, 6).map((t) => (
                      <div key={t.name} className="phase7-row">
                        <span>{t.name}</span>
                        <span>{t.ok_count}/{t.calls} ok · {t.avg_latency_ms.toFixed(0)}ms</span>
                      </div>
                    ))}
                  </>
                )}
                {p8Telemetry?.recent_traces && p8Telemetry.recent_traces.length > 0 && (
                  <>
                    <div className="phase7-sec-title" style={{ marginTop: 8 }}>RECENT TRACES</div>
                    {p8Telemetry.recent_traces.slice(0, 5).map((tr) => (
                      <div key={tr.trace_id} className="phase7-row">
                        <span title={tr.query}>{tr.source}: {tr.query.slice(0, 34)}</span>
                        <span>{tr.status} · {tr.total_tokens}t</span>
                      </div>
                    ))}
                  </>
                )}
              </div>
            )}
          </motion.div>
        )}
      </AnimatePresence>

      {/* Phase 9: Collapsible Persistent Agents, Scheduler, Deep Research & Proactive Drawer */}
      <AnimatePresence>
        {showPhase9 && phase !== 'offline' && (
          <motion.div
            className="phase7-drawer"
            initial={{ opacity: 0, y: -10 }}
            animate={{ opacity: 1, y: 0 }}
            exit={{ opacity: 0, y: -10 }}
            transition={{ duration: 0.18 }}
          >
            <div className="phase7-header">
              <span>AGENTS · SCHEDULER · RESEARCH</span>
              <div className="phase7-row-btns">
                {(['jobs', 'research', 'proactive'] as const).map((tab) => (
                  <button
                    key={tab}
                    type="button"
                    className="dev-dismiss-btn"
                    style={p9Tab === tab ? { borderColor: colour, color: colour } : undefined}
                    onClick={() => setP9Tab(tab)}
                  >
                    {tab.toUpperCase()}
                  </button>
                ))}
                <button type="button" className="dev-dismiss-btn" onClick={() => setShowPhase9(false)}>
                  CLOSE
                </button>
              </div>
            </div>

            {p9StatusMsg && <div className="phase7-empty">{p9StatusMsg}</div>}

            {p9Tab === 'jobs' && (
              <div className="phase7-sec">
                <div className="phase7-row" style={{ gap: 6, marginBottom: 6 }}>
                  <input
                    className="text-input"
                    style={{ flex: 1, padding: '4px 6px', fontSize: 11 }}
                    placeholder="Reminder / job name..."
                    value={p9JobName}
                    onChange={(e) => setP9JobName(e.target.value)}
                  />
                  <input
                    className="text-input"
                    style={{ width: '38%', padding: '4px 6px', fontSize: 11 }}
                    placeholder="every 30 minutes"
                    value={p9JobSchedule}
                    onChange={(e) => setP9JobSchedule(e.target.value)}
                  />
                  <button
                    type="button"
                    className="dev-dismiss-btn"
                    disabled={emergencyStopped}
                    onClick={() => {
                      if (!p9JobName.trim()) return
                      void automationService.schedulePhase9Job(p9JobName.trim(), p9JobSchedule.trim() || 'in 1 minute', 'reminder', { title: p9JobName.trim() }).then((r) => {
                        setP9JobName('')
                        setP9StatusMsg(r.speech_response || r.error || r.detail || 'Scheduled')
                        void refreshPhase9Drawer()
                      })
                    }}
                  >
                    ADD
                  </button>
                </div>

                <div className="phase7-sec-title">
                  ACTIVE AGENTS ({phase9?.active_agents?.length ?? 0}) · SCHEDULED JOBS ({phase9?.scheduler?.jobs?.length ?? 0})
                </div>
                {(phase9?.scheduler?.jobs?.length ?? 0) === 0 ? (
                  <div className="phase7-empty">No scheduled persistent tasks yet.</div>
                ) : (
                  phase9?.scheduler?.jobs?.slice(0, 8).map((j) => (
                    <div key={j.id} className="phase7-row">
                      <div style={{ flex: 1, minWidth: 0 }}>
                        <strong>{j.name}</strong>{' '}
                        <span className="phase7-tier">[{j.status} · {j.schedule_kind} · runs:{j.run_count}]</span>
                      </div>
                      <div className="phase7-row-btns">
                        {j.status === 'active' && (
                          <button type="button" className="dev-dismiss-btn" onClick={() => void automationService.controlPhase9Job(j.id, 'pause').then(() => refreshPhase9Drawer())}>PAUSE</button>
                        )}
                        {j.status === 'paused' && (
                          <button type="button" className="dev-dismiss-btn" onClick={() => void automationService.controlPhase9Job(j.id, 'resume').then(() => refreshPhase9Drawer())}>RESUME</button>
                        )}
                        {j.status !== 'cancelled' && (
                          <button type="button" className="dev-dismiss-btn" onClick={() => void automationService.controlPhase9Job(j.id, 'cancel').then(() => refreshPhase9Drawer())}>CANCEL</button>
                        )}
                      </div>
                    </div>
                  ))
                )}

                {(phase9?.scheduler?.checkpoints?.length ?? 0) > 0 && (
                  <>
                    <div className="phase7-sec-title" style={{ marginTop: 6 }}>PERSISTENT CHECKPOINTS</div>
                    {phase9?.scheduler?.checkpoints?.slice(0, 5).map((cp) => (
                      <div key={cp.task_id} className="phase7-row">
                        <div style={{ flex: 1, minWidth: 0 }}>
                          <strong>{cp.title}</strong>{' '}
                          <span className="phase7-tier">[{cp.status} · {cp.current_step_index}/{cp.total_steps}]</span>
                        </div>
                        <div className="phase7-row-btns">
                          {cp.status === 'running' && (
                            <button type="button" className="dev-dismiss-btn" onClick={() => void automationService.controlPhase9Checkpoint(cp.task_id, 'pause').then(() => refreshPhase9Drawer())}>PAUSE</button>
                          )}
                          {cp.status === 'paused' && (
                            <button type="button" className="dev-dismiss-btn" onClick={() => void automationService.controlPhase9Checkpoint(cp.task_id, 'resume').then(() => refreshPhase9Drawer())}>RESUME</button>
                          )}
                          {cp.status !== 'cancelled' && cp.status !== 'completed' && (
                            <button type="button" className="dev-dismiss-btn" onClick={() => void automationService.controlPhase9Checkpoint(cp.task_id, 'cancel').then(() => refreshPhase9Drawer())}>CANCEL</button>
                          )}
                        </div>
                      </div>
                    ))}
                  </>
                )}
              </div>
            )}

            {p9Tab === 'research' && (
              <div className="phase7-sec">
                <div className="phase7-row" style={{ gap: 6, marginBottom: 6 }}>
                  <input
                    className="text-input"
                    style={{ flex: 1, padding: '4px 6px', fontSize: 11 }}
                    placeholder="Deep research topic..."
                    value={p9ResearchTopic}
                    onChange={(e) => setP9ResearchTopic(e.target.value)}
                  />
                  <button
                    type="button"
                    className="dev-dismiss-btn"
                    disabled={emergencyStopped}
                    onClick={() => {
                      if (!p9ResearchTopic.trim()) return
                      setP9StatusMsg('Running multi-source deep research...')
                      void automationService.runPhase9Research(p9ResearchTopic.trim(), false).then((r) => {
                        setP9ResearchTopic('')
                        setP9StatusMsg(r.summary || r.detail || 'Research complete')
                        void refreshPhase9Drawer()
                      })
                    }}
                  >
                    RESEARCH
                  </button>
                </div>
                <div className="phase7-sec-title">RESEARCH REPORTS ({phase9?.research_reports?.length ?? 0})</div>
                {(phase9?.research_reports?.length ?? 0) === 0 ? (
                  <div className="phase7-empty">No research reports yet.</div>
                ) : (
                  phase9?.research_reports?.slice(0, 6).map((rep) => (
                    <div key={rep.report_id} className="phase7-row" style={{ alignItems: 'flex-start' }}>
                      <div style={{ flex: 1, minWidth: 0 }}>
                        <strong>{rep.topic.slice(0, 46)}</strong>{' '}
                        <span className="phase7-tier">[{rep.source_count} sources]</span>
                        <div style={{ fontSize: 10, opacity: 0.85 }}>{rep.summary.slice(0, 140)}</div>
                      </div>
                      <button
                        type="button"
                        className="dev-dismiss-btn"
                        onClick={() => void automationService.exportPhase9ResearchPdf(rep.report_id).then((r) => {
                          setP9StatusMsg(r.pdf_path ? `PDF saved: ${r.pdf_path}` : 'PDF export failed')
                          void refreshPhase9Drawer()
                        })}
                      >
                        PDF
                      </button>
                    </div>
                  ))
                )}
              </div>
            )}

            {p9Tab === 'proactive' && (
              <div className="phase7-sec">
                <div className="phase7-row" style={{ justifyContent: 'space-between' }}>
                  <span>
                    QUIET HOURS ({phase9?.proactive_config?.quiet_hours?.start ?? '22:00'}–{phase9?.proactive_config?.quiet_hours?.end ?? '07:00'})
                  </span>
                  <div className="phase7-row-btns">
                    <button
                      type="button"
                      className="dev-dismiss-btn"
                      onClick={() => {
                        const qh = phase9?.proactive_config?.quiet_hours
                        void automationService.updateProactiveConfig({
                          quiet_hours: { enabled: !qh?.enabled, start: qh?.start ?? '22:00', end: qh?.end ?? '07:00' },
                        }).then(() => refreshPhase9Drawer())
                      }}
                    >
                      {phase9?.proactive_config?.quiet_hours?.enabled ? 'QUIET ON' : 'QUIET OFF'}
                    </button>
                    <button
                      type="button"
                      className="dev-dismiss-btn"
                      disabled={emergencyStopped}
                      onClick={() => void automationService.triggerPhase9Briefing().then((r) => {
                        setP9StatusMsg(r.speech_response || 'Briefing ready')
                        void refreshPhase9Drawer()
                      })}
                    >
                      BRIEFING
                    </button>
                  </div>
                </div>

                <div className="phase7-row" style={{ gap: 6, marginTop: 4 }}>
                  <input
                    className="text-input"
                    style={{ width: '32%', padding: '4px 6px', fontSize: 11 }}
                    placeholder="Site name"
                    value={p9MonName}
                    onChange={(e) => setP9MonName(e.target.value)}
                  />
                  <input
                    className="text-input"
                    style={{ flex: 1, padding: '4px 6px', fontSize: 11 }}
                    placeholder="https://example.com"
                    value={p9MonUrl}
                    onChange={(e) => setP9MonUrl(e.target.value)}
                  />
                  <button
                    type="button"
                    className="dev-dismiss-btn"
                    onClick={() => {
                      if (!p9MonName.trim() || !p9MonUrl.trim()) return
                      void automationService.addPhase9Monitor(p9MonName.trim(), p9MonUrl.trim()).then((r) => {
                        setP9MonName('')
                        setP9MonUrl('')
                        setP9StatusMsg(r.error || r.detail || 'Monitor registered')
                        void refreshPhase9Drawer()
                      })
                    }}
                  >
                    WATCH
                  </button>
                </div>

                <div className="phase7-sec-title" style={{ marginTop: 6 }}>
                  PROACTIVE ALERTS ({phase9?.notifications?.length ?? 0})
                </div>
                {(phase9?.notifications?.length ?? 0) === 0 ? (
                  <div className="phase7-empty">No pending proactive notifications.</div>
                ) : (
                  phase9?.notifications?.slice(0, 6).map((n) => (
                    <div key={n.id} className="phase7-row">
                      <div style={{ flex: 1, minWidth: 0 }}>
                        <strong>{n.title}</strong> <span className="phase7-tier">[{n.status}]</span>
                        <div style={{ fontSize: 10, opacity: 0.85 }}>{n.message.slice(0, 120)}</div>
                      </div>
                      <button type="button" className="dev-dismiss-btn" onClick={() => void automationService.dismissPhase9Notification(n.id).then(() => refreshPhase9Drawer())}>DISMISS</button>
                    </div>
                  ))
                )}
              </div>
            )}
          </motion.div>
        )}
      </AnimatePresence>

      {/* Phase 10: Collapsible Smart Routing, Offline Intelligence, Learning & Startup Drawer */}
      <AnimatePresence>
        {showPhase10 && phase !== 'offline' && (
          <motion.div
            className="phase7-drawer"
            initial={{ opacity: 0, y: -10 }}
            animate={{ opacity: 1, y: 0 }}
            exit={{ opacity: 0, y: -10 }}
            transition={{ duration: 0.18 }}
          >
            <div className="phase7-header">
              <span>SMART ROUTING · OFFLINE · LEARNING</span>
              <div className="phase7-row-btns">
                {(['routing', 'offline', 'startup'] as const).map((tab) => (
                  <button
                    key={tab}
                    type="button"
                    className="dev-dismiss-btn"
                    style={p10Tab === tab ? { borderColor: colour, color: colour } : undefined}
                    onClick={() => setP10Tab(tab)}
                  >
                    {tab.toUpperCase()}
                  </button>
                ))}
                <button type="button" className="dev-dismiss-btn" onClick={() => setShowPhase10(false)}>
                  CLOSE
                </button>
              </div>
            </div>

            {p10StatusMsg && <div className="phase7-empty">{p10StatusMsg}</div>}

            {p10Tab === 'routing' && (
              <div className="phase7-sec">
                <div className="phase7-row" style={{ gap: 6, marginBottom: 6 }}>
                  <input
                    className="text-input"
                    style={{ flex: 1, padding: '4px 6px', fontSize: 11 }}
                    placeholder="Test query complexity & route..."
                    value={p10TestQuery}
                    onChange={(e) => setP10TestQuery(e.target.value)}
                  />
                  <button
                    type="button"
                    className="dev-dismiss-btn"
                    onClick={() => {
                      if (!p10TestQuery.trim()) return
                      void automationService.analyzePhase10Route(p10TestQuery.trim()).then((r) => {
                        if (!r) return
                        const c = (r.complexity as Record<string, unknown>) || {}
                        setP10RoutePreview(
                          `${String(r.selected_provider)}/${String(r.selected_model)} (${String(c.complexity_level)} · ${String(c.category)} · budget=${String(r.token_budget)})`,
                        )
                      })
                    }}
                  >
                    ANALYZE
                  </button>
                  <button
                    type="button"
                    className="dev-dismiss-btn"
                    onClick={() => {
                      void automationService.refreshPhase10Learning().then((r) => {
                        setP10StatusMsg(r?.insights?.join(' ') || 'Learning metrics refreshed')
                        void refreshPhase10Drawer()
                      })
                    }}
                  >
                    LEARN
                  </button>
                </div>
                {p10RoutePreview && <div className="phase7-empty" style={{ color: colour }}>{p10RoutePreview}</div>}

                <div className="phase7-sec-title">
                  EMPIRICAL MODEL SCORECARD · EVALS ({phase10?.learning?.evaluations?.count ?? 0}, AVG {phase10?.learning?.evaluations?.avg_quality_score ?? 0})
                </div>
                {Object.entries(phase10?.learning?.model_scorecard ?? {}).slice(0, 6).map(([modelName, st]) => (
                  <div key={modelName} className="phase7-row">
                    <span>
                      <strong>{modelName}</strong> · n={st.samples} · ok={Math.round(st.success_rate * 100)}%
                    </span>
                    <span className="phase7-tier">{Math.round(st.avg_latency_ms)}ms</span>
                  </div>
                ))}

                <div className="phase7-row" style={{ marginTop: 6 }}>
                  <span style={{ fontSize: 11 }}>Rate last JARVIS answer:</span>
                  <div className="phase7-row-btns">
                    <button
                      type="button"
                      className="dev-dismiss-btn"
                      onClick={() => {
                        const lastJ = [...turns].reverse().find((t) => t.role === 'jarvis')?.text || ''
                        const lastU = [...turns].reverse().find((t) => t.role === 'user')?.text || ''
                        void automationService.submitPhase10Feedback(1, lastU, lastJ).then(() => {
                          setP10StatusMsg('Positive feedback recorded')
                          void refreshPhase10Drawer()
                        })
                      }}
                    >
                      +1 GOOD
                    </button>
                    <button
                      type="button"
                      className="dev-dismiss-btn"
                      onClick={() => {
                        const lastJ = [...turns].reverse().find((t) => t.role === 'jarvis')?.text || ''
                        const lastU = [...turns].reverse().find((t) => t.role === 'user')?.text || ''
                        void automationService.submitPhase10Feedback(-1, lastU, lastJ).then(() => {
                          setP10StatusMsg('Negative feedback recorded')
                          void refreshPhase10Drawer()
                        })
                      }}
                    >
                      -1 FIX
                    </button>
                  </div>
                </div>
              </div>
            )}

            {p10Tab === 'offline' && (
              <div className="phase7-sec">
                <div className="phase7-row">
                  <span>
                    RAM Free: <strong>{phase10?.offline?.hardware?.ram_available_gb ?? '?'} GB</strong> /{' '}
                    {phase10?.offline?.hardware?.ram_total_gb ?? '?'} GB ({phase10?.offline?.hardware?.ram_used_percent ?? 0}%)
                  </span>
                  <button
                    type="button"
                    className="dev-dismiss-btn"
                    onClick={() => {
                      void automationService.unloadPhase10Models().then((r) => {
                        setP10StatusMsg(`Unloaded local models · Free RAM: ${r.ram_available_gb ?? '?'} GB`)
                        void refreshPhase10Drawer()
                      })
                    }}
                  >
                    RECLAIM RAM
                  </button>
                </div>
                <div className="phase7-row">
                  <span>Offline STT (Faster-Whisper)</span>
                  <span className="phase7-tier">
                    {(phase10?.offline?.hardware?.cached_whisper_models ?? []).join(', ') || 'none'}
                  </span>
                </div>
                <div className="phase7-row">
                  <span>Primary / Fallback TTS</span>
                  <span className="phase7-tier">
                    Fish Audio / {phase10?.offline?.offline_tts_ready ? 'SAPI5 Ready' : 'No SAPI5'}
                  </span>
                </div>
                <div className="phase7-row">
                  <span>Optional Ollama</span>
                  <span className="phase7-tier">{phase10?.offline?.ollama_ready ? 'Connected' : 'Not Installed (Optional)'}</span>
                </div>
                <div className="phase7-row">
                  <span>AI Mode (Online / Offline)</span>
                  <div className="phase7-row-btns">
                    {(['auto', 'offline', 'online'] as const).map((m) => {
                      const active =
                        (m === 'auto' && phase11?.local_llm?.force_offline === null) ||
                        (m === 'offline' && phase11?.local_llm?.force_offline === true) ||
                        (m === 'online' && phase11?.local_llm?.force_offline === false)
                      return (
                        <button
                          key={m}
                          type="button"
                          className="dev-dismiss-btn"
                          style={active ? { borderColor: colour, color: colour } : undefined}
                          onClick={() => {
                            void automationService.setPhase11OfflineMode(m).then((r) => {
                              setP10StatusMsg(`AI Mode: ${m.toUpperCase()} (${r.effectively_offline ? 'Offline Local LLM' : 'Cloud/Auto'})`)
                              void refreshPhase10Drawer()
                            })
                          }}
                        >
                          {m.toUpperCase()}
                        </button>
                      )
                    })}
                  </div>
                </div>
                <div className="phase7-row">
                  <span>Local GGUF (Qwen2.5-1.5B)</span>
                  <span className="phase7-tier">
                    {phase11?.local_llm?.loaded
                      ? `${phase11.local_llm.loaded_model} · ${phase11.local_llm.last_metrics?.tokens_per_sec ?? 0} tok/s`
                      : phase11?.local_llm?.model_ready
                        ? 'Ready (Lazy Load)'
                        : 'Not Downloaded'}
                  </span>
                  {phase11?.local_llm?.loaded && (
                    <button
                      type="button"
                      className="dev-dismiss-btn"
                      onClick={() => {
                        void automationService.unloadPhase11LocalLlm().then(() => {
                          setP10StatusMsg('Unloaded local Qwen2.5 GGUF model')
                          void refreshPhase10Drawer()
                        })
                      }}
                    >
                      UNLOAD GGUF
                    </button>
                  )}
                </div>
                <div className="phase7-row">
                  <span>Browser / Computer Agents</span>
                  <span className="phase7-tier">
                    Browser: {phase11?.browser_agent?.active ? 'ACTIVE' : 'READY'} · OCR: {phase11?.computer_agent?.ocr_engine ?? 'rapidocr'}
                  </span>
                </div>
                <div className="phase7-empty">{phase10?.offline?.local_coding_policy}</div>
              </div>
            )}

            {p10Tab === 'startup' && (
              <div className="phase7-sec">
                <div className="phase7-row">
                  <span>Backend PID / RSS</span>
                  <span className="phase7-tier">
                    PID {phase10?.lifecycle?.pid ?? '?'} · {phase10?.lifecycle?.process_rss_mb ?? 0} MB
                  </span>
                </div>
                <div className="phase7-row">
                  <span>Single-Instance Lock</span>
                  <span className="phase7-tier">
                    {phase10?.lifecycle?.duplicate_instance_detected ? 'DUPLICATE DETECTED' : 'CLEAN SINGLE INSTANCE'}
                  </span>
                </div>
                <div className="phase7-row">
                  <span>Windows Login Startup (Opt-In)</span>
                  <button
                    type="button"
                    className="dev-dismiss-btn"
                    disabled={emergencyStopped}
                    onClick={() => {
                      const next = !(phase10?.lifecycle?.startup?.enabled)
                      void automationService.togglePhase10Startup(next).then((r) => {
                        setP10StatusMsg(r.error || r.detail || (next ? 'Startup enabled' : 'Startup disabled'))
                        void refreshPhase10Drawer()
                      })
                    }}
                  >
                    {phase10?.lifecycle?.startup?.enabled ? 'ENABLED (CLICK TO DISABLE)' : 'DISABLED (CLICK TO ENABLE)'}
                  </button>
                </div>
              </div>
            )}
          </motion.div>
        )}
      </AnimatePresence>

      {/* Left rail: which subsystems are linked */}
      {ui.chrome.systems && (
        <aside className="rail rail-left">
          <div className="rail-title">SYSTEMS</div>
          {connected.length === 0 && <div className="rail-item dim">none linked</div>}
          {connected.map((c) => (
            <div key={c} className="rail-item">
              <span className="tick" />
              {c}
            </div>
          ))}
          <div className="rail-item">
            <span className="tick" />
            Neural Engine
          </div>
        </aside>
      )}

      {/* Right rail: live telemetry (hidden when Conversation Panel occupies right column) */}
      {(!chatOpen || phase === 'offline' || phase === 'boot') && (
        <aside className="rail rail-right">
          <div className="rail-title">SIGNAL</div>
          <div className="meter">
            <div className="meter-fill" style={{ transform: `scaleY(${level})` }} />
          </div>
          <div className="rail-item mono">{(level * 100).toFixed(0).padStart(3, '0')}%</div>
        </aside>
      )}

      <AnimatePresence>
        {activeTool && ui.chrome.toolBadge && (
          <motion.div
            className="tool-badge"
            initial={{ opacity: 0, x: '-50%', y: -8, filter: 'blur(6px)' }}
            animate={{ opacity: 1, x: '-50%', y: 0, filter: 'blur(0px)' }}
            exit={{ opacity: 0, x: '-50%', y: -8, filter: 'blur(6px)' }}
            transition={{ type: 'spring', stiffness: 300, damping: 26 }}
          >
            <span className="tool-kicker">
              <span className="spinner" />
              accessing
            </span>
            <span className="tool-name">{activeTool.replace(/[_-]/g, ' ')}</span>
          </motion.div>
        )}
      </AnimatePresence>

      {/* Conversation log — compact fallback when right-side Conversation Panel is hidden */}
      {ui.chrome.transcript && !chatOpen && (
        <div className="log">
          <AnimatePresence initial={false}>
            {turns.slice(-4).map((t) => (
              <motion.div
                key={t.id}
                className={`log-line log-${t.role}`}
                initial={{ opacity: 0, y: 14 }}
                animate={{ opacity: 1, y: 0 }}
                exit={{ opacity: 0 }}
                transition={{ type: 'spring', stiffness: 320, damping: 32 }}
              >
                <span className="log-who">{t.role === 'user' ? 'YOU' : isUltron ? 'ULTRON' : 'JARVIS'}</span>
                <span className="log-text">
                  {t.role === 'jarvis' ? <DecodeText text={t.text} /> : t.text}
                </span>
              </motion.div>
            ))}
          </AnimatePresence>
        </div>
      )}

      <AnimatePresence>
        {caption && (
          <motion.div
            className="caption"
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            exit={{ opacity: 0 }}
          >
            {caption}
          </motion.div>
        )}
      </AnimatePresence>

      {/* Blades surface */}
      <Blades />

      {ui.chrome.suggestions && <Suggestions />}

      {error && <div className="error">{error}</div>}

      {/* Phase 5: Security Approval Gate Interface */}
      <AnimatePresence>
        {pendingApproval && (
          <motion.div
            className="approval-gate-overlay"
            initial={{ opacity: 0, y: 20, scale: 0.95 }}
            animate={{ opacity: 1, y: 0, scale: 1 }}
            exit={{ opacity: 0, y: 15, scale: 0.95 }}
            transition={{ type: 'spring', stiffness: 350, damping: 28 }}
          >
            <div className="profile-selector-header">
              <div className="profile-selector-title">
                <span className={`approval-tier-badge tier-${pendingApproval.tier}`}>
                  {pendingApproval.tier.toUpperCase()} RISK · APPROVAL REQUIRED
                </span>
                <span>{pendingApproval.action_type.replace(/_/g, ' ').toUpperCase()}</span>
              </div>
              <button
                type="button"
                className="profile-cancel-btn"
                onClick={() => onApprovalDecision?.(pendingApproval.id, 'deny', false)}
              >
                DENY
              </button>
            </div>

            <div className="approval-desc">{pendingApproval.description}</div>

            <div className="approval-actions-row">
              <button
                type="button"
                className="approval-btn approval-btn-allow"
                disabled={emergencyStopped}
                onClick={() => onApprovalDecision?.(pendingApproval.id, 'approve', false)}
              >
                APPROVE ONCE
              </button>
              {pendingApproval.can_remember !== false && pendingApproval.tier !== 'high' && (
                <button
                  type="button"
                  className="approval-btn approval-btn-always"
                  disabled={emergencyStopped}
                  onClick={() => onApprovalDecision?.(pendingApproval.id, 'approve', true)}
                >
                  ALWAYS ALLOW THIS
                </button>
              )}
              <button
                type="button"
                className="approval-btn approval-btn-deny"
                onClick={() => onApprovalDecision?.(pendingApproval.id, 'deny', false)}
              >
                REJECT ACTION
              </button>
            </div>

            <div className="profile-selector-footer">
              <span>SAY “YES” OR “NO” · ACTION-BOUND TOKEN {pendingApproval.id}</span>
              <span>SOURCE: {(pendingApproval.source || 'system').toUpperCase()}</span>
            </div>
          </motion.div>
        )}
      </AnimatePresence>

      {/* Chrome Profile Selection Interface */}
      <AnimatePresence>
        {pendingProfiles && pendingProfiles.length > 0 && (
          <motion.div
            className="profile-selector-overlay"
            initial={{ opacity: 0, y: 20, scale: 0.95 }}
            animate={{ opacity: 1, y: 0, scale: 1 }}
            exit={{ opacity: 0, y: 15, scale: 0.95 }}
            transition={{ type: 'spring', stiffness: 350, damping: 28 }}
          >
            <div className="profile-selector-header">
              <div className="profile-selector-title">
                <span className="profile-selector-badge">CHROME MULTI-PROFILE DETECTED</span>
                <span>SELECT TARGET ACCOUNT OR SAY NAME / NUMBER</span>
              </div>
              <button
                type="button"
                className="profile-cancel-btn"
                onClick={handleCancelProfile}
                title="Cancel Profile Selection"
              >
                CANCEL
              </button>
            </div>

            <div className="profile-grid">
              {pendingProfiles.map((p) => (
                <button
                  key={p.folder}
                  type="button"
                  className="profile-card"
                  onClick={() => handleSelectProfile(p)}
                  title={`Launch Chrome with profile: ${p.name}`}
                >
                  <div className="profile-num">#{p.index}</div>
                  <div className="profile-info">
                    <span className="profile-name">{p.name}</span>
                    {p.email && <span className="profile-email">{p.email}</span>}
                  </div>
                  <span className="profile-action-arrow">LAUNCH &gt;</span>
                </button>
              ))}
            </div>

            <div className="profile-selector-footer">
              <span>VOICE OR CLICK ENABLED · SELECT BY NAME, NUMBER OR EMAIL</span>
              <span>{pendingProfiles.length} PROFILES AVAILABLE</span>
            </div>
          </motion.div>
        )}
      </AnimatePresence>

      {/* Phase 6: Minimal Autonomous Software Engineering Monitor */}
      <AnimatePresence>
        {devTask && (
          <motion.div
            className="dev-monitor-card"
            initial={{ opacity: 0, x: 18 }}
            animate={{ opacity: 1, x: 0 }}
            exit={{ opacity: 0, x: 18 }}
            transition={{ type: 'spring', stiffness: 320, damping: 28 }}
          >
            <div className="dev-monitor-header">
              <div className="dev-monitor-title">
                <span className={`dev-status-pill dev-status-${devTask.status}`}>
                  {devTask.status.replace(/_/g, ' ').toUpperCase()}
                </span>
                <span>ENGINEERING AGENT</span>
              </div>
              <div className="dev-monitor-actions">
                {['queued', 'planning', 'running', 'verifying', 'awaiting_approval'].includes(devTask.status) ? (
                  <button
                    type="button"
                    className="profile-cancel-btn"
                    onClick={() => onCancelDevTask?.(devTask.id)}
                  >
                    CANCEL TASK
                  </button>
                ) : (
                  <button
                    type="button"
                    className="dev-dismiss-btn"
                    onClick={() => setDevTask(null)}
                  >
                    CLOSE
                  </button>
                )}
              </div>
            </div>

            <div className="dev-monitor-step">{devTask.step}</div>
            <div className="dev-monitor-meta">
              <span>TURN {devTask.turn}/{devTask.max_turns}</span>
              <span>{devTask.tokens_used.toLocaleString()} TOKENS</span>
              <span>{devTask.changed_files.length} FILES</span>
            </div>

            {devTask.changed_files.length > 0 && (
              <div className="dev-files-row">
                {devTask.changed_files.slice(-6).map((f) => (
                  <span key={f} className="dev-file-chip" title={f}>
                    {f}
                  </span>
                ))}
              </div>
            )}

            {devTask.terminal_tail.length > 0 && (
              <pre className="dev-term-tail">
                {devTask.terminal_tail.slice(-5).join('\n')}
              </pre>
            )}

            {devTask.servers.filter((srv) => srv.alive).length > 0 && (
              <div className="dev-servers-row">
                {devTask.servers
                  .filter((srv) => srv.alive)
                  .map((srv) => (
                    <a
                      key={srv.id}
                      href={srv.url}
                      target="_blank"
                      rel="noreferrer"
                      className="dev-server-link"
                    >
                      {srv.name}: {srv.url}
                    </a>
                  ))}
              </div>
            )}
          </motion.div>
        )}
      </AnimatePresence>

      {/* Fallback Text Console when right-side Conversation Panel is hidden */}
      {phase !== 'offline' && phase !== 'boot' && !chatOpen && (
        <div
          className="hud-console"
          onDragOver={(e) => {
            if (e.dataTransfer?.types?.includes('Files')) e.preventDefault()
          }}
          onDrop={(e) => {
            e.preventDefault()
            const f = e.dataTransfer?.files?.[0]
            if (f && f.name.toLowerCase().endsWith('.pdf')) onAttachPdf?.(f)
          }}
        >
          {(partialTranscript || speculativeBadge) && (
            <div className="attached-docs-row">
              {partialTranscript && (
                <span className="attached-doc-chip partial-chip" title="Incremental EarlyTranscriber partial">
                  HEARING: {partialTranscript}
                </span>
              )}
              {speculativeBadge && (
                <span className="attached-doc-chip spec-chip" title="Read-only speculative planner status">
                  {speculativeBadge}
                </span>
              )}
            </div>
          )}
          {attachedDocs.length > 0 && (
            <div className="attached-docs-row">
              {attachedDocs.map((doc) => (
                <span key={doc.doc_id} className="attached-doc-chip" title={`${doc.filename} (${doc.page_count}p)`}>
                  PDF: {doc.filename} · {doc.page_count}p
                  {(doc.ocr_pages ?? 0) > 0 ? ' · OCR' : ''}
                  {(doc.redacted_categories?.length ?? 0) > 0 ? ' · REDACTED' : ''}
                  {onRemoveAttachedDoc && (
                    <button
                      type="button"
                      className="attached-doc-x"
                      onClick={() => onRemoveAttachedDoc(doc.doc_id)}
                      title="Remove PDF"
                    >
                      ×
                    </button>
                  )}
                </span>
              ))}
            </div>
          )}
          <form className="hud-input-row" onSubmit={handleSubmit}>
            <span className="hud-prompt-glyph">&gt;</span>
            <input
              ref={inputRef}
              type="text"
              className="hud-input"
              placeholder="ENTER ENGLISH COMMAND OR PDF QUESTION..."
              value={inputText}
              onChange={(e) => setInputText(e.target.value)}
              onKeyDown={handleKeyDown}
            />
            {onToggleMic && (
              <button
                type="button"
                className={`hud-btn ${micStreaming ? 'hud-btn-abort' : 'hud-btn-clear'}`}
                onClick={onToggleMic}
                title={micStreaming ? 'Stop microphone' : 'Start voice input'}
              >
                {micStreaming ? 'STOP MIC' : 'MIC'}
              </button>
            )}
            {onAttachPdf && (
              <>
                <input
                  ref={pdfInputRef}
                  type="file"
                  accept="application/pdf,.pdf"
                  style={{ display: 'none' }}
                  onChange={(e) => {
                    const f = e.target.files?.[0]
                    if (f) onAttachPdf(f)
                    e.target.value = ''
                  }}
                />
                <button
                  type="button"
                  className="hud-btn hud-btn-clear"
                  onClick={() => pdfInputRef.current?.click()}
                  title="Attach PDF Document (Text, Tables & Scanned OCR)"
                >
                  + PDF
                </button>
              </>
            )}
            <button
              type="submit"
              className="hud-btn"
              disabled={!inputText.trim()}
              title="Send Command"
            >
              TRANSMIT
            </button>
            {isBusy && (
              <button
                type="button"
                className="hud-btn hud-btn-abort"
                onClick={onInterrupt}
                title="Interrupt Response"
              >
                ABORT
              </button>
            )}
            {turns.length > 0 && (
              <button
                type="button"
                className="hud-btn hud-btn-clear"
                onClick={() => clearTurns()}
                title="Clear Conversation History"
              >
                PURGE
              </button>
            )}
          </form>
          <div className="hud-controls-row">
            <span>COMMAND INPUT · ENTER TO TRANSMIT</span>
            <div className="hud-actions">
              <span>{isBusy ? 'CORE ACTIVE' : 'SYSTEM STANDBY'}</span>
            </div>
          </div>
        </div>
      )}

      <footer className="hud-bottom">
        <span className="hint">
          say <b>“{isUltron ? 'hey ultron' : 'hey jarvis'}”</b> · <kbd>Space</kbd> to talk · <kbd>G</kbd> hands
          {voice && (
            <>
              {' · '}
              <kbd>V</kbd> voice: {voice.replace(/\(.*?\)/g, '').trim()}
            </>
          )}
        </span>
      </footer>

      <Effects />
      <Pointer />

      {(gestures || looking) && (
        <div className="hands-live">
          {looking ? `LOOKING — ${looking.toUpperCase()}` : 'CAMERA ON · G TO STOP'}
        </div>
      )}
      <GestureGuide live={gestures} />
    </div>
  )
}
