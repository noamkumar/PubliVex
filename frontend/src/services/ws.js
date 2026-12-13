import { createWsTicket } from './api'

export function buildWsUrl(path, ticket) {
  const sep = path.includes('?') ? '&' : '?'
  if (typeof window === 'undefined') return `${path}${sep}ticket=${encodeURIComponent(ticket)}`
  const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:'
  return `${proto}//${window.location.host}${path}${sep}ticket=${encodeURIComponent(ticket)}`
}

const _muxChannels = new Map()

async function _openRawWs({ purpose, sessionId = null, cameraId = null, path, onOpen, onMessage, onClose, onError }) {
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

/**
 * Request a short-lived single-use WS ticket and open an authenticated WebSocket.
 * Transparently multiplexes singleton status/notification streams across concurrent subscribers.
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
  if ((purpose === 'notifications' || purpose === 'status') && !sessionId && cameraId == null) {
    const key = `${purpose}:${path}`
    let ch = _muxChannels.get(key)
    if (!ch) {
      ch = {
        ws: null,
        connectingPromise: null,
        closeTimer: null,
        lastSnapshot: null,
        subs: new Set(),
      }
      _muxChannels.set(key, ch)
    }

    if (ch.closeTimer) {
      clearTimeout(ch.closeTimer)
      ch.closeTimer = null
    }

    const sub = { onOpen, onMessage, onClose, onError, detached: false }
    ch.subs.add(sub)

    const handle = {
      get readyState() {
        return ch.ws ? ch.ws.readyState : 0
      },
      send(data) {
        if (ch.ws && ch.ws.readyState === 1) {
          ch.ws.send(data)
        }
      },
      close() {
        if (sub.detached) return
        sub.detached = true
        ch.subs.delete(sub)
        if (ch.subs.size === 0) {
          ch.closeTimer = setTimeout(() => {
            if (ch.subs.size === 0) {
              if (ch.ws) {
                try {
                  ch.ws.close()
                } catch {
                  // Ignore close error
                }
                ch.ws = null
              }
              _muxChannels.delete(key)
            }
          }, 50)
        }
      },
    }

    if (ch.ws && ch.ws.readyState === 1) {
      if (sub.onOpen) sub.onOpen({}, handle)
      if (ch.lastSnapshot && sub.onMessage) sub.onMessage(ch.lastSnapshot)
      return handle
    }

    if (!ch.connectingPromise) {
      ch.connectingPromise = _openRawWs({
        purpose,
        path,
        onOpen: (ev) => {
          for (const entry of Array.from(ch.subs)) {
            if (entry.onOpen) entry.onOpen(ev, entry._handle || handle)
          }
        },
        onMessage: (msg) => {
          if (msg?.type === 'snapshot') {
            ch.lastSnapshot = msg
          }
          for (const entry of Array.from(ch.subs)) {
            if (entry.onMessage) entry.onMessage(msg)
          }
        },
        onClose: (ev) => {
          ch.ws = null
          ch.connectingPromise = null
          for (const entry of Array.from(ch.subs)) {
            if (entry.onClose) entry.onClose(ev)
          }
        },
        onError: (ev) => {
          for (const entry of Array.from(ch.subs)) {
            if (entry.onError) entry.onError(ev)
          }
        },
      })
        .then((rawWs) => {
          ch.ws = rawWs
          if (ch.subs.size === 0) {
            try {
              rawWs.close()
            } catch {
              // Ignore
            }
            ch.ws = null
            _muxChannels.delete(key)
          }
          return rawWs
        })
        .catch((err) => {
          ch.connectingPromise = null
          if (ch.subs.size === 0) {
            _muxChannels.delete(key)
          }
          throw err
        })
    }

    sub._handle = handle
    await ch.connectingPromise
    return handle
  }

  return _openRawWs({
    purpose,
    sessionId,
    cameraId,
    path,
    onOpen,
    onMessage,
    onClose,
    onError,
  })
}
