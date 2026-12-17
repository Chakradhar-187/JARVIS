import { useEffect, useRef } from 'react'
import { Scene } from './scene/Scene'
import { Hud } from './ui/Hud'
import { Ignition } from './ui/Ignition'
import { Diagnostics } from './ui/Diagnostics'
import { useStore } from './store'
import { startVoice, type Voice, type VoiceMode } from './lib/voice'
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
import { authHeaders, setControlToken } from './services/controlAuth'
import { fishAudioServiceInstance } from './services/audioService'
import { audioRecorder } from './lib/audioRecorder'
import { BACKEND_URL } from './config'

const AWAIT_SPEECH_MS = 16000
const FOLLOW_UP_MS = 18000

const newId = () =>
  globalThis.crypto?.randomUUID?.() ??
  `id${Date.now().toString(36)}${Math.random().toString(36).slice(2, 10)}`

const NAME = '(?:jarvis|jarvys|jervis|travis|jarviss|java\'s|jarv)'
const BARE_NAME = new RegExp(`^(?:hey|hi|ok|okay|yo)?\\s*${NAME}[\\s,.!?]*$`, 'i')
const LEADING_NAME = new RegExp(`^(?:hey|hi|ok|okay|yo)?\\s*${NAME}\\b[\\s,.:!?-]*`, 'i')

export default function App() {
  const store = useStore
  const phase = useStore((s) => s.phase)
  const speaker = useRef<ReturnType<typeof createSpeaker> | null>(null)
  const voice = useRef<Voice | null>(null)
  const turn = useRef(0)
  const booting = useRef(false)
  const idleTimer = useRef<ReturnType<typeof setTimeout> | null>(null)
  const spaceDownAt = useRef<number | null>(null)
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

  const handleInterrupt = () => {
    silence()
    aiService.interrupt()
    wsService.send('stop_speech', {})
    turn.current++
    const s = store.getState()
    s.setActiveTool(null)
    music.working(false)
    sfx.duck(false)
    music.duck(false)
    s.setPhase('dormant')
  }

  const respond = async (said: string): Promise<void> => {
    const mine = ++turn.current
    const stale = () => mine !== turn.current

    clearIdle()
    const s = store.getState()
    s.clearPanels()
    s.clearBlades()
    s.setCaption('')
    s.pushTurn({ id: newId(), role: 'user', text: said })
    s.setPhase('thinking')

    const spk = createSpeaker()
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

    try {
      await aiService.streamAsk(said, history, {
        onDelta: (delta: string) => {
          if (stale()) return
          if (!started) {
            started = true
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
        onToolCall: (name: string) => {
          if (stale()) return
          if (!started) store.getState().setPhase('tooling')
          store.getState().setActiveTool(name)
          sfx.play('tool')
          music.working(true)
        },
      }, liveCameraB64)

      if (stale()) return
      await spk.end()
      if (stale()) return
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
    pauseMicForSpeech()
    const greeting = createSpeaker()
    speaker.current = greeting
    greeting.say('At your service, sir.')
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

    if (BARE_NAME.test(text)) {
      listen(AWAIT_SPEECH_MS)
      return
    }
    const said = text.replace(LEADING_NAME, '').trim()
    if (!said) {
      listen(AWAIT_SPEECH_MS)
      return
    }

    void respond(said)
  }

  const onPartial = (text: string) => {
    store.getState().setCaption(text)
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
        onWake,
        onSpeechStart,
        onPartial,
        onUtterance,
        onError: onVoiceError,
      })
    } catch (err) {
      console.warn('[jarvis] SpeechRecognition could not be armed:', err)
    }

    // Direct transition from 1st interface to 3rd interface (STANDBY)
    s.setPhase('dormant')
    booting.current = false
  }

  // Auto-connect to backend WebSocket & health checks
  useEffect(() => {
    fishAudioServiceInstance.setPlaybackHooks({
      onStart: () => {
        pauseMicForSpeech()
      },
      onEnd: () => {
        // Keep mic released while multi-sentence queue is still pumping; only resume when turn finishes
        if (!speaker.current) {
          resumeMicAfterSpeech()
        }
      },
    })

    void backendService.checkHealth().then((h) => {
      if (h.status === 'ok') {
        store.getState().setBackendOnline(true)
      }
    })

    wsService.connect()

    const refreshPhase8Stats = async () => {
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
      if (online) {
        if (typeof payload.control_token === 'string') {
          setControlToken(payload.control_token)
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
        void refreshPhase8Stats()
      }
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
      void automationService.getPhase9Status().then((p9) => {
        if (p9) store.getState().setPhase9(p9)
      })
    })

    const unbindProactiveQueued = wsService.on('proactive_queued', () => {
      void automationService.getPhase9Status().then((p9) => {
        if (p9) store.getState().setPhase9(p9)
      })
    })

    const unbindAudioReady = wsService.on('audio_ready', (data: unknown) => {
      const payload = data as { audio?: string }
      if (payload?.audio) {
        void fishAudioServiceInstance.playBase64(payload.audio)
      }
    })

    const pingInterval = setInterval(() => {
      if (!wsService.isConnected) {
        wsService.connect()
        void backendService.checkHealth().then((h) => {
          store.getState().setBackendOnline(h.status === 'ok')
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

      // Record voice for Gemini Speech Recognition
      spaceDownAt.current = Date.now()
      store.getState().setPhase('listening')
      store.getState().setCaption('RECORDING MIC FOR GEMINI STT...')
      void audioRecorder.start()
    }

    const onKeyUp = async (e: KeyboardEvent) => {
      const tag = (e.target as HTMLElement)?.tagName
      if (tag === 'INPUT' || tag === 'TEXTAREA') return
      if (e.code !== 'Space') return

      const downAt = spaceDownAt.current
      spaceDownAt.current = null
      if (downAt === null) return

      const duration = Date.now() - downAt

      if (audioRecorder.recording) {
        store.getState().setCaption('TRANSCRIBING WITH GEMINI...')
        const recorded = await audioRecorder.stop()
        if (recorded && recorded.blob.size > 2000) {
          try {
            const formData = new FormData()
            formData.append('file', recorded.blob, 'voice_input.webm')
            const res = await fetch(`${BACKEND_URL}/api/audio/transcribe`, {
              method: 'POST',
              headers: authHeaders(),
              body: formData,
            })
            if (res.ok) {
              const data = await res.json()
              const transcript = data.text?.trim()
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

  return (
    <>
      <Scene />
      <Hud
        onSendMessage={(msg) => void respond(msg)}
        onInterrupt={handleInterrupt}
        onApprovalDecision={(id, decision, always) => void handleApprovalDecision(id, decision, always)}
        onToggleEmergencyStop={() => void handleToggleEmergencyStop()}
        onCancelDevTask={(taskId) => void handleCancelDevTask(taskId)}
        onDisconnectMcp={(name) => void handleDisconnectMcp(name)}
        onToggleSkill={(name, enabled) => void handleToggleSkill(name, enabled)}
        onRunSkill={(name) => void handleRunSkill(name)}
      />
      <Diagnostics />
      <Ignition onStart={() => void powerOn()} />
    </>
  )
}
