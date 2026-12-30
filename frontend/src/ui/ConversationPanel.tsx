import { useEffect, useRef, useState, type FormEvent, type KeyboardEvent } from 'react'
import { useStore } from '../store'

interface ConversationPanelProps {
  onClose: () => void
  onSendMessage?: (text: string, source?: 'voice' | 'text') => void
  onInterrupt?: () => void
  onAttachPdf?: (file: File) => void
  onRemoveAttachedDoc?: (docId: string) => void
  onToggleMic?: () => void
}

export function ConversationPanel({
  onClose,
  onSendMessage,
  onInterrupt,
  onAttachPdf,
  onRemoveAttachedDoc,
  onToggleMic,
}: ConversationPanelProps) {
  const turns = useStore((s) => s.turns)
  const identity = useStore((s) => s.identity)
  const phase = useStore((s) => s.phase)
  const caption = useStore((s) => s.caption)
  const partialTranscript = useStore((s) => s.partialTranscript)
  const speculativeBadge = useStore((s) => s.speculativeBadge)
  const attachedDocs = useStore((s) => s.attachedDocs)
  const micStreaming = useStore((s) => s.micStreaming)
  const clearTurns = useStore((s) => s.clearTurns)

  const scrollRef = useRef<HTMLDivElement>(null)
  const pdfInputRef = useRef<HTMLInputElement>(null)
  const [inputText, setInputText] = useState('')
  const [stickBottom, setStickBottom] = useState(true)
  const [unreadNew, setUnreadNew] = useState(false)
  const prevLenRef = useRef(turns.length)

  const isUltron = identity === 'ultron'
  const botLabel = isUltron ? 'ULTRON' : 'JARVIS'
  const isBusy = phase === 'thinking' || phase === 'speaking' || phase === 'tooling'

  const handleScroll = () => {
    const el = scrollRef.current
    if (!el) return
    const dist = el.scrollHeight - el.scrollTop - el.clientHeight
    const nearBottom = dist < 64
    setStickBottom(nearBottom)
    if (nearBottom) setUnreadNew(false)
  }

  useEffect(() => {
    const el = scrollRef.current
    if (!el) return
    if (stickBottom) {
      el.scrollTop = el.scrollHeight
      setUnreadNew(false)
    } else if (turns.length > prevLenRef.current) {
      setUnreadNew(true)
    }
    prevLenRef.current = turns.length
  }, [turns, caption, partialTranscript, stickBottom])

  const jumpToLatest = () => {
    const el = scrollRef.current
    if (!el) return
    el.scrollTo({ top: el.scrollHeight, behavior: 'smooth' })
    setStickBottom(true)
    setUnreadNew(false)
  }

  const submitCommand = (e?: FormEvent) => {
    e?.preventDefault()
    const trimmed = inputText.trim()
    if (!trimmed || phase === 'offline' || phase === 'boot') return
    setInputText('')
    onSendMessage?.(trimmed, 'text')
  }

  const handleInputKeyDown = (e: KeyboardEvent<HTMLInputElement>) => {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault()
      submitCommand()
    }
  }

  return (
    <aside
      className="chat-panel"
      aria-label="Conversation History"
      onDragOver={(e) => {
        if (e.dataTransfer?.types?.includes('Files')) e.preventDefault()
      }}
      onDrop={(e) => {
        e.preventDefault()
        const f = e.dataTransfer?.files?.[0]
        if (f && f.name.toLowerCase().endsWith('.pdf')) onAttachPdf?.(f)
      }}
    >
      <div className="chat-panel-header">
        <div className="chat-panel-title">
          <span className="chat-panel-dot" />
          <span>CONVERSATION</span>
          <span className="chat-count">{turns.length}</span>
        </div>
        <div className="chat-panel-actions">
          {turns.length > 0 && (
            <button
              type="button"
              className="dev-dismiss-btn"
              onClick={() => clearTurns()}
              title="Clear all conversation messages"
            >
              PURGE
            </button>
          )}
          <button
            type="button"
            className="dev-dismiss-btn"
            onClick={onClose}
            title="Hide Conversation Panel (re-open via CHAT button)"
          >
            HIDE
          </button>
        </div>
      </div>

      <div className="chat-panel-body" ref={scrollRef} onScroll={handleScroll}>
        {turns.length === 0 ? (
          <div className="chat-empty">
            No messages yet.
            <br />
            Type below, press MIC / Space, or say &ldquo;Hey {isUltron ? 'ULTRON' : 'JARVIS'}&rdquo; in English.
          </div>
        ) : (
          turns.map((t) => {
            const isUser = t.role === 'user'
            return (
              <div key={t.id} className={`chat-msg ${isUser ? 'chat-msg-user' : 'chat-msg-bot'}`}>
                <div className="chat-msg-meta">
                  <span className="chat-msg-who">{isUser ? 'YOU' : botLabel}</span>
                  {t.source && <span className="chat-msg-tag">{t.source.toUpperCase()}</span>}
                  {t.at && (
                    <span className="chat-msg-time">
                      {new Date(t.at).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}
                    </span>
                  )}
                </div>
                <div className="chat-msg-text">{t.text || (phase === 'thinking' ? '...' : '')}</div>
              </div>
            )
          })
        )}
        {(partialTranscript || caption) && (
          <div className="chat-msg chat-msg-live">
            <div className="chat-msg-meta">
              <span className="chat-msg-who">LIVE MIC</span>
            </div>
            <div className="chat-msg-text">{partialTranscript || caption}</div>
          </div>
        )}
      </div>

      {unreadNew && (
        <button type="button" className="chat-jump-btn" onClick={jumpToLatest} title="Jump to latest message">
          ↓ NEW MESSAGE
        </button>
      )}

      {/* Docked Input, PDF Attachment, Mic & Action Controls inside Conversation Panel */}
      <div className="chat-dock">
        {(partialTranscript || speculativeBadge) && (
          <div className="attached-docs-row">
            {partialTranscript && (
              <span className="attached-doc-chip partial-chip" title="Incremental speech transcript">
                HEARING: {partialTranscript}
              </span>
            )}
            {speculativeBadge && (
              <span className="attached-doc-chip spec-chip" title="Fast pre-stage status">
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

        <form className="chat-dock-form" onSubmit={submitCommand}>
          <div className="chat-dock-input-wrap">
            <span className="hud-prompt-glyph">&gt;</span>
            <input
              type="text"
              className="chat-dock-input"
              placeholder="Ask in English or drop PDF..."
              value={inputText}
              onChange={(e) => setInputText(e.target.value)}
              onKeyDown={handleInputKeyDown}
            />
          </div>

          <div className="chat-dock-actions">
            {onToggleMic && (
              <button
                type="button"
                className={`chat-dock-btn ${micStreaming ? 'chat-dock-btn-mic-live' : ''}`}
                onClick={onToggleMic}
                title={micStreaming ? 'Stop microphone capture and send speech' : 'Start voice input (English)'}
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
                  className="chat-dock-btn"
                  onClick={() => pdfInputRef.current?.click()}
                  title="Attach PDF document"
                >
                  + PDF
                </button>
              </>
            )}
            <div style={{ flex: 1 }} />
            {isBusy && onInterrupt && (
              <button
                type="button"
                className="chat-dock-btn chat-dock-btn-abort"
                onClick={onInterrupt}
                title="Interrupt response"
              >
                ABORT
              </button>
            )}
            <button
              type="submit"
              className="chat-dock-btn chat-dock-btn-send"
              disabled={!inputText.trim()}
              title="Send command (Enter)"
            >
              TRANSMIT
            </button>
          </div>
        </form>
      </div>
    </aside>
  )
}
