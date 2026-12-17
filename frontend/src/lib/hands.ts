import * as camera from './camera'

/**
 * Lightweight optical motion-centroid pointer & honest gesture status.
 *
 * Preserves the full UI contract for `Pointer.tsx`, `Blades.tsx`, and `App.tsx`
 * without shipping ~15 MB WebAssembly MediaPipe weights on 7.6 GB RAM hardware.
 */

export const WRIST = 0
export const THUMB_TIP = 4
export const INDEX_TIP = 8

export const BONES: [number, number][] = [
  [0, 1], [1, 2], [2, 3], [3, 4],
  [0, 5], [5, 6], [6, 7], [7, 8],
  [0, 9], [9, 10], [10, 11], [11, 12],
  [0, 13], [13, 14], [14, 15], [15, 16],
  [0, 17], [17, 18], [18, 19], [19, 20],
  [5, 9], [9, 13], [13, 17],
]

export const TIPS: readonly number[] = [4, 8, 12, 16, 20]

export type Pt = { x: number; y: number }

export type TrackedHand = {
  points: Pt[]
  span: number
  pinched: boolean
  closeness: number
  x: number
  y: number
  gesture: string
  handedness: string
}

export const hand = {
  present: false,
  x: 0.5,
  y: 0.5,
  pinch: false,
  held: false,
  justPinched: false,
  justReleased: false,
  scroll: 0,
  frame: null as { left: number; top: number; right: number; bottom: number } | null,
}

export const hands: TrackedHand[] = []

export const diag = {
  enabled: false,
  mode: 'optical-motion-centroid' as const,
  hands: 0,
  pinchDistance: 1,
  pinchThreshold: 0.055,
  cursor: [0.5, 0.5] as [number, number],
  gesture: '',
  motionEnergy: 0,
  videoSize: [0, 0] as [number, number],
  lastError: '',
  supported: true,
}

if (typeof window !== 'undefined') {
  ;(window as unknown as Record<string, unknown>).__hands = diag
}

let activeVideo: HTMLVideoElement | null = null
let rafId = 0
let sampleCanvas: HTMLCanvasElement | null = null
let sampleCtx: CanvasRenderingContext2D | null = null
let prevLuma: Uint8Array | null = null
let smoothX = 0.5
let smoothY = 0.5

const W = 48
const H = 36

function stepMotion(): void {
  if (!diag.enabled) return
  try {
    const vid = activeVideo || camera.getVideoElement()
    if (vid && vid.readyState >= 2 && vid.videoWidth > 0 && vid.videoHeight > 0) {
      activeVideo = vid
      diag.videoSize = [vid.videoWidth, vid.videoHeight]
      if (!sampleCanvas) {
        sampleCanvas = document.createElement('canvas')
        sampleCanvas.width = W
        sampleCanvas.height = H
        sampleCtx = sampleCanvas.getContext('2d', { willReadFrequently: true })
      }
      if (sampleCtx) {
        sampleCtx.save()
        sampleCtx.translate(W, 0)
        sampleCtx.scale(-1, 1)
        sampleCtx.drawImage(vid, 0, 0, W, H)
        sampleCtx.restore()

        const data = sampleCtx.getImageData(0, 0, W, H).data
        const luma = new Uint8Array(W * H)
        let sumX = 0
        let sumY = 0
        let totalW = 0

        for (let y = 0; y < H; y++) {
          for (let x = 0; x < W; x++) {
            const p = (y * W + x) * 4
            const lum = (data[p] * 77 + data[p + 1] * 150 + data[p + 2] * 29) >> 8
            const idx = y * W + x
            luma[idx] = lum
            if (prevLuma) {
              const diff = Math.abs(lum - prevLuma[idx])
              if (diff > 22) {
                sumX += (x / W) * diff
                sumY += (y / H) * diff
                totalW += diff
              }
            }
          }
        }
        prevLuma = luma
        const avgEnergy = totalW / (W * H)
        diag.motionEnergy = Number(avgEnergy.toFixed(2))

        if (totalW > 180) {
          const cx = sumX / totalW
          const cy = sumY / totalW
          smoothX = smoothX * 0.72 + cx * 0.28
          smoothY = smoothY * 0.72 + cy * 0.28
          hand.present = true
          hand.x = smoothX
          hand.y = smoothY
          diag.hands = 1
          diag.cursor = [Number(smoothX.toFixed(3)), Number(smoothY.toFixed(3))]
          diag.gesture = avgEnergy > 2.2 ? 'motion-active' : 'motion-track'
        } else {
          hand.present = false
          diag.hands = 0
          diag.gesture = 'camera-live'
        }
      }
    }
  } catch (err) {
    diag.lastError = String((err as Error)?.message ?? err)
  }
  rafId = window.requestAnimationFrame(stepMotion)
}

export async function enableHands(video?: HTMLVideoElement): Promise<void> {
  activeVideo = video ?? camera.getVideoElement()
  prevLuma = null
  diag.enabled = true
  diag.lastError = ''
  diag.gesture = 'camera-live'
  if (typeof window !== 'undefined' && !rafId) {
    rafId = window.requestAnimationFrame(stepMotion)
  }
}

export function disableHands(): void {
  diag.enabled = false
  diag.hands = 0
  diag.gesture = ''
  diag.motionEnergy = 0
  activeVideo = null
  prevLuma = null
  if (rafId && typeof window !== 'undefined') {
    window.cancelAnimationFrame(rafId)
  }
  rafId = 0
  hand.present = false
  hand.pinch = false
  hand.held = false
  hand.justPinched = false
  hand.justReleased = false
  hand.scroll = 0
  hand.frame = null
  hands.length = 0
}

export function pinchCount(): number {
  return hands.filter((h) => h.pinched).length
}

export function frameSpan(_hand?: typeof hand, _w?: number, _h?: number): number | null {
  return null
}

export function peaceScroll(_hand?: typeof hand): number | null {
  return null
}
