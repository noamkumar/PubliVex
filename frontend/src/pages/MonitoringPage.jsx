import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { MonitorPlay, Wifi, WifiOff } from 'lucide-react'
import { CameraPlayer } from '../components/CameraPlayer'
import { DemoBadge } from '../components/DemoBadge'
import { EmptyState } from '../components/EmptyState'
import { ErrorState } from '../components/ErrorState'
import { LoadingSpinner } from '../components/LoadingSpinner'
import { useAsyncData } from '../hooks/useAsyncData'
import { useStreamStatus } from '../hooks/useStreamStatus'
import { getCameras, getSystemHealth } from '../services/api'
import { MAX_MONITORED_CAMERAS } from '../utils/validators'

export function MonitoringPage() {
  const fetcher = useCallback(() => getCameras(), [])
  const { data: cameras, loading, error, reload } = useAsyncData(fetcher)
  const { streamStates, wsConnected } = useStreamStatus(true)

  const [panelOverrides, setPanelOverrides] = useState([undefined, undefined, undefined, undefined])
  const [localFiles, setLocalFiles] = useState([null, null, null, null])
  const [webrtcUnavailable, setWebrtcUnavailable] = useState(false)
  const createdUrlsRef = useRef(new Set())

  useEffect(() => {
    let cancelled = false
    Promise.resolve()
      .then(() => getSystemHealth())
      .then((health) => {
        if (!cancelled && health?.mobile_gateway?.aiortc_importable === false) {
          setWebrtcUnavailable(true)
        }
      })
      .catch(() => {})
    return () => {
      cancelled = true
    }
  }, [])

  useEffect(() => {
    const urls = createdUrlsRef.current
    return () => {
      for (const url of urls) {
        URL.revokeObjectURL(url)
      }
      urls.clear()
    }
  }, [])

  const mergedCameras = useMemo(() => {
    return (cameras || []).map((cam) => {
      const live = streamStates[cam.id]
      if (!live) return cam
      return {
        ...cam,
        status: live.status || cam.status,
        stream: live.stream || cam.stream,
        processing: live.processing || cam.processing,
      }
    })
  }, [cameras, streamStates])

  if (loading) return <LoadingSpinner label="Loading registered cameras..." />
  if (error) return <ErrorState message={error} onRetry={reload} />

  const enabledCameras = mergedCameras.filter((c) => c.is_enabled).slice(0, MAX_MONITORED_CAMERAS)
  const panelCameraIds = [0, 1, 2, 3].map((idx) =>
    panelOverrides[idx] !== undefined ? panelOverrides[idx] : enabledCameras[idx]?.camera_id || '',
  )
  const activeCount = [0, 1, 2, 3].filter((idx) => Boolean(panelCameraIds[idx] || localFiles[idx])).length

  const handleSelectCamera = (panelIdx, cameraId) => {
    setPanelOverrides((prev) => prev.map((val, idx) => (idx === panelIdx ? cameraId : val)))
  }

  const handleSelectLocalFile = (panelIdx, file) => {
    const objectUrl = URL.createObjectURL(file)
    createdUrlsRef.current.add(objectUrl)
    setLocalFiles((prev) => {
      const next = [...prev]
      if (next[panelIdx]?.url) {
        URL.revokeObjectURL(next[panelIdx].url)
        createdUrlsRef.current.delete(next[panelIdx].url)
      }
      next[panelIdx] = { name: file.name, url: objectUrl }
      return next
    })
  }

  const handleClearLocalFile = (panelIdx) => {
    setLocalFiles((prev) => {
      const next = [...prev]
      if (next[panelIdx]?.url) {
        URL.revokeObjectURL(next[panelIdx].url)
        createdUrlsRef.current.delete(next[panelIdx].url)
      }
      next[panelIdx] = null
      return next
    })
  }

  return (
    <div className="space-y-4">
      <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm flex flex-wrap items-center justify-between gap-3">
        <div>
          <div className="flex flex-wrap items-center gap-2">
            <MonitorPlay className="h-5 w-5 text-sky-600" />
            <h2 className="text-base font-semibold text-slate-900">Four-Panel Monitoring Grid</h2>
            <DemoBadge label="LOCAL SAMPLES SUPPORTED FOR IDLE SLOTS" />
          </div>
          <p className="mt-0.5 text-xs text-slate-500">
            Mobile LIVE streams use WebRTC; active CCTV and Recorded cameras stream normalized frames and face-analysis
            overlays over /ws/frames when face analysis is enabled.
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
          <div className="rounded-lg border border-slate-200 bg-slate-50 px-3 py-1.5 text-xs font-semibold text-slate-700">
            Simultaneous sources: {activeCount} / {MAX_MONITORED_CAMERAS} max
          </div>
        </div>
      </div>

      {enabledCameras.length === 0 && (
        <EmptyState
          title="No enabled cameras registered"
          description="Register and enable up to 4 cameras in Camera Management, or load a local MP4 sample for CCTV/recorded testing."
        />
      )}

      <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
        {[0, 1, 2, 3].map((idx) => (
          <CameraPlayer
            key={idx}
            panelNumber={idx + 1}
            enabledCameras={enabledCameras}
            selectedCameraId={panelCameraIds[idx]}
            onSelectCamera={(camId) => handleSelectCamera(idx, camId)}
            localFile={localFiles[idx]}
            onSelectLocalFile={(file) => handleSelectLocalFile(idx, file)}
            onClearLocalFile={() => handleClearLocalFile(idx)}
            onRefreshCameras={reload}
            webrtcUnavailable={webrtcUnavailable}
          />
        ))}
      </div>
    </div>
  )
}
