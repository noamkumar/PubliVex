import { memo, useCallback, useContext, useEffect, useRef, useState } from 'react'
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
import { withRequestSignal } from '../services/requestSignal'
import { formatCameraLocation, formatRelativeTime } from '../utils/formatters'
import {
  LIVE_OVERLAY_HOLD_FADE_START_SECONDS,
  LIVE_OVERLAY_HOLD_MAX_AGE_SECONDS,
  computeLiveOverlayOpacity,
  createSyncPlaybackController,
  extrapolateFaceLists,
  interpolateFaceLists,
  subscribeVideoFrameTick,
} from '../utils/syncPlayback'

function deriveClientSourceLabel(camera) {
  if (!camera) return ''
  const st = String(camera.source_type || '').toUpperCase()
  const sm = String(camera.source_mode || '').toUpperCase()
  if (st === 'CCTV' && sm === 'LIVE') return 'Live CCTV'
  if (st === 'MOBILE' && sm === 'LIVE') return 'Live mobile camera'
  if (sm === 'RECORDED') return 'Offline video (uploaded file)'
  return camera.source_label || ''
}

const OFFLINE_OPTION_VALUE = '__OFFLINE_VIDEO__'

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
          {reviewPolicy === 'off' || reviewPolicy === 'optional' ? 'Machine match' : 'Candidate - needs review'} • sim{' '}
          {Number(item.similarity_score || 0).toFixed(2)}
        </p>
      </div>
    </Link>
  )
}

