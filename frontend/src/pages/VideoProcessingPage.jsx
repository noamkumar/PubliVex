import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import {
  Check,
  Clock,
  Film,
  Layers,
  Loader2,
  Pencil,
  Play,
  RefreshCw,
  Sparkles,
  Square,
  Trash2,
  Upload,
} from 'lucide-react'
import { ConfirmModal } from '../components/ConfirmModal'
import { EmptyState } from '../components/EmptyState'
import { LoadingSpinner } from '../components/LoadingSpinner'
import { StatusBadge } from '../components/StatusBadge'
import { SyncedVideoPlayer } from '../components/SyncedVideoPlayer'
import { VideoBatchSlotCard } from '../components/VideoBatchSlotCard'
import { useAuth } from '../hooks/useAuth'
import { useFramePreview } from '../hooks/useFramePreview'
import { useToast } from '../hooks/useToast'
import { ProcessingPage } from './ProcessingPage'
import {
  buildVideoStreamUrl,
  createVideoPlaybackTicket,
  deleteLibraryVideo,
  detectVideoTimeOverlay,
  getCameras,
  getVideoOverlay,
  getVideos,
  processLibraryVideo,
  selectVideoActiveForCamera,
  stopProcessingSession,
  updateLibraryVideo,
  uploadLibraryVideo,
} from '../services/api'
import { formatDateTime } from '../utils/formatters'
import { isoToLocalDateTimeInput, localDateTimeInputToIsoWithOffset } from '../utils/validators'

const ACCEPTED_VIDEO_ACCEPT = '.mp4,.avi,.mkv,.mov'
const ACTIVE_STATUS_SET = new Set(['starting', 'running', 'reconnecting', 'waiting_for_source'])

function defaultBrowserTz() {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC'
  } catch {
    return 'UTC'
  }
}

function createEmptyBatchSlot(defaultTz) {
  return {
    videoId: null,
    cameraId: '',
    sampleFps: '3',
    playbackSpeed: 'as_fast_as_possible',
    matchProfile: '',
    timeMode: 'auto_ocr',
    ocrDateFormat: 'auto',
    ocrTimezone: defaultTz,
    ocrCustomRoi: null,
    ocrResult: null,
    ocrBusy: false,
    ocrError: '',
    sessionId: '',
    sessionSnapshot: null,
    uploading: false,
    busy: false,
    error: '',
  }
}

function formatDuration(secs) {
  if (secs === null || secs === undefined || !Number.isFinite(Number(secs))) return '--'
  const total = Math.max(0, Math.round(Number(secs)))
  const m = Math.floor(total / 60)
  const s = total % 60
  return m > 0 ? `${m}m ${s}s` : `${s}s`
}

