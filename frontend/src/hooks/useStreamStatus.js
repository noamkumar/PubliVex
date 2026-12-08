import { useEffect, useState } from 'react'
import { getStoredToken } from '../services/api'
import { connectAuthenticatedWs } from '../services/ws'

/**
 * Subscribe to /ws/status with bounded jittered exponential backoff reconnects.
 * Merges real-time stream snapshots and camera status changes keyed by camera ID.
 */
export function useStreamStatus(enabled = true) {
  const [streamStates, setStreamStates] = useState({})
  const [wsConnected, setWsConnected] = useState(false)

  useEffect(() => {
    if (!enabled || typeof window === 'undefined' || typeof window.WebSocket !== 'function') {
      return undefined
    }
    const token = getStoredToken()
    if (!token) {
      return undefined
    }

    let cancelled = false
    let ws = null
    let retryTimer = null
    let pingTimer = null
    let attempt = 0

    const cleanupSocket = () => {
      if (pingTimer) {
        clearInterval(pingTimer)
        pingTimer = null
      }
      if (ws) {
        try {
          ws.close()
        } catch {
          // Ignore
        }
        ws = null
      }
    }

    const scheduleReconnect = () => {
      if (cancelled || retryTimer) return
      const jitter = Math.floor(Math.random() * 200)
      const delay = Math.min(15000, 1000 * 2 ** attempt + jitter)
      attempt += 1
      retryTimer = setTimeout(() => {
        retryTimer = null
        connect()
      }, delay)
    }

    const connect = async () => {
      if (cancelled || !getStoredToken()) return
      try {
        const socket = await connectAuthenticatedWs({
          purpose: 'status',
          path: '/ws/status',
          onOpen: () => {
            if (cancelled) return
            attempt = 0
            setWsConnected(true)
            pingTimer = setInterval(() => {
              if (socket.readyState === 1) {
                socket.send(JSON.stringify({ type: 'ping' }))
              }
            }, 20000)
          },
          onMessage: (msg) => {
            if (cancelled || !msg) return
            if (msg.type === 'snapshot' && Array.isArray(msg.cameras)) {
              const next = {}
              for (const item of msg.cameras) {
                next[item.camera_id] = {
                  status: item.status,
                  stream: item.stream || null,
                  processing: item.processing || null,
                }
              }
              setStreamStates(next)
            } else if ((msg.type === 'camera_status' || msg.type === 'stream_stats') && msg.camera_id != null) {
              setStreamStates((prev) => ({
                ...prev,
                [msg.camera_id]: {
                  ...(prev[msg.camera_id] || {}),
                  status: msg.status,
                  stream: msg.stream || null,
                  reason: msg.reason || null,
                },
              }))
            } else if (msg.type === 'processing_state' && msg.camera_id != null) {
              setStreamStates((prev) => ({
                ...prev,
                [msg.camera_id]: {
                  ...(prev[msg.camera_id] || {}),
                  ...(msg.status ? { status: msg.status } : {}),
                  processing: msg.processing || null,
                  processingReason: msg.reason || null,
                  processingError: msg.error_message || null,
                },
              }))
            }
          },
          onClose: () => {
            if (cancelled) return
            setWsConnected(false)
            cleanupSocket()
            scheduleReconnect()
          },
          onError: () => {
            if (cancelled) return
            setWsConnected(false)
          },
        })
        if (cancelled) {
          socket.close()
          return
        }
        ws = socket
      } catch {
        if (!cancelled) {
          setWsConnected(false)
          scheduleReconnect()
        }
      }
    }

    const handleLogout = () => {
      cancelled = true
      if (retryTimer) clearTimeout(retryTimer)
      cleanupSocket()
      setWsConnected(false)
    }
    window.addEventListener('publivex:logout', handleLogout)

    connect()

    return () => {
      cancelled = true
      window.removeEventListener('publivex:logout', handleLogout)
      if (retryTimer) clearTimeout(retryTimer)
      cleanupSocket()
    }
  }, [enabled])

  return { streamStates, wsConnected }
}
