let _controlToken: string | null = null
const _waiters: Array<(tok: string | null) => void> = []

export function setControlToken(token: string | null | undefined): void {
  const clean = typeof token === 'string' ? token.trim() : ''
  _controlToken = clean || null
  if (_controlToken) {
    while (_waiters.length > 0) {
      const fn = _waiters.shift()
      fn?.(_controlToken)
    }
  }
}

export function getControlToken(): string | null {
  return _controlToken
}

export function waitForControlToken(timeoutMs = 2000): Promise<string | null> {
  if (_controlToken) return Promise.resolve(_controlToken)
  return new Promise((resolve) => {
    let settled = false
    const done = (tok: string | null) => {
      if (settled) return
      settled = true
      clearTimeout(timer)
      const idx = _waiters.indexOf(done)
      if (idx >= 0) _waiters.splice(idx, 1)
      resolve(tok)
    }
    const timer = setTimeout(() => done(_controlToken), Math.max(50, timeoutMs))
    _waiters.push(done)
  })
}

export function authHeaders(extra: Record<string, string> = {}): Record<string, string> {
  if (_controlToken) {
    return { ...extra, 'X-Jarvis-Control-Token': _controlToken }
  }
  return { ...extra }
}
