import { useCallback, useMemo, useState } from 'react'
import {
  Activity,
  AlertTriangle,
  Eye,
  Film,
  Loader2,
  Play,
  RefreshCw,
  Square,
  Wifi,
  WifiOff,
} from 'lucide-react'
import { ConfirmModal } from '../components/ConfirmModal'
import { EmptyState } from '../components/EmptyState'
import { ErrorState } from '../components/ErrorState'
import { LoadingSpinner } from '../components/LoadingSpinner'
import { StatusBadge } from '../components/StatusBadge'
import { useAsyncData } from '../hooks/useAsyncData'
import { useAuth } from '../hooks/useAuth'
import { useFramePreview } from '../hooks/useFramePreview'
import { useStreamStatus } from '../hooks/useStreamStatus'
import { useToast } from '../hooks/useToast'
import {
  getCameras,
  getProcessingSessions,
  startCameraProcessing,
  stopCameraProcessing,
} from '../services/api'
import { formatDateTime } from '../utils/formatters'
import { localDateTimeInputToIsoWithOffset, MAX_MONITORED_CAMERAS } from '../utils/validators'

const PLAYBACK_SPEED_OPTIONS = [
  { value: 'as_fast_as_possible', label: 'As fast as possible (Default)' },
  { value: '1', label: '1x (Real time)' },
  { value: '2', label: '2x' },
  { value: '4', label: '4x' },
]

