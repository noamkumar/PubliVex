import { useCallback, useContext, useEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import {
  Activity,
  AlertTriangle,
  Film,
  Loader2,
  Maximize2,
  Minimize2,
  Pause,
  Play,
  Radio,
  RotateCcw,
  Smartphone,
  Square,
  Upload,
  VideoOff,
  X,
} from 'lucide-react'
import { FaceOverlay } from './FaceOverlay'
import { FaceOverlayFrame } from './FaceOverlayFrame'
import { StatusBadge } from './StatusBadge'
import { AuthContext } from '../context/authContextObject'
import { useAuthedEvidenceImage } from '../hooks/useAuthedImage'
import { useFramePreview } from '../hooks/useFramePreview'
import { useToast } from '../hooks/useToast'
import * as api from '../services/api'
import {
  getRealDetections,
  startCameraProcessing,
  stopCameraProcessing,
} from '../services/api'
import { MonitorViewerSession } from '../services/monitorStream'
import { formatCameraLocation, formatRelativeTime } from '../utils/formatters'
import { computeLiveOverlayOpacity, createSyncPlaybackController, subscribeVideoFrameTick } from '../utils/syncPlayback'
import { validateLocalVideoFile } from '../utils/validators'

function EvidenceCandidateChip({ item, reviewPolicy = 'required' }) {
  const { src } = useAuthedEvidenceImage(item.id, item.sighting_count)
  return (
    <Link
      to={`/history?detection=${item.id}`}
      className="flex items-center gap-2 rounded-lg border border-amber-200 bg-amber-50/70 px-2 py-1 text-[11px] hover:bg-amber-100/70 transition-colors shrink-0"
    >
      {src ? (
        <img
          src={src}
          alt={`Evidence ${item.case_ref_snapshot}`}
          className="h-8 w-8 rounded object-cover border border-amber-300 bg-slate-900"
        />
      ) : (
        <div className="h-8 w-8 rounded border border-amber-300 bg-slate-200 flex items-center justify-center text-[9px] text-slate-500">
          Face
        </div>
      )}
      <div className="min-w-0 leading-tight">
        <p className="font-mono font-bold text-slate-900 truncate">{item.case_ref_snapshot}</p>
        <p className="text-amber-950 font-medium whitespace-nowrap">
          {reviewPolicy === 'optional' ? 'Machine match' : 'Candidate - needs review'} • sim{' '}
          {Number(item.similarity_score || 0).toFixed(2)}
        </p>
      </div>
    </Link>
  )
}

export function CameraPlayer({
  panelNumber,
  enabledCameras = [],
  selectedCameraId = '',
  onSelectCamera,
  localFile = null,
  onSelectLocalFile,
  onClearLocalFile,
  onRefreshCameras = null,
  webrtcUnavailable = false,
  preferSyncedVideo = false,
  liveOverlayOverride = null,
}) {
  const authCtx = useContext(AuthContext)
  const liveOverlay = liveOverlayOverride || authCtx?.liveOverlay || {
    show_names: true,
    show_score: true,
    show_no_match_label: true,
    show_landmarks: false,
  }
  const reviewPolicy = authCtx?.reviewPolicy || 'optional'

  const { addToast } = useToast()
  const containerRef = useRef(null)
  const videoRef = useRef(null)
  const recordedVideoRef = useRef(null)
  const liveVideoRef = useRef(null)
  const fileInputRef = useRef(null)
  const viewerSessionRef = useRef(null)
  const syncControllerRef = useRef(null)
  if (syncControllerRef.current === null) {
    syncControllerRef.current = createSyncPlaybackController()
  }
  const userPausedSyncRef = useRef(false)
  const syncHeldPausedRef = useRef(false)
  const updateSyncTickRef = useRef(null)
  const prevSyncResetRef = useRef({ mediaKey: '', sessionId: '' })

  const selectedCamera = enabledCameras.find((c) => c.camera_id === selectedCameraId) || null
  const selectedCamDbId = selectedCamera?.id || null
  const isMobileLive = Boolean(
    selectedCamera && selectedCamera.source_type === 'MOBILE' && selectedCamera.source_mode === 'LIVE',
  )
  const serverStreamState = selectedCamera?.stream?.state || 'idle'
  const activeSessionId = selectedCamera?.stream?.session_id || null
  const serverProc = selectedCamera?.processing || null
  const serverProcState = serverProc?.state || 'idle'
  const isRecordedServerVideo = Boolean(
    selectedCamera &&
      selectedCamera.source_mode === 'RECORDED' &&
      selectedCamera.source?.media &&
      (preferSyncedVideo || selectedCamera.camera_id === 'DEMO-VIDEO'),
  )
  const isProcessingActive = Boolean(
    selectedCamera &&
      !isMobileLive &&
      ['starting', 'running', 'reconnecting', 'waiting_for_source'].includes(serverProcState),
  )
  const isMobileWsActive = Boolean(
    selectedCamera &&
      isMobileLive &&
      ['starting', 'running', 'reconnecting', 'waiting_for_source'].includes(serverProcState),
  )
  const isAnalysisEnabled = Boolean(serverProc?.analysis?.enabled)

  const [syncedVideoState, setSyncedVideoState] = useState({ camKey: '', url: '', loading: false, error: '' })
  const [codecFallbackKey, setCodecFallbackKey] = useState('')
  const [recordedMediaDims, setRecordedMediaDims] = useState({ width: 0, height: 0 })
  const [liveMediaDims, setLiveMediaDims] = useState({ width: 0, height: 0 })
  const [syncOverlayState, setSyncOverlayState] = useState({ key: '', value: null })
  const [syncStatusState, setSyncStatusState] = useState({ key: '', text: '' })
  const [syncUserPausedKey, setSyncUserPausedKey] = useState('')
  const [phoneFadeState, setPhoneFadeState] = useState({ atMs: 0, tickMs: 0 })

  const handleWsAnalysisResult = useCallback(
    (msg) => {
      if (isRecordedServerVideo && typeof msg?.video_time_ms === 'number') {
        syncControllerRef.current.pushAnalysisFrame(msg)
        updateSyncTickRef.current?.()
      }
    },
    [isRecordedServerVideo],
  )

  const preview = useFramePreview(selectedCamDbId, isProcessingActive || isMobileWsActive, {
    analysisEnabled: isAnalysisEnabled,
    onAnalysisResult: handleWsAnalysisResult,
  })
  const liveProc = preview.processing || serverProc
  const liveAnalysis = liveProc?.analysis || preview.analysis || serverProc?.analysis || null
  const candidateCounter = Number(liveAnalysis?.counters?.candidates_created ?? 0)
  const liveCandidateCount = preview.recentCandidates.length

  const [procBusy, setProcBusy] = useState(false)
  const [recentState, setRecentState] = useState({ camId: null, items: [] })

  const activeSyncedKey = isRecordedServerVideo
    ? `${selectedCamDbId}:${selectedCamera.source.media.original_filename || ''}:${selectedCamera.source.media.size_bytes || 0}`
    : ''
  const liveSessionId = liveProc?.session_id || serverProc?.session_id || ''
  const syncedSessionKey = activeSyncedKey
  const syncedCodecFallback = Boolean(syncedSessionKey && codecFallbackKey === syncedSessionKey)
  const syncOverlay = syncedSessionKey && syncOverlayState.key === syncedSessionKey ? syncOverlayState.value : null
  const syncPausedForUser = Boolean(syncedSessionKey && syncUserPausedKey === syncedSessionKey)

  const effSyncState = liveProc?.state || serverProcState
  const effSyncAnState = liveAnalysis?.state || ''
  const isSyncAnalysisFailed = effSyncState === 'failed' || effSyncAnState === 'error' || effSyncAnState === 'disabled'
  const syncStatusBanner = isSyncAnalysisFailed
    ? 'Analysis unavailable; playing video without overlays.'
    : syncedSessionKey && syncStatusState.key === syncedSessionKey
      ? syncStatusState.text
      : ''

  useEffect(() => {
    const prev = prevSyncResetRef.current
    const mediaChanged = prev.mediaKey !== activeSyncedKey
    const newNonEmptySession = Boolean(liveSessionId && prev.sessionId && prev.sessionId !== liveSessionId)
    if (mediaChanged || newNonEmptySession) {
      syncControllerRef.current.reset()
      syncHeldPausedRef.current = false
      userPausedSyncRef.current = false
    }
    prevSyncResetRef.current = {
      mediaKey: activeSyncedKey,
      sessionId: liveSessionId || (mediaChanged ? '' : prev.sessionId),
    }
  }, [activeSyncedKey, liveSessionId])

  useEffect(() => {
    if (effSyncState === 'completed' || effSyncState === 'completed_with_errors' || (!isProcessingActive && effSyncState === 'idle')) {
      syncControllerRef.current.setAnalysisCompleted(true)
      updateSyncTickRef.current?.()
    } else if (isSyncAnalysisFailed) {
      syncControllerRef.current.setAnalysisFailed(true)
      updateSyncTickRef.current?.()
    }
  }, [effSyncState, isSyncAnalysisFailed, isProcessingActive])

  useEffect(() => {
    if (!isRecordedServerVideo || !selectedCamDbId || !activeSyncedKey) {
      return undefined
    }
    let cancelled = false
    let localObjUrl = ''
    let fetchVideoFn = null
    try {
      fetchVideoFn = typeof api.fetchRecordedCameraVideoBlobUrl === 'function' ? api.fetchRecordedCameraVideoBlobUrl : null
    } catch {
      fetchVideoFn = null
    }
    if (!fetchVideoFn) return undefined
    fetchVideoFn(selectedCamDbId)
      .then((url) => {
        if (cancelled) {
          URL.revokeObjectURL(url)
          return
        }
        localObjUrl = url
        setSyncedVideoState({ camKey: activeSyncedKey, url, loading: false, error: '' })
      })
      .catch((err) => {
        if (!cancelled) {
          setSyncedVideoState({
            camKey: activeSyncedKey,
            url: '',
            loading: false,
            error: err?.message || 'Unable to load recorded video.',
          })
        }
      })
    return () => {
      cancelled = true
      if (localObjUrl) {
        URL.revokeObjectURL(localObjUrl)
      }
    }
  }, [isRecordedServerVideo, selectedCamDbId, activeSyncedKey])

  useEffect(() => {
    if (!isRecordedServerVideo || !selectedCamDbId) return undefined
    let cancelled = false
    const sessId = liveSessionId || null
    let fetchOvFn = null
    try {
      fetchOvFn = typeof api.getRecordedCameraOverlays === 'function' ? api.getRecordedCameraOverlays : null
    } catch {
      fetchOvFn = null
    }
    if (!fetchOvFn) return undefined
    fetchOvFn(selectedCamDbId, sessId)
      .then((res) => {
        if (!cancelled && Array.isArray(res?.frames) && res.frames.length > 0) {
          syncControllerRef.current.loadHistory(res.frames)
          if (effSyncState === 'completed' || effSyncState === 'completed_with_errors' || effSyncState === 'idle') {
            syncControllerRef.current.setAnalysisCompleted(true)
          }
          updateSyncTickRef.current?.()
        }
      })
      .catch(() => {})
    return () => {
      cancelled = true
    }
  }, [isRecordedServerVideo, selectedCamDbId, activeSyncedKey, liveSessionId, effSyncState])

  const useSyncedPlaybackView =
    isRecordedServerVideo && !syncedCodecFallback && syncedVideoState.camKey === activeSyncedKey && Boolean(syncedVideoState.url)

  useEffect(() => {
    const vid = recordedVideoRef.current
    if (!useSyncedPlaybackView || !vid) {
      updateSyncTickRef.current = null
      return undefined
    }
    const ctrl = syncControllerRef.current
    const curKey = syncedSessionKey
    const updateTick = () => {
      const tMs = (vid.currentTime || 0) * 1000
      const ov = ctrl.getOverlayForVideoTime(tMs)
      setSyncOverlayState({ key: curKey, value: ov })
      const evalRes = ctrl.evaluatePlaybackSync({
        currentTimeSeconds: vid.currentTime || 0,
        currentlyHeldPaused: syncHeldPausedRef.current,
      })
      if (evalRes.shouldPauseForBuffer) {
        syncHeldPausedRef.current = true
        setSyncStatusState({ key: curKey, text: evalRes.statusText || 'Analysing...' })
        if (!vid.paused && typeof vid.pause === 'function') {
          try {
            vid.pause()
          } catch {
            // Ignore jsdom pause
          }
        }
      } else {
        if (syncHeldPausedRef.current) {
          syncHeldPausedRef.current = false
          setSyncStatusState({ key: curKey, text: '' })
          if (!userPausedSyncRef.current && !vid.ended && typeof vid.play === 'function') {
            try {
              const p = vid.play()
              if (p && typeof p.catch === 'function') p.catch(() => {})
            } catch {
              // Ignore autoplay block
            }
          }
        } else if (evalRes.statusText === '') {
          setSyncStatusState((prev) => (prev.key === curKey && prev.text === 'Analysing...' ? { key: curKey, text: '' } : prev))
        }
      }
    }
    updateSyncTickRef.current = updateTick
    updateTick()
    const unsub = subscribeVideoFrameTick(vid, updateTick)
    const onSeeked = () => updateTick()
    vid.addEventListener('seeked', onSeeked)
    return () => {
      updateSyncTickRef.current = null
      unsub()
      vid.removeEventListener('seeked', onSeeked)
    }
  }, [useSyncedPlaybackView, syncedSessionKey])

  useEffect(() => {
    const targetAtMs = preview.latestAnalysisAtMs
    if (!isMobileLive || !targetAtMs) return undefined
    const timer = window.setInterval(() => {
      const now = Date.now()
      setPhoneFadeState({ atMs: targetAtMs, tickMs: now })
      if (computeLiveOverlayOpacity(targetAtMs, now) <= 0) {
        window.clearInterval(timer)
      }
    }, 100)
    return () => window.clearInterval(timer)
  }, [isMobileLive, preview.latestAnalysisAtMs])

  useEffect(() => {
    if (!selectedCamDbId || !isAnalysisEnabled) {
      return undefined
    }
    let cancelled = false
    getRealDetections({ camera_id: selectedCamDbId, page_size: 4, sort: 'newest' })
      .then((res) => {
        if (!cancelled) {
          setRecentState({ camId: selectedCamDbId, items: res?.items || [] })
        }
      })
      .catch(() => {
        // Silent fallback: strip remains empty if unavailable
      })
    return () => {
      cancelled = true
    }
  }, [selectedCamDbId, isAnalysisEnabled, candidateCounter, liveCandidateCount])

  const recentDetections = selectedCamDbId && isAnalysisEnabled && recentState.camId === selectedCamDbId ? recentState.items : []

  // Hard Rule 1: Never show a local sample video under a mobile camera or active ingestion preview.
  const activeVideoSrc = isMobileLive || isProcessingActive ? '' : localFile?.url || ''

  const [playbackEntry, setPlaybackEntry] = useState({ src: '', state: 'idle' })
  const [errorEntry, setErrorEntry] = useState({ src: '', message: '' })
  const [fileErrorEntry, setFileErrorEntry] = useState({ src: '', message: '' })
  const [isExpanded, setIsExpanded] = useState(false)
  const [viewerStatus, setViewerStatus] = useState({
    connecting: false,
    live: false,
    framesAdvancing: false,
    error: '',
  })

  const playbackState = playbackEntry.src === activeVideoSrc ? playbackEntry.state : 'idle'
  const videoError = errorEntry.src === activeVideoSrc ? errorEntry.message : ''
  const fileValidationError = fileErrorEntry.src === activeVideoSrc ? fileErrorEntry.message : ''

  useEffect(() => {
    if (!isMobileLive || !selectedCamDbId || webrtcUnavailable) {
      return undefined
    }
    const shouldAttach =
      serverStreamState === 'connected' || (serverStreamState === 'reconnecting' && Boolean(viewerSessionRef.current))
    if (!shouldAttach) {
      return undefined
    }

    let cancelled = false
    const session = new MonitorViewerSession({
      cameraId: selectedCamDbId,
      videoEl: liveVideoRef.current,
      onStatusChange: (patch) => {
        if (cancelled) return
        setViewerStatus((prev) => ({
          ...prev,
          ...patch,
          error: patch.error !== undefined ? patch.error : prev.error,
        }))
      },
    })
    viewerSessionRef.current = session

    session.start().catch((err) => {
      if (!cancelled) {
        setViewerStatus({
          connecting: false,
          live: false,
          framesAdvancing: false,
          error: err?.message || 'Unable to attach WebRTC viewer.',
        })
      }
    })

    const onPageHide = () => {
      session.stop({ keepalive: true })
    }
    window.addEventListener('pagehide', onPageHide)

    return () => {
      cancelled = true
      window.removeEventListener('pagehide', onPageHide)
      viewerSessionRef.current = null
      session.stop()
      setViewerStatus({ connecting: false, live: false, framesAdvancing: false, error: '' })
    }
  }, [isMobileLive, selectedCamDbId, serverStreamState, activeSessionId, webrtcUnavailable])

  const isLiveVerified =
    isMobileLive && serverStreamState === 'connected' && Boolean(viewerStatus.live && viewerStatus.framesAdvancing)

  const handleStartLiveIngest = async () => {
    if (!selectedCamera || selectedCamera.source_mode !== 'LIVE' || isMobileLive) return
    setProcBusy(true)
    try {
      await startCameraProcessing(selectedCamera.id, {})
      addToast(`Started frame ingestion for ${selectedCamera.camera_id}.`, 'success')
      if (onRefreshCameras) onRefreshCameras()
    } catch (err) {
      addToast(err?.message || `Unable to start ingestion for ${selectedCamera.camera_id}.`, 'error')
    } finally {
      setProcBusy(false)
    }
  }

  const handleStopIngest = async () => {
    if (!selectedCamera) return
    setProcBusy(true)
    try {
      await stopCameraProcessing(selectedCamera.id)
      addToast(`Stopped frame ingestion for ${selectedCamera.camera_id}.`, 'info')
      if (onRefreshCameras) onRefreshCameras()
    } catch (err) {
      addToast(err?.message || `Unable to stop ingestion for ${selectedCamera.camera_id}.`, 'error')
    } finally {
      setProcBusy(false)
    }
  }

  const handlePlay = () => {
    if (!activeVideoSrc || videoError) return
    setPlaybackEntry({ src: activeVideoSrc, state: 'playing' })
    if (videoRef.current && typeof videoRef.current.play === 'function') {
      try {
        const p = videoRef.current.play()
        if (p && typeof p.catch === 'function') p.catch(() => {})
      } catch {
        // Ignore jsdom media errors
      }
    }
  }

  const handlePause = () => {
    if (!activeVideoSrc || videoError) return
    setPlaybackEntry({ src: activeVideoSrc, state: 'paused' })
    if (videoRef.current && typeof videoRef.current.pause === 'function') {
      try {
        videoRef.current.pause()
      } catch {
        // Ignore
      }
    }
  }

  const handleStop = () => {
    if (!activeVideoSrc || videoError) return
    setPlaybackEntry({ src: activeVideoSrc, state: 'stopped' })
    if (videoRef.current) {
      try {
        if (typeof videoRef.current.pause === 'function') {
          videoRef.current.pause()
        }
        videoRef.current.currentTime = 0
      } catch {
        // Ignore
      }
    }
  }

  const handleToggleFullscreen = async () => {
    if (containerRef.current && typeof containerRef.current.requestFullscreen === 'function') {
      try {
        if (document.fullscreenElement) {
          await document.exitFullscreen()
          setIsExpanded(false)
        } else {
          await containerRef.current.requestFullscreen()
          setIsExpanded(true)
        }
        return
      } catch {
        // Fallback to CSS state
      }
    }
    setIsExpanded((prev) => !prev)
  }

  const handleFilePicked = (e) => {
    const file = e.target.files?.[0]
    e.target.value = ''
    if (!file) return
    const err = validateLocalVideoFile(file)
    if (err) {
      setFileErrorEntry({ src: activeVideoSrc, message: err })
      return
    }
    setFileErrorEntry({ src: '', message: '' })
    setErrorEntry({ src: '', message: '' })
    onSelectLocalFile(file)
  }

  const displayFrame = isAnalysisEnabled ? preview.matchedFrame?.frame || null : preview.latestFrame
  const displayAnalysis = isAnalysisEnabled ? preview.matchedFrame?.analysis || null : null

  useEffect(() => {
    const activeOverlayFaces =
      useSyncedPlaybackView && syncOverlay?.faces
        ? syncOverlay.faces
        : isMobileLive && preview.latestAnalysis?.faces
          ? preview.latestAnalysis.faces
          : displayAnalysis?.faces
    if (!selectedCamera || !Array.isArray(activeOverlayFaces) || activeOverlayFaces.length === 0) {
      return
    }
    const candidates = activeOverlayFaces.filter((f) => f && f.kind === 'candidate')
    if (candidates.length > 0 && typeof window !== 'undefined') {
      window.dispatchEvent(
        new CustomEvent('publivex:live-candidates-seen', {
          detail: {
            camera_code: selectedCamera.camera_id,
            faces: candidates,
            seenAtMs: Date.now(),
          },
        }),
      )
    }
  }, [selectedCamera, useSyncedPlaybackView, isMobileLive, syncOverlay, preview.latestAnalysis, displayAnalysis])

  const effectivePhoneFadeNowMs =
    phoneFadeState.atMs === preview.latestAnalysisAtMs && phoneFadeState.tickMs > 0
      ? phoneFadeState.tickMs
      : preview.latestAnalysisAtMs

  const phoneOverlayOpacity =
    isMobileLive && preview.latestAnalysis
      ? computeLiveOverlayOpacity(preview.latestAnalysisAtMs, effectivePhoneFadeNowMs)
      : 0

  const handleSyncedReplay = () => {
    const vid = recordedVideoRef.current
    if (!vid) return
    userPausedSyncRef.current = false
    syncHeldPausedRef.current = false
    setSyncUserPausedKey('')
    setSyncStatusState((prev) => (prev.key === syncedSessionKey ? { key: syncedSessionKey, text: '' } : prev))
    if (selectedCamDbId && syncControllerRef.current.getStats().frameCount === 0) {
      try {
        if (typeof api.getRecordedCameraOverlays === 'function') {
          api.getRecordedCameraOverlays(selectedCamDbId, liveSessionId || null)
            .then((res) => {
              if (Array.isArray(res?.frames) && res.frames.length > 0) {
                syncControllerRef.current.loadHistory(res.frames)
                syncControllerRef.current.setAnalysisCompleted(true)
                updateSyncTickRef.current?.()
              }
            })
            .catch(() => {})
        }
      } catch {
        // Ignore
      }
    }
    vid.currentTime = 0
    if (typeof vid.play === 'function') {
      try {
        const p = vid.play()
        if (p && typeof p.catch === 'function') p.catch(() => {})
      } catch {
        // Ignore
      }
    }
    updateSyncTickRef.current?.()
  }

  return (
    <section
      ref={containerRef}
      aria-label={`Monitoring panel ${panelNumber}`}
      className={`rounded-xl border border-slate-200 bg-white shadow-sm overflow-hidden flex flex-col ${
        isExpanded ? 'ring-2 ring-sky-500' : ''
      }`}
    >
      {/* Panel Header */}
      <div className="border-b border-slate-200 bg-slate-50 px-3.5 py-2.5 flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2 min-w-0">
          <span className="inline-flex h-6 w-6 items-center justify-center rounded bg-slate-900 text-xs font-bold text-white shrink-0">
            {panelNumber}
          </span>
          <div className="min-w-0">
            <p className="text-sm font-semibold text-slate-900 truncate">
              {selectedCamera ? `${selectedCamera.camera_id} • ${selectedCamera.name}` : 'Unassigned Panel'}
            </p>
            <p className="text-xs text-slate-500 truncate">
              {selectedCamera ? formatCameraLocation(selectedCamera) : 'Select a registered enabled camera or local MP4'}
            </p>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-1.5">
          {selectedCamera && (
            <div className="flex items-center gap-1" title="Registry status (from last connectivity test)">
              <span className="text-[10px] text-slate-500">Registry status (from last connectivity test):</span>
              <StatusBadge status={selectedCamera.status} />
            </div>
          )}

          {isMobileLive ? (
            isLiveVerified ? (
              <span
                data-testid={`panel-live-badge-${panelNumber}`}
                className="inline-flex items-center gap-1 rounded bg-emerald-600 px-2 py-0.5 text-[10px] font-bold uppercase tracking-wide text-white"
              >
                <span className="h-1.5 w-1.5 rounded-full bg-white animate-pulse" />
                LIVE
              </span>
            ) : (
              <span className="inline-flex items-center gap-1 rounded bg-slate-200 px-2 py-0.5 text-[10px] font-bold uppercase tracking-wide text-slate-700">
                <Smartphone className="h-3 w-3" />
                {serverStreamState === 'connected'
                  ? 'Waiting for frames...'
                  : serverStreamState === 'reconnecting'
                    ? 'Reconnecting'
                    : serverStreamState === 'connecting'
                      ? 'Connecting'
                      : 'Mobile Offline'}
              </span>
            )
          ) : isProcessingActive ? (
            selectedCamera.source_mode === 'LIVE' && serverProcState === 'running' && displayFrame ? (
              <span
                data-testid={`panel-ingest-badge-${panelNumber}`}
                className="inline-flex items-center gap-1 rounded bg-emerald-600 px-2 py-0.5 text-[10px] font-bold uppercase tracking-wide text-white"
              >
                <span className="h-1.5 w-1.5 rounded-full bg-white animate-pulse" />
                {isAnalysisEnabled ? 'LIVE INGEST • FACE ANALYSIS' : 'LIVE INGEST (NO OVERLAYS)'}
              </span>
            ) : (
              <span
                data-testid={`panel-ingest-badge-${panelNumber}`}
                className="inline-flex items-center gap-1 rounded bg-sky-100 border border-sky-300 px-2 py-0.5 text-[10px] font-bold uppercase tracking-wide text-sky-900"
              >
                <Activity className="h-3 w-3" />
                {serverProcState === 'reconnecting'
                  ? 'RECONNECTING'
                  : serverProcState === 'waiting_for_source'
                    ? 'WAITING FOR SOURCE'
                    : selectedCamera.source_mode === 'RECORDED'
                      ? isAnalysisEnabled
                        ? 'RECORDED • FACE ANALYSIS'
                        : 'RECORDED FRAMES (NO OVERLAYS)'
                      : isAnalysisEnabled
                        ? 'STARTING ANALYSIS'
                        : 'STARTING INGEST'}
              </span>
            )
          ) : (
            <span className="inline-flex items-center gap-1 rounded bg-amber-100 border border-amber-300 px-2 py-0.5 text-[10px] font-bold uppercase tracking-wide text-amber-900">
              SAMPLE VIDEO - NOT A LIVE CCTV FEED
            </span>
          )}
        </div>
      </div>

      {/* Camera Selector & Local Sample Controls (hidden for MOBILE+LIVE) */}
      <div className="border-b border-slate-100 bg-white px-3.5 py-2 flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2 flex-1 min-w-[180px]">
          <label htmlFor={`panel-select-${panelNumber}`} className="text-xs font-medium text-slate-600 shrink-0">
            Registered Camera:
          </label>
          <select
            id={`panel-select-${panelNumber}`}
            value={selectedCameraId}
            onChange={(e) => onSelectCamera(e.target.value)}
            className="w-full rounded-md border border-slate-300 bg-white px-2.5 py-1 text-xs font-medium text-slate-800 focus:border-sky-500 focus:outline-none"
          >
            <option value="">-- No camera selected --</option>
            {enabledCameras.map((cam) => (
              <option key={cam.camera_id} value={cam.camera_id}>
                {cam.camera_id} — {cam.name} ({cam.location?.path || 'Unknown'}) [{cam.status}]
              </option>
            ))}
          </select>
        </div>

        {!isMobileLive && !isProcessingActive && (
          <div className="flex items-center gap-1.5">
            <input
              ref={fileInputRef}
              type="file"
              accept=".mp4,video/mp4"
              onChange={handleFilePicked}
              className="hidden"
              aria-label={`Choose local MP4 file for panel ${panelNumber}`}
            />
            <button
              type="button"
              onClick={() => fileInputRef.current?.click()}
              className="inline-flex items-center gap-1 rounded-md border border-slate-300 bg-slate-50 px-2.5 py-1 text-xs font-medium text-slate-700 hover:bg-slate-100"
            >
              <Upload className="h-3.5 w-3.5" />
              Use local video file
            </button>
            {localFile && (
              <button
                type="button"
                onClick={onClearLocalFile}
                aria-label={`Clear local video file on panel ${panelNumber}`}
                className="inline-flex items-center gap-1 rounded-md border border-slate-300 bg-white px-2 py-1 text-xs text-slate-600 hover:bg-slate-100"
              >
                <X className="h-3.5 w-3.5" />
              </button>
            )}
          </div>
        )}
      </div>

      {fileValidationError && !isMobileLive && (
        <div role="alert" className="bg-red-50 border-b border-red-200 px-3.5 py-1.5 text-xs font-medium text-red-700">
          {fileValidationError}
        </div>
      )}

      {localFile && !isMobileLive && (
        <div className="bg-sky-50 border-b border-sky-200 px-3.5 py-1.5 flex items-center justify-between text-xs text-sky-900">
          <span className="font-medium truncate">File: {localFile.name}</span>
          <span className="rounded bg-sky-100 border border-sky-300 px-2 py-0.5 text-[10px] font-semibold uppercase">
            Local sample - not stored
          </span>
        </div>
      )}

      {/* Viewport */}
      <div className="relative aspect-video bg-slate-950 flex items-center justify-center text-center overflow-hidden">
        {isMobileLive ? (
          <>
            <video
              ref={(el) => {
                liveVideoRef.current = el
                if (el && viewerSessionRef.current) {
                  viewerSessionRef.current.setVideoElement(el)
                }
              }}
              playsInline
              muted
              autoPlay
              onLoadedMetadata={(e) => {
                setLiveMediaDims({
                  width: e.currentTarget.videoWidth || 0,
                  height: e.currentTarget.videoHeight || 0,
                })
              }}
              className={`h-full w-full object-contain bg-black ${
                serverStreamState === 'connected' || serverStreamState === 'reconnecting' ? 'block' : 'hidden'
              }`}
            />
            {(serverStreamState === 'connected' || serverStreamState === 'reconnecting') &&
              preview.latestAnalysis &&
              phoneOverlayOpacity > 0 && (
                <FaceOverlay
                  faces={preview.latestAnalysis.faces || []}
                  mediaWidth={liveMediaDims.width || preview.latestAnalysis.frame_width || 0}
                  mediaHeight={liveMediaDims.height || preview.latestAnalysis.frame_height || 0}
                  showNames={liveOverlay.show_names}
                  showScore={liveOverlay.show_score}
                  showNoMatchLabel={liveOverlay.show_no_match_label}
                  showLandmarks={liveOverlay.show_landmarks}
                  opacity={phoneOverlayOpacity}
                  showDisclaimer={false}
                  dataTestId={`phone-face-overlay-${panelNumber}`}
                />
              )}
            {serverStreamState !== 'connected' && serverStreamState !== 'reconnecting' && (
              <div className="flex flex-col items-center gap-2 px-4 text-slate-400">
                <Smartphone className="h-8 w-8 text-slate-500" />
                {webrtcUnavailable ? (
                  <>
                    <p className="text-sm font-semibold text-amber-200">
                      Mobile streaming is unavailable on this server
                    </p>
                    <p className="text-xs text-slate-400">
                      WebRTC media dependencies are unavailable; CCTV and recorded cameras remain active.
                    </p>
                  </>
                ) : (
                  <>
                    <p className="text-sm font-medium text-slate-200">
                      {serverProcState === 'waiting_for_source'
                        ? `${selectedCamera.camera_id} waiting for phone camera...`
                        : serverStreamState === 'connecting'
                          ? `${selectedCamera.camera_id} connecting...`
                          : `${selectedCamera.camera_id} offline`}
                    </p>
                    <p className="text-xs text-slate-400">
                      {serverProcState === 'waiting_for_source' || serverStreamState === 'connecting'
                        ? 'Open the QR/phone link and tap Start Streaming to publish live video.'
                        : 'Waiting for an assigned operator to start streaming from Mobile Camera.'}
                    </p>
                  </>
                )}
              </div>
            )}
            {(viewerStatus.error || (webrtcUnavailable && serverStreamState === 'connected')) && (
              <div className="absolute inset-x-3 bottom-2 rounded bg-red-950/90 px-2.5 py-1 text-xs text-red-100">
                {webrtcUnavailable || /WEBRTC_UNAVAILABLE|unavailable on this server/i.test(viewerStatus.error)
                  ? 'Mobile streaming is unavailable on this server'
                  : viewerStatus.error}
              </div>
            )}
            {serverStreamState === 'reconnecting' && (
              <div className="absolute inset-0 flex flex-col items-center justify-center bg-slate-950/75 text-amber-200 gap-2">
                <Loader2 className="h-7 w-7 animate-spin" />
                <p className="text-xs font-semibold">Mobile publisher reconnecting...</p>
              </div>
            )}
            {selectedCamera.stream && ['connected', 'reconnecting'].includes(serverStreamState) && (
              <div className="absolute bottom-2 left-2 rounded bg-slate-900/85 px-2 py-0.5 text-[11px] font-medium text-slate-200 flex items-center gap-1.5">
                <Radio className={`h-3 w-3 ${isLiveVerified ? 'text-emerald-400' : 'text-amber-400'}`} />
                <span>
                  @{selectedCamera.stream.operator_username || 'operator'} •{' '}
                  {Number(selectedCamera.stream.fps || 0).toFixed(1)} fps
                  {selectedCamera.stream.width && selectedCamera.stream.height
                    ? ` • ${selectedCamera.stream.width}x${selectedCamera.stream.height}`
                    : ''}
                  {preview.latestAnalysis?.lag_ms != null ? ` • Lag: ${preview.latestAnalysis.lag_ms} ms` : ''}
                </span>
              </div>
            )}
          </>
        ) : useSyncedPlaybackView ? (
          <>
            <video
              ref={recordedVideoRef}
              src={syncedVideoState.url}
              playsInline
              muted
              autoPlay
              controls
              onLoadedMetadata={(e) => {
                setRecordedMediaDims({
                  width: e.currentTarget.videoWidth || 0,
                  height: e.currentTarget.videoHeight || 0,
                })
              }}
              onError={() => {
                setCodecFallbackKey(syncedSessionKey)
              }}
              className="h-full w-full object-contain bg-black"
            />
            <FaceOverlay
              faces={syncOverlay?.faces || []}
              mediaWidth={recordedMediaDims.width || syncOverlay?.frame_width || 0}
              mediaHeight={recordedMediaDims.height || syncOverlay?.frame_height || 0}
              showNames={liveOverlay.show_names}
              showScore={liveOverlay.show_score}
              showNoMatchLabel={liveOverlay.show_no_match_label}
              showLandmarks={liveOverlay.show_landmarks}
              opacity={1}
              showDisclaimer={false}
              dataTestId={`synced-face-overlay-${panelNumber}`}
            />
            {syncStatusBanner && (
              <div
                data-testid={`sync-status-banner-${panelNumber}`}
                className="pointer-events-none absolute top-2 left-1/2 -translate-x-1/2 rounded-full bg-slate-900/90 border border-sky-400/50 px-3 py-1 text-xs font-semibold text-sky-100 flex items-center gap-1.5"
              >
                <Loader2 className="h-3 w-3 animate-spin" />
                <span>{syncStatusBanner}</span>
              </div>
            )}
          </>
        ) : isProcessingActive ? (
          displayFrame?.dataUrl ? (
            <>
              <FaceOverlayFrame
                frame={displayFrame}
                analysis={displayAnalysis}
                greyed={serverProcState === 'reconnecting' || serverProcState === 'waiting_for_source'}
                alt={`Ingested frame ${displayFrame.seq} from ${selectedCamera.camera_id}`}
                liveOverlay={liveOverlay}
                showDisclaimer={false}
              />
              {syncedCodecFallback && (
                <div className="absolute top-2 right-2 rounded bg-amber-950/90 border border-amber-400/50 px-2.5 py-1 text-[10px] font-medium text-amber-100">
                  Video codec not supported by browser; showing sampled frames
                </div>
              )}
              {(serverProcState === 'reconnecting' || serverProcState === 'waiting_for_source') && (
                <div className="absolute inset-x-0 top-2 mx-auto w-fit rounded bg-amber-950/90 px-3 py-1 text-xs font-semibold text-amber-200 flex items-center gap-1.5">
                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                  <span>
                    {serverProcState === 'waiting_for_source'
                      ? serverProc?.error_message || 'Waiting for source frames...'
                      : `Stalled / Reconnecting: ${serverProc?.error_message || 'Reconnecting camera...'}`}
                  </span>
                </div>
              )}
            </>
          ) : (
            <div className="flex flex-col items-center gap-2 px-4 text-slate-300">
              <Loader2 className="h-7 w-7 animate-spin text-sky-400" />
              <p className="text-sm font-medium text-white">
                {serverProcState === 'reconnecting'
                  ? `${selectedCamera.camera_id} stalled / reconnecting...`
                  : serverProcState === 'waiting_for_source'
                    ? `${selectedCamera.camera_id} waiting for source...`
                    : `${selectedCamera.camera_id} ingestion ${serverProcState}...`}
              </p>
              <p className="text-xs text-slate-400">
                {serverProc?.error_message ||
                  (isAnalysisEnabled
                    ? 'Waiting for next analysed frame with synchronized overlays over /ws/frames.'
                    : 'Waiting for sampled normalized frames over /ws/frames.')}
              </p>
            </div>
          )
        ) : !activeVideoSrc ? (
          <div className="flex flex-col items-center gap-2 px-4 text-slate-400">
            <VideoOff className="h-8 w-8 text-slate-500" />
            <p className="text-sm font-medium text-slate-200">
              {selectedCamera ? `${selectedCamera.camera_id} ready for ingestion` : 'No local sample loaded'}
            </p>
            <p className="text-xs text-sky-300 font-medium">
              {selectedCamera
                ? selectedCamera.source_mode === 'RECORDED'
                  ? 'Start recorded ingestion on the Video Processing page (with recording start timestamp).'
                  : 'Click "Start Ingest" below to stream sampled frames, or load a local MP4 sample.'
                : 'Select a registered camera or click "Use local video file" to play a local MP4 sample.'}
            </p>
            {selectedCamera && (
              <p className="text-[11px] text-slate-400">
                Registry status (from last connectivity test): {selectedCamera.status} (
                {selectedCamera.last_tested_at ? formatRelativeTime(selectedCamera.last_tested_at) : 'never tested'})
              </p>
            )}
            {selectedCamera && selectedCamera.source_mode === 'LIVE' && (
              <button
                type="button"
                disabled={procBusy}
                onClick={handleStartLiveIngest}
                className="mt-1 inline-flex items-center gap-1.5 rounded-lg bg-sky-600 px-3 py-1.5 text-xs font-semibold text-white hover:bg-sky-700 disabled:opacity-50"
              >
                {procBusy ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Play className="h-3.5 w-3.5" />}
                Start Ingest
              </button>
            )}
            {selectedCamera && selectedCamera.source_mode === 'RECORDED' && (
              <Link
                to="/processing"
                className="mt-1 inline-flex items-center gap-1.5 rounded-lg bg-sky-600 px-3 py-1.5 text-xs font-semibold text-white hover:bg-sky-700"
              >
                <Activity className="h-3.5 w-3.5" />
                Open Video Processing
              </Link>
            )}
          </div>
        ) : videoError ? (
          <div role="alert" className="flex flex-col items-center gap-2 px-4 text-amber-200">
            <AlertTriangle className="h-8 w-8 text-amber-400" />
            <p className="text-sm font-semibold text-white">{videoError}</p>
          </div>
        ) : (
          <video
            ref={videoRef}
            src={activeVideoSrc}
            playsInline
            muted
            onError={() => setErrorEntry({ src: activeVideoSrc, message: 'Sample video not found' })}
            className="h-full w-full object-contain bg-black"
          />
        )}

        {activeVideoSrc && !videoError && !isMobileLive && (
          <div className="absolute bottom-2 left-2 rounded bg-slate-900/80 px-2 py-0.5 text-[11px] font-medium text-slate-200 flex items-center gap-1.5">
            <Film className="h-3 w-3 text-amber-400" />
            <span className="capitalize">{playbackState}</span>
          </div>
        )}
      </div>

      {/* Recent Candidates Strip (shown only when real analysis / candidate records exist for this camera) */}
      {(isAnalysisEnabled || recentDetections.length > 0) && selectedCamera && (
        <>
          {(() => {
            const cov = liveAnalysis?.coverage
            if (!cov || !liveAnalysis?.enabled) return null
            const thr = Number(cov.warn_threshold ?? 0.5)
            const hasSamples = (cov.rolling_60s_sampled ?? cov.sampled ?? 0) > 0
            const activeRatio =
              cov.rolling_60s_sampled > 0 ? Number(cov.rolling_60s_ratio ?? 0) : Number(cov.ratio ?? 0)
            const showWarn =
              Boolean(cov.low_coverage_warning) ||
              (hasSamples && liveAnalysis.state === 'running' && activeRatio < thr)
            if (!showWarn) return null
            const covPct = Math.round(activeRatio * 100)
            return (
              <div
                role="alert"
                data-testid={`panel-low-coverage-warning-${panelNumber}`}
                className="border-t border-amber-300 bg-amber-50 px-3.5 py-1.5 text-[11px] font-medium text-amber-900 flex items-center gap-1.5"
              >
                <AlertTriangle className="h-3.5 w-3.5 text-amber-700 shrink-0" />
                <span>Analysis is skipping frames (coverage {covPct}%). Faces may be missed.</span>
              </div>
            )
          })()}
          <div
            data-testid={`panel-recent-candidates-${panelNumber}`}
            className="border-t border-slate-200 bg-white px-3.5 py-2 flex items-center gap-2 overflow-x-auto"
          >
          <span className="text-[11px] font-semibold text-slate-600 shrink-0">Recent candidates:</span>
          {recentDetections.length === 0 ? (
            <span className="text-[11px] text-slate-400">
              No candidate events above threshold yet (unmatched faces are discarded).
            </span>
          ) : (
            <div className="flex items-center gap-2">
              {recentDetections.map((det) => (
                <EvidenceCandidateChip key={det.id} item={det} reviewPolicy={reviewPolicy} />
              ))}
            </div>
          )}
        </div>
        </>
      )}

      {(liveOverlay.show_names &&
        ((syncOverlay?.faces || []).some((f) => f?.kind === 'candidate' && f.label) ||
          (displayAnalysis?.faces || []).some((f) => f?.kind === 'candidate' && f.label) ||
          (preview.latestAnalysis?.faces || []).some((f) => f?.kind === 'candidate' && f.label))) && (
        <div
          data-testid={`player-names-disclaimer-${panelNumber}`}
          className="border-t border-amber-200 bg-amber-50 px-3.5 py-1 text-[11px] font-medium text-amber-950"
        >
          Names are machine matches from enrolled faces, not human-verified. Matching has not been validated (demo).
        </div>
      )}

      {/* Transport Controls */}
      <div className="bg-slate-50 px-3.5 py-2 border-t border-slate-200 flex items-center justify-between gap-2">
        {useSyncedPlaybackView ? (
          <div className="flex flex-wrap items-center gap-2 text-xs text-slate-700 font-medium">
            <button
              type="button"
              onClick={() => {
                const vid = recordedVideoRef.current
                if (!vid) return
                if (vid.paused) {
                  userPausedSyncRef.current = false
                  setSyncUserPausedKey('')
                  vid.play?.().catch?.(() => {})
                } else {
                  userPausedSyncRef.current = true
                  setSyncUserPausedKey(syncedSessionKey)
                  vid.pause?.()
                }
              }}
              className="inline-flex items-center gap-1 rounded-md border border-slate-300 bg-white px-2.5 py-1 text-xs font-medium text-slate-700 hover:bg-slate-100"
            >
              {syncPausedForUser ? <Play className="h-3.5 w-3.5" /> : <Pause className="h-3.5 w-3.5" />}
              {syncPausedForUser ? 'Play' : 'Pause'}
            </button>
            <button
              type="button"
              onClick={handleSyncedReplay}
              className="inline-flex items-center gap-1 rounded-md border border-slate-300 bg-white px-2.5 py-1 text-xs font-medium text-slate-700 hover:bg-slate-100"
            >
              <RotateCcw className="h-3.5 w-3.5" />
              Replay
            </button>
            {isProcessingActive && (
              <button
                type="button"
                disabled={procBusy}
                onClick={handleStopIngest}
                aria-label={`Stop processing panel ${panelNumber}`}
                className="inline-flex items-center gap-1 rounded-md border border-red-300 bg-red-50 px-2.5 py-1 text-xs font-semibold text-red-800 hover:bg-red-100 disabled:opacity-50"
              >
                {procBusy ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Square className="h-3.5 w-3.5" />}
                Stop Processing
              </button>
            )}
            <span className="text-[11px] font-mono text-slate-600">
              Sampled: {liveProc?.frames_sampled ?? 0} • Analysed: {liveAnalysis?.counters?.frames_analyzed ?? 0}
            </span>
          </div>
        ) : isMobileLive ? (
          <div className="text-xs text-slate-600 font-medium">
            {selectedCamera.stream?.session_id
              ? `Live session (${selectedCamera.stream.viewer_count || 0} viewer${
                  selectedCamera.stream.viewer_count === 1 ? '' : 's'
                })`
              : 'Live WebRTC mobile channel (idle)'}
          </div>
        ) : isProcessingActive ? (
          <div className="flex flex-wrap items-center gap-2 text-xs text-slate-700 font-medium">
            <button
              type="button"
              disabled={procBusy}
              onClick={handleStopIngest}
              aria-label={`Stop processing panel ${panelNumber}`}
              className="inline-flex items-center gap-1 rounded-md border border-red-300 bg-red-50 px-2.5 py-1 text-xs font-semibold text-red-800 hover:bg-red-100 disabled:opacity-50"
            >
              {procBusy ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Square className="h-3.5 w-3.5" />}
              Stop Processing
            </button>
            <span>
              Sampled: {liveProc?.frames_sampled ?? 0} • {Number(liveProc?.actual_fps || 0).toFixed(1)} fps
            </span>
            {liveAnalysis?.enabled && (
              <span className="font-mono text-[11px] text-slate-600">
                • Analysed: {liveAnalysis.counters?.frames_analyzed ?? 0} • Candidates:{' '}
                {liveAnalysis.counters?.candidates_created ?? 0}
              </span>
            )}
          </div>
        ) : (
          <div className="flex items-center gap-1.5">
            <button
              type="button"
              onClick={handlePlay}
              disabled={!activeVideoSrc || Boolean(videoError)}
              aria-label={`Play panel ${panelNumber}`}
              className="inline-flex items-center gap-1 rounded-md border border-slate-300 bg-white px-2.5 py-1 text-xs font-medium text-slate-700 hover:bg-slate-100 disabled:opacity-40"
            >
              <Play className="h-3.5 w-3.5" />
              Play
            </button>
            <button
              type="button"
              onClick={handlePause}
              disabled={!activeVideoSrc || Boolean(videoError)}
              aria-label={`Pause panel ${panelNumber}`}
              className="inline-flex items-center gap-1 rounded-md border border-slate-300 bg-white px-2.5 py-1 text-xs font-medium text-slate-700 hover:bg-slate-100 disabled:opacity-40"
            >
              <Pause className="h-3.5 w-3.5" />
              Pause
            </button>
            <button
              type="button"
              onClick={handleStop}
              disabled={!activeVideoSrc || Boolean(videoError)}
              aria-label={`Stop panel ${panelNumber}`}
              className="inline-flex items-center gap-1 rounded-md border border-slate-300 bg-white px-2.5 py-1 text-xs font-medium text-slate-700 hover:bg-slate-100 disabled:opacity-40"
            >
              <Square className="h-3.5 w-3.5" />
              Stop
            </button>
          </div>
        )}

        <button
          type="button"
          onClick={handleToggleFullscreen}
          aria-label={`Toggle fullscreen panel ${panelNumber}`}
          className="inline-flex items-center gap-1 rounded-md border border-slate-300 bg-white px-2.5 py-1 text-xs font-medium text-slate-700 hover:bg-slate-100"
        >
          {isExpanded ? <Minimize2 className="h-3.5 w-3.5" /> : <Maximize2 className="h-3.5 w-3.5" />}
          {isExpanded ? 'Exit' : 'Fullscreen'}
        </button>
      </div>
    </section>
  )
}
