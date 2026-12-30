/**
 * A single shared microphone stream plus an analyser, so the reactor can pulse
 * with the user's voice. Opening the mic more than once causes Chrome to drop
 * the earlier stream, so everything that needs audio goes through here.
 *
 * Bluetooth note: on Windows 11, merely setting track.enabled = false leaves
 * the OS Bluetooth headset locked in low-volume Hands-Free (HFP) mono profile.
 * releaseMicForTts() actually stops the capture tracks during JARVIS speech so
 * Windows switches cleanly to high-volume A2DP Stereo, and reacquireMic()
 * restores monitoring smoothly after playback ends.
 */

let stream: MediaStream | null = null
let ctx: AudioContext | null = null
let analyser: AnalyserNode | null = null
let buf: Uint8Array | null = null
let releasedForTts = false
let lastMicReleaseAt = 0
const MIC_PREF_KEY = 'jarvis.micDeviceId'
let preferredMicDeviceId =
  typeof localStorage !== 'undefined' ? localStorage.getItem(MIC_PREF_KEY) || 'default' : 'default'

export function getPreferredMicDeviceId(): string {
  return preferredMicDeviceId
}

export function setPreferredMicDeviceId(deviceId: string): void {
  const next = (deviceId || 'default').trim() || 'default'
  const changed = next !== preferredMicDeviceId
  preferredMicDeviceId = next
  if (typeof localStorage !== 'undefined') {
    localStorage.setItem(MIC_PREF_KEY, next)
  }
  // Re-open stream on next capture if user switched between laptop & Bluetooth mic
  if (changed && stream) {
    stream.getAudioTracks().forEach((t) => {
      try {
        t.stop()
      } catch {
        // ignore
      }
    })
    stream = null
    if (!releasedForTts && analyser) {
      analyser = null
      if (ctx && ctx.state !== 'closed') void ctx.close().catch(() => {})
      ctx = null
      buf = null
      void startAnalyser().catch(() => {})
    }
  }
}

/** Timestamp (performance.now) when the mic stream was last stopped for Bluetooth A2DP switch. */
export function getLastMicReleaseAt(): number {
  return lastMicReleaseAt
}

export async function getMic(): Promise<MediaStream> {
  if (stream && stream.getAudioTracks().some((t) => t.readyState === 'live')) {
    return stream
  }
  const baseAudio: MediaTrackConstraints = {
    echoCancellation: true,
    noiseSuppression: true,
    autoGainControl: true,
  }
  try {
    stream = await navigator.mediaDevices.getUserMedia({
      audio:
        preferredMicDeviceId && preferredMicDeviceId !== 'default'
          ? { ...baseAudio, deviceId: { ideal: preferredMicDeviceId } }
          : baseAudio,
    })
  } catch {
    // Graceful recovery if preferred Bluetooth mic disconnected
    stream = await navigator.mediaDevices.getUserMedia({ audio: baseAudio })
  }
  return stream
}

/**
 * Temporarily stop/release all live microphone capture tracks during TTS playback
 * so Windows Bluetooth headsets leave HFP telephony mode and switch cleanly to
 * crisp, full-volume A2DP Stereo output.
 */
export function setMicTrackPaused(paused: boolean): void {
  if (paused) {
    const hadLiveTracks = Boolean(stream && stream.getAudioTracks().some((t) => t.readyState === 'live'))
    releasedForTts = true
    if (hadLiveTracks) {
      lastMicReleaseAt = performance.now()
    }
    if (stream) {
      stream.getAudioTracks().forEach((track) => {
        try {
          track.enabled = false
          track.stop()
        } catch {
          // ignore
        }
      })
      stream = null
    }
    if (analyser || ctx) {
      try {
        analyser?.disconnect()
      } catch {
        // ignore
      }
      try {
        if (ctx && ctx.state !== 'closed') {
          void ctx.close()
        }
      } catch {
        // ignore
      }
      analyser = null
      ctx = null
      buf = null
    }
  } else {
    releasedForTts = false
    if (!analyser) {
      void startAnalyser().catch(() => {
        // Silent ignore if mic unavailable
      })
    }
  }
}

export async function startAnalyser(): Promise<void> {
  if (releasedForTts) return
  if (analyser && stream && stream.getAudioTracks().some((t) => t.readyState === 'live')) {
    return
  }
  const s = await getMic()
  // Crucial race guard: if TTS paused the mic while getUserMedia() was resolving,
  // immediately stop the newly acquired tracks so Windows Bluetooth cannot get trapped in HFP!
  if (releasedForTts) {
    s.getAudioTracks().forEach((t) => {
      try {
        t.enabled = false
        t.stop()
      } catch {
        // ignore
      }
    })
    if (stream === s) stream = null
    lastMicReleaseAt = performance.now()
    return
  }
  ctx = new AudioContext()
  const src = ctx.createMediaStreamSource(s)
  analyser = ctx.createAnalyser()
  analyser.fftSize = 512
  analyser.smoothingTimeConstant = 0.75
  src.connect(analyser)
  buf = new Uint8Array(analyser.frequencyBinCount)
}

/** 0..1 loudness. Returns 0 before the analyser is up or while paused for TTS. */
export function micLevel(): number {
  if (!analyser || !buf || releasedForTts) return 0
  analyser.getByteFrequencyData(buf as Uint8Array<ArrayBuffer>)
  let sum = 0
  for (let i = 4; i < buf.length; i++) sum += buf[i]
  const avg = sum / (buf.length - 4) / 255
  return Math.min(1, avg * 3.2)
}

/** Analyser fed from an <audio> element, so the orb reacts while JARVIS talks. */
export function attachOutputAnalyser(el: HTMLAudioElement): () => number {
  const c = new AudioContext()
  const src = c.createMediaElementSource(el)
  const a = c.createAnalyser()
  a.fftSize = 512
  a.smoothingTimeConstant = 0.7
  src.connect(a)
  a.connect(c.destination)
  const b = new Uint8Array(a.frequencyBinCount)
  return () => {
    a.getByteFrequencyData(b as Uint8Array<ArrayBuffer>)
    let sum = 0
    for (let i = 2; i < b.length; i++) sum += b[i]
    return Math.min(1, (sum / (b.length - 2) / 255) * 3)
  }
}
