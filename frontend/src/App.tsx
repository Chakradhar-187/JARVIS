import { useEffect, useRef } from 'react'
import { Scene } from './scene/Scene'
import { Hud } from './ui/Hud'
import { Ignition } from './ui/Ignition'
import { Diagnostics } from './ui/Diagnostics'
import { useStore } from './store'
import { startVoice, detectClientInterruption, type Voice, type VoiceMode } from './lib/voice'
import { createSpeaker, cycleVoice, currentVoiceName } from './lib/tts'
import * as sfx from './lib/sfx'
import * as music from './lib/music'
import * as hands from './lib/hands'
import * as camera from './lib/camera'
import { listenForClap } from './lib/clap'
import { startAnalyser, micLevel, setMicTrackPaused } from './lib/audio'
import { aiService } from './services/aiService'
import { wsService } from './services/websocketService'
import { backendService } from './services/backendService'
import { automationService } from './services/automationService'
import { authHeaders, getControlToken, setControlToken, waitForControlToken } from './services/controlAuth'
import { fishAudioServiceInstance } from './services/audioService'
import { audioRecorder } from './lib/audioRecorder'
import { streamAudio } from './lib/streamAudio'
import { BACKEND_URL } from './config'

const AWAIT_SPEECH_MS = 16000
const FOLLOW_UP_MS = 18000

const newId = () =>
  globalThis.crypto?.randomUUID?.() ??
  `id${Date.now().toString(36)}${Math.random().toString(36).slice(2, 10)}`

const NAME_JARVIS = '(?:jarvis|jarvys|jervis|travis|jarviss|java\'s|jarv)'
const NAME_ULTRON = '(?:ultron|altron|ultra\\s*on|ultran|oltron)'
const BARE_JARVIS = new RegExp(`^(?:hey|hi|ok|okay|yo)?\\s*${NAME_JARVIS}[\\s,.!?]*$`, 'i')
const LEADING_JARVIS = new RegExp(`^(?:hey|hi|ok|okay|yo)?\\s*${NAME_JARVIS}\\b[\\s,.:!?-]*`, 'i')
const BARE_ULTRON = new RegExp(`^(?:hey|hi|ok|okay|yo)?\\s*${NAME_ULTRON}[\\s,.!?]*$`, 'i')
const LEADING_ULTRON = new RegExp(`^(?:hey|hi|ok|okay|yo)?\\s*${NAME_ULTRON}\\b[\\s,.:!?-]*`, 'i')

