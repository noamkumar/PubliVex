import { useCallback, useEffect, useRef, useState } from 'react'
import { useLocation } from 'react-router-dom'
import {
  AlertTriangle,
  Camera,
  CheckCircle2,
  Clock,
  Loader2,
  RefreshCw,
  ShieldAlert,
  Smartphone,
  Square,
  SwitchCamera,
  Video,
  VideoOff,
  XCircle,
} from 'lucide-react'
import { EmptyState } from '../components/EmptyState'
import { ErrorState } from '../components/ErrorState'
import { LoadingSpinner } from '../components/LoadingSpinner'
import { StatusBadge } from '../components/StatusBadge'
import { useAsyncData } from '../hooks/useAsyncData'
import { useAuth } from '../hooks/useAuth'
import { useToast } from '../hooks/useToast'
import { getMobileConfig, getMyMobileCameras, getSystemHealth } from '../services/api'
import {
  acquireMobileVideoStream,
  MobilePublisherController,
  stopMediaStreamTracks,
} from '../services/mobileStream'

function ChecklistBadge({ status }) {
  if (status === 'pass') {
    return (
      <span className="inline-flex items-center gap-1 rounded-full bg-emerald-100 px-2 py-0.5 text-[11px] font-semibold text-emerald-800">
        <CheckCircle2 className="h-3.5 w-3.5" />
        Pass
      </span>
    )
  }
  if (status === 'warn' || status === 'pending') {
    return (
      <span className="inline-flex items-center gap-1 rounded-full bg-amber-100 px-2 py-0.5 text-[11px] font-semibold text-amber-900">
        <Clock className="h-3.5 w-3.5" />
        {status === 'warn' ? 'Warning' : 'Action needed'}
      </span>
    )
  }
  return (
    <span className="inline-flex items-center gap-1 rounded-full bg-red-100 px-2 py-0.5 text-[11px] font-semibold text-red-800">
      <XCircle className="h-3.5 w-3.5" />
      Blocked
    </span>
  )
}

