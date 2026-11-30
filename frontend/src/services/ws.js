import { createWsTicket } from './api'

export function buildWsUrl(path, ticket) {
  if (typeof window === 'undefined') return `${path}?ticket=${encodeURIComponent(ticket)}`
  const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:'
  return `${proto}//${window.location.host}${path}?ticket=${encodeURIComponent(ticket)}`
}

/**
 * Request a short-lived single-use WS ticket and open an authenticated WebSocket.
 * Never logs the ticket string to console.
 */
export async function connectAuthenticatedWs({
  purpose,
  sessionId = null,
  cameraId = null,
  path,
  onOpen,
  onMessage,
  onClose,
  onError,
}) {
  const { ticket } = await createWsTicket(purpose, sessionId, cameraId)
  const url = buildWsUrl(path, ticket)
  const ws = new WebSocket(url)

  ws.onopen = (event) => {
    if (onOpen) onOpen(event, ws)
  }

  ws.onmessage = (event) => {
    if (!onMessage) return
    try {
      const parsed = JSON.parse(event.data)
      onMessage(parsed)
    } catch {
      // Ignore malformed JSON frames cleanly
    }
  }

  ws.onerror = (event) => {
    if (onError) onError(event)
  }

  ws.onclose = (event) => {
    if (onClose) onClose(event)
  }

  return ws
}
