import { useEffect, useRef, useState } from 'react'
import { getStoredToken } from '../services/api'
import { connectAuthenticatedWs } from '../services/ws'

/**
 * Subscribe to /ws/frames/{cameraId} using paired text JSON (`frame_meta`) + binary JPEG messages.
 * Revokes prior object URLs immediately on replacement and on unmount/socket cleanup.
 */
export function useFramePreview(cameraId, enabled = false) {
  const activeUrlRef = useRef(null)
  const pendingMetaRef = useRef(null)

  const [state, setState] = useState({
    cameraId: null,
    connected: false,
    latestFrame: null,
    processing: null,
    error: '',
  })

  useEffect(() => {
    const revokeActiveUrl = () => {
      if (activeUrlRef.current) {
        try {
          URL.revokeObjectURL(activeUrlRef.current)
        } catch {
          // Ignore
        }
        activeUrlRef.current = null
      }
    }

    if (!enabled || !cameraId || typeof window === 'undefined' || typeof window.WebSocket !== 'function') {
      revokeActiveUrl()
      return undefined
    }
    if (!getStoredToken()) {
      return undefined
    }

    let cancelled = false
    let ws = null
    let retryTimer = null
    let pingTimer = null
    let attempt = 0

    const cleanup = () => {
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
      pendingMetaRef.current = null
    }

    const scheduleReconnect = () => {
      if (cancelled || retryTimer) return
      const delay = Math.min(10000, 1000 * 2 ** attempt)
      attempt += 1
      retryTimer = setTimeout(() => {
        retryTimer = null
        connect()
      }, delay)
    }

    const handlePairedBinary = (rawData) => {
      const meta = pendingMetaRef.current
      pendingMetaRef.current = null
      if (!meta) return

      const blob =
        rawData instanceof Blob
          ? rawData
          : new Blob([rawData], { type: 'image/jpeg' })
      const objectUrl = URL.createObjectURL(blob)
      revokeActiveUrl()
      activeUrlRef.current = objectUrl

      setState((prev) => ({
        ...prev,
        cameraId,
        error: '',
        latestFrame: {
          ...meta,
          dataUrl: objectUrl,
        },
      }))
    }

    const connect = async () => {
      if (cancelled || !getStoredToken()) return
      try {
        const socket = await connectAuthenticatedWs({
          purpose: 'frames',
          cameraId,
          path: `/ws/frames/${cameraId}`,
          onOpen: () => {
            if (cancelled) return
            attempt = 0
            setState((prev) => ({ ...prev, cameraId, connected: true, error: '' }))
            pingTimer = setInterval(() => {
              if (socket.readyState === 1) {
                socket.send(JSON.stringify({ type: 'ping' }))
              }
            }, 20000)
          },
          onClose: () => {
            if (cancelled) return
            setState((prev) => ({ ...prev, cameraId, connected: false }))
            cleanup()
            scheduleReconnect()
          },
          onError: () => {
            if (cancelled) return
            setState((prev) => ({ ...prev, cameraId, connected: false }))
          },
        })
        if (cancelled) {
          socket.close()
          return
        }
        socket.binaryType = 'arraybuffer'
        socket.onmessage = (event) => {
          if (cancelled || !event) return
          if (typeof event.data === 'string') {
            try {
              const msg = JSON.parse(event.data)
              if (msg?.type === 'frame_meta') {
                pendingMetaRef.current = msg
              } else if (msg?.type === 'processing_status') {
                setState((prev) => ({
                  ...prev,
                  cameraId,
                  processing: msg.processing || prev.processing,
                  error: msg.error_message || '',
                }))
              }
            } catch {
              // Ignore malformed JSON
            }
          } else if (event.data instanceof ArrayBuffer || event.data instanceof Blob || ArrayBuffer.isView(event.data)) {
            handlePairedBinary(event.data)
          }
        }
        ws = socket
      } catch (err) {
        if (!cancelled) {
          setState((prev) => ({
            ...prev,
            cameraId,
            connected: false,
            error: err?.message || 'Unable to connect to frame preview socket.',
          }))
          scheduleReconnect()
        }
      }
    }

    connect()

    return () => {
      cancelled = true
      if (retryTimer) clearTimeout(retryTimer)
      cleanup()
      revokeActiveUrl()
    }
  }, [cameraId, enabled])

  if (!enabled || !cameraId || state.cameraId !== cameraId) {
    return {
      connected: false,
      latestFrame: null,
      processing: null,
      error: '',
    }
  }
  return state
}
