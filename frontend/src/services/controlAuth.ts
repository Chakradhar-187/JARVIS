let _controlToken: string | null = null

export function setControlToken(token: string | null | undefined): void {
  const clean = typeof token === 'string' ? token.trim() : ''
  _controlToken = clean || null
}

export function getControlToken(): string | null {
  return _controlToken
}

export function authHeaders(extra: Record<string, string> = {}): Record<string, string> {
  if (_controlToken) {
    return { ...extra, 'X-Jarvis-Control-Token': _controlToken }
  }
  return { ...extra }
}