export function MobileCameraPage() {
  const { user } = useAuth()
  const { addToast } = useToast()
  const fetcher = useCallback(() => getMyMobileCameras(), [])
  const { data: cameras, loading, error, reload } = useAsyncData(fetcher)

  const [selectedCameraId, setSelectedCameraId] = useState('')
  const [facingMode, setFacingMode] = useState('environment')
  const [qualityPreset, setQualityPreset] = useState('auto') // auto | hd_1080 | balanced_720 | low_480
  const [streamState, setStreamState] = useState('idle') // idle | connecting | live | reconnecting
  const [statusReason, setStatusReason] = useState('')
  const [streamError, setStreamError] = useState('')
  const [telemetry, setTelemetry] = useState(null)
  const [senderStats, setSenderStats] = useState(null)
  const [sessionId, setSessionId] = useState(null)

  const [mobileConfig, setMobileConfig] = useState(null)
  const [configLoaded, setConfigLoaded] = useState(false)
  const [webrtcUnavailable, setWebrtcUnavailable] = useState(false)
  const [webrtcUnavailableDetail, setWebrtcUnavailableDetail] = useState('')

  const [enablingCamera, setEnablingCamera] = useState(false)
  const [cameraTrackActive, setCameraTrackActive] = useState(false)
  const [cameraPermissionError, setCameraPermissionError] = useState('')
  const [cameraTrackInfo, setCameraTrackInfo] = useState('')

  const videoRef = useRef(null)
  const controllerRef = useRef(null)
  const previewStreamRef = useRef(null)

  const hostname = typeof window !== 'undefined' ? window.location?.hostname || '' : ''
  const isLocalhost = ['localhost', '127.0.0.1', '::1'].includes(hostname)
  const secureContextOk =
    typeof window === 'undefined'
      ? true
      : typeof window.isSecureContext === 'boolean'
        ? window.isSecureContext || isLocalhost
        : typeof navigator !== 'undefined' &&
          Boolean(navigator.mediaDevices) &&
          typeof navigator.mediaDevices.getUserMedia === 'function'

  const secureMediaAvailable =
    typeof navigator !== 'undefined' &&
    Boolean(navigator.mediaDevices) &&
    typeof navigator.mediaDevices.getUserMedia === 'function'

  const browserWebRtcSupported =
    typeof window === 'undefined'
      ? false
      : typeof (window.RTCPeerConnection || window.webkitRTCPeerConnection || window.mozRTCPeerConnection) ===
        'function'

  const location = useLocation()
  const assignedCameras = cameras || []
  const preselectCode = new URLSearchParams(location.search || '').get('camera') || ''
  const matchedPreselect = preselectCode
    ? assignedCameras.find((c) => c.camera_id?.toUpperCase() === preselectCode.toUpperCase())
    : null
  const cameraMismatch = Boolean(preselectCode && cameras && !matchedPreselect)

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
    setCameraTrackActive(false)
    setCameraTrackInfo('')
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

  const loadServerConfig = useCallback(async () => {
    let cancelled = false
    const [cfgRes, healthRes] = await Promise.allSettled([getMobileConfig(), getSystemHealth()])
    if (cancelled) return
    let unavail = false
    let detail = ''
    let loadedAny = false

    if (cfgRes.status === 'fulfilled' && cfgRes.value) {
      loadedAny = true
      setMobileConfig(cfgRes.value)
      if (cfgRes.value.webrtc_available === false) {
        unavail = true
        detail = cfgRes.value.webrtc_error || ''
      }
    }
    if (healthRes.status === 'fulfilled' && healthRes.value) {
      loadedAny = true
      if (healthRes.value.mobile_gateway?.aiortc_importable === false) {
        unavail = true
        detail = healthRes.value.mobile_gateway.error || detail
      }
    }

    setWebrtcUnavailable(unavail)
    setWebrtcUnavailableDetail(detail)
    setConfigLoaded(loadedAny)
    return () => {
      cancelled = true
    }
  }, [])

  useEffect(() => {
    let active = true
    Promise.allSettled([getMobileConfig(), getSystemHealth()]).then(([cfgRes, healthRes]) => {
      if (!active) return
      let unavail = false
      let detail = ''
      let loadedAny = false

      if (cfgRes.status === 'fulfilled' && cfgRes.value) {
        loadedAny = true
        setMobileConfig(cfgRes.value)
        if (cfgRes.value.webrtc_available === false) {
          unavail = true
          detail = cfgRes.value.webrtc_error || ''
        }
      }
      if (healthRes.status === 'fulfilled' && healthRes.value) {
        loadedAny = true
        if (healthRes.value.mobile_gateway?.aiortc_importable === false) {
          unavail = true
          detail = healthRes.value.mobile_gateway.error || detail
        }
      }

      setWebrtcUnavailable(unavail)
      setWebrtcUnavailableDetail(detail)
      setConfigLoaded(loadedAny)
    })
    return () => {
      active = false
    }
  }, [])

  const handleEnableCamera = async (overrideFacing = facingMode) => {
    setCameraPermissionError('')
    setStreamError('')
    setEnablingCamera(true)
    try {
      stopMediaStreamTracks(previewStreamRef.current)
      const stream = await acquireMobileVideoStream({
        facingMode: overrideFacing,
        maxWidth: effWidth,
        maxHeight: effHeight,
        maxFps,
      })
      const videoTracks = typeof stream?.getVideoTracks === 'function' ? stream.getVideoTracks() : []
      if (videoTracks.length === 0) {
        stopMediaStreamTracks(stream)
        throw new Error('No camera video track was returned by the browser.')
      }
      const primaryTrack = videoTracks[0]
      if (primaryTrack.readyState && primaryTrack.readyState !== 'live') {
        stopMediaStreamTracks(stream)
        throw new Error(`Camera video track is not live (${primaryTrack.readyState}).`)
      }

      previewStreamRef.current = stream
      if (videoRef.current) {
        videoRef.current.srcObject = stream
        const p = videoRef.current.play?.()
        if (p && typeof p.catch === 'function') p.catch(() => {})
      }

      const trackSettings = typeof primaryTrack.getSettings === 'function' ? primaryTrack.getSettings() : {}
      const dims =
        trackSettings.width && trackSettings.height
          ? `${trackSettings.width}x${trackSettings.height}`
          : 'Live video track ready'
      const labelText = primaryTrack.label ? `${primaryTrack.label} (${dims})` : dims
      setCameraTrackActive(true)
      setCameraTrackInfo(labelText)
      setStatusReason('Camera preview active — ready to stream')
    } catch (err) {
      clearPreview()
      const msg = err?.message || 'Camera access was blocked or failed.'
      setCameraPermissionError(msg)
      addToast(msg, 'error')
    } finally {
      setEnablingCamera(false)
    }
  }

  const handleStartStreaming = async () => {
    if (!selectedCamera || !previewStreamRef.current) return
    setStreamError('')
    setStatusReason('')

    const ctrl = new MobilePublisherController({
      cameraId: selectedCamera.id,
      facingMode,
      maxWidth: effWidth,
      maxHeight: effHeight,
      maxFramerate: maxFps,
      maxBitrate: effBitrate,
      iceServers: mobileConfig?.ice_servers || [],
      onStateChange: (update) => {
        if (update.state) setStreamState(update.state)
        if (update.sessionId !== undefined) setSessionId(update.sessionId)
        if (update.summary) setTelemetry(update.summary)
        if (update.senderStats) setSenderStats(update.senderStats)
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
      const { stream } = await ctrl.start(previewStreamRef.current)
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
    setSenderStats(null)
    setSessionId(null)
    reload()
    addToast('Mobile camera stream stopped.', 'info')
  }

  const handleToggleFacing = async () => {
    const nextFacing = facingMode === 'environment' ? 'user' : 'environment'
    setFacingMode(nextFacing)
    if (streamState !== 'idle' && controllerRef.current) {
      try {
        const nextStream = await acquireMobileVideoStream({
          facingMode: nextFacing,
          maxWidth: effWidth,
          maxHeight: effHeight,
          maxFps,
        })
        const replaced = await controllerRef.current.replaceVideoTrack(nextStream)
        if (replaced) {
          previewStreamRef.current = nextStream
          if (videoRef.current) {
            videoRef.current.srcObject = nextStream
            const p = videoRef.current.play?.()
            if (p && typeof p.catch === 'function') p.catch(() => {})
          }
          addToast('Switched camera without dropping stream.', 'success')
          return
        }
        stopMediaStreamTracks(nextStream)
      } catch {
        // Fall through to full stop & re-acquire
      }
      addToast('Switching camera: stopping current stream first...', 'info')
      await handleStopStreaming()
      return
    }
    if (cameraTrackActive) {
      await handleEnableCamera(nextFacing)
    }
  }

  const handleRefreshAll = async () => {
    await Promise.all([reload(), loadServerConfig()])
  }

  if (loading && !cameras) return <LoadingSpinner label="Loading your assigned mobile cameras..." />
  if (error) return <ErrorState message={error} onRetry={handleRefreshAll} />

  const isBusy = streamState !== 'idle'
  const inUseByAnother =
    !isBusy &&
    selectedCamera?.stream &&
    ['connecting', 'connected', 'reconnecting'].includes(selectedCamera.stream.state)

  const stunCount = (mobileConfig?.ice_servers || []).length
  const maxW = mobileConfig?.max_width || 640
  const maxH = mobileConfig?.max_height || 480
  const maxFps = mobileConfig?.max_fps || 15
  const hdW = mobileConfig?.hd_max_width || maxW
  const hdH = mobileConfig?.hd_max_height || maxH
  const hdBitrate = mobileConfig?.hd_max_bitrate_bps || mobileConfig?.max_bitrate_bps || 2_000_000
  const effWidth =
    qualityPreset === 'low_480'
      ? Math.min(640, maxW)
      : qualityPreset === 'balanced_720'
        ? Math.min(1280, hdW)
        : hdW
  const effHeight =
    qualityPreset === 'low_480'
      ? Math.min(480, maxH)
      : qualityPreset === 'balanced_720'
        ? Math.min(720, hdH)
        : hdH
  const effBitrate =
    qualityPreset === 'low_480'
      ? 900_000
      : qualityPreset === 'balanced_720'
        ? mobileConfig?.max_bitrate_bps || 2_000_000
        : hdBitrate

  const readinessItems = [
    {
      id: 'auth',
      label: '1. Staff Authentication',
      status: user?.username ? 'pass' : 'fail',
      detail: user?.username ? `Signed in as ${user.username} (${user.role})` : 'Sign in required.',
    },
    {
      id: 'https',
      label: '2. HTTPS / Secure Context',
      status: secureContextOk ? 'pass' : 'fail',
      detail: secureContextOk
        ? 'Browser origin supports secure camera capture.'
        : 'Plain HTTP LAN origin detected. Open https://<server-ip>:5173/mobile-camera.',
    },
    {
      id: 'camera_api',
      label: '3. Camera Capture API',
      status: secureMediaAvailable ? 'pass' : 'fail',
      detail: secureMediaAvailable
        ? 'navigator.mediaDevices.getUserMedia is available.'
        : 'Camera capture API unavailable in this browser context.',
    },
    {
      id: 'browser_webrtc',
      label: '4. Browser WebRTC Support',
      status: browserWebRtcSupported ? 'pass' : 'fail',
      detail: browserWebRtcSupported
        ? 'RTCPeerConnection supported (video-only H.264/VP8).'
        : 'WebRTC RTCPeerConnection missing in this browser.',
    },
    {
      id: 'server_webrtc',
      label: '5. Server WebRTC Gateway',
      status: webrtcUnavailable ? 'fail' : configLoaded ? 'pass' : 'pending',
      detail: webrtcUnavailable
        ? webrtcUnavailableDetail || 'Server aiortc gateway unavailable.'
        : configLoaded
          ? `Ready (${maxW}x${maxH} @ ${maxFps} fps max, video-only).`
          : 'Checking server WebRTC availability...',
    },
    {
      id: 'assigned_camera',
      label: '6. Assigned Mobile Camera',
      status: !selectedCamera ? 'fail' : cameraMismatch ? 'warn' : 'pass',
      detail: !selectedCamera
        ? 'No enabled MOBILE+LIVE camera is assigned to this account.'
        : cameraMismatch
          ? `Requested '${preselectCode}' was not found; showing ${selectedCamera.camera_id}.`
          : `${selectedCamera.camera_id} (${selectedCamera.location?.path || 'Assigned'})`,
    },
    {
      id: 'channel_free',
      label: '7. Channel Availability',
      status: !selectedCamera ? 'pending' : inUseByAnother ? 'fail' : 'pass',
      detail: inUseByAnother
        ? `Currently held by @${selectedCamera.stream.operator_username}.`
        : 'Single-publisher slot is available.',
    },
    {
      id: 'video_track',
      label: '8. Live Camera Video Track',
      status: cameraTrackActive ? 'pass' : cameraPermissionError ? 'fail' : 'pending',
      detail: cameraTrackActive
        ? cameraTrackInfo || 'Camera video track active'
        : cameraPermissionError || 'Click Enable Camera to preview and confirm a live video track.',
    },
    {
      id: 'ice_config',
      label: '9. ICE / LAN Candidates',
      status: configLoaded ? 'pass' : 'pending',
      detail:
        stunCount > 0
          ? `${stunCount} STUN server group(s) configured.`
          : 'Host-only LAN mode active (phone and server must be on the same Wi-Fi/LAN).',
    },
  ]

  const allRequiredChecksPass =
    Boolean(user?.username) &&
    secureContextOk &&
    secureMediaAvailable &&
    browserWebRtcSupported &&
    !webrtcUnavailable &&
    Boolean(selectedCamera) &&
    !inUseByAnother &&
    cameraTrackActive

  const canEnableCamera =
    !isBusy &&
    !enablingCamera &&
    secureContextOk &&
    secureMediaAvailable &&
    browserWebRtcSupported &&
    !webrtcUnavailable &&
    Boolean(selectedCamera) &&
    !inUseByAnother

  const showVideoElement = isBusy || cameraTrackActive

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

      {(!secureMediaAvailable || !secureContextOk) && (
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

      {cameraMismatch && (
        <div
          role="alert"
          data-testid="mobile-camera-mismatch-banner"
          className="rounded-xl border border-amber-300 bg-amber-50 p-3.5 text-xs text-amber-950 flex items-start gap-2.5"
        >
          <AlertTriangle className="h-4 w-4 text-amber-700 shrink-0 mt-0.5" />
          <div>
            <p className="font-semibold">Requested camera &ldquo;{preselectCode}&rdquo; not available</p>
            <p className="text-amber-900">
              It may not be assigned to your account or is disabled. Showing{' '}
              <span className="font-mono font-semibold">{selectedCamera?.camera_id || 'none'}</span> instead, or ask an
              administrator to assign your operator account.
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
            onClick={handleRefreshAll}
            disabled={isBusy}
            className="inline-flex min-h-[44px] items-center gap-1.5 rounded-lg border border-slate-300 bg-white px-3 py-2 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50"
          >
            <RefreshCw className="h-4 w-4" />
            Refresh
          </button>
        </div>

        {/* 9-item Pre-Stream Readiness Checklist */}
        <div
          data-testid="mobile-readiness-checklist"
          className="rounded-xl border border-slate-200 bg-slate-50 p-3 space-y-2"
        >
          <p className="text-xs font-semibold uppercase tracking-wide text-slate-600">
            Stream Readiness Checklist (9 Checks)
          </p>
          <div className="grid grid-cols-1 gap-1.5">
            {readinessItems.map((item) => (
              <div
                key={item.id}
                data-testid={`readiness-item-${item.id}`}
                data-status={item.status}
                className="flex items-start justify-between gap-2 rounded-lg bg-white px-2.5 py-1.5 border border-slate-200/80 text-xs"
              >
                <div className="min-w-0">
                  <p className="font-semibold text-slate-800">{item.label}</p>
                  <p className="text-[11px] text-slate-500">{item.detail}</p>
                </div>
                <div className="shrink-0 pt-0.5">
                  <ChecklistBadge status={item.status} />
                </div>
              </div>
            ))}
          </div>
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
                  <p className="text-slate-500">
                    Target cap: {effWidth}×{effHeight} @ {maxFps} fps • Video only
                  </p>
                </div>
                <div className="flex flex-wrap items-center gap-2">
                  <div
                    role="group"
                    aria-label="Stream video quality"
                    className="inline-flex rounded-lg border border-slate-300 bg-white p-0.5 text-[11px] font-semibold"
                  >
                    {[
                      { id: 'auto', label: hdW >= 1920 ? '1080p Auto' : 'Auto' },
                      { id: 'balanced_720', label: '720p' },
                      { id: 'low_480', label: '480p' },
                    ].map((opt) => (
                      <button
                        key={opt.id}
                        type="button"
                        disabled={isBusy}
                        aria-pressed={qualityPreset === opt.id}
                        onClick={() => setQualityPreset(opt.id)}
                        className={`rounded-md px-2 py-1 transition-colors disabled:opacity-50 ${
                          qualityPreset === opt.id
                            ? 'bg-sky-600 text-white'
                            : 'text-slate-700 hover:bg-slate-100'
                        }`}
                      >
                        {opt.label}
                      </button>
                    ))}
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

            {(streamError || cameraPermissionError) && (
              <div role="alert" className="rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-700">
                {streamError || cameraPermissionError}
              </div>
            )}

            {statusReason && !streamError && !cameraPermissionError && (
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
                data-testid="mobile-preview-video"
                className={`h-full w-full object-cover ${showVideoElement ? 'block' : 'hidden'}`}
              />
              {!showVideoElement && (
                <div className="flex flex-col items-center gap-2 px-4 text-center text-slate-400">
                  <VideoOff className="h-8 w-8 text-slate-500" />
                  <p className="text-sm font-medium text-slate-200">Camera stopped</p>
                  <p className="text-xs">
                    Step 1: Press Enable Camera to grant permission and confirm preview. Step 2: Press Start Streaming.
                  </p>
                </div>
              )}

              {!isBusy && cameraTrackActive && (
                <span className="absolute top-3 left-3 inline-flex items-center gap-1.5 rounded-full bg-amber-500 px-2.5 py-1 text-xs font-bold text-slate-950 shadow">
                  PREVIEW READY
                </span>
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
              <div className="space-y-2 rounded-lg border border-slate-200 bg-slate-50 p-2.5 text-center text-xs">
                <div className="grid grid-cols-3 gap-2">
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
                {(senderStats?.encodedFps != null || senderStats?.width) && (
                  <p className="text-[11px] font-mono text-slate-500">
                    Outbound WebRTC:{' '}
                    {senderStats.width && senderStats.height ? `${senderStats.width}x${senderStats.height}` : '--'}
                    {senderStats.encodedFps != null ? ` @ ${Number(senderStats.encodedFps).toFixed(1)} encoded fps` : ''}
                    {senderStats.bitrateKbps != null ? ` • ${senderStats.bitrateKbps} kbps` : ''}
                    {senderStats.rttMs != null ? ` • RTT ${senderStats.rttMs} ms` : ''}
                  </p>
                )}
              </div>
            )}

            {/* Touch-friendly Action Controls (>= 48px height) */}
            <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-3">
              <button
                type="button"
                onClick={handleToggleFacing}
                className="inline-flex min-h-[48px] items-center justify-center gap-2 rounded-xl border border-slate-300 bg-white px-3 py-2.5 text-xs sm:text-sm font-semibold text-slate-800 hover:bg-slate-50"
              >
                <SwitchCamera className="h-4 w-4 text-slate-600" />
                {facingMode === 'environment' ? 'Back Camera (Env)' : 'Front Camera (User)'}
              </button>

              {!isBusy && (
                <button
                  type="button"
                  onClick={() => handleEnableCamera(facingMode)}
                  disabled={!canEnableCamera}
                  data-testid="mobile-enable-camera-btn"
                  className={`inline-flex min-h-[48px] items-center justify-center gap-2 rounded-xl px-3 py-2.5 text-xs sm:text-sm font-bold disabled:cursor-not-allowed disabled:opacity-50 ${
                    cameraTrackActive
                      ? 'border border-emerald-300 bg-emerald-50 text-emerald-800 hover:bg-emerald-100'
                      : 'bg-slate-900 text-white hover:bg-slate-800'
                  }`}
                >
                  {enablingCamera ? <Loader2 className="h-4 w-4 animate-spin" /> : <Camera className="h-4 w-4" />}
                  {cameraTrackActive ? 'Re-check Camera' : 'Enable Camera'}
                </button>
              )}

              {!isBusy ? (
                <button
                  type="button"
                  onClick={handleStartStreaming}
                  disabled={!allRequiredChecksPass}
                  className="inline-flex min-h-[48px] items-center justify-center gap-2 rounded-xl bg-sky-600 px-3 py-2.5 text-xs sm:text-sm font-bold text-white hover:bg-sky-700 disabled:cursor-not-allowed disabled:opacity-50"
                >
                  <Video className="h-4 w-4" />
                  Start Streaming
                </button>
              ) : (
                <button
                  type="button"
                  onClick={handleStopStreaming}
                  className="sm:col-span-2 inline-flex min-h-[48px] items-center justify-center gap-2 rounded-xl bg-red-600 px-4 py-2.5 text-sm font-bold text-white hover:bg-red-700"
                >
                  <Square className="h-4 w-4" />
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
        <span>Mobile camera video is streamed live over WebRTC to FastAPI (aiortc) for frame analysis only.</span>
      </div>
    </div>
  )
}