export const LivePanel = memo(function LivePanel({
  panelNumber,
  enabledCameras = [],
  selectedCameraId = '',
  onSelectCamera,
  onRefreshCameras = null,
  webrtcUnavailable = false,
  preferSyncedVideo = false,
  liveOverlayOverride = null,
  isSelected = false,
  isEnlarged = false,
  onSelectPanel = null,
  onToggleEnlarge = null,
  className = '',
}) {
  const authCtx = useContext(AuthContext)
  const isOperationalMode = authCtx?.deploymentMode === 'operational'
  const liveOverlay = liveOverlayOverride || authCtx?.liveOverlay || {
    show_names: true,
    uncertain_shows_name: true,
    show_score: false,
    show_no_match_label: false,
    show_landmarks: false,
    overlay_style: 'reference',
    name_bar_size: 'standard',
    show_unregistered_boxes: false,
    show_case_type_tag: false,
    snapshot_draw_box: false,
  }
  const reviewPolicy = authCtx?.reviewPolicy || 'off'

  const { addToast } = useToast()
  const containerRef = useRef(null)
  const recordedVideoRef = useRef(null)
  const offlineVideoRef = useRef(null)
  const offlineFileInputRef = useRef(null)
  const offlineOcrAbortRef = useRef(null)
  const liveVideoRef = useRef(null)
  const viewerSessionRef = useRef(null)
  const [syncCtrl] = useState(() => createSyncPlaybackController())
  const syncControllerRef = useRef(syncCtrl)
  const [offlineSyncCtrl] = useState(() => createSyncPlaybackController())
  const offlineSyncRef = useRef(offlineSyncCtrl)
  const userPausedSyncRef = useRef(false)
  const syncHeldPausedRef = useRef(false)
  const updateSyncTickRef = useRef(null)
  const offlineTickRef = useRef(null)
  const prevSyncResetRef = useRef({ mediaKey: '', sessionId: '' })

  const isOfflineMode = selectedCameraId === OFFLINE_OPTION_VALUE
  const selectedCamera = isOfflineMode ? null : enabledCameras.find((c) => c.camera_id === selectedCameraId) || null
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
      preferSyncedVideo,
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
  const serverAnalysisEnabled = Boolean(serverProc?.analysis?.enabled)

  const [syncedVideoState, setSyncedVideoState] = useState({ camKey: '', url: '', loading: false, error: '' })
  const [codecFallbackKey, setCodecFallbackKey] = useState('')
  const [recordedMediaDims, setRecordedMediaDims] = useState({ width: 0, height: 0 })
  const [liveMediaDims, setLiveMediaDims] = useState({ width: 0, height: 0 })
  const [syncOverlayState, setSyncOverlayState] = useState({ key: '', value: null })
  const [syncStatusState, setSyncStatusState] = useState({ key: '', text: '' })
  const [syncUserPausedKey, setSyncUserPausedKey] = useState('')
  const [phoneFadeState, setPhoneFadeState] = useState({ atMs: 0, tickMs: 0, faces: null })
  const liveSmoothHistoryRef = useRef({ prevFaces: [], prevAtMs: 0, currFaces: [], currAtMs: 0 })

  const [procBusy, setProcBusy] = useState(false)
  const [isDragOver, setIsDragOver] = useState(false)
  const procLockRef = useRef(false)
  const [panelError, setPanelError] = useState('')
  const [pendingSwitchState, setPendingSwitchState] = useState({ camId: '', nextId: null })
  const [recordedPromptState, setRecordedPromptState] = useState({ camId: '', open: false })
  const [recTimeUnknown, setRecTimeUnknown] = useState(true)
  const [recStartLocal, setRecStartLocal] = useState('')
  const pendingSwitchId = pendingSwitchState.camId === selectedCameraId ? pendingSwitchState.nextId : null
  const showRecordedPrompt = recordedPromptState.camId === selectedCameraId && recordedPromptState.open
  const [recentState, setRecentState] = useState({ camId: null, items: [] })
  const [isExpanded, setIsExpanded] = useState(false)
  const [viewerStatus, setViewerStatus] = useState({
    connecting: false,
    live: false,
    framesAdvancing: false,
    error: '',
  })

  const [offlineVideos, setOfflineVideos] = useState([])
  const [offlineSelectedVidId, setOfflineSelectedVidId] = useState('')
  const [offlineMedia, setOfflineMedia] = useState(null)
  const [offlineSession, setOfflineSession] = useState(null)
  const [offlineStreamUrl, setOfflineStreamUrl] = useState('')
  const [offlineOcrInfo, setOfflineOcrInfo] = useState(null)
  const [offlineOcrForceUnknown, setOfflineOcrForceUnknown] = useState(false)
  const [offlineUploading, setOfflineUploading] = useState(false)
  const [offlineUploadPct, setOfflineUploadPct] = useState(0)
  const [offlineCodecFallback, setOfflineCodecFallback] = useState(false)
  const [offlineMediaDims, setOfflineMediaDims] = useState({ width: 0, height: 0 })
  const [offlineOverlay, setOfflineOverlay] = useState(null)
  const [offlineLagBehind, setOfflineLagBehind] = useState(false)
  const offlineSessionId = offlineSession?.id || ''

  const handleWsAnalysisResult = useCallback(
    (msg) => {
      if (isOfflineMode) {
        if (!offlineSessionId || !msg?.session_id || msg.session_id === offlineSessionId) {
          if (typeof msg?.video_time_ms === 'number') {
            offlineSyncRef.current.pushAnalysisFrame(msg)
            offlineTickRef.current?.()
          }
        }
        return
      }
      if (isRecordedServerVideo && typeof msg?.video_time_ms === 'number') {
        syncControllerRef.current.pushAnalysisFrame(msg)
        updateSyncTickRef.current?.()
      }
    },
    [isOfflineMode, offlineSessionId, isRecordedServerVideo],
  )

  const previewTargetCamId = isOfflineMode ? offlineSession?.camera_id || null : selectedCamDbId
  const previewTargetEnabled = isOfflineMode
    ? Boolean(isOfflineMode && offlineSession?.id)
    : isProcessingActive || isMobileWsActive

  const preview = useFramePreview(previewTargetCamId, previewTargetEnabled, {
    analysisEnabled: isOfflineMode ? true : serverAnalysisEnabled,
    includeFrames: isOfflineMode ? offlineCodecFallback : !isMobileLive,
    onAnalysisResult: handleWsAnalysisResult,
  })
  const wsOfflineMatches = Boolean(
    isOfflineMode && offlineSession?.id && preview.processing?.session_id === offlineSession.id,
  )
  const effectiveOfflineStatus =
    wsOfflineMatches && preview.processing?.state ? preview.processing.state : offlineSession?.status || ''
  const isOfflineSessionActive = Boolean(
    isOfflineMode &&
      offlineSession?.id &&
      ['starting', 'running', 'reconnecting', 'waiting_for_source'].includes(effectiveOfflineStatus),
  )
  const liveProc = preview.processing
    ? {
        ...(serverProc || {}),
        ...preview.processing,
        analysis: preview.processing.analysis || preview.analysis || serverProc?.analysis || null,
      }
    : serverProc
  const liveAnalysis = liveProc?.analysis || preview.analysis || serverProc?.analysis || null
  const effectiveProcState = liveProc?.state || serverProcState
  const isAnalysisEnabled = Boolean(liveAnalysis?.enabled ?? serverAnalysisEnabled)
  const isMobileProcessingActive = Boolean(
    selectedCamera &&
      isMobileLive &&
      ['starting', 'running', 'reconnecting', 'waiting_for_source'].includes(effectiveProcState),
  )
  const isAnyProcessingActive = isProcessingActive || isMobileProcessingActive
  const candidateCounter = Number(liveAnalysis?.counters?.candidates_created ?? 0)
  const liveCandidateCount = preview.recentCandidates.length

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
    let ticketFn = null
    let blobFn = null
    const mediaId = selectedCamera?.source?.media?.id || selectedCamera?.source?.media?.media_id || null
    try {
      ticketFn = mediaId && typeof api.createVideoPlaybackTicket === 'function' ? api.createVideoPlaybackTicket : null
    } catch {
      ticketFn = null
    }
    try {
      blobFn = typeof api.fetchRecordedCameraVideoBlobUrl === 'function' ? api.fetchRecordedCameraVideoBlobUrl : null
    } catch {
      blobFn = null
    }

    const loadPlaybackUrl = async () => {
      if (ticketFn) {
        try {
          const tRes = await ticketFn(mediaId)
          if (!cancelled && (tRes?.ticket || tRes?.stream_path)) {
            const absUrl =
              typeof api.buildVideoStreamUrl === 'function' && tRes?.ticket
                ? api.buildVideoStreamUrl(mediaId, tRes.ticket)
                : tRes.stream_path
            setSyncedVideoState({ camKey: activeSyncedKey, url: absUrl, loading: false, error: '' })
            return
          }
        } catch {
          // Fall back to camera recorded video blob endpoint cleanly
        }
      }
      if (!blobFn) return
      try {
        const url = await blobFn(selectedCamDbId)
        if (cancelled) {
          URL.revokeObjectURL(url)
          return
        }
        localObjUrl = url
        setSyncedVideoState({ camKey: activeSyncedKey, url, loading: false, error: '' })
      } catch (err) {
        if (!cancelled) {
          setSyncedVideoState({
            camKey: activeSyncedKey,
            url: '',
            loading: false,
            error: err?.message || 'Unable to load recorded video.',
          })
        }
      }
    }

    loadPlaybackUrl()
    return () => {
      cancelled = true
      if (localObjUrl) {
        URL.revokeObjectURL(localObjUrl)
      }
    }
  }, [isRecordedServerVideo, selectedCamDbId, activeSyncedKey, selectedCamera?.source?.media])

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
    liveSmoothHistoryRef.current = { prevFaces: [], prevAtMs: 0, currFaces: [], currAtMs: 0 }
  }, [selectedCamDbId])

  useEffect(() => {
    const targetAtMs = preview.latestAnalysisAtMs
    const latestFaces = preview.latestAnalysis?.faces || []
    const shouldSmooth = Boolean(isMobileLive || (isProcessingActive && preview.smoothPreviewActive))
    if (!shouldSmooth || !targetAtMs) return undefined

    const maxAgeMs = LIVE_OVERLAY_HOLD_MAX_AGE_SECONDS * 1000
    const fadeOpts = {
      fadeStartSeconds: LIVE_OVERLAY_HOLD_FADE_START_SECONDS,
      maxAgeSeconds: LIVE_OVERLAY_HOLD_MAX_AGE_SECONDS,
    }
    const hist = liveSmoothHistoryRef.current
    if (hist.currAtMs !== targetAtMs) {
      liveSmoothHistoryRef.current = {
        prevFaces: hist.currAtMs && targetAtMs - hist.currAtMs <= maxAgeMs ? hist.currFaces : [],
        prevAtMs: hist.currAtMs && targetAtMs - hist.currAtMs <= maxAgeMs ? hist.currAtMs : 0,
        currFaces: latestFaces,
        currAtMs: targetAtMs,
      }
    }

    let rafId = null
    let cancelled = false
    let lastPushAt = 0
    const rafStep = () => {
      if (cancelled) return
      const now = Date.now()
      const snapshot = liveSmoothHistoryRef.current
      const ageMs = now - snapshot.currAtMs
      if (ageMs >= maxAgeMs) {
        setPhoneFadeState({ atMs: snapshot.currAtMs, tickMs: now, faces: [] })
        return
      }
      if (now - lastPushAt >= 32) {
        lastPushAt = now
        let nextFaces = snapshot.currFaces
        if (nextFaces.length > 0 && snapshot.prevAtMs > 0 && snapshot.prevFaces.length > 0) {
          if (ageMs <= 260) {
            nextFaces = interpolateFaceLists(snapshot.prevFaces, snapshot.currFaces, ageMs / 260)
          } else if (ageMs <= 1800) {
            nextFaces = extrapolateFaceLists(
              snapshot.prevFaces,
              snapshot.currFaces,
              snapshot.prevAtMs,
              snapshot.currAtMs,
              now,
              600,
            )
          }
        }
        setPhoneFadeState({ atMs: snapshot.currAtMs, tickMs: now, faces: nextFaces })
      }
      if (typeof window !== 'undefined' && typeof window.requestAnimationFrame === 'function') {
        rafId = window.requestAnimationFrame(rafStep)
      }
    }

    const fallbackTimer =
      typeof window !== 'undefined'
        ? window.setInterval(() => {
            const now = Date.now()
            setPhoneFadeState((prev) => ({
              atMs: targetAtMs,
              tickMs: now,
              faces: prev.atMs === targetAtMs ? prev.faces : latestFaces,
            }))
            if (computeLiveOverlayOpacity(targetAtMs, now, fadeOpts) <= 0) {
              window.clearInterval(fallbackTimer)
            }
          }, 120)
        : null

    if (typeof window !== 'undefined' && typeof window.requestAnimationFrame === 'function') {
      rafId = window.requestAnimationFrame(rafStep)
    }

    return () => {
      cancelled = true
      if (rafId !== null && typeof window !== 'undefined' && typeof window.cancelAnimationFrame === 'function') {
        window.cancelAnimationFrame(rafId)
      }
      if (fallbackTimer !== null) {
        window.clearInterval(fallbackTimer)
      }
    }
  }, [isMobileLive, isProcessingActive, preview.smoothPreviewActive, preview.latestAnalysisAtMs, preview.latestAnalysis])

  useEffect(() => {
    if (!isOfflineMode || typeof api.getVideos !== 'function') return undefined
    let cancelled = false
    api.getVideos()
      .then((list) => {
        if (!cancelled && Array.isArray(list)) {
          setOfflineVideos(list)
        }
      })
      .catch(() => {})
    return () => {
      cancelled = true
    }
  }, [isOfflineMode])

  useEffect(() => {
    const vid = offlineVideoRef.current
    if (!isOfflineMode || !offlineStreamUrl || offlineCodecFallback || !vid) {
      offlineTickRef.current = null
      return undefined
    }
    const ctrl = offlineSyncRef.current
    const updateOfflineTick = () => {
      const tMs = (vid.currentTime || 0) * 1000
      let ov = ctrl.getOverlayForVideoTime(tMs)
      const stats = ctrl.getStats()
      const lagMs = stats.maxAnalyzedMs >= 0 ? tMs - stats.maxAnalyzedMs : 0
      const behind = Boolean(!vid.paused && isOfflineSessionActive && lagMs > 1200)
      if (!ov && behind && lagMs <= 4500 && stats.maxAnalyzedMs >= 0) {
        ov = ctrl.getOverlayForVideoTime(stats.maxAnalyzedMs)
      }
      setOfflineOverlay(ov)
      setOfflineLagBehind(Boolean(behind && lagMs > 1800))
    }
    offlineTickRef.current = updateOfflineTick
    updateOfflineTick()
    const unsub = subscribeVideoFrameTick(vid, updateOfflineTick)
    const onSeeked = () => updateOfflineTick()
    vid.addEventListener('seeked', onSeeked)
    return () => {
      offlineTickRef.current = null
      unsub()
      vid.removeEventListener('seeked', onSeeked)
    }
  }, [isOfflineMode, offlineStreamUrl, offlineCodecFallback, isOfflineSessionActive])

  const offlineMediaId = offlineMedia?.id || null
  useEffect(
    () => () => {
      if (offlineOcrAbortRef.current) {
        offlineOcrAbortRef.current.abort()
        offlineOcrAbortRef.current = null
      }
    },
    [],
  )
  useEffect(() => {
    if (!isOfflineMode || !offlineMediaId || !offlineSessionId || typeof api.getVideoOverlay !== 'function') {
      return undefined
    }
    if (!['completed', 'completed_with_errors', 'stopped'].includes(effectiveOfflineStatus)) {
      return undefined
    }
    let cancelled = false
    Promise.resolve(api.getVideoOverlay(offlineMediaId, offlineSessionId))
      .then((res) => {
        if (!cancelled && Array.isArray(res?.frames) && res.frames.length > 0) {
          offlineSyncRef.current.loadHistory(res.frames)
          offlineTickRef.current?.()
        }
      })
      .catch(() => {})
    return () => {
      cancelled = true
    }
  }, [isOfflineMode, offlineMediaId, offlineSessionId, effectiveOfflineStatus])

  const recentQueryCamId = isOfflineMode ? offlineSession?.camera_id || null : selectedCamDbId
  const recentQueryEnabled = isOfflineMode ? Boolean(offlineSession?.id) : Boolean(selectedCamDbId && isAnalysisEnabled)

  useEffect(() => {
    if (!recentQueryCamId || !recentQueryEnabled) {
      return undefined
    }
    let cancelled = false
    Promise.resolve(getRealDetections({ camera_id: recentQueryCamId, page_size: 4, sort: 'newest' }))
      .then((res) => {
        if (!cancelled) {
          setRecentState({ camId: recentQueryCamId, items: res?.items || [] })
        }
      })
      .catch(() => {})
    return () => {
      cancelled = true
    }
  }, [recentQueryCamId, recentQueryEnabled, candidateCounter, liveCandidateCount])

  const recentDetections = recentQueryCamId && recentQueryEnabled && recentState.camId === recentQueryCamId ? recentState.items : []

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

  const startOfflinePlaybackSession = async (mediaItem, { forceUnknownClock = offlineOcrForceUnknown } = {}) => {
    if (!mediaItem?.id) return
    if (offlineOcrAbortRef.current) {
      offlineOcrAbortRef.current.abort()
      offlineOcrAbortRef.current = null
    }
    setPanelError('')
    setProcBusy(true)
    setOfflineMedia(mediaItem)
    setOfflineCodecFallback(false)
    setOfflineOverlay(null)
    setOfflineLagBehind(false)
    offlineSyncRef.current.reset()
    try {
      let detectedOcr = null
      if (!forceUnknownClock && typeof api.detectVideoTimeOverlay === 'function') {
        const ocrCtrl = typeof AbortController === 'function' ? new AbortController() : null
        offlineOcrAbortRef.current = ocrCtrl
        const timerId = ocrCtrl ? setTimeout(() => ocrCtrl.abort(), 12000) : null
        try {
          detectedOcr = await withRequestSignal(ocrCtrl ? ocrCtrl.signal : null, () =>
            api.detectVideoTimeOverlay(mediaItem.id),
          )
          setOfflineOcrInfo(detectedOcr)
        } catch {
          setOfflineOcrInfo(null)
        } finally {
          if (timerId) clearTimeout(timerId)
          if (offlineOcrAbortRef.current === ocrCtrl) {
            offlineOcrAbortRef.current = null
          }
        }
      } else if (forceUnknownClock) {
        setOfflineOcrInfo(null)
      }

      const useOcr = Boolean(
        !forceUnknownClock &&
          detectedOcr &&
          ['verified', 'not_advancing', 'inconsistent'].includes(detectedOcr.verdict),
      )
      const processPayload = {
        camera_id: null,
        session_mode: 'live_paced',
        sample_fps: 3.0,
        playback_speed: 1.0,
        confirm_reprocess: true,
        ocr_enabled: useOcr,
        ocr_roi_json: useOcr ? detectedOcr.detected_roi_norm || null : null,
        ocr_date_format: useOcr ? detectedOcr.detected_format || 'auto' : 'auto',
        ocr_timezone: useOcr ? detectedOcr.inferred_timezone || 'UTC' : null,
        ocr_verdict: useOcr ? detectedOcr.verdict : null,
        ocr_fit_json:
          useOcr && detectedOcr?.base_utc && detectedOcr?.slope != null
            ? { base_utc: detectedOcr.base_utc, slope: detectedOcr.slope }
            : null,
      }
      const sess = await api.processLibraryVideo(mediaItem.id, processPayload)
      setOfflineSession(sess)
      if (typeof api.createVideoPlaybackTicket === 'function' && typeof api.buildVideoStreamUrl === 'function') {
        try {
          const tkRes = await api.createVideoPlaybackTicket(mediaItem.id)
          if (tkRes?.ticket) {
            setOfflineStreamUrl(api.buildVideoStreamUrl(mediaItem.id, tkRes.ticket))
          }
        } catch {
          setOfflineStreamUrl('')
        }
      }
      addToast(`Started offline video live playback for "${mediaItem.title || mediaItem.original_filename}".`, 'success')
      if (onRefreshCameras) onRefreshCameras()
    } catch (err) {
      const msg = err?.message || 'Unable to start offline video playback.'
      setPanelError(msg)
      addToast(msg, 'error')
    } finally {
      setProcBusy(false)
    }
  }

  const handleOfflineUploadFile = async (file) => {
    if (!file || offlineUploading || procBusy) return
    setPanelError('')
    setOfflineUploading(true)
    setOfflineUploadPct(0)
    try {
      const created = await api.uploadLibraryVideo({
        file,
        title: file.name,
        recordingTimeUnknown: true,
        onProgress: (pct) => setOfflineUploadPct(pct),
      })
      setOfflineVideos((prev) => [created, ...prev.filter((v) => v.id !== created.id)])
      setOfflineSelectedVidId(String(created.id))
      setOfflineUploading(false)
      await startOfflinePlaybackSession(created)
    } catch (err) {
      const msg = err?.message || 'Unable to upload offline video.'
      setPanelError(msg)
      addToast(msg, 'error')
    } finally {
      setOfflineUploading(false)
    }
  }

  const handleStopOfflineSession = async () => {
    if (!offlineSession?.id) return
    setPanelError('')
    setProcBusy(true)
    try {
      if (typeof api.stopProcessingSession === 'function') {
        await api.stopProcessingSession(offlineSession.id)
      } else if (offlineSession.camera_id) {
        await stopCameraProcessing(offlineSession.camera_id)
      }
      setOfflineSession((prev) => (prev ? { ...prev, status: 'stopped' } : prev))
      if (offlineVideoRef.current && !offlineVideoRef.current.paused) {
        try {
          offlineVideoRef.current.pause()
        } catch {
          // Ignore pause error
        }
      }
      addToast(`Stopped offline video on panel ${panelNumber}.`, 'info')
      if (onRefreshCameras) onRefreshCameras()
    } catch (err) {
      const msg = err?.message || 'Unable to stop offline video session.'
      setPanelError(msg)
      addToast(msg, 'error')
    } finally {
      setProcBusy(false)
    }
  }

  const handleCameraDropdownChange = (nextCamCode) => {
    if (nextCamCode === selectedCameraId) return
    setPanelError('')
    setRecordedPromptState({ camId: selectedCameraId, open: false })
    const isActivelyStreamingMobile =
      isMobileProcessingActive &&
      (effectiveProcState !== 'waiting_for_source' || ['connected', 'reconnecting'].includes(serverStreamState))
    if (isProcessingActive || isActivelyStreamingMobile || isOfflineSessionActive) {
      setPendingSwitchState({ camId: selectedCameraId, nextId: nextCamCode })
      return
    }
    setPendingSwitchState({ camId: selectedCameraId, nextId: null })
    onSelectCamera?.(nextCamCode)
  }

  const handleConfirmSwitch = async (stopFirst) => {
    const targetId = pendingSwitchId
    setPendingSwitchState({ camId: selectedCameraId, nextId: null })
    if (stopFirst && isOfflineSessionActive && offlineSession?.id) {
      setProcBusy(true)
      try {
        await api.stopProcessingSession(offlineSession.id)
        setOfflineSession((prev) => (prev ? { ...prev, status: 'stopped' } : prev))
        addToast(`Stopped offline video on panel ${panelNumber}.`, 'info')
        if (onRefreshCameras) onRefreshCameras()
      } catch (err) {
        setPanelError(err?.message || 'Unable to stop offline video session.')
        setProcBusy(false)
        return
      } finally {
        setProcBusy(false)
      }
    } else if (stopFirst && selectedCamera) {
      setProcBusy(true)
      try {
        await stopCameraProcessing(selectedCamera.id)
        addToast(`Stopped processing on ${selectedCamera.camera_id}.`, 'info')
        if (onRefreshCameras) onRefreshCameras()
      } catch (err) {
        setPanelError(err?.message || `Unable to stop processing on ${selectedCamera.camera_id}.`)
        setProcBusy(false)
        return
      } finally {
        setProcBusy(false)
      }
    }
    if (targetId !== null) {
      onSelectCamera?.(targetId)
    }
  }

  const handleStartProcessing = async (recordedOptions = null) => {
    if (!selectedCamera) return
    if (selectedCamera.source_mode === 'RECORDED' && !recordedOptions) {
      setRecTimeUnknown(true)
      setRecStartLocal('')
      setRecordedPromptState({ camId: selectedCameraId, open: true })
      return
    }

    setPanelError('')
    setProcBusy(true)
    try {
      const payload = { analysis_enabled: true }
      if (selectedCamera.source_mode === 'RECORDED' && recordedOptions) {
        if (recordedOptions.recordingTimeUnknown) {
          payload.recording_time_unknown = true
        } else if (recordedOptions.recordingStartedAt) {
          const dt = new Date(recordedOptions.recordingStartedAt)
          if (Number.isNaN(dt.getTime())) {
            setPanelError('Enter a valid recording start date/time or choose Unknown.')
            setProcBusy(false)
            return
          }
          payload.recording_started_at = dt.toISOString()
          payload.recording_time_unknown = false
        } else {
          payload.recording_time_unknown = true
        }
      }
      await startCameraProcessing(selectedCamera.id, payload)
      setRecordedPromptState({ camId: selectedCameraId, open: false })
      addToast(`Started processing for ${selectedCamera.camera_id}.`, 'success')
      if (onRefreshCameras) onRefreshCameras()
    } catch (err) {
      const msg = err?.message || `Unable to start processing for ${selectedCamera.camera_id}.`
      setPanelError(msg)
      addToast(msg, 'error')
    } finally {
      setProcBusy(false)
    }
  }

  const handleStopIngest = async () => {
    if (!selectedCamera || procLockRef.current) return
    procLockRef.current = true
    setPanelError('')
    setProcBusy(true)
    try {
      await stopCameraProcessing(selectedCamera.id)
      addToast(`Stopped processing for ${selectedCamera.camera_id}.`, 'info')
      if (onRefreshCameras) onRefreshCameras()
    } catch (err) {
      const msg = err?.message || `Unable to stop processing for ${selectedCamera.camera_id}.`
      setPanelError(msg)
      addToast(msg, 'error')
    } finally {
      procLockRef.current = false
      setProcBusy(false)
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

  const useSmoothCctv = Boolean(!isMobileLive && isProcessingActive && preview.smoothPreviewActive)
  const displayFrame = useSmoothCctv
    ? preview.latestFrame
    : isAnalysisEnabled
      ? preview.matchedFrame?.frame || null
      : preview.latestFrame
  const displayAnalysis = useSmoothCctv
    ? preview.latestAnalysis
    : isAnalysisEnabled
      ? preview.matchedFrame?.analysis || null
      : null

  useEffect(() => {
    const activeOverlayFaces =
      useSyncedPlaybackView && syncOverlay?.faces
        ? syncOverlay.faces
        : (isMobileLive || useSmoothCctv) && preview.latestAnalysis?.faces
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
  }, [selectedCamera, useSyncedPlaybackView, isMobileLive, useSmoothCctv, syncOverlay, preview.latestAnalysis, displayAnalysis])

  const phoneOverlayFaces =
    (isMobileLive || useSmoothCctv) && preview.latestAnalysis
      ? phoneFadeState.atMs === preview.latestAnalysisAtMs && Array.isArray(phoneFadeState.faces)
        ? phoneFadeState.faces
        : preview.latestAnalysis.faces || []
      : []

  const effectivePhoneFadeNowMs =
    phoneFadeState.atMs === preview.latestAnalysisAtMs && phoneFadeState.tickMs > 0
      ? phoneFadeState.tickMs
      : preview.latestAnalysisAtMs

  const phoneOverlayOpacity =
    (isMobileLive || useSmoothCctv) && preview.latestAnalysis
      ? computeLiveOverlayOpacity(preview.latestAnalysisAtMs, effectivePhoneFadeNowMs, {
          fadeStartSeconds: LIVE_OVERLAY_HOLD_FADE_START_SECONDS,
          maxAgeSeconds: LIVE_OVERLAY_HOLD_MAX_AGE_SECONDS,
        })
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

  const handleDragOverPanel = (ev) => {
    const dt = ev.dataTransfer
    if (!dt) return
    const hasFiles = Array.from(dt.types || []).includes('Files')
    if (hasFiles) {
      ev.preventDefault()
      dt.dropEffect = 'copy'
      if (!isDragOver) setIsDragOver(true)
    }
  }

  const handleDragLeavePanel = (ev) => {
    if (!ev.currentTarget.contains(ev.relatedTarget)) {
      setIsDragOver(false)
    }
  }

  const handleDropPanel = async (ev) => {
    ev.preventDefault()
    setIsDragOver(false)
    const file = ev.dataTransfer?.files?.[0]
    if (!file) return
    const lowerName = String(file.name || '').toLowerCase()
    const isVideo =
      String(file.type || '').startsWith('video/') ||
      /\.(mp4|mov|avi|mkv)$/.test(lowerName)
    if (!isVideo) {
      addToast('Drop an MP4, MOV, AVI, or MKV video file.', 'error')
      return
    }
    onSelectPanel?.(panelNumber)
    if (!isOfflineMode) {
      onSelectCamera?.(OFFLINE_OPTION_VALUE)
    }
    await handleOfflineUploadFile(file)
  }

  const handleToggleEnlargePanel = () => {
    if (onToggleEnlarge) {
      onToggleEnlarge(panelNumber)
    }
  }

  const effectiveErrorBanner = panelError || (serverProcState === 'failed' ? serverProc?.error_message : '') || ''
  const sourceLabel = deriveClientSourceLabel(selectedCamera)

  useEffect(() => {
    if (typeof window === 'undefined') return undefined
    const handleSpaceAction = (ev) => {
      if (Number(ev?.detail?.panelNumber) !== Number(panelNumber)) return
      const vid = offlineVideoRef.current || recordedVideoRef.current || liveVideoRef.current
      if (vid && typeof vid.play === 'function' && typeof vid.pause === 'function') {
        if (vid.paused) {
          userPausedSyncRef.current = false
          vid.play().catch?.(() => {})
        } else {
          userPausedSyncRef.current = true
          vid.pause()
        }
        return
      }
      if (isOfflineMode) {
        if (isOfflineSessionActive) handleStopOfflineSession()
      } else if (selectedCamera && !isMobileLive) {
        if (isProcessingActive) handleStopIngest()
        else handleStartProcessing()
      } else if (selectedCamera && isMobileLive) {
        if (isAnyProcessingActive) handleStopIngest()
        else if (['connected', 'reconnecting'].includes(serverStreamState)) handleStartProcessing()
      }
    }
    window.addEventListener('publivex:panel-space-action', handleSpaceAction)
    return () => window.removeEventListener('publivex:panel-space-action', handleSpaceAction)
  })

  return (
    <section
      ref={containerRef}
      data-testid={`live-panel-${panelNumber}`}
      aria-label={`Live panel ${panelNumber}`}
      onClick={() => onSelectPanel?.(panelNumber)}
      onDoubleClick={(ev) => {
        if (ev.target?.closest?.('button, select, input, textarea, a, label')) return
        handleToggleEnlargePanel()
      }}
      onDragOver={handleDragOverPanel}
      onDragLeave={handleDragLeavePanel}
      onDrop={handleDropPanel}
      title="Click to select panel • Double-click or press F to enlarge • Drop video file to play offline"
      className={`relative rounded-xl border bg-white shadow-sm overflow-hidden flex flex-col transition-shadow ${
        isDragOver
          ? 'border-sky-500 ring-2 ring-sky-400'
          : isExpanded || isEnlarged
            ? 'border-sky-500 ring-2 ring-sky-500'
            : isSelected
              ? 'border-sky-400 ring-1 ring-sky-400/70'
              : 'border-slate-200'
      } ${className}`}
    >
      {isDragOver && (
        <div
          data-testid={`panel-drop-overlay-${panelNumber}`}
          className="pointer-events-none absolute inset-0 z-30 flex flex-col items-center justify-center bg-slate-950/80 text-white gap-2"
        >
          <Upload className="h-7 w-7 text-sky-400 animate-bounce" />
          <p className="text-sm font-semibold">Drop video to play in Panel {panelNumber}</p>
          <p className="text-xs text-slate-300">MP4, MOV, AVI, MKV</p>
        </div>
      )}
      {/* Panel Header */}
      <div className="border-b border-slate-200 bg-slate-50 px-3.5 py-2.5 flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2 min-w-0">
          <span className="inline-flex h-6 w-6 items-center justify-center rounded bg-slate-900 text-xs font-bold text-white shrink-0">
            {panelNumber}
          </span>
          <div className="min-w-0">
            <p className="text-sm font-semibold text-slate-900 truncate">
              {isOfflineMode
                ? offlineMedia
                  ? `Offline Video • ${offlineMedia.title || offlineMedia.original_filename}`
                  : 'Offline Video (uploaded file)'
                : selectedCamera
                  ? `${selectedCamera.camera_id} • ${selectedCamera.name}`
                  : 'Unassigned Panel'}
            </p>
            <p className="text-xs text-slate-500 truncate">
              {isOfflineMode ? (
                <>
                  Offline video (uploaded file)
                  {offlineOcrInfo?.verdict
                    ? ` • OCR clock: ${offlineOcrInfo.verdict}`
                    : offlineOcrForceUnknown
                      ? ' • Clock: Unknown'
                      : ''}
                </>
              ) : selectedCamera ? (
                <>
                  {formatCameraLocation(selectedCamera)}
                  {sourceLabel ? ` • ${sourceLabel}` : ''}
                </>
              ) : (
                'Select a registered enabled camera or Offline video'
              )}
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

          {isOfflineMode ? (
            isOfflineSessionActive ? (
              <span
                data-testid={`panel-ingest-badge-${panelNumber}`}
                className="inline-flex items-center gap-1 rounded bg-emerald-600 px-2 py-0.5 text-[10px] font-bold uppercase tracking-wide text-white"
              >
                <span className="h-1.5 w-1.5 rounded-full bg-white animate-pulse" />
                OFFLINE LIVE PACED
              </span>
            ) : (
              <span
                data-testid={`panel-idle-badge-${panelNumber}`}
                className="inline-flex items-center gap-1 rounded bg-slate-100 border border-slate-300 px-2 py-0.5 text-[10px] font-bold uppercase tracking-wide text-slate-700"
              >
                OFFLINE VIDEO IDLE
              </span>
            )
          ) : isMobileLive ? (
            <div className="inline-flex items-center gap-1.5">
              {isLiveVerified ? (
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
              )}
              {isMobileProcessingActive && (
                <span
                  data-testid={`panel-ingest-badge-${panelNumber}`}
                  className="inline-flex items-center gap-1 rounded bg-sky-100 border border-sky-300 px-2 py-0.5 text-[10px] font-bold uppercase tracking-wide text-sky-900"
                >
                  <Activity className="h-3 w-3" />
                  {isAnalysisEnabled ? 'FACE ANALYSIS' : 'INGEST ONLY'}
                </span>
              )}
            </div>
          ) : isProcessingActive ? (
            selectedCamera.source_mode === 'LIVE' && effectiveProcState === 'running' && displayFrame ? (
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
                {effectiveProcState === 'reconnecting'
                  ? 'RECONNECTING'
                  : effectiveProcState === 'waiting_for_source'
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
            <span
              data-testid={`panel-idle-badge-${panelNumber}`}
              className="inline-flex items-center gap-1 rounded bg-slate-100 border border-slate-300 px-2 py-0.5 text-[10px] font-bold uppercase tracking-wide text-slate-700"
            >
              {selectedCamera ? 'IDLE' : 'NO CAMERA SELECTED'}
            </span>
          )}
        </div>
      </div>

      {/* Camera Selector */}
      <div className="border-b border-slate-100 bg-white px-3.5 py-2 flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2 flex-1 min-w-[180px]">
          <label htmlFor={`panel-select-${panelNumber}`} className="text-xs font-medium text-slate-600 shrink-0">
            Registered Camera:
          </label>
          <select
            id={`panel-select-${panelNumber}`}
            value={selectedCameraId}
            onChange={(e) => handleCameraDropdownChange(e.target.value)}
            className="w-full rounded-md border border-slate-300 bg-white px-2.5 py-1 text-xs font-medium text-slate-800 focus:border-sky-500 focus:outline-none"
          >
            <option value="">-- No camera selected --</option>
            <option value={OFFLINE_OPTION_VALUE}>Offline video (uploaded file)</option>
            {enabledCameras.map((cam) => (
              <option key={cam.camera_id} value={cam.camera_id}>
                {cam.camera_id} — {cam.name} ({cam.location?.path || 'Unknown'}) [{cam.status}]
              </option>
            ))}
          </select>
        </div>

        {isOfflineMode && (
          <div className="flex flex-wrap items-center gap-1.5">
            <input
              ref={offlineFileInputRef}
              type="file"
              data-testid={`panel-offline-upload-${panelNumber}`}
              accept=".mp4,.mov,.avi,.mkv,video/mp4,video/quicktime,video/x-msvideo,video/x-matroska"
              className="hidden"
              onChange={(e) => {
                const f = e.target.files?.[0]
                if (f) handleOfflineUploadFile(f)
                e.target.value = ''
              }}
            />
            <button
              type="button"
              disabled={offlineUploading || procBusy}
              onClick={() => offlineFileInputRef.current?.click()}
              data-testid={`panel-offline-upload-btn-${panelNumber}`}
              className="inline-flex items-center gap-1 rounded-md bg-sky-600 px-2.5 py-1 text-xs font-semibold text-white hover:bg-sky-700 disabled:opacity-50"
            >
              {offlineUploading ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Upload className="h-3.5 w-3.5" />}
              {offlineUploading ? `Uploading ${offlineUploadPct}%` : 'Upload Video'}
            </button>
            <label className="inline-flex items-center gap-1 text-[11px] text-slate-600 cursor-pointer">
              <input
                type="checkbox"
                checked={offlineOcrForceUnknown}
                onChange={(e) => setOfflineOcrForceUnknown(e.target.checked)}
                className="h-3 w-3 rounded border-slate-300"
              />
              Unknown clock
            </label>
          </div>
        )}
        {!isOfflineMode &&
          selectedCamera &&
          !isAnyProcessingActive &&
          (isMobileLive || selectedCamera.source_mode !== 'RECORDED' || selectedCamera.source?.media) && (
            <button
              type="button"
              disabled={procBusy || (isMobileLive && !['connected', 'reconnecting'].includes(serverStreamState))}
              title={
                isMobileLive && !['connected', 'reconnecting'].includes(serverStreamState)
                  ? 'Start mobile phone camera stream first'
                  : 'Start face processing'
              }
              data-testid={`panel-start-processing-${panelNumber}`}
              onClick={() => handleStartProcessing()}
              className="inline-flex items-center gap-1 rounded-md bg-sky-600 px-2.5 py-1 text-xs font-semibold text-white hover:bg-sky-700 disabled:opacity-50"
            >
              {procBusy ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Play className="h-3.5 w-3.5" />}
              Start Processing
            </button>
          )}
      </div>

      {/* Switch Confirmation Banner */}
      {pendingSwitchId !== null && (
        <div
          data-testid={`panel-switch-confirm-${panelNumber}`}
          className="border-b border-amber-300 bg-amber-50 px-3.5 py-2 text-xs text-amber-950 flex flex-wrap items-center justify-between gap-2"
        >
          <span>
            Processing is active on <strong>{selectedCamera?.camera_id}</strong>. Stop processing before switching?
          </span>
          <div className="flex flex-wrap items-center gap-1.5">
            <button
              type="button"
              disabled={procBusy}
              onClick={() => handleConfirmSwitch(true)}
              className="rounded bg-red-600 px-2.5 py-1 text-[11px] font-semibold text-white hover:bg-red-700 disabled:opacity-50"
            >
              Stop &amp; Switch
            </button>
            <button
              type="button"
              onClick={() => handleConfirmSwitch(false)}
              className="rounded border border-amber-400 bg-white px-2.5 py-1 text-[11px] font-semibold text-amber-900 hover:bg-amber-100"
            >
              Switch (Keep Running)
            </button>
            <button
              type="button"
              onClick={() => setPendingSwitchState({ camId: selectedCameraId, nextId: null })}
              className="rounded border border-slate-300 bg-white px-2 py-1 text-[11px] font-medium text-slate-700 hover:bg-slate-50"
            >
              Cancel
            </button>
          </div>
        </div>
      )}

      {/* Recorded Timestamp Prompt Banner (defaults to Unknown) */}
      {showRecordedPrompt && selectedCamera && (
        <div
          data-testid={`panel-recorded-ts-prompt-${panelNumber}`}
          className="border-b border-sky-200 bg-sky-50 px-3.5 py-2 text-xs text-sky-950 space-y-2"
        >
          <p className="font-semibold">Recorded Video Timestamp (required before analysis)</p>
          <div className="flex flex-wrap items-center gap-3">
            <label className="inline-flex items-center gap-1.5 font-medium">
              <input
                type="checkbox"
                checked={recTimeUnknown}
                onChange={(e) => setRecTimeUnknown(e.target.checked)}
                className="h-3.5 w-3.5 rounded border-slate-300 text-sky-600"
              />
              Recording start time unknown (default)
            </label>
            {!recTimeUnknown && (
              <input
                type="datetime-local"
                aria-label={`Recording start time panel ${panelNumber}`}
                value={recStartLocal}
                onChange={(e) => setRecStartLocal(e.target.value)}
                className="rounded border border-slate-300 bg-white px-2 py-1 text-xs text-slate-900"
              />
            )}
          </div>
          <div className="flex items-center gap-2">
            <button
              type="button"
              disabled={procBusy}
              onClick={() => handleStartProcessing({ recordingTimeUnknown: recTimeUnknown, recordingStartedAt: recStartLocal })}
              className="rounded bg-sky-600 px-3 py-1 text-xs font-semibold text-white hover:bg-sky-700 disabled:opacity-50"
            >
              Confirm &amp; Start Processing
            </button>
            <button
              type="button"
              onClick={() => setRecordedPromptState({ camId: selectedCameraId, open: false })}
              className="rounded border border-slate-300 bg-white px-2.5 py-1 text-xs font-medium text-slate-700 hover:bg-slate-50"
            >
              Cancel
            </button>
          </div>
        </div>
      )}

      {/* Panel Error Banner */}
      {effectiveErrorBanner && (
        <div
          role="alert"
          data-testid={`panel-error-banner-${panelNumber}`}
          className="border-b border-red-200 bg-red-50 px-3.5 py-1.5 text-xs font-medium text-red-800 flex items-center gap-1.5"
        >
          <AlertTriangle className="h-3.5 w-3.5 text-red-600 shrink-0" />
          <span>{effectiveErrorBanner}</span>
        </div>
      )}

      {/* Viewport */}
      <div className="relative aspect-video bg-slate-950 flex items-center justify-center text-center overflow-hidden">
        {isOfflineMode ? (
          offlineStreamUrl && !offlineCodecFallback ? (
            <>
              <video
                ref={offlineVideoRef}
                src={offlineStreamUrl}
                playsInline
                muted
                autoPlay
                controls
                data-testid={`panel-offline-video-${panelNumber}`}
                onLoadedMetadata={(e) => {
                  setOfflineMediaDims({
                    width: e.currentTarget.videoWidth || 0,
                    height: e.currentTarget.videoHeight || 0,
                  })
                }}
                onResize={(e) => {
                  setOfflineMediaDims({
                    width: e.currentTarget.videoWidth || 0,
                    height: e.currentTarget.videoHeight || 0,
                  })
                }}
                onError={() => setOfflineCodecFallback(true)}
                className="h-full w-full object-contain bg-black"
              />
              <FaceOverlay
                faces={offlineOverlay?.faces || []}
                mediaWidth={offlineMediaDims.width || offlineOverlay?.frame_width || 0}
                mediaHeight={offlineMediaDims.height || offlineOverlay?.frame_height || 0}
                showNames={liveOverlay.show_names}
                uncertainShowsName={liveOverlay.uncertain_shows_name !== false}
                showScore={liveOverlay.show_score}
                showNoMatchLabel={liveOverlay.show_no_match_label}
                showLandmarks={liveOverlay.show_landmarks}
                overlayStyle={liveOverlay.overlay_style || 'reference'}
                nameBarSize={liveOverlay.name_bar_size || 'standard'}
                showUnregisteredBoxes={Boolean(liveOverlay.show_unregistered_boxes)}
                showCaseTypeTag={Boolean(liveOverlay.show_case_type_tag)}
                isOperationalMode={isOperationalMode}
                opacity={1}
                showDisclaimer={false}
                dataTestId={`offline-face-overlay-${panelNumber}`}
              />
              {(offlineLagBehind || liveAnalysis?.coverage?.low_coverage_warning) && (
                <div
                  data-testid={`panel-analysis-behind-${panelNumber}`}
                  className="pointer-events-none absolute top-2 left-2 rounded bg-amber-950/90 border border-amber-400/60 px-2.5 py-1 text-[10px] font-semibold text-amber-100 flex items-center gap-1"
                >
                  <AlertTriangle className="h-3 w-3 text-amber-300" />
                  Analysis behind — showing latest machine boxes
                </div>
              )}
            </>
          ) : offlineCodecFallback ? (
            preview.latestFrame?.dataUrl ? (
              <>
                <FaceOverlayFrame
                  frame={preview.matchedFrame?.frame || preview.latestFrame}
                  analysis={preview.matchedFrame?.analysis || preview.latestAnalysis}
                  alt={`Offline video frame ${offlineMedia?.title || ''}`}
                  liveOverlay={liveOverlay}
                  isOperationalMode={isOperationalMode}
                  showDisclaimer={false}
                />
                <div className="absolute top-2 right-2 rounded bg-amber-950/90 border border-amber-400/50 px-2.5 py-1 text-[10px] font-medium text-amber-100">
                  Video codec not supported by browser; showing sampled frames
                </div>
              </>
            ) : (
              <div className="flex flex-col items-center gap-2 px-4 text-slate-300">
                <Loader2 className="h-6 w-6 animate-spin text-amber-400" />
                <p className="text-xs font-medium text-amber-100">
                  Video codec not supported by browser; waiting for sampled frames...
                </p>
              </div>
            )
          ) : (
            <div className="flex flex-col items-center gap-2.5 px-4 text-slate-300 max-w-sm">
              <Film className="h-8 w-8 text-sky-400" />
              <p className="text-sm font-medium text-white">Offline Video (uploaded file)</p>
              <p className="text-xs text-slate-400">
                Upload a video clip or pick one from the library to stream at 1x speed with live face boxes.
              </p>
              {offlineVideos.length > 0 && (
                <div className="flex flex-wrap items-center justify-center gap-2 w-full">
                  <select
                    aria-label={`Select library clip panel ${panelNumber}`}
                    value={offlineSelectedVidId}
                    onChange={(e) => setOfflineSelectedVidId(e.target.value)}
                    className="rounded border border-slate-700 bg-slate-900 px-2 py-1 text-xs text-slate-100 max-w-[200px]"
                  >
                    <option value="">-- Choose uploaded clip --</option>
                    {offlineVideos.map((v) => (
                      <option key={v.id} value={String(v.id)}>
                        {v.title || v.original_filename}
                      </option>
                    ))}
                  </select>
                  <button
                    type="button"
                    disabled={!offlineSelectedVidId || procBusy}
                    onClick={() => {
                      const chosen = offlineVideos.find((v) => String(v.id) === String(offlineSelectedVidId))
                      if (chosen) startOfflinePlaybackSession(chosen)
                    }}
                    data-testid={`panel-offline-start-library-${panelNumber}`}
                    className="inline-flex items-center gap-1 rounded bg-sky-600 px-2.5 py-1 text-xs font-semibold text-white hover:bg-sky-700 disabled:opacity-50"
                  >
                    <Play className="h-3 w-3" />
                    Play &amp; Analyse
                  </button>
                </div>
              )}
            </div>
          )
        ) : isMobileLive ? (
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
              onResize={(e) => {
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
                  faces={phoneOverlayFaces}
                  mediaWidth={liveMediaDims.width || preview.latestAnalysis.frame_width || 0}
                  mediaHeight={liveMediaDims.height || preview.latestAnalysis.frame_height || 0}
                  showNames={liveOverlay.show_names}
                  uncertainShowsName={liveOverlay.uncertain_shows_name !== false}
                  showScore={liveOverlay.show_score}
                  showNoMatchLabel={liveOverlay.show_no_match_label}
                  showLandmarks={liveOverlay.show_landmarks}
                  overlayStyle={liveOverlay.overlay_style || 'reference'}
                  nameBarSize={liveOverlay.name_bar_size || 'standard'}
                  showUnregisteredBoxes={Boolean(liveOverlay.show_unregistered_boxes)}
                  showCaseTypeTag={Boolean(liveOverlay.show_case_type_tag)}
                  isOperationalMode={isOperationalMode}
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
                  @{selectedCamera.stream.operator_username || 'operator'} • Rx{' '}
                  {Number(selectedCamera.stream.fps || 0).toFixed(1)} fps
                  {selectedCamera.stream.width && selectedCamera.stream.height
                    ? ` • ${selectedCamera.stream.width}x${selectedCamera.stream.height}`
                    : ''}
                  {viewerStatus?.viewerFps != null ? ` • Viewer ${Number(viewerStatus.viewerFps).toFixed(1)} fps` : ''}
                  {liveAnalysis?.analysis_fps ? ` • AI ${Number(liveAnalysis.analysis_fps).toFixed(1)} fps` : ''}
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
              onResize={(e) => {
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
              uncertainShowsName={liveOverlay.uncertain_shows_name !== false}
              showScore={liveOverlay.show_score}
              showNoMatchLabel={liveOverlay.show_no_match_label}
              showLandmarks={liveOverlay.show_landmarks}
              overlayStyle={liveOverlay.overlay_style || 'reference'}
              nameBarSize={liveOverlay.name_bar_size || 'standard'}
              showUnregisteredBoxes={Boolean(liveOverlay.show_unregistered_boxes)}
              showCaseTypeTag={Boolean(liveOverlay.show_case_type_tag)}
              isOperationalMode={isOperationalMode}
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
                smoothFaces={useSmoothCctv && isAnalysisEnabled ? phoneOverlayFaces : null}
                smoothOpacity={useSmoothCctv && isAnalysisEnabled ? phoneOverlayOpacity : 1}
                previewFps={useSmoothCctv ? (liveProc?.preview_fps || preview.previewFps || null) : null}
                greyed={effectiveProcState === 'reconnecting' || effectiveProcState === 'waiting_for_source'}
                alt={`Ingested frame ${displayFrame.seq} from ${selectedCamera.camera_id}`}
                liveOverlay={liveOverlay}
                isOperationalMode={isOperationalMode}
                showDisclaimer={false}
              />
              {syncedCodecFallback && (
                <div className="absolute top-2 right-2 rounded bg-amber-950/90 border border-amber-400/50 px-2.5 py-1 text-[10px] font-medium text-amber-100">
                  Video codec not supported by browser; showing sampled frames
                </div>
              )}
              {(effectiveProcState === 'reconnecting' || effectiveProcState === 'waiting_for_source') && (
                <div className="absolute inset-x-0 top-2 mx-auto w-fit rounded bg-amber-950/90 px-3 py-1 text-xs font-semibold text-amber-200 flex items-center gap-1.5">
                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                  <span>
                    {effectiveProcState === 'waiting_for_source'
                      ? liveProc?.error_message || 'Waiting for source frames...'
                      : `Stalled / Reconnecting: ${liveProc?.error_message || 'Reconnecting camera...'}`}
                  </span>
                </div>
              )}
            </>
          ) : (
            <div className="flex flex-col items-center gap-2 px-4 text-slate-300">
              <Loader2 className="h-7 w-7 animate-spin text-sky-400" />
              <p className="text-sm font-medium text-white">
                {effectiveProcState === 'reconnecting'
                  ? `${selectedCamera.camera_id} stalled / reconnecting...`
                  : effectiveProcState === 'waiting_for_source'
                    ? `${selectedCamera.camera_id} waiting for source...`
                    : `${selectedCamera.camera_id} ingestion ${effectiveProcState}...`}
              </p>
              <p className="text-xs text-slate-400">
                {liveProc?.error_message ||
                  (isAnalysisEnabled
                    ? 'Waiting for next analysed frame with synchronized overlays over /ws/frames.'
                    : 'Waiting for sampled normalized frames over /ws/frames.')}
              </p>
            </div>
          )
        ) : (
          <div className="flex flex-col items-center gap-2 px-4 text-slate-400">
            <VideoOff className="h-8 w-8 text-slate-500" />
            <p className="text-sm font-medium text-slate-200">
              {selectedCamera ? `${selectedCamera.camera_id} ready` : 'No camera selected'}
            </p>
            <p className="text-xs text-sky-300 font-medium">
              {selectedCamera
                ? selectedCamera.source_mode === 'RECORDED'
                  ? selectedCamera.source?.media
                    ? 'Click "Start Processing" to run face analysis on this uploaded video.'
                    : 'Upload or select a recorded clip under Video Processing.'
                  : 'Click "Start Processing" to stream sampled frames and face analysis.'
                : 'Choose a registered camera from the dropdown above.'}
            </p>
            {selectedCamera && (
              <p className="text-[11px] text-slate-400">
                Registry status (from last connectivity test): {selectedCamera.status} (
                {selectedCamera.last_tested_at ? formatRelativeTime(selectedCamera.last_tested_at) : 'never tested'})
              </p>
            )}
            {selectedCamera && selectedCamera.source_mode === 'RECORDED' && !selectedCamera.source?.media && (
              <Link
                to="/video-processing"
                className="mt-1 inline-flex items-center gap-1.5 rounded-lg bg-sky-600 px-3 py-1.5 text-xs font-semibold text-white hover:bg-sky-700"
              >
                <Activity className="h-3.5 w-3.5" />
                Open Video Processing
              </Link>
            )}
          </div>
        )}
      </div>

      {/* Recent Candidates Strip */}
      {(isAnalysisEnabled || isOfflineSessionActive || recentDetections.length > 0) &&
        (selectedCamera || isOfflineMode) && (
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
                <span>
                  {isOfflineMode
                    ? `Analysis behind (coverage ${covPct}%). Video continues playing smoothly; some frames skipped.`
                    : `Analysis is skipping frames (coverage ${covPct}%). Faces may be missed.`}
                </span>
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

      {(isOperationalMode &&
        liveOverlay.show_names &&
        ((offlineOverlay?.faces || []).some((f) => ['candidate', 'uncertain', 'ambiguous'].includes(f?.kind) && f.label) ||
          (syncOverlay?.faces || []).some((f) => ['candidate', 'uncertain', 'ambiguous'].includes(f?.kind) && f.label) ||
          (displayAnalysis?.faces || []).some((f) => ['candidate', 'uncertain', 'ambiguous'].includes(f?.kind) && f.label) ||
          (preview.latestAnalysis?.faces || []).some((f) => ['candidate', 'uncertain', 'ambiguous'].includes(f?.kind) && f.label))) && (
        <div
          data-testid={`player-names-disclaimer-${panelNumber}`}
          className="border-t border-slate-200 bg-slate-50 px-3.5 py-1 text-[11px] font-medium text-slate-600"
        >
          Names are machine matches from enrolled faces, not human-verified.
        </div>
      )}

      {/* Transport Controls */}
      <div className="bg-slate-50 px-3.5 py-2 border-t border-slate-200 flex items-center justify-between gap-2">
        {isOfflineMode ? (
          <div className="flex flex-wrap items-center gap-2 text-xs text-slate-700 font-medium">
            {offlineStreamUrl && (
              <button
                type="button"
                onClick={async () => {
                  const vid = offlineVideoRef.current
                  if (offlineMediaId && offlineSessionId && typeof api.getVideoOverlay === 'function' && offlineSyncRef.current.getStats().frameCount === 0) {
                    try {
                      const ovRes = await api.getVideoOverlay(offlineMediaId, offlineSessionId)
                      if (Array.isArray(ovRes?.frames) && ovRes.frames.length > 0) {
                        offlineSyncRef.current.loadHistory(ovRes.frames)
                      }
                    } catch {
                      // Best effort
                    }
                  }
                  if (vid) {
                    vid.currentTime = 0
                    vid.play?.().catch?.(() => {})
                  }
                  offlineTickRef.current?.()
                }}
                data-testid={`panel-offline-replay-${panelNumber}`}
                className="inline-flex items-center gap-1 rounded-md border border-slate-300 bg-white px-2.5 py-1 text-xs font-medium text-slate-700 hover:bg-slate-100"
              >
                <RotateCcw className="h-3.5 w-3.5" />
                Replay
              </button>
            )}
            {isOfflineSessionActive && (
              <button
                type="button"
                disabled={procBusy}
                onClick={handleStopOfflineSession}
                aria-label={`Stop processing panel ${panelNumber}`}
                data-testid={`panel-stop-processing-${panelNumber}`}
                className="inline-flex items-center gap-1 rounded-md border border-red-300 bg-red-50 px-2.5 py-1 text-xs font-semibold text-red-800 hover:bg-red-100 disabled:opacity-50"
              >
                {procBusy ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Square className="h-3.5 w-3.5" />}
                Stop
              </button>
            )}
            <span className="text-[11px] font-mono text-slate-600">
              {offlineSession
                ? `Sampled: ${liveProc?.frames_sampled ?? 0} • Analysed: ${liveAnalysis?.counters?.frames_analyzed ?? 0}`
                : 'Select or upload a clip above'}
            </span>
          </div>
        ) : useSyncedPlaybackView ? (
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
                data-testid={`panel-stop-processing-${panelNumber}`}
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
          <div className="flex flex-wrap items-center gap-2 text-xs text-slate-700 font-medium">
            {isAnyProcessingActive && (
              <button
                type="button"
                disabled={procBusy}
                onClick={handleStopIngest}
                aria-label={`Stop processing panel ${panelNumber}`}
                data-testid={`panel-stop-processing-${panelNumber}`}
                className="inline-flex items-center gap-1 rounded-md border border-red-300 bg-red-50 px-2.5 py-1 text-xs font-semibold text-red-800 hover:bg-red-100 disabled:opacity-50"
              >
                {procBusy ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Square className="h-3.5 w-3.5" />}
                Stop Processing
              </button>
            )}
            <span className="text-slate-600">
              {selectedCamera.stream?.session_id
                ? `Live session (${selectedCamera.stream.viewer_count || 0} viewer${
                    selectedCamera.stream.viewer_count === 1 ? '' : 's'
                  })`
                : 'Live WebRTC mobile channel (idle)'}
            </span>
            {isAnyProcessingActive && (
              <span className="font-mono text-[11px] text-slate-600">
                • Sampled: {liveProc?.frames_sampled ?? 0} • {Number(liveProc?.actual_fps || 0).toFixed(1)} fps
                {liveAnalysis?.enabled
                  ? ` • Analysed: ${liveAnalysis.counters?.frames_analyzed ?? 0} • Candidates: ${liveAnalysis.counters?.candidates_created ?? 0}`
                  : ''}
              </span>
            )}
          </div>
        ) : isProcessingActive ? (
          <div className="flex flex-wrap items-center gap-2 text-xs text-slate-700 font-medium">
            <button
              type="button"
              disabled={procBusy}
              onClick={handleStopIngest}
              aria-label={`Stop processing panel ${panelNumber}`}
              data-testid={`panel-stop-processing-${panelNumber}`}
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
          <div className="text-xs text-slate-500">
            {selectedCamera ? `${selectedCamera.camera_id} idle` : 'Panel unassigned'}
          </div>
        )}

        <div className="flex items-center gap-1.5">
          {onToggleEnlarge && (
            <button
              type="button"
              onClick={handleToggleEnlargePanel}
              data-testid={`panel-enlarge-btn-${panelNumber}`}
              aria-label={isEnlarged ? `Restore panel ${panelNumber} size` : `Enlarge panel ${panelNumber}`}
              title={isEnlarged ? 'Restore grid view (F / Esc)' : 'Enlarge panel in grid (F or double-click)'}
              className="inline-flex items-center gap-1 rounded-md border border-slate-300 bg-white px-2.5 py-1 text-xs font-medium text-slate-700 hover:bg-slate-100"
            >
              {isEnlarged ? <Minimize2 className="h-3.5 w-3.5" /> : <Maximize2 className="h-3.5 w-3.5" />}
              {isEnlarged ? 'Restore' : 'Focus'}
            </button>
          )}
          <button
            type="button"
            onClick={handleToggleFullscreen}
            aria-label={`Toggle fullscreen panel ${panelNumber}`}
            title="Native browser fullscreen"
            className="inline-flex items-center gap-1 rounded-md border border-slate-300 bg-white px-2.5 py-1 text-xs font-medium text-slate-700 hover:bg-slate-100"
          >
            {isExpanded ? <Minimize2 className="h-3.5 w-3.5" /> : <Maximize2 className="h-3.5 w-3.5" />}
            {isExpanded ? 'Exit' : 'Fullscreen'}
          </button>
        </div>
      </div>
    </section>
  )
})
