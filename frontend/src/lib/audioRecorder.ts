/**
 * JARVIS Microphone Audio Recorder
 *
 * Captures microphone audio using the shared MediaStream for Gemini STT transcription.
 * Exports audio as binary Blob and Base64 string for WebSocket and REST communication.
 */

import { getMic } from './audio'

export interface RecordedAudio {
  blob: Blob
  mimeType: string
  base64: string
}

export class AudioRecorder {
  private mediaRecorder: MediaRecorder | null = null
  private chunks: Blob[] = []
  private isRecording = false

  async start(): Promise<void> {
    if (this.isRecording) return
    const stream = await getMic()
    this.chunks = []

    let mimeType = 'audio/webm'
    if (typeof MediaRecorder !== 'undefined') {
      if (MediaRecorder.isTypeSupported('audio/webm;codecs=opus')) {
        mimeType = 'audio/webm;codecs=opus'
      } else if (MediaRecorder.isTypeSupported('audio/webm')) {
        mimeType = 'audio/webm'
      } else if (MediaRecorder.isTypeSupported('audio/mp4')) {
        mimeType = 'audio/mp4'
      }
    }

    try {
      this.mediaRecorder = new MediaRecorder(stream, { mimeType })
    } catch {
      this.mediaRecorder = new MediaRecorder(stream)
    }

    this.mediaRecorder.ondataavailable = (e) => {
      if (e.data && e.data.size > 0) {
        this.chunks.push(e.data)
      }
    }

    this.mediaRecorder.start(100)
    this.isRecording = true
  }

  async stop(): Promise<RecordedAudio | null> {
    if (!this.isRecording || !this.mediaRecorder) return null

    return new Promise((resolve) => {
      if (!this.mediaRecorder) {
        resolve(null)
        return
      }

      this.mediaRecorder.onstop = async () => {
        const mimeType = this.mediaRecorder?.mimeType || 'audio/webm'
        const blob = new Blob(this.chunks, { type: mimeType })
        this.chunks = []
        this.isRecording = false
        this.mediaRecorder = null

        if (blob.size === 0) {
          resolve(null)
          return
        }

        const arrayBuffer = await blob.arrayBuffer()
        const bytes = new Uint8Array(arrayBuffer)
        let binary = ''
        const chunkSize = 8192
        for (let i = 0; i < bytes.length; i += chunkSize) {
          const slice = bytes.subarray(i, i + chunkSize)
          binary += String.fromCharCode.apply(null, Array.from(slice))
        }
        const base64 = btoa(binary)

        resolve({
          blob,
          mimeType,
          base64,
        })
      }

      try {
        this.mediaRecorder.stop()
      } catch {
        this.isRecording = false
        this.mediaRecorder = null
        resolve(null)
      }
    })
  }

  cancel(): void {
    if (this.isRecording && this.mediaRecorder) {
      this.isRecording = false
      try {
        this.mediaRecorder.stop()
      } catch {
        // Ignored
      }
      this.chunks = []
      this.mediaRecorder = null
    }
  }

  get recording(): boolean {
    return this.isRecording
  }
}

export const audioRecorder = new AudioRecorder()