export default function App() {
  const store = useStore
  const phase = useStore((s) => s.phase)
  const speaker = useRef<ReturnType<typeof createSpeaker> | null>(null)
  const voice = useRef<Voice | null>(null)
  const turn = useRef(0)
  const booting = useRef(false)
  const idleTimer = useRef<ReturnType<typeof setTimeout> | null>(null)
  const spaceDownAt = useRef<number | null>(null)
  const pendingDocsLoad = useRef(false)
  const cameraToggling = useRef(false)
  const proactiveQueue = useRef<{ msg: string; announceVoice: boolean; audioB64?: string }[]>([])

  const clearIdle = () => {
    if (idleTimer.current) clearTimeout(idleTimer.current)
    idleTimer.current = null
  }

  const micReacquireTimer = useRef<ReturnType<typeof setTimeout> | null>(null)

  const pauseMicForSpeech = () => {
    if (micReacquireTimer.current) {
      clearTimeout(micReacquireTimer.current)
      micReacquireTimer.current = null
    }
    if (streamAudio.streaming) {
      streamAudio.cancel()
      store.getState().setMicStreaming(false)
    }
    voice.current?.pause()
    setMicTrackPaused(true)
  }

  const resumeMicAfterSpeech = () => {
    if (micReacquireTimer.current) clearTimeout(micReacquireTimer.current)
    micReacquireTimer.current = setTimeout(() => {
      micReacquireTimer.current = null
      if (store.getState().phase !== 'speaking') {
        setMicTrackPaused(false)
        voice.current?.resume()
      }
    }, 450)
  }

  const silence = () => {
    speaker.current?.cancel()
    speaker.current = null
    fishAudioServiceInstance.stop()
    setMicTrackPaused(false)
    voice.current?.resume()
  }

  const goDormant = () => {
    clearIdle()
    silence()
    turn.current++
    aiService.interrupt()
    wsService.send('stop_speech', {})
    const s = store.getState()
    s.setCaption('')
    s.setActiveTool(null)
    music.working(false)
    music.duck(false)
    sfx.duck(false)
    s.setPhase('dormant')
  }

  const listen = (windowMs: number) => {
    clearIdle()
    const s = store.getState()
    s.setCaption('')
    s.setPhase('listening')
    sfx.play('listen')
    idleTimer.current = setTimeout(goDormant, windowMs)
  }

  const handleInterrupt = (reason = 'keyboard_or_ui_abort') => {
    if (streamAudio.streaming) {
      streamAudio.cancel()
    }
    if (audioRecorder.recording) {
      audioRecorder.cancel()
    }
    silence()
    aiService.interrupt()
    wsService.send('interrupt', { reason, kind: 'speech_stop' })
    wsService.send('stop_speech', {})
    turn.current++
    const s = store.getState()
    s.setActiveTool(null)
    s.setMicStreaming(false)
    s.setPartialTranscript('')
    s.setSpeculativeBadge('')
    music.working(false)
    sfx.duck(false)
    music.duck(false)
    s.setPhase('dormant')
  }

  const respond = async (said: string, src: 'voice' | 'text' = 'voice'): Promise<void> => {
    const mine = ++turn.current
    const stale = () => mine !== turn.current

    clearIdle()
    const s = store.getState()
    s.clearPanels()
    s.clearBlades()
    s.setCaption('')
    s.pushTurn({ id: newId(), role: 'user', text: said, source: src, at: Date.now() })
    s.setPhase('thinking')
    void fishAudioServiceInstance.unlock()

    const turnStartedAt = performance.now()
    let ttftMs: number | undefined
    let ttfaMs: number | undefined
    let resolvedProvider: string | undefined

    const spk = createSpeaker({
      purpose: 'response',
      identity: s.identity,
      onFirstAudio: () => {
        if (ttfaMs === undefined) {
          ttfaMs = Math.round(performance.now() - turnStartedAt)
          const curM = store.getState().latencyMetrics
          store.getState().setLatencyMetrics({
            ...curM,
            ttfaMs,
            recordedAt: Date.now(),
          })
        }
      },
    })
    speaker.current = spk
    sfx.duck(true)
    music.duck(true)

    const turnId = newId()
    let started = false

    const isCameraQuery =
      /\b(?:see\s+me|camera|am\s+i\s+holding|holding|in\s+my\s+hand|behind\s+me|surroundings|background|what\s+(?:do\s+you\s+see|can\s+you\s+see|is\s+this|brand|company)|identify\s+(?:this|what)|look\s+at\s+(?:this|me)|read\s+(?:this|the)\s+(?:label|text|packet|bottle|box|wrapper)|snack|wrapper|logo)\b/i.test(
        said,
      )
    const isScreenQuery =
      /\b(?:see\s+my\s+screen|see\s+the\s+screen|on\s+(?:my|the)\s+screen|look\s+at\s+(?:my|the)\s+screen|analy[sz]e\s+(?:my|the)\s+screen|read\s+(?:my|the)\s+screen|describe\s+(?:my|the)\s+screen|check\s+(?:my|the)\s+screen|what\s+am\s+i\s+watching)\b/i.test(
        said,
      )

    let liveCameraB64: string | null = null
    if (isCameraQuery || (s.gestures && camera.cameraLive() && !isScreenQuery)) {
      s.setLooking('CAMERA ACTIVE · VALIDATING FRAME')
      s.setActiveTool('camera_vision')
      liveCameraB64 = await camera.withCaptureLock(async () => {
        if (camera.cameraLive()) {
          try {
            return (await camera.grabValidatedFrame()).data
          } catch {
            return null
          }
        }
        // Temporarily acquire browser WebRTC camera lock, wait for validated non-black frame, then release
        let held = false
        try {
          await camera.holdCamera()
          held = true
          return (await camera.grabValidatedFrame()).data
        } catch {
          return null
        } finally {
          if (held) camera.releaseCamera()
        }
      })
    } else if (isScreenQuery) {
      s.setLooking('SCREEN CAPTURE ACTIVE')
      s.setActiveTool('screen_vision')
    }

    const history = s.turns.map((t) => ({
      id: t.id,
      role: (t.role === 'jarvis' ? 'assistant' : 'user') as 'assistant' | 'user',
      content: t.text,
      timestamp: Date.now(),
    }))

    const activeDocIds = s.attachedDocs.filter((d) => d.active !== false).map((d) => d.doc_id)

    try {
      await aiService.streamAsk(said, history, {
        onDelta: (delta: string) => {
          if (stale()) return
          if (!started) {
            started = true
            if (ttftMs === undefined) {
              ttftMs = Math.round(performance.now() - turnStartedAt)
            }
            store.getState().setPhase('speaking')
            store.getState().setLooking(null)
            store.getState().setActiveTool(null)
            music.working(false)
            pauseMicForSpeech()
            store.getState().pushTurn({ id: turnId, role: 'jarvis', text: '' })
          }
          store.getState().appendToLastTurn(delta)
          spk.push(delta)
        },
        onMetrics: (meta) => {
          if (stale()) return
          if (meta.provider) resolvedProvider = meta.provider
          if (typeof meta.ttft_ms === 'number') ttftMs = Math.round(meta.ttft_ms)
          const curM = store.getState().latencyMetrics
          store.getState().setLatencyMetrics({
            sttMs: curM?.sttMs,
            ttftMs,
            ttfaMs,
            totalMs: typeof meta.total_ms === 'number' ? Math.round(meta.total_ms) : Math.round(performance.now() - turnStartedAt),
            provider: resolvedProvider ?? meta.provider,
            recordedAt: Date.now(),
          })
        },
        onToolCall: (name: string) => {
          if (stale()) return
          if (!started) store.getState().setPhase('tooling')
          store.getState().setActiveTool(name)
          sfx.play('tool')
          music.working(true)
        },
      }, liveCameraB64, activeDocIds)

      if (stale()) return
      await spk.end()
      if (stale()) return
      const curM = store.getState().latencyMetrics
      store.getState().setLatencyMetrics({
        sttMs: curM?.sttMs,
        ttftMs,
        ttfaMs,
        totalMs: Math.round(performance.now() - turnStartedAt),
        provider: resolvedProvider ?? curM?.provider,
        recordedAt: Date.now(),
      })
      sfx.play('done')
    } catch (err) {
      if (stale()) return
      console.error('[jarvis] turn error:', err)
      sfx.play('error')
      store
        .getState()
        .setError(err instanceof Error ? err.message : 'System processing error.')
    } finally {
      if (!stale()) {
        speaker.current = null
        sfx.duck(false)
        music.duck(false)
        store.getState().setLooking(null)
        store.getState().setActiveTool(null)
        music.working(false)
        listen(FOLLOW_UP_MS)
        resumeMicAfterSpeech()
      }
    }
  }

  const mode = (): VoiceMode => {
    switch (store.getState().phase) {
      case 'offline':
      case 'boot':
        return 'deaf'
      case 'dormant':
        return 'wake'
      case 'waking':
      case 'listening':
        return 'command'
      default:
        return 'guard'
    }
  }

  const onWake = (trailing: string) => {
    const curPhase = store.getState().phase
    if (curPhase === 'offline' || curPhase === 'boot') return

    store.getState().setError(null)
    sfx.play('wake')

    if (trailing) {
      void respond(trailing)
      return
    }

    store.getState().setPhase('waking')
    const curId = store.getState().identity
    pauseMicForSpeech()
    const greeting = createSpeaker({ purpose: 'intro', identity: curId })
    speaker.current = greeting
    greeting.say(curId === 'ultron' ? 'Listening. Be concise.' : 'At your service, sir.')
    void greeting.end().finally(() => {
      if (speaker.current === greeting) speaker.current = null
      resumeMicAfterSpeech()
    })

    listen(AWAIT_SPEECH_MS)
  }

  const onSpeechStart = () => {
    clearIdle()
    const curPhase = store.getState().phase
    if (curPhase === 'offline' || curPhase === 'boot' || curPhase === 'dormant') return

    const wasBusy =
      curPhase === 'thinking' || curPhase === 'tooling' || curPhase === 'speaking'

    silence()
    if (wasBusy) {
      turn.current++
      aiService.interrupt()
      wsService.send('stop_speech', {})
      store.getState().setActiveTool(null)
      music.working(false)
      sfx.duck(false)
      music.duck(false)
    }
    store.getState().setPhase('listening')
  }

  const onUtterance = (text: string) => {
    const curPhase = store.getState().phase
    if (curPhase === 'offline' || curPhase === 'boot' || curPhase === 'dormant') return

    const wasBusy =
      curPhase === 'thinking' || curPhase === 'tooling' || curPhase === 'speaking'
    if (detectClientInterruption(text) && (wasBusy || speaker.current !== null)) {
      handleInterrupt('voice_interrupt_phrase')
      return
    }

    const curId = store.getState().identity
    const bareRe = curId === 'ultron' ? BARE_ULTRON : BARE_JARVIS
    const leadRe = curId === 'ultron' ? LEADING_ULTRON : LEADING_JARVIS
    if (bareRe.test(text)) {
      listen(AWAIT_SPEECH_MS)
      return
    }
    const said = text.replace(leadRe, '').trim()
    if (!said) {
      listen(AWAIT_SPEECH_MS)
      return
    }
    if (detectClientInterruption(said) && (wasBusy || speaker.current !== null)) {
      handleInterrupt('voice_interrupt_phrase')
      return
    }

    store.getState().setPartialTranscript('')
    store.getState().setSpeculativeBadge('')
    void respond(said)
  }

  const onPartial = (text: string) => {
    store.getState().setCaption(text)
    store.getState().setPartialTranscript(text)
  }

  const onVoiceError = (message: string) => {
    console.warn('[jarvis] voice loop notification:', message)
  }

  const powerOn = async () => {
    if (booting.current) return
    booting.current = true

    try {
      await ignite()
    } catch (err) {
      booting.current = false
      console.error('[jarvis] power-up error:', err)
      store.getState().setPhase('offline')
      store
        .getState()
        .setError(
          err instanceof Error
            ? `Initialisation failed: ${err.message}`
            : 'Initialisation failed. Click to retry.',
        )
    }
  }

  const ignite = async () => {
    const s = store.getState()

    await sfx.unlockAudio()
    await fishAudioServiceInstance.unlock()
    sfx.play('boot')
    music.enable()
    music.playBoot()
    music.startAmbient()

    try {
      await startAnalyser()
    } catch {
      console.warn('[jarvis] Microphone audio stream unavailable for visual analyzer.')
    }

    store.getState().setVoice(currentVoiceName())

    try {
      voice.current = await startVoice({
        mode,
        lang: () => store.getState().voiceLang,
        identity: () => store.getState().identity,
        onWake,
        onSpeechStart,
        onPartial,
        onUtterance,
        onError: onVoiceError,
      })
    } catch (err) {
      console.warn('[jarvis] SpeechRecognition could not be armed:', err)
    }

    if (getControlToken()) {
      void automationService.listPhase12Documents(true).then((docs) => {
        if (docs.length > 0) store.getState().setAttachedDocs(docs)
      })
    } else {
      pendingDocsLoad.current = true
    }

    // Direct transition from 1st interface to 3rd interface (STANDBY)
    s.setPhase('dormant')
    booting.current = false

    // Wait briefly for WebSocket control_token before intro TTS so startup never hits HTTP 403
    void waitForControlToken(2000).then(() => {
      if (store.getState().phase === 'offline') return
      const curState = store.getState()
      const introPhrase =
        curState.identity === 'ultron'
          ? curState.internetOnline
            ? 'Ultron online. Systems primed. State your objective.'
            : 'Ultron online in isolated local mode. Speak.'
          : curState.internetOnline
            ? 'At your service, sir. All systems are online.'
            : 'JARVIS offline systems engaged, sir. Local intelligence is standing by.'
      pauseMicForSpeech()
      const introSpk = createSpeaker({ purpose: 'intro', identity: curState.identity })
      speaker.current = introSpk
      introSpk.say(introPhrase)
      void introSpk.end().finally(() => {
        if (speaker.current === introSpk) speaker.current = null
        resumeMicAfterSpeech()
      })
    })
  }

  // Auto-connect to backend WebSocket & health checks
  useEffect(() => {
    fishAudioServiceInstance.setPlaybackHooks({
      onStart: () => {
        pauseMicForSpeech()
      },
      onEnd: () => {
        // Keep mic released while multi-sentence queue is still pumping; only resume when turn finishes
        if (!speaker.current && !fishAudioServiceInstance.isPlayingOrQueued()) {
          resumeMicAfterSpeech()
        }
      },
      onQueueDrain: () => {
        if (!speaker.current) {
          const st = store.getState()
          if (st.phase === 'speaking') {
            st.setPhase('dormant')
          }
          resumeMicAfterSpeech()
        }
      },
    })

    void backendService.checkHealth().then((h) => {
      if (h.status === 'ok' || h.status === 'online' || h.status === 'offline') {
        store.getState().setBackendOnline(true)
      }
    })

    wsService.connect()

    const refreshPhase8Stats = async () => {
      if (!getControlToken()) return
      try {
        const [mem, docs, tel] = await Promise.all([
          automationService.getPhase8Memory(),
          automationService.listPhase8RagDocs(),
          automationService.getPhase8Telemetry(),
        ])
        store.getState().setPhase8Stats({
          memoryCount: mem?.count ?? 0,
          docCount: docs?.length ?? 0,
          totalTokens: tel?.totals?.total_tokens ?? 0,
          traces: tel?.totals?.traces ?? 0,
          avgLatencyMs: tel?.totals?.avg_latency_ms ?? 0,
        })
      } catch {
        // non-fatal HUD stat polling
      }
    }

    const unbindConn = wsService.on('connection', (data: unknown) => {
      const payload = data as {
        status?: string
        control_token?: string
        emergency_stop_active?: boolean
        pending_approvals?: import('./store').PendingApprovalItem[]
        active_dev_task?: import('./store').DevTaskTelemetry | null
        phase7_status?: import('./store').Phase7State
      }
      const online = payload?.status === 'connected'
      store.getState().setBackendOnline(online)
      if (payload?.status === 'disconnected') {
        setControlToken(null)
      } else if (online) {
        if (typeof payload.control_token === 'string' && payload.control_token.trim()) {
          setControlToken(payload.control_token)
          if (pendingDocsLoad.current) {
            pendingDocsLoad.current = false
            void automationService.listPhase12Documents(true).then((docs) => {
              if (docs.length > 0) store.getState().setAttachedDocs(docs)
            })
          }
        }
        store.getState().setError(null)
        if (typeof payload.emergency_stop_active === 'boolean') {
          store.getState().setEmergencyStopped(payload.emergency_stop_active)
        }
        if (Array.isArray(payload.pending_approvals) && payload.pending_approvals.length > 0) {
          store.getState().setPendingApproval(payload.pending_approvals[0])
        }
        if (payload.active_dev_task) {
          store.getState().setDevTask(payload.active_dev_task)
        }
        if (payload.phase7_status) {
          store.getState().setPhase7(payload.phase7_status)
        }
        const p9 = (payload as { phase9_status?: import('./store').Phase9State }).phase9_status
        if (p9) {
          store.getState().setPhase9(p9)
        }
        const p10 = (payload as { phase10_status?: import('./store').Phase10State }).phase10_status
        if (p10) {
          store.getState().setPhase10(p10)
        }
        const p11 = (payload as { phase11_status?: import('./store').Phase11State }).phase11_status
        if (p11) {
          store.getState().setPhase11(p11)
        }
        const p13 = (payload as { phase13_status?: { streaming?: { audio_profile?: { warning?: string | null } } } }).phase13_status
        if (p13?.streaming?.audio_profile) {
          const warn = p13.streaming.audio_profile.warning ?? null
          store.getState().setBtAudioWarning(warn)
          fishAudioServiceInstance.setBluetoothActiveHint(Boolean(warn))
        }
        const p15 = (payload as { phase15_mode?: { mode?: import('./store').ExecutionModeType } }).phase15_mode
        if (p15?.mode) {
          store.getState().setExecutionMode(p15.mode)
        }
        const p16 = (payload as {
          phase16_state?: {
            identity?: import('./store').AssistantIdentity
            internet_online?: boolean
            orb_running?: boolean
            orb_color?: 'blue' | 'red'
            hud_color?: 'blue' | 'red'
          }
        }).phase16_state
        if (p16) {
          if (p16.identity === 'jarvis' || p16.identity === 'ultron') {
            store.getState().setIdentity(p16.identity)
          }
          if (typeof p16.internet_online === 'boolean') {
            store.getState().setInternetOnline(p16.internet_online)
          }
          if (typeof p16.orb_running === 'boolean') {
            store.getState().setOrbRunning(p16.orb_running)
          }
          if (p16.orb_color && p16.hud_color) {
            store.getState().setPhase16Colors(p16.orb_color, p16.hud_color)
          }
        }
        if (getControlToken()) {
          void refreshPhase8Stats()
        }
      }
    })

    const unbindSttPartial = wsService.on('stt_partial', (data: unknown) => {
      const payload = data as {
        text?: string
        language?: string
        latency_ms?: number
        speculative_plan?: {
          intent_category?: string
          side_effect_blocked?: boolean
          is_interruption?: boolean
        }
      }
      if (payload?.text) {
        store.getState().setPartialTranscript(payload.text)
        store.getState().setCaption(payload.text)
      }
      const plan = payload?.speculative_plan
      if (plan?.is_interruption) {
        store.getState().setSpeculativeBadge('INTERRUPT DETECTED')
      } else if (plan?.side_effect_blocked) {
        store.getState().setSpeculativeBadge('SPEC: ACTION HELD UNTIL FINAL')
      } else if (plan?.intent_category && plan.intent_category !== 'empty') {
        store.getState().setSpeculativeBadge(`SPEC: ${plan.intent_category.replace(/_/g, ' ').toUpperCase()}`)
      }
    })

    const unbindSttFinal = wsService.on('stt_final', (data: unknown) => {
      const payload = data as { text?: string; latency_ms?: number; reused_early_transcript?: boolean }
      store.getState().setMicStreaming(false)
      store.getState().setPartialTranscript('')
      store.getState().setSpeculativeBadge(
        payload?.reused_early_transcript ? 'EARLY STT REUSED (0 EXTRA CALL)' : '',
      )
      if (typeof payload?.latency_ms === 'number') {
        const curM = store.getState().latencyMetrics
        store.getState().setLatencyMetrics({ ...curM, sttMs: Math.round(payload.latency_ms), recordedAt: Date.now() })
      }
      if (payload?.text) {
        store.getState().pushTurn({ id: newId(), role: 'user', text: payload.text })
        store.getState().setPhase('thinking')
      }
    })

    const unbindWsStreamStart = wsService.on('stream_start', () => {
      const st = store.getState()
      if (st.phase === 'listening' || st.phase === 'thinking' || st.phase === 'dormant') {
        st.setPhase('speaking')
        st.pushTurn({ id: newId(), role: 'jarvis', text: '' })
      }
    })

    const unbindWsStreamDelta = wsService.on('stream_delta', (data: unknown) => {
      const payload = data as { delta?: string }
      if (payload?.delta) {
        store.getState().appendToLastTurn(payload.delta)
      }
    })

    const unbindWsStreamEnd = wsService.on('stream_end', () => {
      const st = store.getState()
      st.setSpeculativeBadge('')
      // Keep 'speaking' phase & mic paused if sentence audio chunks are still queued or playing
      if (st.phase === 'speaking' && !fishAudioServiceInstance.isPlayingOrQueued()) {
        st.setPhase('dormant')
      }
    })

    const unbindStreamCancel = wsService.on('audio_stream_cancelled', () => {
      store.getState().setMicStreaming(false)
      store.getState().setPartialTranscript('')
      store.getState().setSpeculativeBadge('')
    })

    const unbindPhase7 = wsService.on('phase7_update', (data: unknown) => {
      const p7 = data as import('./store').Phase7State
      if (p7 && Array.isArray(p7.servers)) {
        store.getState().setPhase7(p7)
      }
    })

    const unbindDevTask = wsService.on('dev_task_update', (data: unknown) => {
      const payload = data as import('./store').DevTaskTelemetry
      if (payload?.id) {
        store.getState().setDevTask(payload)
        if (['completed', 'failed', 'cancelled'].includes(payload.status)) {
          void refreshPhase8Stats()
        }
      }
    })

    const unbindProfileReq = wsService.on('profile_selection_required', (data: unknown) => {
      const payload = data as { profiles?: import('./store').ChromeProfileOption[] }
      if (payload?.profiles) {
        store.getState().setPendingProfiles(payload.profiles)
      }
    })

    const unbindProfileClear = wsService.on('profile_selection_cleared', () => {
      store.getState().setPendingProfiles(null)
    })

    const unbindApprovalReq = wsService.on('approval_required', (data: unknown) => {
      const payload = data as import('./store').PendingApprovalItem
      if (payload?.id) {
        store.getState().setPendingApproval(payload)
      }
    })

    const unbindApprovalResolved = wsService.on('approval_resolved', (data: unknown) => {
      const payload = data as { id?: string; speech_response?: string }
      const cur = store.getState().pendingApproval
      if (!cur || !payload?.id || cur.id === payload.id) {
        store.getState().setPendingApproval(null)
      }
    })

    const unbindApprovalExpired = wsService.on('approval_expired', (data: unknown) => {
      const payload = data as { id?: string }
      const cur = store.getState().pendingApproval
      if (cur && (!payload?.id || cur.id === payload.id)) {
        store.getState().setPendingApproval(null)
      }
    })

    const unbindEmergencyState = wsService.on('emergency_stop_state', (data: unknown) => {
      const payload = data as { active?: boolean }
      const active = Boolean(payload?.active)
      store.getState().setEmergencyStopped(active)
      if (active) {
        store.getState().setPendingApproval(null)
        store.getState().setPendingProfiles(null)
        aiService.interrupt()
        silence()
      }
    })

    const unbindInterrupted = wsService.on('speech_interrupted', () => {
      silence()
    })

    const unbindReminderDue = wsService.on('reminder_due', (data: unknown) => {
      const payload = data as { speech_response?: string }
      const msg = payload?.speech_response
      if (msg && !store.getState().emergencyStopped) {
        store.getState().setCaption(msg)
        store.getState().pushTurn({ id: newId(), role: 'jarvis', text: msg })
      }
    })

    const drainProactiveQueue = () => {
      const st = store.getState()
      if (st.emergencyStopped) {
        proactiveQueue.current = []
        return
      }
      const busy =
        st.phase === 'listening' ||
        st.phase === 'thinking' ||
        st.phase === 'tooling' ||
        st.phase === 'speaking' ||
        st.phase === 'waking' ||
        speaker.current !== null
      if (busy || proactiveQueue.current.length === 0) return
      const next = proactiveQueue.current.shift()
      if (!next) return
      st.setCaption(next.msg)
      st.pushTurn({ id: newId(), role: 'jarvis', text: next.msg })
      if (next.audioB64) {
        pauseMicForSpeech()
        void fishAudioServiceInstance.playBase64(next.audioB64).finally(() => resumeMicAfterSpeech())
      } else if (next.announceVoice && st.phase !== 'offline' && st.phase !== 'boot') {
        const spk = createSpeaker()
        speaker.current = spk
        pauseMicForSpeech()
        spk.say(next.msg)
        void spk.end().finally(() => {
          if (speaker.current === spk) speaker.current = null
          resumeMicAfterSpeech()
        })
      }
    }

    const unbindPhase9Update = wsService.on('phase9_update', () => {
      if (!getControlToken()) return
      void automationService.getPhase9Status().then((p9) => {
        if (p9) store.getState().setPhase9(p9)
      })
    })

    const unbindProactiveNotif = wsService.on('proactive_notification', (data: unknown) => {
      const payload = data as {
        notification?: { message?: string; announce_voice?: boolean }
        speech_response?: string
        audio_b64?: string
      }
      const msg = payload?.speech_response || payload?.notification?.message
      if (msg && !store.getState().emergencyStopped) {
        proactiveQueue.current.push({
          msg,
          announceVoice: Boolean(payload?.notification?.announce_voice ?? true),
          audioB64: payload?.audio_b64,
        })
        drainProactiveQueue()
      }
      if (!getControlToken()) return
      void automationService.getPhase9Status().then((p9) => {
        if (p9) store.getState().setPhase9(p9)
      })
    })

    const unbindProactiveQueued = wsService.on('proactive_queued', () => {
      if (!getControlToken()) return
      void automationService.getPhase9Status().then((p9) => {
        if (p9) store.getState().setPhase9(p9)
      })
    })

    const unbindAudioReady = wsService.on('audio_ready', (data: unknown) => {
      const payload = data as { audio?: string; text?: string }
      if (payload?.audio) {
        pauseMicForSpeech()
        const st = store.getState()
        if (st.phase !== 'offline' && st.phase !== 'boot') {
          st.setPhase('speaking')
        }
        fishAudioServiceInstance.enqueueBase64(payload.audio, undefined, undefined, payload.text)
      }
    })

    const applyPhase16Payload = (data: unknown) => {
      const p = data as {
        identity?: import('./store').AssistantIdentity
        internet_online?: boolean
        orb_color?: 'blue' | 'red'
        hud_color?: 'blue' | 'red'
      }
      if (!p) return
      if (p.identity === 'jarvis' || p.identity === 'ultron') {
        store.getState().setIdentity(p.identity)
      }
      if (typeof p.internet_online === 'boolean') {
        store.getState().setInternetOnline(p.internet_online)
      }
      if (p.orb_color && p.hud_color) {
        store.getState().setPhase16Colors(p.orb_color, p.hud_color)
      }
    }

    const unbindIdentityState = wsService.on('identity_state', applyPhase16Payload)
    const unbindConnectivityState = wsService.on('connectivity_state', applyPhase16Payload)
    const unbindPhase16State = wsService.on('phase16_state', applyPhase16Payload)

    const pingInterval = setInterval(() => {
      if (!wsService.isConnected) {
        wsService.connect()
        void backendService.checkHealth().then((h) => {
          store.getState().setBackendOnline(h.status === 'ok' || h.status === 'online' || h.status === 'offline')
        })
      } else {
        wsService.send('ping', {})
        void refreshPhase8Stats()
        drainProactiveQueue()
      }
    }, 8000)

    return () => {
      clearInterval(pingInterval)
      unbindConn()
      unbindSttPartial()
      unbindSttFinal()
      unbindWsStreamStart()
      unbindWsStreamDelta()
      unbindWsStreamEnd()
      unbindStreamCancel()
      unbindPhase7()
      unbindPhase9Update()
      unbindProactiveNotif()
      unbindProactiveQueued()
      unbindDevTask()
      unbindProfileReq()
      unbindProfileClear()
      unbindApprovalReq()
      unbindApprovalResolved()
      unbindApprovalExpired()
      unbindEmergencyState()
      unbindInterrupted()
      unbindReminderDue()
      unbindAudioReady()
      unbindIdentityState()
      unbindConnectivityState()
      unbindPhase16State()
      streamAudio.cancel()
      wsService.disconnect()
    }
  }, [])

  useEffect(() => {
    const busy =
      phase === 'listening' ||
      phase === 'thinking' ||
      phase === 'tooling' ||
      phase === 'speaking' ||
      phase === 'waking'
    if (wsService.isConnected) {
      wsService.send('speech_state', { speech_busy: busy })
      wsService.send('set_orb_phase', { phase })
    }
    if (!busy && !store.getState().emergencyStopped && proactiveQueue.current.length > 0 && !speaker.current) {
      const next = proactiveQueue.current.shift()
      if (next) {
        store.getState().setCaption(next.msg)
        store.getState().pushTurn({ id: newId(), role: 'jarvis', text: next.msg })
        if (next.audioB64) {
          pauseMicForSpeech()
          void fishAudioServiceInstance.playBase64(next.audioB64).finally(() => resumeMicAfterSpeech())
        } else if (next.announceVoice && phase !== 'offline' && phase !== 'boot') {
          const spk = createSpeaker()
          speaker.current = spk
          pauseMicForSpeech()
          spk.say(next.msg)
          void spk.end().finally(() => {
            if (speaker.current === spk) speaker.current = null
            resumeMicAfterSpeech()
          })
        }
      }
    }
  }, [phase])

  useEffect(() => {
    if (phase !== 'offline') return
    let live: { stop: () => void } | null = null
    let gone = false
    void listenForClap(() => {
      if (!gone) void powerOn()
    }).then((l) => {
      if (gone) l.stop()
      else live = l
    })
    return () => {
      gone = true
      live?.stop()
    }
  }, [phase])

  useEffect(() => {
    let raf = 0

    const pump = () => {
      const st = store.getState()
      const lvl =
        st.phase === 'speaking' && speaker.current
          ? speaker.current.level()
          : micLevel()
      st.setLevel(lvl)
      raf = requestAnimationFrame(pump)
    }
    pump()

    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        const cur = store.getState().phase
        if (cur !== 'offline' && cur !== 'boot') {
          e.preventDefault()
          handleInterrupt('keyboard_escape')
          return
        }
      }
      const tag = (e.target as HTMLElement)?.tagName
      if (tag === 'INPUT' || tag === 'TEXTAREA') return

      if (e.key === 'v' && !e.repeat && !e.metaKey && !e.ctrlKey && !e.altKey) {
        e.preventDefault()
        const name = cycleVoice()
        store.getState().setVoice(name)
        silence()
        pauseMicForSpeech()
        const demo = createSpeaker()
        speaker.current = demo
        demo.say(`Voice set to ${name.replace(/\(.*?\)/g, '').trim()}. At your service, sir.`)
        void demo.end().finally(() => {
          if (speaker.current === demo) speaker.current = null
          resumeMicAfterSpeech()
        })
        return
      }

      if ((e.key === 'g' || e.key === 'G') && !e.repeat && !e.metaKey && !e.ctrlKey && !e.altKey) {
        e.preventDefault()
        if (cameraToggling.current) return
        cameraToggling.current = true
        void camera
          .withCaptureLock(async () => {
            const on = store.getState().gestures
            if (on) {
              hands.disableHands()
              store.getState().closeBlade('live-camera')
              camera.releaseCamera()
              store.getState().setGestures(false)
              store.getState().setLooking(null)
              return
            }
            store.getState().setError(null)
            store.getState().setLooking('OPENING LIVE CAMERA')
            try {
              await camera.holdCamera()
              camera.startBuffer()
              await hands.enableHands()
              store.getState().setGestures(true)
              store.getState().setLooking('LIVE CAMERA ACTIVE · BRAND & OBJECT LOCK')
              store.getState().pushBlade({
                id: 'live-camera',
                title: 'LIVE OPTICAL FEED',
                kind: 'camera',
                mode: 'live',
                size: 'compact',
                hold: 'sticky',
              })
            } catch (err) {
              camera.releaseCamera()
              store.getState().setGestures(false)
              store.getState().setLooking(null)
              store.getState().setError(`Live camera unavailable: ${(err as Error)?.message ?? err}`)
            }
          })
          .finally(() => {
            cameraToggling.current = false
          })
        return
      }

      // Test Fish Audio English Sentence: T
      if ((e.key === 't' || e.key === 'T') && !e.repeat && !e.metaKey && !e.ctrlKey && !e.altKey) {
        e.preventDefault()
        silence()
        pauseMicForSpeech()
        store.getState().setPhase('speaking')
        store.getState().pushTurn({
          id: newId(),
          role: 'jarvis',
          text: 'Hello! I am JARVIS, your personal AI assistant. How may I help you today?',
        })
        void fishAudioServiceInstance.playTestSentence('en', undefined, () => {
          store.getState().setPhase('dormant')
          resumeMicAfterSpeech()
        })
        return
      }

      if (e.key === 'Escape') {
        e.preventDefault()
        if (store.getState().phase !== 'offline') handleInterrupt()
        return
      }

      if (e.code !== 'Space' || e.repeat) return
      e.preventDefault()

      const curPhase = store.getState().phase
      if (curPhase === 'offline') {
        void powerOn()
        return
      }

      if (
        curPhase === 'thinking' ||
        curPhase === 'tooling' ||
        curPhase === 'speaking'
      ) {
        handleInterrupt()
        return
      }

      // Phase 13 Push-to-Talk: prefer low-latency 16kHz PCM WebSocket streaming with EarlyTranscriber;
      // fall back seamlessly to REST `/api/audio/transcribe` when WebSocket is offline.
      // Keep strictly ONE active microphone listener: pause SpeechRecognition during PTT stream/recording
      voice.current?.pause()
      spaceDownAt.current = Date.now()
      store.getState().setPhase('listening')
      store.getState().setPartialTranscript('')
      store.getState().setSpeculativeBadge('')
      if (wsService.isConnected) {
        const curState = store.getState()
        const history = curState.turns.map((t) => ({
          role: t.role === 'jarvis' ? 'assistant' : 'user',
          content: t.text,
        }))
        const docIds = curState.attachedDocs.filter((d) => d.active !== false).map((d) => d.doc_id)
        store.getState().setMicStreaming(true)
        store.getState().setCaption('STREAMING MIC (ENGLISH)...')
        void streamAudio
          .start({
            language: 'en',
            mode: 'ptt',
            autoRespond: true,
            history,
            docIds,
          })
          .then((ok) => {
            if (!ok) {
              store.getState().setMicStreaming(false)
              store.getState().setCaption('RECORDING MIC FOR STT...')
              void audioRecorder.start()
            }
          })
      } else {
        store.getState().setCaption('RECORDING MIC FOR STT...')
        void audioRecorder.start()
      }
    }

    const onKeyUp = async (e: KeyboardEvent) => {
      const tag = (e.target as HTMLElement)?.tagName
      if (tag === 'INPUT' || tag === 'TEXTAREA') return
      if (e.code !== 'Space') return

      const downAt = spaceDownAt.current
      spaceDownAt.current = null
      if (downAt === null) return

      const duration = Date.now() - downAt

      if (streamAudio.streaming) {
        store.getState().setMicStreaming(false)
        if (duration < 350) {
          streamAudio.cancel()
          onWake('')
          return
        }
        const curState = store.getState()
        const history = curState.turns.map((t) => ({
          role: t.role === 'jarvis' ? 'assistant' : 'user',
          content: t.text,
        }))
        const docIds = curState.attachedDocs.filter((d) => d.active !== false).map((d) => d.doc_id)
        store.getState().setCaption('FINALIZING STREAM...')
        streamAudio.finish({ history, docIds, autoRespond: true })
        resumeMicAfterSpeech()
        return
      }

      if (audioRecorder.recording) {
        store.getState().setCaption('TRANSCRIBING AUDIO...')
        const recorded = await audioRecorder.stop()
        if (recorded && recorded.blob.size > 2000) {
          try {
            const sttStarted = performance.now()
            const formData = new FormData()
            formData.append('file', recorded.blob, 'voice_input.webm')
            formData.append('language', 'en')
            const res = await fetch(`${BACKEND_URL}/api/audio/transcribe`, {
              method: 'POST',
              headers: authHeaders(),
              body: formData,
            })
            if (res.ok) {
              const data = await res.json()
              const transcript = data.text?.trim()
              const sttMs = Math.round(typeof data.latency_ms === 'number' ? data.latency_ms : performance.now() - sttStarted)
              const curM = store.getState().latencyMetrics
              store.getState().setLatencyMetrics({ ...curM, sttMs, recordedAt: Date.now() })
              if (transcript) {
                store.getState().setCaption('')
                void respond(transcript)
                return
              }
            }
          } catch (err) {
            console.warn('[Gemini STT] Transcription error:', err)
          }
        }
        store.getState().setCaption('')
      }

      if (duration < 350) {
        onWake('')
      } else {
        resumeMicAfterSpeech()
      }
    }

    window.addEventListener('keydown', onKey)
    window.addEventListener('keyup', onKeyUp)

    return () => {
      cancelAnimationFrame(raf)
      window.removeEventListener('keydown', onKey)
      window.removeEventListener('keyup', onKeyUp)
      clearIdle()
      voice.current?.stop()
      speaker.current?.cancel()
      if (store.getState().gestures) camera.releaseCamera()
      hands.disableHands()
    }
  }, [])

  const handleApprovalDecision = async (
    id: string,
    decision: 'approve' | 'deny',
    always = false,
  ) => {
    store.getState().setPendingApproval(null)
    if (wsService.isConnected) {
      wsService.send('approval_decision', { id, decision, always })
      return
    }
    const res = await automationService.decideApproval(id, decision, always)
    if (res.speech_response) {
      store.getState().pushTurn({ id: newId(), role: 'jarvis', text: res.speech_response })
    }
  }

  const handleToggleEmergencyStop = async () => {
    const active = store.getState().emergencyStopped
    if (!active) {
      turn.current++
      aiService.interrupt()
      silence()
      wsService.send('stop_speech', {})
      const res = await automationService.emergencyStop()
      store.getState().setEmergencyStopped(true)
      store.getState().setPendingApproval(null)
      store.getState().setPendingProfiles(null)
      if (res.message) {
        store.getState().pushTurn({ id: newId(), role: 'jarvis', text: res.message })
      }
    } else {
      const res = await automationService.resetEmergencyStop()
      store.getState().setEmergencyStopped(false)
      if (res.message) {
        store.getState().pushTurn({ id: newId(), role: 'jarvis', text: res.message })
      }
    }
  }

  const handleCancelDevTask = async (taskId?: string) => {
    if (wsService.isConnected) {
      wsService.send('cancel_dev_task', { task_id: taskId ?? null })
      return
    }
    await automationService.cancelDevTask(taskId)
  }

  const handleDisconnectMcp = async (name: string) => {
    await automationService.disconnectMcpServer(name)
    const p7 = await automationService.getPhase7Status()
    if (p7) store.getState().setPhase7(p7)
  }

  const handleToggleSkill = async (name: string, enabled: boolean) => {
    await automationService.toggleSkill(name, enabled)
    const p7 = await automationService.getPhase7Status()
    if (p7) store.getState().setPhase7(p7)
  }

  const handleRunSkill = async (name: string) => {
    const res = await automationService.runSkill(name)
    if (res.speech_response || res.error) {
      store.getState().pushTurn({
        id: newId(),
        role: 'jarvis',
        text: res.speech_response || res.error || `Skill ${name} executed.`,
      })
    }
  }

  const handleToggleMic = async () => {
    void fishAudioServiceInstance.unlock()
    const st = store.getState()
    if (st.phase === 'offline' || st.phase === 'boot') return
    if (streamAudio.streaming) {
      st.setMicStreaming(false)
      const history = st.turns.map((t) => ({
        role: t.role === 'jarvis' ? 'assistant' : 'user',
        content: t.text,
      }))
      const docIds = st.attachedDocs.filter((d) => d.active !== false).map((d) => d.doc_id)
      st.setCaption('FINALIZING STREAM...')
      streamAudio.finish({ history, docIds, autoRespond: true })
      resumeMicAfterSpeech()
      return
    }
    if (audioRecorder.recording) {
      st.setMicStreaming(false)
      st.setCaption('TRANSCRIBING AUDIO...')
      const recorded = await audioRecorder.stop()
      if (recorded && recorded.blob.size > 1500) {
        try {
          const sttStarted = performance.now()
          const formData = new FormData()
          formData.append('file', recorded.blob, 'voice_input.webm')
          formData.append('language', 'en')
          const res = await fetch(`${BACKEND_URL}/api/audio/transcribe`, {
            method: 'POST',
            headers: authHeaders(),
            body: formData,
          })
          if (res.ok) {
            const data = await res.json()
            const transcript = data.text?.trim()
            const curM = store.getState().latencyMetrics
            store.getState().setLatencyMetrics({
              ...curM,
              sttMs: Math.round(typeof data.latency_ms === 'number' ? data.latency_ms : performance.now() - sttStarted),
              recordedAt: Date.now(),
            })
            if (transcript) {
              st.setCaption('')
              void respond(transcript)
              return
            }
          }
        } catch (err) {
          console.warn('[Mic Button] Transcription error:', err)
        }
      }
      st.setCaption('')
      resumeMicAfterSpeech()
      return
    }
    voice.current?.pause()
    st.setPhase('listening')
    st.setPartialTranscript('')
    st.setSpeculativeBadge('')
    const history = st.turns.map((t) => ({
      role: t.role === 'jarvis' ? 'assistant' : 'user',
      content: t.text,
    }))
    const docIds = st.attachedDocs.filter((d) => d.active !== false).map((d) => d.doc_id)
    if (wsService.isConnected) {
      st.setMicStreaming(true)
      st.setCaption('LISTENING (ENGLISH)...')
      const ok = await streamAudio.start({
        language: 'en',
        mode: 'ptt',
        autoRespond: true,
        history,
        docIds,
      })
      if (!ok) {
        st.setMicStreaming(false)
        st.setCaption('RECORDING MIC (ENGLISH)...')
        st.setMicStreaming(true)
        await audioRecorder.start()
      }
    } else {
      st.setMicStreaming(true)
      st.setCaption('RECORDING MIC (ENGLISH)...')
      await audioRecorder.start()
    }
  }

  const handleToggleIdentity = async () => {
    const cur = store.getState().identity
    const next: import('./store').AssistantIdentity = cur === 'ultron' ? 'jarvis' : 'ultron'
    store.getState().setIdentity(next)
    const res = await automationService.setPhase16Identity(next, 'hud_switch')
    if (res?.success && (res.identity === 'jarvis' || res.identity === 'ultron')) {
      store.getState().setIdentity(res.identity)
      if (typeof res.internet_online === 'boolean') {
        store.getState().setInternetOnline(res.internet_online)
      }
      if (res.speech_response && store.getState().phase !== 'offline') {
        store.getState().pushTurn({ id: newId(), role: 'jarvis', text: res.speech_response })
      }
    } else if (!res?.success) {
      store.getState().setIdentity(cur)
    }
  }

  const handleToggleOrb = async () => {
    const nextStart = !store.getState().orbRunning
    const res = await automationService.togglePhase16Orb(nextStart)
    store.getState().setOrbRunning(Boolean(res?.running))
  }

  const handleSetExecutionMode = async (next: import('./store').ExecutionModeType) => {
    const cur = store.getState().executionMode
    store.getState().setExecutionMode(next)
    const res = await automationService.setPhase15ExecutionMode(next)
    if (res?.success && res.mode) {
      store.getState().setExecutionMode(res.mode as import('./store').ExecutionModeType)
    } else if (!res?.success) {
      store.getState().setExecutionMode(cur)
    }
  }

  const handleCycleExecutionMode = async () => {
    const order = ['autonomous', 'guide', 'preview'] as const
    const cur = store.getState().executionMode
    await handleSetExecutionMode(order[(order.indexOf(cur) + 1) % order.length])
  }

  const handleAttachPdf = async (file: File) => {
    store.getState().setCaption(`UPLOADING PDF: ${file.name}...`)
    const res = await automationService.uploadPhase12Pdf(file)
    store.getState().setCaption('')
    if (res && res.success) {
      store.getState().addAttachedDoc({
        doc_id: res.doc_id,
        filename: res.filename,
        page_count: res.page_count,
        ocr_pages: res.ocr_pages,
        table_count: res.table_count,
        redacted_categories: res.redacted_categories || [],
        injection_warnings: res.injection_warnings || [],
        active: true,
      })
      const ocrNote = res.ocr_pages > 0 ? ` (${res.ocr_pages} OCR page${res.ocr_pages > 1 ? 's' : ''})` : ''
      const redNote = (res.redacted_categories || []).length > 0 ? ' [Sensitive data auto-redacted]' : ''
      store.getState().pushTurn({
        id: newId(),
        role: 'jarvis',
        text: `PDF attached cleanly, sir: ${res.filename} (${res.page_count} page${res.page_count > 1 ? 's' : ''}${ocrNote}).${redNote} Ask me to summarize, answer questions with page citations, extract requirements, or compare it.`,
      })
    } else {
      store.getState().setError(res?.error || 'Could not upload PDF.')
    }
  }

  const handleRemoveAttachedDoc = async (docId: string) => {
    store.getState().removeAttachedDoc(docId)
    await automationService.deletePhase12Document(docId)
  }

  return (
    <>
      <Scene />
      <Hud
        onSendMessage={(msg, src) => void respond(msg, src ?? 'text')}
        onInterrupt={() => handleInterrupt('hud_abort_btn')}
        onApprovalDecision={(id, decision, always) => void handleApprovalDecision(id, decision, always)}
        onToggleEmergencyStop={() => void handleToggleEmergencyStop()}
        onCancelDevTask={(taskId) => void handleCancelDevTask(taskId)}
        onDisconnectMcp={(name) => void handleDisconnectMcp(name)}
        onToggleSkill={(name, enabled) => void handleToggleSkill(name, enabled)}
        onRunSkill={(name) => void handleRunSkill(name)}
        onCycleExecutionMode={() => void handleCycleExecutionMode()}
        onSetExecutionMode={(mode) => void handleSetExecutionMode(mode)}
        onToggleIdentity={() => void handleToggleIdentity()}
        onToggleOrb={() => void handleToggleOrb()}
        onToggleMic={() => void handleToggleMic()}
        onAttachPdf={(file) => void handleAttachPdf(file)}
        onRemoveAttachedDoc={(docId) => void handleRemoveAttachedDoc(docId)}
      />
      <Diagnostics />
      <Ignition onStart={() => void powerOn()} />
    </>
  )
}