export function ProcessingPage() {
  const { user, role } = useAuth()
  const { addToast } = useToast()
  const { streamStates, wsConnected } = useStreamStatus(true)

  const fetcher = useCallback(async () => {
    const [cameras, sessions] = await Promise.all([getCameras(), getProcessingSessions({ limit: 30 })])
    return { cameras, sessions }
  }, [])

  const { data, loading, error, reload } = useAsyncData(fetcher)
  const [optionsByCam, setOptionsByCam] = useState({})
  const [busyCameraId, setBusyCameraId] = useState(null)
  const [confirmStopCam, setConfirmStopCam] = useState(null)
  const [actionErrorsByCam, setActionErrorsByCam] = useState({})
  const [previewCameraId, setPreviewCameraId] = useState(null)

  const cameras = useMemo(() => {
    const list = data?.cameras || []
    return list.map((cam) => {
      const live = streamStates[cam.id]
      if (!live) return cam
      return {
        ...cam,
        status: live.status || cam.status,
        stream: live.stream || cam.stream,
        processing: live.processing || cam.processing,
      }
    })
  }, [data?.cameras, streamStates])

  const enabledCameras = useMemo(() => cameras.filter((c) => c.is_enabled), [cameras])
  const activeCount = useMemo(
    () =>
      cameras.filter((c) => c.processing && ['starting', 'running', 'reconnecting', 'stopping'].includes(c.processing.state))
        .length,
    [cameras],
  )

  const previewCamera = useMemo(
    () => cameras.find((c) => c.id === previewCameraId) || null,
    [cameras, previewCameraId],
  )
  const previewActive = Boolean(
    previewCamera?.processing &&
      ['starting', 'running', 'reconnecting'].includes(previewCamera.processing.state),
  )
  const preview = useFramePreview(previewCameraId, previewActive)

  if (loading && !data) return <LoadingSpinner label="Loading video processing pipelines..." />
  if (error) return <ErrorState message={error} onRetry={reload} />

  const getOpts = (cam) => {
    const saved = optionsByCam[cam.id] || {}
    return {
      sample_fps: saved.sample_fps !== undefined ? saved.sample_fps : String(cam.source?.sample_fps ?? 2.0),
      max_frame_side: saved.max_frame_side !== undefined ? saved.max_frame_side : String(cam.source?.max_frame_side ?? 960),
      playback_speed: saved.playback_speed || 'as_fast_as_possible',
      recording_started_at: saved.recording_started_at || '',
      recording_time_unknown: Boolean(saved.recording_time_unknown),
    }
  }

  const updateOpts = (camId, patch) => {
    setActionErrorsByCam((prev) => ({ ...prev, [camId]: '' }))
    setOptionsByCam((prev) => ({
      ...prev,
      [camId]: { ...(prev[camId] || {}), ...patch },
    }))
  }

  const validateCardOpts = (cam, opts) => {
    const fps = Number(opts.sample_fps)
    if (Number.isNaN(fps) || fps < 0.2 || fps > 15.0) {
      return 'Sample FPS must be between 0.2 and 15.0.'
    }
    const side = Number(opts.max_frame_side)
    if (!Number.isInteger(side) || side < 240 || side > 1920) {
      return 'Max Frame Side must be an integer between 240 and 1920.'
    }
    if (cam.source_mode === 'RECORDED' && !opts.recording_time_unknown && !opts.recording_started_at) {
      return 'Provide a recording start timestamp or check "Recording timestamp unknown".'
    }
    return ''
  }

  const handleStart = async (cam) => {
    const opts = getOpts(cam)
    const validationErr = validateCardOpts(cam, opts)
    if (validationErr) {
      setActionErrorsByCam((prev) => ({ ...prev, [cam.id]: validationErr }))
      addToast(validationErr, 'error')
      return
    }

    const payload = {
      sample_fps: Number(opts.sample_fps || 2.0),
      max_frame_side: Number(opts.max_frame_side || 960),
    }

    if (cam.source_mode === 'RECORDED') {
      payload.playback_speed =
        opts.playback_speed === 'as_fast_as_possible' ? 'as_fast_as_possible' : Number(opts.playback_speed || 0)
      payload.recording_time_unknown = Boolean(opts.recording_time_unknown)
      if (!opts.recording_time_unknown) {
        const isoWithOffset = localDateTimeInputToIsoWithOffset(opts.recording_started_at)
        if (!isoWithOffset) {
          const msg = 'Provide a valid recording start timestamp or check "Timestamp unknown".'
          setActionErrorsByCam((prev) => ({ ...prev, [cam.id]: msg }))
          addToast(msg, 'error')
          return
        }
        payload.recording_started_at = isoWithOffset
      }
    }

    setActionErrorsByCam((prev) => ({ ...prev, [cam.id]: '' }))
    setBusyCameraId(cam.id)
    try {
      await startCameraProcessing(cam.id, payload)
      addToast(`Started frame processing for ${cam.camera_id}.`, 'success')
      setPreviewCameraId(cam.id)
      reload()
    } catch (err) {
      const msg = err?.message || `Unable to start processing for ${cam.camera_id}.`
      setActionErrorsByCam((prev) => ({ ...prev, [cam.id]: msg }))
      addToast(msg, 'error')
    } finally {
      setBusyCameraId(null)
    }
  }

  const handleConfirmStop = async () => {
    if (!confirmStopCam) return
    const cam = confirmStopCam
    setBusyCameraId(cam.id)
    try {
      await stopCameraProcessing(cam.id)
      addToast(`Stopped processing for ${cam.camera_id}.`, 'info')
      setConfirmStopCam(null)
      reload()
    } catch (err) {
      const msg = err?.message || `Unable to stop processing for ${cam.camera_id}.`
      setActionErrorsByCam((prev) => ({ ...prev, [cam.id]: msg }))
      addToast(msg, 'error')
    } finally {
      setBusyCameraId(null)
    }
  }

  const sessionsHistory = data?.sessions || []

  return (
    <div className="space-y-6">
      {/* Header */}
      <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm flex flex-wrap items-center justify-between gap-3">
        <div>
          <div className="flex flex-wrap items-center gap-2">
            <Activity className="h-5 w-5 text-sky-600" />
            <h2 className="text-base font-semibold text-slate-900">Video Ingestion &amp; Frame Normalization</h2>
          </div>
          <p className="mt-0.5 text-xs text-slate-500">
            Start or stop normalized frame pipelines across CCTV and Mobile sources. Phase 5 produces sampled,
            timestamped frames only (overlays arrive in Phase 6).
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <span
            className={`inline-flex items-center gap-1 rounded-full border px-2.5 py-1 text-[11px] font-semibold ${
              wsConnected
                ? 'border-emerald-200 bg-emerald-50 text-emerald-800'
                : 'border-slate-200 bg-slate-50 text-slate-600'
            }`}
          >
            {wsConnected ? <Wifi className="h-3.5 w-3.5" /> : <WifiOff className="h-3.5 w-3.5" />}
            {wsConnected ? 'Live Status Socket' : 'Status Socket Offline'}
          </span>
          <div
            data-testid="active-processing-counter"
            className="rounded-lg border border-slate-200 bg-slate-50 px-3 py-1.5 text-xs font-semibold text-slate-700"
          >
            Active Processing: {activeCount} / {MAX_MONITORED_CAMERAS}
          </div>
          <button
            type="button"
            onClick={reload}
            className="inline-flex items-center gap-1 rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-xs font-semibold text-slate-700 hover:bg-slate-50"
          >
            <RefreshCw className="h-3.5 w-3.5" />
            Refresh
          </button>
        </div>
      </div>

      {/* Live Preview Panel (when selected) */}
      {previewCamera && (
        <section
          aria-label="Normalized frame preview"
          className="rounded-xl border border-sky-200 bg-white p-4 shadow-sm space-y-3"
        >
          <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-100 pb-2.5">
            <div className="flex items-center gap-2">
              <Eye className="h-4 w-4 text-sky-600" />
              <h3 className="text-sm font-semibold text-slate-900">
                Frame Preview: {previewCamera.camera_id} • {previewCamera.name}
              </h3>
              <StatusBadge status={previewCamera.processing?.state || 'idle'} />
              <span className="rounded bg-slate-100 px-2 py-0.5 text-[10px] font-semibold uppercase text-slate-700">
                Sampled Frame Only (No Overlays)
              </span>
            </div>
            <button
              type="button"
              onClick={() => setPreviewCameraId(null)}
              className="text-xs font-medium text-slate-600 hover:text-slate-900"
            >
              Close Preview
            </button>
          </div>

          <div className="grid grid-cols-1 gap-4 lg:grid-cols-3">
            <div className="lg:col-span-2 aspect-video rounded-lg bg-slate-950 flex items-center justify-center overflow-hidden relative">
              {preview.latestFrame?.dataUrl ? (
                <>
                  <img
                    src={preview.latestFrame.dataUrl}
                    alt={`Processed preview frame ${preview.latestFrame.seq} from ${previewCamera.camera_id}`}
                    className="h-full w-full object-contain"
                  />
                  <div className="absolute bottom-2 left-2 rounded bg-slate-900/85 px-2.5 py-1 text-[11px] font-mono text-slate-100">
                    {preview.latestFrame.camera_code} • seq #{preview.latestFrame.seq} •{' '}
                    {preview.latestFrame.width}x{preview.latestFrame.height} •{' '}
                    {formatDateTime(preview.latestFrame.captured_at)}
                    {!preview.latestFrame.timestamp_known ? ' (unknown recording start)' : ''}
                  </div>
                </>
              ) : (
                <div className="text-xs text-slate-400 px-4 text-center">
                  {previewActive
                    ? 'Connected to preview stream — waiting for next sampled frame...'
                    : 'Start processing this camera to view sampled normalized frames.'}
                </div>
              )}
            </div>

            <dl className="rounded-lg border border-slate-200 bg-slate-50 p-3.5 space-y-2 text-xs h-fit">
              <div className="flex justify-between gap-2">
                <dt className="text-slate-500">Socket</dt>
                <dd className="font-semibold text-slate-800">{preview.connected ? 'Connected' : 'Idle / Disconnected'}</dd>
              </div>
              <div className="flex justify-between gap-2">
                <dt className="text-slate-500">Decoded Frames</dt>
                <dd className="font-mono text-slate-900">{previewCamera.processing?.frames_decoded ?? 0}</dd>
              </div>
              <div className="flex justify-between gap-2">
                <dt className="text-slate-500">Sampled Frames</dt>
                <dd className="font-mono text-slate-900">{previewCamera.processing?.frames_sampled ?? 0}</dd>
              </div>
              <div className="flex justify-between gap-2">
                <dt className="text-slate-500">Dropped (Live Only)</dt>
                <dd className="font-mono text-slate-900">{previewCamera.processing?.frames_dropped ?? 0}</dd>
              </div>
              <div className="flex justify-between gap-2">
                <dt className="text-slate-500">Actual Sample FPS</dt>
                <dd className="font-mono text-slate-900">
                  {Number(previewCamera.processing?.actual_fps || 0).toFixed(2)} fps
                </dd>
              </div>
              <div className="flex justify-between gap-2">
                <dt className="text-slate-500">Timestamp Anomalies</dt>
                <dd className="font-mono text-slate-900">{previewCamera.processing?.timestamp_anomalies ?? 0}</dd>
              </div>
            </dl>
          </div>
        </section>
      )}

      {/* Registered Enabled Sources Controls */}
      {enabledCameras.length === 0 ? (
        <EmptyState
          title="No enabled cameras"
          description="Register and enable cameras in Camera Management before starting video ingestion."
        />
      ) : (
        <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
          {enabledCameras.map((cam) => {
            const proc = cam.processing || { state: 'idle' }
            const procState = proc.state || 'idle'
            const isActive = ['starting', 'running', 'reconnecting', 'stopping'].includes(procState)
            const opts = getOpts(cam)
            const isMobileLive = cam.source_type === 'MOBILE' && cam.source_mode === 'LIVE'
            const isMobileOnline = Boolean(
              cam.stream && ['connected', 'reconnecting'].includes(cam.stream.state),
            )
            const isRecorded = cam.source_mode === 'RECORDED'
            const hasMedia = Boolean(cam.source?.media)
            const operatorNotAssigned =
              role === 'operator' && cam.source_type === 'MOBILE' && !cam.is_assigned_to_me
            const recordedNeedsStart =
              isRecorded && !opts.recording_time_unknown && !opts.recording_started_at
            const limitBlocked = !isActive && activeCount >= MAX_MONITORED_CAMERAS
            const startDisabled =
              isActive ||
              busyCameraId === cam.id ||
              limitBlocked ||
              operatorNotAssigned ||
              (isMobileLive && !isMobileOnline) ||
              (isRecorded && !hasMedia) ||
              recordedNeedsStart

            return (
              <article
                key={cam.id}
                data-testid={`processing-card-${cam.camera_id}`}
                className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm flex flex-col justify-between gap-4"
              >
                <div className="space-y-3">
                  <div className="flex flex-wrap items-start justify-between gap-2">
                    <div>
                      <div className="flex items-center gap-2">
                        <span className="font-mono text-xs font-bold text-slate-900">{cam.camera_id}</span>
                        <span className="text-sm font-semibold text-slate-900">{cam.name}</span>
                      </div>
                      <p className="text-xs text-slate-500">
                        {cam.source_type} / {cam.source_mode} • {cam.location?.path}
                      </p>
                    </div>
                    <div className="flex items-center gap-1.5">
                      <StatusBadge status={procState} />
                      <StatusBadge status={cam.status} />
                    </div>
                  </div>

                  {(proc.error_message || actionErrorsByCam[cam.id]) && (
                    <div
                      role="alert"
                      className="rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-800 flex items-start gap-2"
                    >
                      <AlertTriangle className="h-4 w-4 shrink-0 mt-0.5 text-red-600" />
                      <span>{actionErrorsByCam[cam.id] || proc.error_message}</span>
                    </div>
                  )}

                  {operatorNotAssigned && (
                    <p className="rounded-lg border border-amber-200 bg-amber-50 px-3 py-1.5 text-xs text-amber-900">
                      Operator not assigned to this mobile camera ({user?.username}).
                    </p>
                  )}

                  {isMobileLive && !isMobileOnline && (
                    <p className="rounded-lg border border-slate-200 bg-slate-50 px-3 py-1.5 text-xs text-slate-600">
                      Mobile live source offline — start phone camera streaming on Mobile Camera first.
                    </p>
                  )}

                  {isRecorded && !hasMedia && (
                    <p className="rounded-lg border border-amber-200 bg-amber-50 px-3 py-1.5 text-xs text-amber-900">
                      No recorded video uploaded yet. Upload a clip in Camera Management.
                    </p>
                  )}

                  {/* Configuration controls */}
                  <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 text-xs">
                    <label className="space-y-1">
                      <span className="font-medium text-slate-700">Sample FPS (0.2–15)</span>
                      <input
                        type="number"
                        step="0.2"
                        min={0.2}
                        max={15}
                        disabled={isActive}
                        value={opts.sample_fps}
                        onChange={(e) => updateOpts(cam.id, { sample_fps: e.target.value })}
                        className="w-full rounded-lg border border-slate-300 px-2.5 py-1.5 text-xs focus:border-sky-500 focus:outline-none disabled:bg-slate-100"
                      />
                    </label>
                    <label className="space-y-1">
                      <span className="font-medium text-slate-700">Max Frame Side (px)</span>
                      <input
                        type="number"
                        step="32"
                        min={240}
                        max={1920}
                        disabled={isActive}
                        value={opts.max_frame_side}
                        onChange={(e) => updateOpts(cam.id, { max_frame_side: e.target.value })}
                        className="w-full rounded-lg border border-slate-300 px-2.5 py-1.5 text-xs focus:border-sky-500 focus:outline-none disabled:bg-slate-100"
                      />
                    </label>

                    {isRecorded && (
                      <>
                        <label className="space-y-1">
                          <span className="font-medium text-slate-700">Playback Speed</span>
                          <select
                            disabled={isActive}
                            value={opts.playback_speed}
                            onChange={(e) => updateOpts(cam.id, { playback_speed: e.target.value })}
                            className="w-full rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 text-xs focus:border-sky-500 focus:outline-none disabled:bg-slate-100"
                          >
                            {PLAYBACK_SPEED_OPTIONS.map((o) => (
                              <option key={o.value} value={o.value}>
                                {o.label}
                              </option>
                            ))}
                          </select>
                        </label>
                        <label className="space-y-1">
                          <span className="font-medium text-slate-700">Recording Started At (local)</span>
                          <input
                            type="datetime-local"
                            step="1"
                            disabled={isActive || opts.recording_time_unknown}
                            value={opts.recording_started_at}
                            onChange={(e) => updateOpts(cam.id, { recording_started_at: e.target.value })}
                            className="w-full rounded-lg border border-slate-300 px-2.5 py-1.5 text-xs focus:border-sky-500 focus:outline-none disabled:bg-slate-100"
                          />
                        </label>
                        <label className="sm:col-span-2 flex items-center gap-2 text-xs text-slate-700 cursor-pointer">
                          <input
                            type="checkbox"
                            disabled={isActive}
                            checked={opts.recording_time_unknown}
                            onChange={(e) => updateOpts(cam.id, { recording_time_unknown: e.target.checked })}
                            className="h-3.5 w-3.5 rounded border-slate-300 text-sky-600"
                          />
                          <span>Recording timestamp unknown (label frames with processing clock)</span>
                        </label>
                      </>
                    )}
                  </div>

                  {/* Runtime Stats */}
                  <div className="grid grid-cols-4 gap-2 rounded-lg border border-slate-100 bg-slate-50 px-3 py-2 text-center text-[11px]">
                    <div>
                      <p className="text-slate-500">Decoded</p>
                      <p className="font-mono font-semibold text-slate-900">{proc.frames_decoded ?? 0}</p>
                    </div>
                    <div>
                      <p className="text-slate-500">Sampled</p>
                      <p className="font-mono font-semibold text-slate-900">{proc.frames_sampled ?? 0}</p>
                    </div>
                    <div>
                      <p className="text-slate-500">Dropped</p>
                      <p className="font-mono font-semibold text-slate-900">{proc.frames_dropped ?? 0}</p>
                    </div>
                    <div>
                      <p className="text-slate-500">FPS</p>
                      <p className="font-mono font-semibold text-slate-900">
                        {Number(proc.actual_fps || 0).toFixed(1)}
                      </p>
                    </div>
                  </div>
                </div>

                {/* Action buttons */}
                <div className="flex flex-wrap items-center justify-between gap-2 border-t border-slate-100 pt-3">
                  <button
                    type="button"
                    onClick={() => setPreviewCameraId((prev) => (prev === cam.id ? null : cam.id))}
                    className="inline-flex items-center gap-1 rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50"
                  >
                    <Eye className="h-3.5 w-3.5" />
                    {previewCameraId === cam.id ? 'Hide Preview' : 'Preview Frames'}
                  </button>

                  {isActive ? (
                    <button
                      type="button"
                      disabled={busyCameraId === cam.id}
                      onClick={() => setConfirmStopCam(cam)}
                      aria-label={`Stop processing ${cam.camera_id}`}
                      className="inline-flex items-center gap-1.5 rounded-lg bg-red-600 px-3.5 py-1.5 text-xs font-semibold text-white hover:bg-red-700 disabled:opacity-50"
                    >
                      {busyCameraId === cam.id ? (
                        <Loader2 className="h-3.5 w-3.5 animate-spin" />
                      ) : (
                        <Square className="h-3.5 w-3.5" />
                      )}
                      Stop Processing
                    </button>
                  ) : (
                    <button
                      type="button"
                      disabled={startDisabled}
                      title={
                        limitBlocked
                          ? `Maximum ${MAX_MONITORED_CAMERAS} concurrent sessions reached`
                          : recordedNeedsStart
                            ? 'Set recording start time or check Timestamp unknown'
                            : 'Start video processing'
                      }
                      onClick={() => handleStart(cam)}
                      aria-label={`Start processing ${cam.camera_id}`}
                      className="inline-flex items-center gap-1.5 rounded-lg bg-sky-600 px-3.5 py-1.5 text-xs font-semibold text-white hover:bg-sky-700 disabled:cursor-not-allowed disabled:opacity-45"
                    >
                      {busyCameraId === cam.id ? (
                        <Loader2 className="h-3.5 w-3.5 animate-spin" />
                      ) : (
                        <Play className="h-3.5 w-3.5" />
                      )}
                      Start Processing
                    </button>
                  )}
                </div>
              </article>
            )
          })}
        </div>
      )}

      <ConfirmModal
        open={Boolean(confirmStopCam)}
        title={`Stop processing ${confirmStopCam?.camera_id || ''}?`}
        message="Stopping ingestion halts frame extraction for this source and closes its active worker session cleanly."
        confirmLabel="Confirm Stop"
        cancelLabel="Cancel"
        loading={Boolean(busyCameraId)}
        onConfirm={handleConfirmStop}
        onCancel={() => setConfirmStopCam(null)}
      />

      {/* Session History */}
      <section className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm space-y-3">
        <div className="flex items-center gap-2">
          <Film className="h-4 w-4 text-slate-600" />
          <h3 className="text-sm font-semibold text-slate-900">Recent Processing Sessions</h3>
        </div>
        {sessionsHistory.length === 0 ? (
          <p className="text-xs text-slate-500">No processing sessions recorded yet.</p>
        ) : (
          <div className="overflow-x-auto">
            <table className="min-w-full divide-y divide-slate-200 text-xs">
              <thead className="bg-slate-50 text-left text-slate-600">
                <tr>
                  <th className="px-3 py-2 font-semibold">Camera</th>
                  <th className="px-3 py-2 font-semibold">Source</th>
                  <th className="px-3 py-2 font-semibold">Status</th>
                  <th className="px-3 py-2 font-semibold">Config</th>
                  <th className="px-3 py-2 font-semibold">Counts (Dec / Smp / Drp)</th>
                  <th className="px-3 py-2 font-semibold">Started</th>
                  <th className="px-3 py-2 font-semibold">Reason / Error</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {sessionsHistory.map((s) => (
                  <tr key={s.id}>
                    <td className="px-3 py-2 font-mono font-semibold text-slate-900">
                      {s.camera_code || `#${s.camera_id}`}
                    </td>
                    <td className="px-3 py-2 text-slate-700">
                      {s.source_type} / {s.source_mode}
                    </td>
                    <td className="px-3 py-2">
                      <StatusBadge status={s.status} />
                    </td>
                    <td className="px-3 py-2 text-slate-600">
                      {s.sample_fps} fps • {s.max_frame_side}px
                    </td>
                    <td className="px-3 py-2 font-mono text-slate-800">
                      {s.frames_decoded} / {s.frames_sampled} / {s.frames_dropped}
                    </td>
                    <td className="px-3 py-2 text-slate-600">{formatDateTime(s.started_at)}</td>
                    <td className="px-3 py-2 text-slate-600 max-w-xs truncate">
                      {s.error_message || s.end_reason || '—'}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </div>
  )
}
