import { useEffect, useRef, useState } from 'react'
import { getStoredToken } from '../services/api'
import { connectAuthenticatedWs } from '../services/ws'

const FRAME_FIFO_CAP = 8
const ANALYSIS_MAP_CAP = 24

function safeRevokeUrl(url) {
  if (!url) return
  try {
    URL.revokeObjectURL(url)
  } catch {
    // Ignore revoke errors
  }
}

/**
 * Subscribe to /ws/frames/{cameraId} using paired text JSON (`frame_meta`) + binary JPEG messages
 * plus optional Phase 6 `analysis_result` JSON messages keyed by `seq`.
 *
 * When `analysisEnabled` is false (Phase 5 raw ingestion mode), holds only 1 active ObjectURL
 * and revokes the previous URL immediately on the next frame.
 * When `analysisEnabled` is true (Phase 6), retains a FIFO cache of up to 8 frames by `seq`
 * (revoking ObjectURLs as evicted or on cleanup) so the image and bounding boxes always match
 * identically by `seq`.
 */
export function useFramePreview(cameraId, enabled = false, options = {}) {
  const analysisEnabled = Boolean(options?.analysisEnabled)
  const analysisEnabledRef = useRef(analysisEnabled)
  analysisEnabledRef.current = analysisEnabled
  const onAnalysisRef = useRef(options?.onAnalysisResult)
  onAnalysisRef.current = options?.onAnalysisResult

  const activeUrlRef = useRef(null)
  const latestUnpairedRef = useRef(null)
  const wsAnalysisEnabledRef = useRef(null)
  const pendingMetaRef = useRef(null)
  const frameCacheRef = useRef([])
  const analysisCacheRef = useRef(new Map())

  const [state, setState] = useState({
    cameraId: null,
    connected: false,
    latestFrame: null,
    matchedFrame: null,
    latestAnalysis: null,
    latestAnalysisAtMs: 0,
    recentCandidates: [],
    processing: null,
    analysis: null,
    error: '',
  })

  useEffect(() => {
    const clearAllUrls = () => {
      if (activeUrlRef.current) {
        safeRevokeUrl(activeUrlRef.current)
        activeUrlRef.current = null
      }
      if (frameCacheRef.current.length > 0) {
        for (const entry of frameCacheRef.current) {
          safeRevokeUrl(entry.dataUrl)
        }
        frameCacheRef.current = []
      }
      analysisCacheRef.current.clear()
    }

    if (!enabled || !cameraId || typeof window === 'undefined' || typeof window.WebSocket !== 'function') {
      wsAnalysisEnabledRef.current = null
      latestUnpairedRef.current = null
      clearAllUrls()
      return undefined
    }
    wsAnalysisEnabledRef.current = null
    latestUnpairedRef.current = null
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

    const findBestMatchedEntry = () => {
      const cache = frameCacheRef.current
      const analyses = analysisCacheRef.current
      for (let i = cache.length - 1; i >= 0; i -= 1) {
        const frameEntry = cache[i]
        const hit = analyses.get(frameEntry.seq)
        if (hit) {
          return { frame: frameEntry, analysis: hit }
        }
      }
      return null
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
      const frameObj = { ...meta, dataUrl: objectUrl }

      if (!analysisEnabledRef.current && !wsAnalysisEnabledRef.current) {
        if (activeUrlRef.current) {
          safeRevokeUrl(activeUrlRef.current)
        }
        activeUrlRef.current = objectUrl
        latestUnpairedRef.current = frameObj
        setState((prev) => ({
          ...prev,
          cameraId,
          error: '',
          latestFrame: frameObj,
          matchedFrame: null,
        }))
        return
      }

      if (latestUnpairedRef.current && latestUnpairedRef.current.dataUrl !== objectUrl) {
        if (
          frameCacheRef.current.length === 0 &&
          latestUnpairedRef.current.dataUrl === activeUrlRef.current
        ) {
          frameCacheRef.current.push(latestUnpairedRef.current)
          activeUrlRef.current = null
        } else if (activeUrlRef.current) {
          safeRevokeUrl(activeUrlRef.current)
          activeUrlRef.current = null
        }
        latestUnpairedRef.current = null
      } else if (activeUrlRef.current) {
        safeRevokeUrl(activeUrlRef.current)
        activeUrlRef.current = null
      }
      frameCacheRef.current.push(frameObj)
      while (frameCacheRef.current.length > FRAME_FIFO_CAP) {
        const evicted = frameCacheRef.current.shift()
        safeRevokeUrl(evicted?.dataUrl)
      }
      const matched = findBestMatchedEntry()
      setState((prev) => ({
        ...prev,
        cameraId,
        error: '',
        latestFrame: frameObj,
        matchedFrame: matched || prev.matchedFrame,
      }))
    }

    const handleAnalysisResult = (msg) => {
      const seq = Number(msg.seq)
      if (!Number.isFinite(seq)) return
      onAnalysisRef.current?.(msg)
      if (wsAnalysisEnabledRef.current === null) {
        wsAnalysisEnabledRef.current = true
      }
      if (
        latestUnpairedRef.current &&
        activeUrlRef.current &&
        latestUnpairedRef.current.dataUrl === activeUrlRef.current &&
        !frameCacheRef.current.some((f) => f.seq === latestUnpairedRef.current.seq)
      ) {
        frameCacheRef.current.push(latestUnpairedRef.current)
        activeUrlRef.current = null
        latestUnpairedRef.current = null
      }
      const nowMs = Date.now()
      analysisCacheRef.current.set(seq, msg)
      while (analysisCacheRef.current.size > ANALYSIS_MAP_CAP) {
        const oldestKey = analysisCacheRef.current.keys().next().value
        analysisCacheRef.current.delete(oldestKey)
      }

      const matched = findBestMatchedEntry()
      const candidateFaces = (msg.faces || []).filter((f) => f.kind === 'candidate')
      setState((prev) => {
        let nextRecent = prev.recentCandidates
        if (candidateFaces.length > 0) {
          const stamped = candidateFaces.map((f, idx) => ({
            key: `${msg.session_id || 's'}-${seq}-${idx}`,
            seq,
            case_ref: f.case_ref || f.person_ref || '',
            label: f.label || null,
            score: f.score ?? null,
            analyzed_at: msg.analyzed_at || null,
            received_at_ms: nowMs,
          }))
          nextRecent = [...stamped, ...prev.recentCandidates].slice(0, 6)
        }
        return {
          ...prev,
          cameraId,
          latestAnalysis: msg,
          latestAnalysisAtMs: nowMs,
          matchedFrame: matched || prev.matchedFrame,
          recentCandidates: nextRecent,
        }
      })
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
              } else if (msg?.type === 'analysis_result') {
                handleAnalysisResult(msg)
              } else if (msg?.type === 'processing_status') {
                const nextAnalysis = msg.analysis || msg.processing?.analysis || null
                if (nextAnalysis && typeof nextAnalysis.enabled === 'boolean') {
                  wsAnalysisEnabledRef.current = nextAnalysis.enabled
                }
                setState((prev) => ({
                  ...prev,
                  cameraId,
                  processing: msg.processing || prev.processing,
                  analysis: nextAnalysis || prev.analysis,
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
      clearAllUrls()
    }
  }, [cameraId, enabled])

  if (!enabled || !cameraId || state.cameraId !== cameraId) {
    return {
      connected: false,
      latestFrame: null,
      matchedFrame: null,
      latestAnalysis: null,
      latestAnalysisAtMs: 0,
      recentCandidates: [],
      processing: null,
      analysis: null,
      error: '',
    }
  }
  return state
}