export function VideoProcessingPage() {
  const { hasPermission } = useAuth()
  const { addToast } = useToast()
  const canControlProcessing = typeof hasPermission === 'function' ? hasPermission('processing_control') : true

  const [videos, setVideos] = useState([])
  const [cameras, setCameras] = useState([])
  const [libraryLoading, setLibraryLoading] = useState(true)
  const [libraryError, setLibraryError] = useState('')

  // Upload state (default Unknown timestamp!)
  const fileInputRef = useRef(null)
  const [uploadTitle, setUploadTitle] = useState('')
  const [uploadCameraId, setUploadCameraId] = useState('')
  const [uploadTimeMode, setUploadTimeMode] = useState('unknown') // 'unknown' | 'declared'
  const [uploadStartedLocal, setUploadStartedLocal] = useState('')
  const [uploading, setUploading] = useState(false)
  const [uploadPct, setUploadPct] = useState(0)
  const [uploadError, setUploadError] = useState('')

  // Selection, playback, overlay replay state
  const [selectedVideoId, setSelectedVideoId] = useState(null)
  const [selectedSessionId, setSelectedSessionId] = useState('')
  const [streamState, setStreamState] = useState({ videoId: null, url: '', loading: false, error: '' })
  const [overlayData, setOverlayData] = useState(null)
  const [liveAnalysisMsg, setLiveAnalysisMsg] = useState(null)

  // Process / Reprocess / Edit / Delete modal states
  const [processCameraId, setProcessCameraId] = useState('')
  const [processSpeed, setProcessSpeed] = useState('as_fast_as_possible')
  const [processFps, setProcessFps] = useState('3')
  const [processMatchProfile, setProcessMatchProfile] = useState('')
  const [reprocessTarget, setReprocessTarget] = useState(null) // { video, cameraId, message }
  const [deleteTarget, setDeleteTarget] = useState(null)
  const [editingVideoId, setEditingVideoId] = useState(null)
  const [editTitle, setEditTitle] = useState('')
  const [editTimeMode, setEditTimeMode] = useState('unknown')
  const [editStartedLocal, setEditStartedLocal] = useState('')
  const [actionBusy, setActionBusy] = useState(false)

  const tzOptions = useMemo(() => {
    const b = defaultBrowserTz()
    return Array.from(new Set([b, 'UTC', 'Asia/Kolkata', 'Europe/London', 'America/New_York']))
  }, [])
  const [slots, setSlots] = useState(() => [0, 1, 2, 3].map(() => createEmptyBatchSlot(defaultBrowserTz())))
  const slotsRef = useRef(slots)
  useEffect(() => {
    slotsRef.current = slots
  }, [slots])
  const [batchProcessingAll, setBatchProcessingAll] = useState(false)

  const loadLibrary = useCallback(async () => {
    try {
      const [vids, cams] = await Promise.all([getVideos(), getCameras()])
      const vidList = Array.isArray(vids) ? vids : []
      const camList = Array.isArray(cams) ? cams : []
      setVideos(vidList)
      setCameras(camList)
      setLibraryError('')
      setSelectedVideoId((prev) => {
        if (prev && vidList.some((v) => v.id === prev)) return prev
        return vidList[0]?.id ?? null
      })
    } catch (err) {
      setLibraryError(err?.message || 'Unable to load video library.')
    } finally {
      setLibraryLoading(false)
    }
  }, [])

  useEffect(() => {
    let active = true
    Promise.all([getVideos(), getCameras()])
      .then(([vids, cams]) => {
        if (!active) return
        const vidList = Array.isArray(vids) ? vids : []
        const camList = Array.isArray(cams) ? cams : []
        setVideos(vidList)
        setCameras(camList)
        setLibraryError('')
        setSelectedVideoId((prev) => {
          if (prev && vidList.some((v) => v.id === prev)) return prev
          return vidList[0]?.id ?? null
        })
      })
      .catch((err) => {
        if (!active) return
        setLibraryError(err?.message || 'Unable to load video library.')
      })
      .finally(() => {
        if (active) setLibraryLoading(false)
      })
    return () => {
      active = false
    }
  }, [])

  const recordedCameras = useMemo(
    () => cameras.filter((c) => c.source_mode === 'RECORDED' && c.is_enabled),
    [cameras],
  )

  const effectiveUploadCameraId =
    uploadCameraId && recordedCameras.some((c) => String(c.id) === String(uploadCameraId))
      ? String(uploadCameraId)
      : recordedCameras[0]
        ? String(recordedCameras[0].id)
        : ''

  const selectedVideo = useMemo(
    () => videos.find((v) => v.id === selectedVideoId) || null,
    [videos, selectedVideoId],
  )

  const effectiveProcessCameraId =
    processCameraId && recordedCameras.some((c) => String(c.id) === String(processCameraId))
      ? String(processCameraId)
      : ''

  const effectiveSession = useMemo(() => {
    if (!selectedVideo) return null
    const sessions = selectedVideo.sessions || []
    if (selectedSessionId) {
      const found = sessions.find((s) => s.id === selectedSessionId)
      if (found) return found
    }
    return selectedVideo.latest_session || sessions[0] || null
  }, [selectedVideo, selectedSessionId])

  const selectedSessionIsActive = Boolean(effectiveSession && ACTIVE_STATUS_SET.has(effectiveSession.status))

  const resolvedSlotSessions = useMemo(() => {
    return slots.map((slot) => {
      const vid = videos.find((v) => Number(v.id) === Number(slot.videoId)) || null
      if (!slot.sessionId) return slot.sessionSnapshot || null
      const match = (vid?.sessions || []).find((s) => s.id === slot.sessionId)
      return match || slot.sessionSnapshot || null
    })
  }, [slots, videos])

  const anySlotIsActive = resolvedSlotSessions.some((s) => s && ACTIVE_STATUS_SET.has(s.status))

  // Poll library briefly while selected video or any batch slot is actively running
  useEffect(() => {
    if (!selectedSessionIsActive && !anySlotIsActive) return undefined
    const timer = window.setInterval(() => {
      loadLibrary()
    }, 1200)
    return () => window.clearInterval(timer)
  }, [selectedSessionIsActive, anySlotIsActive, loadLibrary])

  const selectedVidId = selectedVideo?.id ?? null
  const effectiveSessId = effectiveSession?.id || null
  const effectiveSessStatus = effectiveSession?.status || null
  const effectiveSessSampleCount = effectiveSession?.sample_count ?? 0

  // Mint ticket & load persisted DetectionSamples whenever selectedVideo or effectiveSession changes
  useEffect(() => {
    if (!selectedVidId) {
      return undefined
    }
    let cancelled = false
    const vidId = selectedVidId
    const sessId = effectiveSessId

    Promise.all([
      createVideoPlaybackTicket(vidId),
      getVideoOverlay(vidId, sessId).catch(() => null),
    ])
      .then(([tkRes, ovRes]) => {
        if (cancelled) return
        const streamUrl = tkRes?.ticket ? buildVideoStreamUrl(vidId, tkRes.ticket) : ''
        setStreamState({ videoId: vidId, url: streamUrl, loading: false, error: '' })
        setOverlayData(ovRes || null)
      })
      .catch((err) => {
        if (cancelled) return
        setStreamState({
          videoId: vidId,
          url: '',
          loading: false,
          error: err?.message || 'Unable to authorize video stream.',
        })
      })
    return () => {
      cancelled = true
    }
  }, [selectedVidId, effectiveSessId, effectiveSessStatus, effectiveSessSampleCount])

  // Subscribe to live WS analysis_result while selected video is actively processing
  const liveCamIdForWs = selectedSessionIsActive ? effectiveSession?.camera_id || null : null
  const preview = useFramePreview(liveCamIdForWs, selectedSessionIsActive, {
    analysisEnabled: true,
    onAnalysisResult: (msg) => {
      if (msg && (!effectiveSession?.id || !msg.session_id || msg.session_id === effectiveSession.id)) {
        setLiveAnalysisMsg(msg)
      }
    },
  })

  const handleUploadSelectedFile = async (file) => {
    if (!file || uploading) return
    setUploadError('')
    let isoStartedAt = null
    const isUnknown = uploadTimeMode !== 'declared'
    if (!isUnknown) {
      isoStartedAt = localDateTimeInputToIsoWithOffset(uploadStartedLocal)
      if (!isoStartedAt) {
        setUploadError('Enter a valid recording start date/time or keep Unknown (default).')
        return
      }
    }

    setUploading(true)
    setUploadPct(0)
    try {
      const created = await uploadLibraryVideo({
        file,
        title: uploadTitle.trim(),
        cameraId: effectiveUploadCameraId || null,
        recordingStartedAt: isoStartedAt,
        recordingTimeUnknown: isUnknown,
        onProgress: (pct) => setUploadPct(pct),
      })
      addToast(`Uploaded "${created.title}".`, 'success')
      setUploadTitle('')
      setUploadStartedLocal('')
      setUploadTimeMode('unknown')
      await loadLibrary()
      setSelectedVideoId(created.id)
      setSelectedSessionId('')
    } catch (err) {
      const msg = err?.message || 'Unable to upload video file.'
      setUploadError(msg)
      addToast(msg, 'error')
    } finally {
      setUploading(false)
    }
  }

  const startEditingVideo = (v) => {
    setEditingVideoId(v.id)
    setEditTitle(v.title || v.original_filename || '')
    setEditTimeMode(v.recording_time_unknown ? 'unknown' : 'declared')
    setEditStartedLocal(
      v.recording_started_at ? isoToLocalDateTimeInput(v.recording_started_at) : '',
    )
  }

  const handleSaveEdit = async (videoId) => {
    setActionBusy(true)
    try {
      const isUnknown = editTimeMode !== 'declared'
      let isoTs = null
      if (!isUnknown) {
        isoTs = localDateTimeInputToIsoWithOffset(editStartedLocal)
        if (!isoTs) {
          addToast('Enter a valid date/time or choose Unknown.', 'error')
          setActionBusy(false)
          return
        }
      }
      await updateLibraryVideo(videoId, {
        title: editTitle.trim(),
        recording_time_unknown: isUnknown,
        recording_started_at: isoTs,
      })
      addToast('Updated video metadata.', 'success')
      setEditingVideoId(null)
      await loadLibrary()
    } catch (err) {
      addToast(err?.message || 'Unable to update video metadata.', 'error')
    } finally {
      setActionBusy(false)
    }
  }

  const handleApplySuggestedTimestamp = async (v) => {
    if (!v.suggested_recording_started_at) return
    setActionBusy(true)
    try {
      await updateLibraryVideo(v.id, {
        recording_time_unknown: false,
        recording_started_at: v.suggested_recording_started_at,
      })
      addToast('Applied suggested metadata timestamp to video.', 'success')
      await loadLibrary()
    } catch (err) {
      addToast(err?.message || 'Unable to apply suggested timestamp.', 'error')
    } finally {
      setActionBusy(false)
    }
  }

  const handleSelectActiveCamera = async (v, camIdStr) => {
    if (!camIdStr) return
    setActionBusy(true)
    try {
      await selectVideoActiveForCamera(v.id, Number(camIdStr))
      addToast(`Attached "${v.title}" as active clip on camera.`, 'success')
      await loadLibrary()
    } catch (err) {
      addToast(err?.message || 'Unable to attach video to camera.', 'error')
    } finally {
      setActionBusy(false)
    }
  }

  const updateSlot = useCallback((idx, patch) => {
    setSlots((prev) => prev.map((s, i) => (i === idx ? { ...s, ...patch } : s)))
  }, [])

  const runSlotOcrDetect = useCallback(
    async (idx, overrideRoi, overrideFmt, overrideTz) => {
      const cur = slotsRef.current[idx]
      if (!cur?.videoId) return null
      const roiArg = overrideRoi !== undefined ? overrideRoi : cur.ocrCustomRoi
      const fmtArg = overrideFmt !== undefined ? overrideFmt : cur.ocrDateFormat
      const tzArg = overrideTz !== undefined ? overrideTz : cur.ocrTimezone
      updateSlot(idx, { ocrBusy: true, ocrError: '', error: '' })
      try {
        const res = await detectVideoTimeOverlay(cur.videoId, {
          roi_norm: roiArg || null,
          date_format: fmtArg || 'auto',
          timezone: tzArg || defaultBrowserTz(),
        })
        updateSlot(idx, {
          ocrBusy: false,
          ocrResult: res,
          ocrCustomRoi: res?.detected_roi_norm || roiArg || null,
        })
        return res
      } catch (err) {
        updateSlot(idx, {
          ocrBusy: false,
          ocrError: err?.message || 'Unable to detect on-screen clock.',
        })
        return null
      }
    },
    [updateSlot],
  )

  const handleUploadFileToSlot = async (idx, file) => {
    if (!file) return
    updateSlot(idx, { uploading: true, error: '', ocrError: '', ocrResult: null, sessionId: '', sessionSnapshot: null })
    try {
      const created = await uploadLibraryVideo({
        file,
        title: file.name,
        cameraId: null,
        recordingTimeUnknown: true,
      })
      addToast(`Uploaded "${created.title}" into Slot ${idx + 1}.`, 'success')
      await loadLibrary()
      updateSlot(idx, {
        uploading: false,
        videoId: created.id,
        timeMode: 'auto_ocr',
      })
      if (typeof detectVideoTimeOverlay === 'function') {
        const cur = slotsRef.current[idx]
        updateSlot(idx, { ocrBusy: true })
        try {
          const ocrRes = await detectVideoTimeOverlay(created.id, {
            date_format: cur?.ocrDateFormat || 'auto',
            timezone: cur?.ocrTimezone || defaultBrowserTz(),
          })
          updateSlot(idx, {
            ocrBusy: false,
            ocrResult: ocrRes,
            ocrCustomRoi: ocrRes?.detected_roi_norm || null,
          })
        } catch {
          updateSlot(idx, { ocrBusy: false })
        }
      }
    } catch (err) {
      const msg = err?.message || 'Unable to upload video file.'
      updateSlot(idx, { uploading: false, error: msg })
      addToast(msg, 'error')
    }
  }

  const handleStartSlot = async (idx) => {
    const cur = slotsRef.current[idx]
    if (!cur?.videoId) return
    updateSlot(idx, { busy: true, error: '' })
    try {
      let ocrRes = cur.ocrResult
      if (cur.timeMode !== 'unknown' && !ocrRes && typeof detectVideoTimeOverlay === 'function') {
        try {
          ocrRes = await detectVideoTimeOverlay(cur.videoId, {
            roi_norm: cur.ocrCustomRoi || null,
            date_format: cur.ocrDateFormat || 'auto',
            timezone: cur.ocrTimezone || defaultBrowserTz(),
          })
          updateSlot(idx, { ocrResult: ocrRes, ocrCustomRoi: ocrRes?.detected_roi_norm || cur.ocrCustomRoi })
        } catch {
          ocrRes = null
        }
      }
      const useOcr = Boolean(
        cur.timeMode !== 'unknown' &&
          ocrRes &&
          ocrRes.ocr_available !== false &&
          ['verified', 'not_advancing', 'inconsistent'].includes(ocrRes.verdict),
      )
      const payload = {
        camera_id: cur.cameraId ? Number(cur.cameraId) : null,
        session_mode: 'batch',
        sample_fps: Number(cur.sampleFps) || 3.0,
        playback_speed: cur.playbackSpeed === 'as_fast_as_possible' ? 'as_fast_as_possible' : Number(cur.playbackSpeed || 1.0),
        confirm_reprocess: true,
        match_profile: cur.matchProfile || null,
        ocr_enabled: useOcr,
        ocr_roi_json: useOcr ? cur.ocrCustomRoi || ocrRes.detected_roi_norm || null : null,
        ocr_date_format: useOcr ? cur.ocrDateFormat || ocrRes.detected_format || 'auto' : 'auto',
        ocr_timezone: useOcr ? cur.ocrTimezone || ocrRes.inferred_timezone || 'UTC' : null,
        ocr_verdict: useOcr ? ocrRes.verdict : null,
        ocr_fit_json:
          useOcr && ocrRes?.base_utc && ocrRes?.slope != null
            ? { base_utc: ocrRes.base_utc, slope: ocrRes.slope }
            : null,
        recording_time_unknown: cur.timeMode === 'unknown' ? true : undefined,
      }
      const sess = await processLibraryVideo(cur.videoId, payload)
      updateSlot(idx, { busy: false, sessionId: sess.id, sessionSnapshot: sess })
      addToast(`Started batch job in Slot ${idx + 1}.`, 'success')
      await loadLibrary()
    } catch (err) {
      const msg = err?.message || `Unable to start Slot ${idx + 1}.`
      updateSlot(idx, { busy: false, error: msg })
      addToast(msg, 'error')
    }
  }

  const handleStopSlot = async (idx) => {
    const sess = resolvedSlotSessions[idx]
    if (!sess?.id) return
    updateSlot(idx, { busy: true, error: '' })
    try {
      await stopProcessingSession(sess.id)
      updateSlot(idx, { busy: false, sessionSnapshot: { ...sess, status: 'stopped' } })
      addToast(`Stopped batch job in Slot ${idx + 1}.`, 'info')
      await loadLibrary()
    } catch (err) {
      updateSlot(idx, { busy: false, error: err?.message || `Unable to stop Slot ${idx + 1}.` })
    }
  }

  const handleProcessAllSlots = async () => {
    setBatchProcessingAll(true)
    try {
      for (let i = 0; i < 4; i += 1) {
        const cur = slotsRef.current[i]
        const sess = resolvedSlotSessions[i]
        const isActive = sess && ACTIVE_STATUS_SET.has(sess.status)
        if (cur?.videoId && !isActive) {
          await handleStartSlot(i)
        }
      }
    } finally {
      setBatchProcessingAll(false)
    }
  }

  const assignVideoToFreeSlot = (videoId) => {
    setSlots((prev) => {
      const emptyIdx = prev.findIndex((s) => !s.videoId)
      const targetIdx = emptyIdx >= 0 ? emptyIdx : 0
      return prev.map((s, i) =>
        i === targetIdx ? { ...createEmptyBatchSlot(defaultBrowserTz()), videoId, error: '' } : s,
      )
    })
    addToast('Loaded clip into batch slot.', 'info')
  }

  const triggerProcessVideo = async (v, { confirmReprocess = false } = {}) => {
    const targetCamId = effectiveProcessCameraId ? Number(effectiveProcessCameraId) : null
    setActionBusy(true)
    try {
      const res = await processLibraryVideo(v.id, {
        camera_id: targetCamId,
        session_mode: 'batch',
        sample_fps: Number(processFps) || 3.0,
        playback_speed: processSpeed === 'as_fast_as_possible' ? 'as_fast_as_possible' : Number(processSpeed || 1.0),
        match_profile: processMatchProfile || null,
        confirm_reprocess: confirmReprocess,
      })
      addToast(`Started analysis session ${res.id.slice(0, 8)} for "${v.title}".`, 'success')
      setReprocessTarget(null)
      setSelectedVideoId(v.id)
      setSelectedSessionId(res.id)
      setLiveAnalysisMsg(null)
      await loadLibrary()
    } catch (err) {
      if (err?.code === 'REPROCESS_CONFIRMATION_REQUIRED') {
        setReprocessTarget({
          video: v,
          cameraId: targetCamId,
          message:
            err?.message ||
            'This video already has prior analysis results. Run a fresh reprocessing session?',
        })
      } else {
        addToast(err?.message || 'Unable to start processing for this video.', 'error')
      }
    } finally {
      setActionBusy(false)
    }
  }

  const handleConfirmDelete = async () => {
    if (!deleteTarget) return
    setActionBusy(true)
    try {
      await deleteLibraryVideo(deleteTarget.id)
      addToast(`Deleted "${deleteTarget.title}" from library.`, 'info')
      setDeleteTarget(null)
      if (selectedVideoId === deleteTarget.id) {
        setSelectedVideoId(null)
        setSelectedSessionId('')
      }
      await loadLibrary()
    } catch (err) {
      addToast(err?.message || 'Unable to delete video.', 'error')
    } finally {
      setActionBusy(false)
    }
  }

  const fallbackImgUrl = selectedSessionIsActive ? preview.latestFrame?.url || '' : ''
  const readySlotCount = slots.filter(
    (s, i) => s.videoId && !(resolvedSlotSessions[i] && ACTIVE_STATUS_SET.has(resolvedSlotSessions[i].status)),
  ).length

  return (
    <div className="space-y-6">
      {/* Batch 4-Slot Video Processing Workspace (Part C) */}
      <section className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm space-y-4" data-testid="vp-batch-slots-section">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <div className="flex items-center gap-2">
              <Layers className="h-5 w-5 text-sky-600" />
              <h2 className="text-base font-semibold text-slate-900">Batch Video Processing (Up to 4 Slots)</h2>
            </div>
            <p className="mt-0.5 text-xs text-slate-500">
              Add up to 4 offline clips, detect &amp; confirm on-screen clocks (OCR), choose optional sensitivity presets, and process concurrently without slowing live dashboard panels.
            </p>
          </div>
          <button
            type="button"
            disabled={!canControlProcessing || readySlotCount === 0 || batchProcessingAll}
            onClick={handleProcessAllSlots}
            data-testid="vp-process-all-btn"
            className="inline-flex items-center gap-1.5 rounded-lg bg-sky-600 px-3.5 py-2 text-xs font-semibold text-white hover:bg-sky-700 disabled:opacity-50"
          >
            {batchProcessingAll ? <Loader2 className="h-4 w-4 animate-spin" /> : <Play className="h-4 w-4" />}
            Process All Ready ({readySlotCount})
          </button>
        </div>

        {libraryLoading ? (
          <LoadingSpinner label="Loading video library and cameras..." />
        ) : (
          <div className="grid grid-cols-1 gap-4 lg:grid-cols-2" data-testid="vp-batch-slots-grid">
            {slots.map((slot, idx) => (
              <VideoBatchSlotCard
                key={idx}
                slotNumber={idx + 1}
                slot={slot}
                videos={videos}
                cameras={cameras}
                tzOptions={tzOptions}
                activeSession={resolvedSlotSessions[idx]}
                canControlProcessing={canControlProcessing}
                onUpdateSlot={(patch) => updateSlot(idx, patch)}
                onUploadFileToSlot={(file) => handleUploadFileToSlot(idx, file)}
                onDetectOcr={(roi, fmt, tz) => runSlotOcrDetect(idx, roi, fmt, tz)}
                onStartSlot={() => handleStartSlot(idx)}
                onStopSlot={() => handleStopSlot(idx)}
                onClearSlot={() => updateSlot(idx, createEmptyBatchSlot(defaultBrowserTz()))}
              />
            ))}
          </div>
        )}
      </section>

      {/* Header + Upload Video Card */}
      <section className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <div className="flex items-center gap-2">
              <Film className="h-5 w-5 text-sky-600" />
              <h2 className="text-base font-semibold text-slate-900">Video Processing &amp; Library</h2>
            </div>
            <p className="mt-0.5 text-xs text-slate-500">
              Upload recorded clips, configure recording start timestamps, run face analysis, and replay synced detection boxes.
            </p>
          </div>
          <button
            type="button"
            onClick={loadLibrary}
            className="inline-flex items-center gap-1.5 rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50"
          >
            <RefreshCw className="h-3.5 w-3.5" />
            Refresh Library
          </button>
        </div>

        {/* Upload Recorded Clip Form */}
        <div className="rounded-xl border border-slate-200 bg-slate-50/70 p-3.5 space-y-3">
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-3 text-xs">
            <label className="space-y-1">
              <span className="font-semibold text-slate-700">Clip Title (optional)</span>
              <input
                type="text"
                placeholder="Defaults to uploaded filename"
                value={uploadTitle}
                onChange={(e) => setUploadTitle(e.target.value)}
                disabled={!canControlProcessing || uploading}
                className="w-full rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 text-xs"
              />
            </label>

            <label className="space-y-1">
              <span className="font-semibold text-slate-700">Attach to RECORDED Camera</span>
              <select
                aria-label="Target recorded camera"
                value={effectiveUploadCameraId}
                onChange={(e) => setUploadCameraId(e.target.value)}
                disabled={!canControlProcessing || uploading}
                className="w-full rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 text-xs"
              >
                <option value="">Library only (attach later)</option>
                {recordedCameras.map((cam) => (
                  <option key={cam.id} value={String(cam.id)}>
                    {cam.camera_id} — {cam.name}
                  </option>
                ))}
              </select>
            </label>

            <div className="space-y-1">
              <span className="font-semibold text-slate-700">Recording Start Time</span>
              <div className="flex flex-wrap items-center gap-3 pt-1">
                <label className="inline-flex items-center gap-1.5 cursor-pointer">
                  <input
                    type="radio"
                    name="vp-upload-ts-mode"
                    checked={uploadTimeMode === 'unknown'}
                    onChange={() => setUploadTimeMode('unknown')}
                    disabled={!canControlProcessing || uploading}
                  />
                  <span>Unknown (default)</span>
                </label>
                <label className="inline-flex items-center gap-1.5 cursor-pointer">
                  <input
                    type="radio"
                    name="vp-upload-ts-mode"
                    checked={uploadTimeMode === 'declared'}
                    onChange={() => setUploadTimeMode('declared')}
                    disabled={!canControlProcessing || uploading}
                  />
                  <span>Declared timestamp</span>
                </label>
              </div>
              {uploadTimeMode === 'declared' && (
                <input
                  type="datetime-local"
                  step="1"
                  aria-label="Upload recording started at"
                  value={uploadStartedLocal}
                  onChange={(e) => setUploadStartedLocal(e.target.value)}
                  className="mt-1 w-full rounded-lg border border-slate-300 bg-white px-2 py-1 text-xs"
                />
              )}
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-3">
            <input
              ref={fileInputRef}
              type="file"
              data-testid="video-library-upload-input"
              accept={ACCEPTED_VIDEO_ACCEPT}
              className="hidden"
              onChange={(e) => {
                const picked = e.target.files?.[0]
                if (picked) handleUploadSelectedFile(picked)
                e.target.value = ''
              }}
            />
            <button
              type="button"
              disabled={!canControlProcessing || uploading}
              onClick={() => fileInputRef.current?.click()}
              data-testid="video-library-upload-btn"
              className="inline-flex items-center gap-1.5 rounded-lg bg-sky-600 px-3.5 py-2 text-xs font-semibold text-white hover:bg-sky-700 disabled:opacity-50"
            >
              {uploading ? <Loader2 className="h-4 w-4 animate-spin" /> : <Upload className="h-4 w-4" />}
              {uploading ? `Uploading... ${uploadPct}%` : 'Upload Video Clip'}
            </button>
            <span className="text-[11px] text-slate-500">Supports .mp4, .mov, .avi, .mkv (ffprobe checked).</span>
          </div>

          {uploadError && (
            <div role="alert" className="rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-800">
              {uploadError}
            </div>
          )}
        </div>

        {/* Library + Player Workspace */}
        {libraryError ? (
          <div role="alert" className="rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-900">
            Video library note: {libraryError}
          </div>
        ) : libraryLoading ? (
          <p className="text-xs text-slate-500">Loading uploaded video library...</p>
        ) : videos.length === 0 ? (
          <EmptyState
            title="No recorded videos in library yet"
            description="Upload a clip above or via Demo Quick Start to manage recording timestamps, process faces, and inspect synced overlays."
          />
        ) : (
          <div className="grid grid-cols-1 gap-4 lg:grid-cols-12 items-start">
            {/* Left: Video Cards */}
            <div className="lg:col-span-5 space-y-2.5 max-h-[620px] overflow-y-auto pr-1">
              {videos.map((v) => {
                const isSelected = v.id === selectedVideoId
                const isEditing = editingVideoId === v.id
                const meta = v.metadata_json || {}
                return (
                  <article
                    key={v.id}
                    data-testid={`video-library-card-${v.id}`}
                    className={`rounded-xl border p-3 text-xs space-y-2 transition-colors ${
                      isSelected ? 'border-sky-500 bg-sky-50/40' : 'border-slate-200 bg-white'
                    }`}
                  >
                    <div className="flex items-start justify-between gap-2">
                      <button
                        type="button"
                        onClick={() => {
                          setSelectedVideoId(v.id)
                          setSelectedSessionId('')
                          setLiveAnalysisMsg(null)
                        }}
                        className="text-left min-w-0 flex-1"
                      >
                        <p className="font-semibold text-slate-900 truncate">{v.title}</p>
                        <p className="text-[11px] text-slate-500 font-mono truncate">
                          {v.original_filename} • {formatDuration(v.duration_seconds)}
                          {meta.width && meta.height ? ` • ${meta.width}x${meta.height}` : ''}
                        </p>
                      </button>
                      <div className="flex items-center gap-1 shrink-0">
                        {v.latest_session && <StatusBadge status={v.latest_session.status} />}
                        {canControlProcessing && (
                          <>
                            <button
                              type="button"
                              aria-label={`Edit video ${v.title}`}
                              onClick={() => (isEditing ? setEditingVideoId(null) : startEditingVideo(v))}
                              className="rounded p-1 text-slate-500 hover:bg-slate-100 hover:text-slate-900"
                            >
                              <Pencil className="h-3.5 w-3.5" />
                            </button>
                            <button
                              type="button"
                              aria-label={`Delete video ${v.title}`}
                              onClick={() => setDeleteTarget(v)}
                              className="rounded p-1 text-red-600 hover:bg-red-50"
                            >
                              <Trash2 className="h-3.5 w-3.5" />
                            </button>
                          </>
                        )}
                      </div>
                    </div>

                    <div className="flex flex-wrap items-center gap-2 text-[11px] text-slate-600">
                      <span className="inline-flex items-center gap-1">
                        <Clock className="h-3 w-3 text-slate-400" />
                        {v.recording_time_unknown
                          ? 'Clock: Unknown'
                          : `Recorded: ${formatDateTime(v.recording_started_at)}`}
                      </span>
                      {v.attached_camera_codes?.length > 0 && (
                        <span className="rounded bg-slate-100 px-1.5 py-0.5 font-mono text-[10px] text-slate-800">
                          Active on {v.attached_camera_codes.join(', ')}
                        </span>
                      )}
                    </div>

                    {v.suggested_recording_started_at && v.recording_time_unknown && canControlProcessing && (
                      <div className="rounded-lg border border-sky-200 bg-sky-50 px-2.5 py-1.5 flex items-center justify-between gap-2 text-[11px]">
                        <span className="text-sky-900 inline-flex items-center gap-1">
                          <Sparkles className="h-3 w-3 shrink-0" />
                          Metadata suggests: <strong className="font-mono">{v.suggested_recording_started_at}</strong>
                        </span>
                        <button
                          type="button"
                          onClick={() => handleApplySuggestedTimestamp(v)}
                          disabled={actionBusy}
                          className="rounded bg-sky-600 px-2 py-0.5 font-semibold text-white hover:bg-sky-700"
                        >
                          Use suggested
                        </button>
                      </div>
                    )}

                    {isEditing && (
                      <div className="rounded-lg border border-slate-200 bg-slate-50 p-2.5 space-y-2">
                        <input
                          type="text"
                          value={editTitle}
                          onChange={(e) => setEditTitle(e.target.value)}
                          placeholder="Video title"
                          className="w-full rounded border border-slate-300 bg-white px-2 py-1 text-xs"
                        />
                        <div className="flex flex-wrap items-center gap-3 text-[11px]">
                          <label className="inline-flex items-center gap-1">
                            <input
                              type="radio"
                              checked={editTimeMode === 'unknown'}
                              onChange={() => setEditTimeMode('unknown')}
                            />
                            Unknown
                          </label>
                          <label className="inline-flex items-center gap-1">
                            <input
                              type="radio"
                              checked={editTimeMode === 'declared'}
                              onChange={() => setEditTimeMode('declared')}
                            />
                            Declared
                          </label>
                          {editTimeMode === 'declared' && (
                            <input
                              type="datetime-local"
                              step="1"
                              value={editStartedLocal}
                              onChange={(e) => setEditStartedLocal(e.target.value)}
                              className="rounded border border-slate-300 bg-white px-2 py-0.5 text-xs"
                            />
                          )}
                        </div>
                        <div className="flex justify-end gap-2">
                          <button
                            type="button"
                            onClick={() => setEditingVideoId(null)}
                            className="rounded border border-slate-300 px-2 py-1 text-[11px]"
                          >
                            Cancel
                          </button>
                          <button
                            type="button"
                            disabled={actionBusy}
                            onClick={() => handleSaveEdit(v.id)}
                            className="inline-flex items-center gap-1 rounded bg-slate-900 px-2.5 py-1 text-[11px] font-semibold text-white"
                          >
                            <Check className="h-3 w-3" />
                            Save
                          </button>
                        </div>
                      </div>
                    )}

                    <div className="flex flex-wrap items-center gap-2 pt-1">
                      <button
                        type="button"
                        onClick={() => {
                          setSelectedVideoId(v.id)
                          setSelectedSessionId('')
                          setLiveAnalysisMsg(null)
                        }}
                        className="rounded-lg border border-slate-300 bg-white px-2.5 py-1 text-[11px] font-semibold text-slate-700 hover:bg-slate-50"
                      >
                        {isSelected ? 'Selected in Player' : 'Inspect & Play'}
                      </button>
                      {canControlProcessing && (
                        <>
                          <button
                            type="button"
                            onClick={() => assignVideoToFreeSlot(v.id)}
                            className="rounded-lg border border-slate-300 bg-white px-2.5 py-1 text-[11px] font-medium text-slate-700 hover:bg-slate-50"
                          >
                            Load in Slot
                          </button>
                          {recordedCameras.length > 0 && (
                            <button
                              type="button"
                              disabled={actionBusy}
                              onClick={() =>
                                handleSelectActiveCamera(
                                  v,
                                  effectiveProcessCameraId || String(recordedCameras[0].id),
                                )
                              }
                              className="rounded-lg border border-slate-300 bg-white px-2.5 py-1 text-[11px] font-medium text-slate-700 hover:bg-slate-50"
                            >
                              Set Active Clip
                            </button>
                          )}
                          <button
                            type="button"
                            disabled={actionBusy || v.active_processing}
                            data-testid={`process-video-btn-${v.id}`}
                            onClick={() => triggerProcessVideo(v, { confirmReprocess: false })}
                            className="inline-flex items-center gap-1 rounded-lg bg-sky-600 px-2.5 py-1 text-[11px] font-semibold text-white hover:bg-sky-700 disabled:opacity-50"
                          >
                            <Play className="h-3 w-3" />
                            {v.session_count > 0 ? 'Reprocess' : 'Run Analysis'}
                          </button>
                        </>
                      )}
                    </div>
                  </article>
                )
              })}
            </div>

            {/* Right: Synced Player + Analysis Run Selector */}
            <div className="lg:col-span-7 rounded-xl border border-slate-200 bg-slate-50/70 p-3.5 space-y-3">
              {selectedVideo ? (
                <>
                  <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
                    <div>
                      <p className="font-semibold text-slate-900">{selectedVideo.title}</p>
                      <p className="text-[11px] text-slate-500">
                        Overlay source: {overlayData?.source || 'none'} • Sessions: {selectedVideo.session_count}
                      </p>
                    </div>
                    {canControlProcessing && (
                      <div className="flex flex-wrap items-center gap-2">
                        <select
                          aria-label="Process target camera"
                          value={effectiveProcessCameraId}
                          onChange={(e) => setProcessCameraId(e.target.value)}
                          className="rounded border border-slate-300 bg-white px-2 py-1 text-xs"
                        >
                          <option value="">Offline video (no camera)</option>
                          {recordedCameras.map((c) => (
                            <option key={c.id} value={String(c.id)}>
                              {c.camera_id}
                            </option>
                          ))}
                        </select>
                        <select
                          aria-label="Process sensitivity profile"
                          value={processMatchProfile}
                          onChange={(e) => setProcessMatchProfile(e.target.value)}
                          className="rounded border border-slate-300 bg-white px-2 py-1 text-xs"
                        >
                          <option value="">Default profile</option>
                          <option value="strict">Clear &amp; close CCTV (strict)</option>
                          <option value="balanced">Normal CCTV (balanced)</option>
                          <option value="cctv_relaxed">Distant / unclear CCTV (relaxed)</option>
                        </select>
                        <select
                          aria-label="Process sample FPS"
                          value={processFps}
                          onChange={(e) => setProcessFps(e.target.value)}
                          className="rounded border border-slate-300 bg-white px-2 py-1 text-xs"
                        >
                          <option value="1">1 fps</option>
                          <option value="2">2 fps</option>
                          <option value="3">3 fps</option>
                          <option value="5">5 fps</option>
                        </select>
                        <select
                          aria-label="Process playback speed"
                          value={processSpeed}
                          onChange={(e) => setProcessSpeed(e.target.value)}
                          className="rounded border border-slate-300 bg-white px-2 py-1 text-xs"
                        >
                          <option value="as_fast_as_possible">Max speed</option>
                          <option value="2">2x</option>
                          <option value="1">1x</option>
                        </select>
                        {selectedSessionIsActive && effectiveSession?.id && (
                          <button
                            type="button"
                            disabled={actionBusy}
                            onClick={async () => {
                              setActionBusy(true)
                              try {
                                await stopProcessingSession(effectiveSession.id)
                                addToast('Stopped analysis session.', 'info')
                                await loadLibrary()
                              } catch (err) {
                                addToast(err?.message || 'Unable to stop session.', 'error')
                              } finally {
                                setActionBusy(false)
                              }
                            }}
                            className="inline-flex items-center gap-1 rounded border border-red-300 bg-red-50 px-2 py-1 text-xs font-semibold text-red-800 hover:bg-red-100"
                          >
                            <Square className="h-3 w-3" />
                            Stop
                          </button>
                        )}
                      </div>
                    )}
                  </div>

                  <SyncedVideoPlayer
                    videoSrc={streamState.videoId === selectedVideo.id ? streamState.url : ''}
                    sessionKey={`${selectedVideo.id}:${effectiveSession?.id || 'none'}`}
                    initialFrames={overlayData?.frames || []}
                    liveFrameMessage={liveAnalysisMsg}
                    processingState={effectiveSession?.status || 'idle'}
                    analysisState={effectiveSession?.analysis_state || 'off'}
                    overlaySettings={overlayData?.overlay_settings || null}
                    fallbackFrameSrc={fallbackImgUrl}
                    loadingVideo={streamState.loading}
                    videoError={streamState.error}
                    testIdPrefix="vp-synced-player"
                  />

                  {selectedVideo.sessions?.length > 0 && (
                    <div className="flex flex-wrap items-center justify-between gap-2 text-xs pt-1">
                      <label className="inline-flex items-center gap-2">
                        <span className="font-semibold text-slate-700">Analysis Run:</span>
                        <select
                          aria-label="Select analysis session"
                          value={effectiveSession?.id || ''}
                          onChange={(e) => {
                            setSelectedSessionId(e.target.value)
                            setLiveAnalysisMsg(null)
                          }}
                          className="rounded border border-slate-300 bg-white px-2 py-1 text-xs font-mono"
                        >
                          {selectedVideo.sessions.map((s) => (
                            <option key={s.id} value={s.id}>
                              {s.camera_code || s.camera_id} • {s.status} ({s.frames_analyzed} frames, {s.sample_count} boxes)
                            </option>
                          ))}
                        </select>
                      </label>
                      {effectiveSession && (
                        <span className="font-mono text-[11px] text-slate-600">
                          Analysed {effectiveSession.frames_analyzed} / {effectiveSession.frames_sampled} sampled • Candidates{' '}
                          {effectiveSession.candidates_created}
                        </span>
                      )}
                    </div>
                  )}
                </>
              ) : (
                <p className="text-xs text-slate-500">Select a clip on the left to play back with overlays.</p>
              )}
            </div>
          </div>
        )}
      </section>

      {/* Reprocessing Confirmation Modal */}
      <ConfirmModal
        open={Boolean(reprocessTarget)}
        title="Confirm Video Reprocessing"
        message={
          reprocessTarget?.message ||
          'This video has already been processed. Running a new session creates fresh detection records without merging into previous sessions.'
        }
        confirmLabel="Confirm Reprocess"
        cancelLabel="Cancel"
        loading={actionBusy}
        onConfirm={() => {
          if (reprocessTarget?.video) {
            triggerProcessVideo(reprocessTarget.video, { confirmReprocess: true })
          }
        }}
        onCancel={() => setReprocessTarget(null)}
      />

      {/* Delete Video Confirmation Modal */}
      <ConfirmModal
        open={Boolean(deleteTarget)}
        title={`Delete "${deleteTarget?.title || 'video'}"?`}
        message="This permanently removes the uploaded video file from storage. Existing audited detection records remain preserved."
        confirmLabel="Delete Video"
        cancelLabel="Cancel"
        loading={actionBusy}
        onConfirm={handleConfirmDelete}
        onCancel={() => setDeleteTarget(null)}
      />

      {/* Shared Live & Recorded Camera Processing Pipelines Section */}
      <ProcessingPage showHeader />
    </div>
  )
}
