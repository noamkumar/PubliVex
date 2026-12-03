import { useCallback, useEffect, useRef, useState } from 'react'
import { useLocation } from 'react-router-dom'
import {
  AlertTriangle,
  Camera,
  Loader2,
  RefreshCw,
  ShieldAlert,
  Smartphone,
  Square,
  SwitchCamera,
  Video,
  VideoOff,
} from 'lucide-react'
import { EmptyState } from '../components/EmptyState'
import { ErrorState } from '../components/ErrorState'
import { LoadingSpinner } from '../components/LoadingSpinner'
import { StatusBadge } from '../components/StatusBadge'
import { useAsyncData } from '../hooks/useAsyncData'
import { useToast } from '../hooks/useToast'
import { getMyMobileCameras, getSystemHealth } from '../services/api'
import { MobilePublisherController, stopMediaStreamTracks } from '../services/mobileStream'

export function MobileCameraPage() {
  const { addToast } = useToast()
  const fetcher = useCallback(() => getMyMobileCameras(), [])
  const { data: cameras, loading, error, reload } = useAsyncData(fetcher)

  const [selectedCameraId, setSelectedCameraId] = useState('')
  const [facingMode, setFacingMode] = useState('environment')
  const [streamState, setStreamState] = useState('idle') // idle | connecting | live | reconnecting
  const [statusReason, setStatusReason] = useState('')
  const [streamError, setStreamError] = useState('')
  const [telemetry, setTelemetry] = useState(null)
  const [sessionId, setSessionId] = useState(null)
  const [webrtcUnavailable, setWebrtcUnavailable] = useState(false)
  const [webrtcUnavailableDetail, setWebrtcUnavailableDetail] = useState('')

  const videoRef = useRef(null)
  const controllerRef = useRef(null)
  const previewStreamRef = useRef(null)

  const secureMediaAvailable =
    typeof navigator !== 'undefined' &&
    Boolean(navigator.mediaDevices) &&
    typeof navigator.mediaDevices.getUserMedia === 'function'

  const location = useLocation()
  const assignedCameras = cameras || []
  const preselectCode = new URLSearchParams(location.search || '').get('camera') || ''
  const matchedPreselect = preselectCode
    ? assignedCameras.find((c) => c.camera_id?.toUpperCase() === preselectCode.toUpperCase())
    : null
  const effectiveCameraId =
    selectedCameraId && assignedCameras.some((c) => String(c.id) === String(selectedCameraId))
      ? String(selectedCameraId)
      : matchedPreselect
        ? String(matchedPreselect.id)
        : assignedCameras[0]
          ? String(assignedCameras[0].id)
          : ''
  const selectedCamera = assignedCameras.find((c) => String(c.id) === effectiveCameraId) || null

  const clearPreview = useCallback(() => {
    stopMediaStreamTracks(previewStreamRef.current)
    previewStreamRef.current = null
    if (videoRef.current) {
      videoRef.current.srcObject = null
    }
  }, [])

  const stopController = useCallback(
    async ({ notifyServer = true, keepalive = false } = {}) => {
      const ctrl = controllerRef.current
      controllerRef.current = null
      if (ctrl) {
        await ctrl.stop({ notifyServer, keepalive })
      }
      clearPreview()
    },
    [clearPreview],
  )

  useEffect(() => {
    const handleUnload = () => {
      if (controllerRef.current) {
        controllerRef.current.stop({ notifyServer: true, keepalive: true })
      }
      stopMediaStreamTracks(previewStreamRef.current)
    }
    window.addEventListener('pagehide', handleUnload)
    window.addEventListener('beforeunload', handleUnload)
    return () => {
      window.removeEventListener('pagehide', handleUnload)
      window.removeEventListener('beforeunload', handleUnload)
      stopController({ notifyServer: true })
    }
  }, [stopController])

  useEffect(() => {
    let cancelled = false
    Promise.resolve()
      .then(() => getSystemHealth())
      .then((health) => {
        if (cancelled) return
        if (health?.mobile_gateway?.aiortc_importable === false) {
          setWebrtcUnavailable(true)
          setWebrtcUnavailableDetail(health.mobile_gateway.error || '')
        } else if (health?.mobile_gateway?.aiortc_importable === true) {
          setWebrtcUnavailable(false)
          setWebrtcUnavailableDetail('')
        }
      })
      .catch(() => {})
    return () => {
      cancelled = true
    }
  }, [])

  const handleStartStreaming = async () => {
    if (!selectedCamera) return
    setStreamError('')
    setStatusReason('')

    const ctrl = new MobilePublisherController({
      cameraId: selectedCamera.id,
      facingMode,
      onStateChange: (update) => {
        if (update.state) setStreamState(update.state)
        if (update.sessionId !== undefined) setSessionId(update.sessionId)
        if (update.summary) setTelemetry(update.summary)
        if (update.endReason) {
          setStatusReason(`Stream ended (${update.endReason})`)
          clearPreview()
          reload()
        } else if (update.reason) {
          setStatusReason(update.reason)
        }
      },
    })
    controllerRef.current = ctrl

    try {
      const { stream } = await ctrl.start()
      previewStreamRef.current = stream
      if (videoRef.current) {
        videoRef.current.srcObject = stream
        const p = videoRef.current.play?.()
        if (p && typeof p.catch === 'function') p.catch(() => {})
      }
      addToast(`Connecting mobile camera ${selectedCamera.camera_id}...`, 'info')
    } catch (err) {
      await stopController({ notifyServer: Boolean(ctrl.sessionId) })
      setStreamState('idle')
      const isUnavailable = err?.code === 'WEBRTC_UNAVAILABLE' || err?.status === 503
      if (isUnavailable) {
        setWebrtcUnavailable(true)
        setWebrtcUnavailableDetail(err?.message || '')
      }
      const msg = isUnavailable
        ? 'Mobile streaming is unavailable on this server'
        : err?.message || 'Unable to start mobile camera stream.'
      setStreamError(msg)
      addToast(msg, 'error')
      reload()
    }
  }

  const handleStopStreaming = async () => {
    setStatusReason('Stopped by operator')
    await stopController({ notifyServer: true })
    setStreamState('idle')
    setTelemetry(null)
    setSessionId(null)
    reload()
    addToast('Mobile camera stream stopped.', 'info')
  }

  const handleToggleFacing = async () => {
    const nextFacing = facingMode === 'environment' ? 'user' : 'environment'
    setFacingMode(nextFacing)
    if (streamState !== 'idle') {
      addToast('Switching camera: stopping current stream and restarting with new lens...', 'info')
      await handleStopStreaming()
    }
  }

  if (loading && !cameras) return <LoadingSpinner label="Loading your assigned mobile cameras..." />
  if (error) return <ErrorState message={error} onRetry={reload} />

  const isBusy = streamState !== 'idle'
  const inUseByAnother =
    !isBusy &&
    selectedCamera?.stream &&
    ['connecting', 'connected', 'reconnecting'].includes(selectedCamera.stream.state)

  return (
    <div className="mx-auto max-w-xl space-y-4">
      {webrtcUnavailable && (
        <div
          role="alert"
          data-testid="mobile-webrtc-unavailable-banner"
          className="rounded-xl border border-red-300 bg-red-50 p-4 text-xs sm:text-sm text-red-900 flex items-start gap-3"
        >
          <ShieldAlert className="h-5 w-5 text-red-700 shrink-0 mt-0.5" />
          <div className="space-y-1">
            <p className="font-bold">Mobile streaming is unavailable on this server</p>
            <p className="text-xs text-red-800">
              {webrtcUnavailableDetail ||
                'WebRTC media dependencies failed to load on this server. CCTV and recorded video remain active.'}
            </p>
          </div>
        </div>
      )}

      {!secureMediaAvailable && (
        <div
          role="alert"
          className="rounded-xl border border-amber-300 bg-amber-50 p-4 text-xs sm:text-sm text-amber-950 flex items-start gap-3"
        >
          <ShieldAlert className="h-5 w-5 text-amber-700 shrink-0 mt-0.5" />
          <div className="space-y-1">
            <p className="font-bold">HTTPS required for phone camera capture</p>
            <p>
              <code>navigator.mediaDevices.getUserMedia</code> is blocked on plain HTTP origins over LAN. Open this page
              over <code>https://&lt;server-ip&gt;:5173/mobile-camera</code> and accept the local development TLS
              certificate.
            </p>
          </div>
        </div>
      )}

      <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2.5">
            <Smartphone className="h-5 w-5 text-sky-600" />
            <div>
              <h2 className="text-base font-semibold text-slate-900">Mobile Camera Publisher</h2>
              <p className="text-xs text-slate-500">Video-only WebRTC stream (microphone disabled)</p>
            </div>
          </div>

          <button
            type="button"
            onClick={reload}
            disabled={isBusy}
            className="inline-flex min-h-[44px] items-center gap-1.5 rounded-lg border border-slate-300 bg-white px-3 py-2 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50"
          >
            <RefreshCw className="h-4 w-4" />
            Refresh
          </button>
        </div>

        {assignedCameras.length === 0 ? (
          <EmptyState
            title="No assigned mobile cameras"
            description="Ask an administrator to register an enabled MOBILE + LIVE camera and assign your account under Camera Management -> Operators."
          />
        ) : (
          <>
            <div className="space-y-1.5">
              <label htmlFor="mobile-camera-select" className="block text-xs font-semibold text-slate-700">
                Assigned Camera
              </label>
              <select
                id="mobile-camera-select"
                value={effectiveCameraId}
                disabled={isBusy}
                onChange={(e) => setSelectedCameraId(e.target.value)}
                className="w-full min-h-[44px] rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm font-medium text-slate-900 focus:border-sky-500 focus:outline-none disabled:bg-slate-100"
              >
                {assignedCameras.map((cam) => (
                  <option key={cam.id} value={cam.id}>
                    {cam.camera_id} — {cam.name} ({cam.location?.path || 'Unknown'}) [{cam.status}]
                  </option>
                ))}
              </select>
            </div>

            {selectedCamera && (
              <div className="rounded-lg border border-slate-200 bg-slate-50 px-3 py-2.5 flex flex-wrap items-center justify-between gap-2 text-xs">
                <div className="space-y-0.5">
                  <p className="font-semibold text-slate-900">{selectedCamera.location?.path}</p>
                  <p className="text-slate-500">Target cap: 640×480 @ 15 fps • Video only</p>
                </div>
                <StatusBadge
                  status={
                    streamState === 'live'
                      ? 'online'
                      : streamState === 'connecting'
                        ? 'connecting'
                        : streamState === 'reconnecting'
                          ? 'reconnecting'
                          : selectedCamera.status
                  }
                />
              </div>
            )}

            {inUseByAnother && (
              <div
                role="alert"
                className="rounded-lg border border-amber-300 bg-amber-50 px-3 py-2 text-xs text-amber-900 flex items-center gap-2"
              >
                <AlertTriangle className="h-4 w-4 shrink-0 text-amber-700" />
                <span>
                  Camera currently shows active operator @{selectedCamera.stream.operator_username}. Only one active
                  publisher is allowed per camera.
                </span>
              </div>
            )}

            {streamError && (
              <div role="alert" className="rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-700">
                {streamError}
              </div>
            )}

            {statusReason && !streamError && (
              <p className="text-xs font-medium text-slate-600" role="status">
                Status update: {statusReason}
              </p>
            )}

            {/* Live Self Preview Viewport */}
            <div className="relative aspect-[4/3] w-full overflow-hidden rounded-xl bg-slate-950 flex items-center justify-center">
              <video
                ref={videoRef}
                autoPlay
                muted
                playsInline
                className={`h-full w-full object-cover ${isBusy ? 'block' : 'hidden'}`}
              />
              {!isBusy && (
                <div className="flex flex-col items-center gap-2 px-4 text-center text-slate-400">
                  <VideoOff className="h-8 w-8 text-slate-500" />
                  <p className="text-sm font-medium text-slate-200">Camera stopped</p>
                  <p className="text-xs">Press Start Streaming to grant camera access and begin WebRTC upload.</p>
                </div>
              )}

              {streamState === 'live' && (
                <span className="absolute top-3 left-3 inline-flex items-center gap-1.5 rounded-full bg-emerald-600 px-2.5 py-1 text-xs font-bold text-white shadow">
                  <span className="h-2 w-2 rounded-full bg-white animate-pulse" />
                  LIVE TO SERVER
                </span>
              )}
              {streamState === 'connecting' && (
                <span className="absolute top-3 left-3 inline-flex items-center gap-1.5 rounded-full bg-sky-600 px-2.5 py-1 text-xs font-bold text-white shadow">
                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                  CONNECTING
                </span>
              )}
              {streamState === 'reconnecting' && (
                <span className="absolute top-3 left-3 inline-flex items-center gap-1.5 rounded-full bg-amber-600 px-2.5 py-1 text-xs font-bold text-white shadow">
                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                  RECONNECTING
                </span>
              )}
            </div>

            {telemetry && isBusy && (
              <div className="grid grid-cols-3 gap-2 rounded-lg border border-slate-200 bg-slate-50 p-2.5 text-center text-xs">
                <div>
                  <p className="text-slate-500">Server FPS</p>
                  <p className="font-mono font-bold text-slate-900">{Number(telemetry.fps || 0).toFixed(1)}</p>
                </div>
                <div>
                  <p className="text-slate-500">Resolution</p>
                  <p className="font-mono font-bold text-slate-900">
                    {telemetry.width && telemetry.height ? `${telemetry.width}x${telemetry.height}` : '--'}
                  </p>
                </div>
                <div>
                  <p className="text-slate-500">Viewers</p>
                  <p className="font-mono font-bold text-slate-900">{telemetry.viewer_count ?? 0}</p>
                </div>
              </div>
            )}

            {/* Touch-friendly Action Controls (>= 44px height) */}
            <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2">
              <button
                type="button"
                onClick={handleToggleFacing}
                className="inline-flex min-h-[48px] items-center justify-center gap-2 rounded-xl border border-slate-300 bg-white px-4 py-2.5 text-sm font-semibold text-slate-800 hover:bg-slate-50"
              >
                <SwitchCamera className="h-5 w-5 text-slate-600" />
                {facingMode === 'environment' ? 'Back Camera (Env)' : 'Front Camera (User)'}
              </button>

              {!isBusy ? (
                <button
                  type="button"
                  onClick={handleStartStreaming}
                  disabled={!selectedCamera || !secureMediaAvailable || webrtcUnavailable || Boolean(inUseByAnother)}
                  className="inline-flex min-h-[48px] items-center justify-center gap-2 rounded-xl bg-sky-600 px-4 py-2.5 text-sm font-bold text-white hover:bg-sky-700 disabled:cursor-not-allowed disabled:opacity-50"
                >
                  <Video className="h-5 w-5" />
                  Start Streaming
                </button>
              ) : (
                <button
                  type="button"
                  onClick={handleStopStreaming}
                  className="inline-flex min-h-[48px] items-center justify-center gap-2 rounded-xl bg-red-600 px-4 py-2.5 text-sm font-bold text-white hover:bg-red-700"
                >
                  <Square className="h-5 w-5" />
                  Stop Streaming
                </button>
              )}
            </div>

            {sessionId && (
              <p className="text-[11px] font-mono text-slate-400 text-center">Session: {sessionId}</p>
            )}
          </>
        )}
      </div>

      <div className="rounded-xl border border-slate-200 bg-white p-3.5 text-xs text-slate-600 flex items-center gap-2">
        <Camera className="h-4 w-4 text-slate-400 shrink-0" />
        <span>No video or frames are recorded on the server in Phase 3; streams are relayed live only.</span>
      </div>
    </div>
  )
}
