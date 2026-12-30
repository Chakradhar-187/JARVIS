import { useCallback, useEffect, useState } from 'react'
import { getPreferredMicDeviceId, setPreferredMicDeviceId } from '../lib/audio'
import { fishAudioServiceInstance } from '../services/audioService'
import {
  phase21Service,
  type Phase21AudioInfo,
  type Phase21PerfStatus,
  type Phase21ProvidersStatus,
} from '../services/phase21Service'
import { useStore, type ExecutionModeType } from '../store'

type Tab = 'audio' | 'perf' | 'providers' | 'systems' | 'logs'

interface AdvancedSettingsPanelProps {
  onClose: () => void
  onOpenMcp: () => void
  onOpenMemory: () => void
  onOpenJobs: () => void
  onOpenRouting: () => void
  onSetExecutionMode?: (mode: ExecutionModeType) => void
}

export function AdvancedSettingsPanel({
  onClose,
  onOpenMcp,
  onOpenMemory,
  onOpenJobs,
  onOpenRouting,
  onSetExecutionMode,
}: AdvancedSettingsPanelProps) {
  const identity = useStore((s) => s.identity)
  const executionMode = useStore((s) => s.executionMode)
  const latencyMetrics = useStore((s) => s.latencyMetrics)
  const [tab, setTab] = useState<Tab>('audio')

  // Audio state
  const [browserMics, setBrowserMics] = useState<MediaDeviceInfo[]>([])
  const [browserSpks, setBrowserSpks] = useState<MediaDeviceInfo[]>([])
  const [selMic, setSelMic] = useState(getPreferredMicDeviceId())
  const [selSpk, setSelSpk] = useState(fishAudioServiceInstance.getOutputDeviceId())
  const [vol, setVol] = useState(Math.round(fishAudioServiceInstance.getVolume() * 100))
  const [audioInfo, setAudioInfo] = useState<Phase21AudioInfo | null>(null)
  const [audioMsg, setAudioMsg] = useState('')

  // Perf state
  const [perf, setPerf] = useState<Phase21PerfStatus | null>(null)
  const [perfMsg, setPerfMsg] = useState('')

  // Providers & Logs
  const [provStatus, setProvStatus] = useState<Phase21ProvidersStatus | null>(null)
  const [safeLogs, setSafeLogs] = useState<Record<string, unknown> | null>(null)

  const refreshAudio = useCallback(async () => {
    try {
      if (navigator.mediaDevices?.enumerateDevices) {
        const list = await navigator.mediaDevices.enumerateDevices()
        setBrowserMics(list.filter((d) => d.kind === 'audioinput'))
        setBrowserSpks(list.filter((d) => d.kind === 'audiooutput'))
      }
    } catch {
      // ignore
    }
    const info = await phase21Service.getAudioDevices()
    if (info) {
      setAudioInfo(info)
      fishAudioServiceInstance.setBluetoothActiveHint(Boolean(info.bluetooth_connected_now))
    }
  }, [])

  const refreshPerf = useCallback(async () => {
    const p = await phase21Service.getPerfStatus()
    if (p) setPerf(p)
  }, [])

  useEffect(() => {
    if (tab === 'audio') void refreshAudio()
    if (tab === 'perf') void refreshPerf()
    if (tab === 'providers') void phase21Service.getProvidersStatus().then((r) => r && setProvStatus(r))
    if (tab === 'logs') void phase21Service.getSafeLogs().then((r) => r && setSafeLogs(r))
  }, [tab, refreshAudio, refreshPerf])

  const handleSaveAudio = async () => {
    setPreferredMicDeviceId(selMic)
    const outRes = await fishAudioServiceInstance.setOutputDeviceId(selSpk)
    fishAudioServiceInstance.setVolume(vol / 100)
    const micLabel = browserMics.find((m) => m.deviceId === selMic)?.label || 'System Default'
    const spkLabel = browserSpks.find((s) => s.deviceId === selSpk)?.label || 'System Default'
    const btMatch = /bluetooth|buds|airdopes|wireless|headset|earbud|airpods/i.test(`${micLabel} ${spkLabel}`)
    fishAudioServiceInstance.setBluetoothActiveHint(btMatch || Boolean(audioInfo?.bluetooth_connected_now))
    await phase21Service.saveAudioPrefs({
      input_device_id: selMic,
      input_device_label: micLabel,
      output_device_id: selSpk,
      output_device_label: spkLabel,
      output_volume: vol / 100,
    })
    setAudioMsg(
      outRes.sinkSupported
        ? outRes.applied
          ? 'Saved audio preferences and switched active output sink.'
          : 'Saved preferences (fallback to OS default sink).'
        : 'Saved preferences (browser routes output via Windows default audio device).',
    )
  }

  const handleTestChime = async () => {
    setAudioMsg('Playing 3-tone test chime through selected output...')
    try {
      await fishAudioServiceInstance.setOutputDeviceId(selSpk)
      fishAudioServiceInstance.setVolume(vol / 100)
      await fishAudioServiceInstance.playChimeTest()
      setAudioMsg('Chime playback finished — verify you heard 3 clear tones.')
    } catch (e) {
      setAudioMsg(`Chime failed: ${e instanceof Error ? e.message : String(e)}`)
    }
  }

  const handleTestVoice = async () => {
    setAudioMsg(`Testing ${identity.toUpperCase()} voice output...`)
    try {
      await fishAudioServiceInstance.setOutputDeviceId(selSpk)
      fishAudioServiceInstance.setVolume(vol / 100)
      await fishAudioServiceInstance.speak(
        identity === 'ultron'
          ? 'Audio output verified. Ultron channel is clear.'
          : 'Audio test complete, sir. All voice channels are clear.',
        undefined,
        () => setAudioMsg(`Finished ${identity.toUpperCase()} voice test.`),
        { purpose: 'response', identity },
      )
    } catch (e) {
      setAudioMsg(`Voice test failed: ${e instanceof Error ? e.message : String(e)}`)
    }
  }

  const handleBoostWindowsAudio = async () => {
    setAudioMsg('Unmuting & boosting browser/JARVIS Windows audio sessions...')
    const res = await phase21Service.boostAudioSessions(75)
    if (res?.success) {
      const sessInfo = (res.repaired_sessions?.length ?? 0) > 0 ? ` · Repaired: ${res.repaired_sessions!.join(', ')}` : ''
      setAudioMsg(`Output '${res.speaker}' ready (${res.master_volume_after_pct ?? '?'}% Windows master)${sessInfo}`)
      void refreshAudio()
    } else {
      setAudioMsg(`Audio boost unavailable: ${res?.error ?? 'backend unreachable'}`)
    }
  }

  const handlePerfMode = async (mode: 'auto' | 'balanced' | 'lightweight') => {
    const res = await phase21Service.setPerfMode(mode)
    if (res) {
      setPerf(res)
      setPerfMsg(`Performance mode set to ${mode.toUpperCase()} (active: ${res.active_profile.toUpperCase()}).`)
    }
  }

  const handleReclaim = async () => {
    const res = await phase21Service.reclaimMemory(true)
    if (res) {
      setPerfMsg(`Reclaimed ${res.freed_mb} MB (free RAM now ${Math.round(res.after_free_mb)} MB).`)
      void refreshPerf()
    }
  }

  return (
    <div className="phase7-drawer adv-drawer" role="dialog" aria-label="Advanced Settings">
      <div className="phase7-header">
        <span>ADVANCED SETTINGS &amp; DIAGNOSTICS</span>
        <button type="button" className="dev-dismiss-btn" onClick={onClose}>
          CLOSE
        </button>
      </div>

      <div className="adv-tabs">
        {(
          [
            ['audio', 'AUDIO & BT', 'Configure microphone, Bluetooth earphones, volume & test audio'],
            ['perf', 'PERFORMANCE', 'Monitor CPU/RAM/GPU/disk & adaptive lightweight mode'],
            ['providers', 'AI PROVIDERS', 'View free-only AI providers & circuit breakers'],
            ['systems', 'SYSTEMS', 'Open MCP, Memory/RAG, Jobs, Routing & Execution Mode'],
            ['logs', 'LOGS', 'Inspect redacted runtime status snapshot (zero secrets)'],
          ] as [Tab, string, string][]
        ).map(([id, label, tip]) => (
          <button
            key={id}
            type="button"
            className={`adv-tab ${tab === id ? 'adv-tab-active' : ''}`}
            onClick={() => setTab(id)}
            title={tip}
          >
            {label}
          </button>
        ))}
      </div>

      {tab === 'audio' && (
        <div className="phase7-sec">
          <div className="adv-desc">
            Choose separate microphone and output devices. During replies, JARVIS pauses mic capture automatically so Bluetooth earphones stay in loud A2DP Stereo instead of quiet Hands-Free mono.
          </div>
          {audioInfo && (
            <div className={`adv-note ${audioInfo.bluetooth_connected_now ? 'ok' : 'warn'}`}>
              {audioInfo.diagnosis}
              {typeof audioInfo.windows_volume_pct === 'number' && (
                <>
                  {' '}
                  (Windows master volume: <strong>{Math.round(audioInfo.windows_volume_pct)}%</strong>
                  {audioInfo.windows_muted ? ' — MUTED' : ''})
                </>
              )}
            </div>
          )}

          <label className="adv-label">Microphone Input (Laptop / Bluetooth)</label>
          <div className="adv-row">
            <select className="adv-select" value={selMic} onChange={(e) => setSelMic(e.target.value)}>
              <option value="default">Auto (System Default Microphone)</option>
              {browserMics.map((m, i) => (
                <option key={m.deviceId || i} value={m.deviceId}>
                  {m.label || `Microphone ${i + 1}`}
                </option>
              ))}
            </select>
            <button type="button" className="dev-dismiss-btn" onClick={() => void refreshAudio()} title="Re-scan connected audio devices">
              REFRESH
            </button>
          </div>

          <label className="adv-label">Speaker / Earphone Output (Laptop / Bluetooth)</label>
          <select className="adv-select" value={selSpk} onChange={(e) => setSelSpk(e.target.value)}>
            <option value="default">Auto (System Default Output)</option>
            {browserSpks.map((s, i) => (
              <option key={s.deviceId || i} value={s.deviceId}>
                {s.label || `Output Device ${i + 1}`}
              </option>
            ))}
          </select>

          <label className="adv-label">Output Gain Boost: {vol}%</label>
          <input
            type="range"
            min={15}
            max={100}
            value={vol}
            onChange={(e) => setVol(Number(e.target.value))}
            className="adv-slider"
          />

          <div className="adv-btn-row">
            <button type="button" className="hud-btn" onClick={() => void handleSaveAudio()} title="Save mic, speaker, and volume preferences">
              SAVE PREFS
            </button>
            <button type="button" className="hud-btn hud-btn-clear" onClick={() => void handleTestChime()} title="Play 3-tone test chime on selected output">
              TEST CHIME
            </button>
            <button type="button" className="hud-btn hud-btn-clear" onClick={() => void handleTestVoice()} title="Play current JARVIS/ULTRON voice sample">
              TEST VOICE
            </button>
            <button type="button" className="hud-btn hud-btn-clear" onClick={() => void handleBoostWindowsAudio()} title="Unmute app audio sessions and lift quiet Windows master volume to 75%">
              UNMUTE &amp; BOOST 75%
            </button>
          </div>
          {audioMsg && <div className="adv-msg">{audioMsg}</div>}
          {audioInfo && audioInfo.paired_bluetooth_headsets.length > 0 && (
            <div className="phase7-empty">
              Paired BT profiles detected: {audioInfo.paired_bluetooth_headsets.join(', ')}
            </div>
          )}
        </div>
      )}

      {tab === 'perf' && (
        <div className="phase7-sec">
          <div className="adv-desc">
            Adaptive optimization tailored for Intel Core i3-1315U / 8 GB RAM. Heavy models unload automatically under tight RAM. Unrelated Windows apps are never terminated.
          </div>
          {perf ? (
            <div className="adv-metrics">
              <div><strong>Profile:</strong> {perf.active_profile.toUpperCase()} (override: {perf.mode_override.toUpperCase()})</div>
              <div><strong>CPU:</strong> {perf.cpu.percent ?? 0}% ({perf.cpu.physical_cores}C/{perf.cpu.logical_cores}T)</div>
              <div><strong>RAM:</strong> {perf.ram.available_gb} / {perf.ram.total_gb} GB free ({perf.ram.used_pct}% used, swap {perf.ram.swap_used_mb} MB)</div>
              <div><strong>Disk:</strong> {perf.disk.free_gb} GB free ({perf.disk.used_pct}% used)</div>
              <div><strong>GPU:</strong> {perf.gpu.name}</div>
              <div><strong>JARVIS RSS:</strong> {perf.jarvis_process.rss_mb} MB · Orb: {perf.jarvis_process.orb?.running ? `${perf.jarvis_process.orb.rss_mb} MB` : 'OFF'}</div>
              <div><strong>Loaded Models:</strong> Qwen={perf.jarvis_process.models_loaded?.local_qwen ? 'ON' : 'UNLOADED'} · Whisper={perf.jarvis_process.models_loaded?.whisper ? 'ON' : 'UNLOADED'}</div>
              {latencyMetrics && (
                <div>
                  <strong>Last Turn Latency:</strong> STT={latencyMetrics.sttMs ?? 0}ms · TTFT={latencyMetrics.ttftMs ?? '?'}ms · TTFA={latencyMetrics.ttfaMs ?? '?'}ms · Total={latencyMetrics.totalMs ?? '?'}ms ({latencyMetrics.provider ?? 'auto'})
                </div>
              )}
            </div>
          ) : (
            <div className="adv-metrics">
              <div>Loading live CPU / RAM telemetry...</div>
              {latencyMetrics && (
                <div>
                  <strong>Last Turn Latency:</strong> STT={latencyMetrics.sttMs ?? 0}ms · TTFT={latencyMetrics.ttftMs ?? '?'}ms · TTFA={latencyMetrics.ttfaMs ?? '?'}ms · Total={latencyMetrics.totalMs ?? '?'}ms ({latencyMetrics.provider ?? 'auto'})
                </div>
              )}
            </div>
          )}
          <div className="adv-btn-row">
            {(['auto', 'balanced', 'lightweight'] as const).map((m) => (
              <button
                key={m}
                type="button"
                className={`hud-btn ${perf?.mode_override === m ? '' : 'hud-btn-clear'}`}
                onClick={() => void handlePerfMode(m)}
              >
                {m.toUpperCase()}
              </button>
            ))}
            <button type="button" className="hud-btn hud-btn-clear" onClick={() => void handleReclaim()} title="Unload idle Qwen, Whisper, ONNX & screenshot caches">
              RECLAIM RAM
            </button>
            <button type="button" className="dev-dismiss-btn" onClick={() => void refreshPerf()}>
              REFRESH
            </button>
          </div>
          {perfMsg && <div className="adv-msg">{perfMsg}</div>}
        </div>
      )}

      {tab === 'providers' && (
        <div className="phase7-sec">
          <div className="adv-desc">
            Free-only AI failover chain: Gemini → Groq → NVIDIA Nemotron → OpenRouter (:free) → Local Qwen. Circuit breakers skip failing providers automatically to avoid quota waste and duplicate actions.
          </div>
          {provStatus ? (
            Object.entries(provStatus.providers).map(([name, info]) => (
              <div key={name} className="phase7-row">
                <div>
                  <span className={`phase7-dot ${(info.configured || info.model_ready) && info.breaker?.state !== 'open' ? 'on' : 'off'}`} />
                  <strong>{name.toUpperCase()}</strong> · {info.model || info.default_model || (info.loaded ? 'loaded' : 'ready')}
                </div>
                <span className="adv-pill-mini">
                  {info.breaker ? info.breaker.state.toUpperCase() : info.model_ready ? 'LOCAL' : 'OFF'}
                </span>
              </div>
            ))
          ) : (
            <div className="phase7-empty">Loading provider telemetry...</div>
          )}
          <div className="adv-btn-row">
            <button type="button" className="hud-btn hud-btn-clear" onClick={onOpenRouting}>
              OPEN FULL ROUTING MATRIX
            </button>
          </div>
        </div>
      )}

      {tab === 'systems' && (
        <div className="phase7-sec">
          <div className="adv-desc">
            Technical modules moved here to keep the main HUD clean and uncluttered.
          </div>
          <div className="adv-sys-grid">
            <button type="button" className="adv-sys-card" onClick={onOpenMcp}>
              <strong>MCP &amp; SKILLS</strong>
              <span>Connected MCP servers, dynamic tools &amp; reusable skills</span>
            </button>
            <button type="button" className="adv-sys-card" onClick={onOpenMemory}>
              <strong>MEMORY &amp; RAG</strong>
              <span>Persistent facts, indexed documents &amp; token telemetry</span>
            </button>
            <button type="button" className="adv-sys-card" onClick={onOpenJobs}>
              <strong>JOBS &amp; ALERTS</strong>
              <span>Scheduled agents, deep research &amp; proactive alerts</span>
            </button>
            <button type="button" className="adv-sys-card" onClick={onOpenRouting}>
              <strong>ROUTING &amp; OFFLINE</strong>
              <span>Model scorecard, Whisper STT &amp; Windows startup</span>
            </button>
          </div>
          {onSetExecutionMode && (
            <>
              <div className="adv-label">Execution Safety Mode (currently {executionMode.toUpperCase()})</div>
              <div className="adv-btn-row">
                {(
                  [
                    ['autonomous', 'AUTONOMOUS', 'Executes authorized actions directly'],
                    ['guide', 'GUIDE', 'Observes screen & coaches step by step (read-only)'],
                    ['preview', 'PREVIEW', 'Explains planned actions before performing them'],
                  ] as [ExecutionModeType, string, string][]
                ).map(([m, label, tip]) => (
                  <button
                    key={m}
                    type="button"
                    className={`hud-btn ${executionMode === m ? '' : 'hud-btn-clear'}`}
                    onClick={() => onSetExecutionMode(m)}
                    title={tip}
                  >
                    {label}
                  </button>
                ))}
              </div>
            </>
          )}
        </div>
      )}

      {tab === 'logs' && (
        <div className="phase7-sec">
          <div className="adv-desc">
            Live redacted system status snapshot. API keys, bot tokens, and credentials are strictly excluded.
          </div>
          <pre className="dev-term-tail adv-logs">
            {safeLogs ? JSON.stringify(safeLogs, null, 2) : 'Loading safe logs...'}
          </pre>
        </div>
      )}
    </div>
  )
}
