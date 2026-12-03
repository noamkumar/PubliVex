import { useEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import QRCode from 'qrcode'
import {
  AlertTriangle,
  Check,
  Copy,
  Film,
  Loader2,
  QrCode,
  Rocket,
  Smartphone,
  Trash2,
  Upload,
} from 'lucide-react'
import {
  clearDemoQuickVideo,
  startDemoQuickPhone,
  startDemoQuickVideo,
} from '../services/api'
import { StatusBadge } from './StatusBadge'

const ACCEPTED_VIDEO_ACCEPT = '.mp4,.avi,.mkv,.mov'

export function QuickStartPanel({
  demoStatus = null,
  enrolledCount = 0,
  canOperate = true,
  onQuickSourceReady = null,
  onRefreshDashboard = null,
}) {
  const [activeMode, setActiveMode] = useState('video') // 'video' | 'phone'
  const [dragOver, setDragOver] = useState(false)
  const [uploading, setUploading] = useState(false)
  const [uploadPct, setUploadPct] = useState(0)
  const [videoError, setVideoError] = useState('')
  const [clearing, setClearing] = useState(false)

  const [phoneBusy, setPhoneBusy] = useState(false)
  const [phoneError, setPhoneError] = useState('')
  const [phoneResult, setPhoneResult] = useState(null)
  const [qrEntry, setQrEntry] = useState({ url: '', dataUrl: '' })
  const [copiedUrl, setCopiedUrl] = useState('')

  const fileInputRef = useRef(null)

  const quickVideoCam = demoStatus?.quick_video_camera || null
  const quickVideoProc = demoStatus?.quick_video_processing || quickVideoCam?.processing || null
  const quickPhoneCam = demoStatus?.quick_phone_camera || null
  const quickPhoneProc = demoStatus?.quick_phone_processing || quickPhoneCam?.processing || null

  const effectivePhoneUrls = phoneResult?.urls || demoStatus?.phone_urls || []
  const effectiveQrUrl = phoneResult?.qr_url || demoStatus?.phone_qr_url || ''
  const effectiveHttpsNote = phoneResult?.https_note ?? demoStatus?.https_note ?? null
  const effectiveEnrolledCount = Number(demoStatus?.enrolled_person_count ?? enrolledCount ?? 0)
  const qrDataUrl = effectiveQrUrl && qrEntry.url === effectiveQrUrl ? qrEntry.dataUrl : ''

  useEffect(() => {
    if (!effectiveQrUrl) {
      return undefined
    }
    let cancelled = false
    QRCode.toDataURL(effectiveQrUrl, { width: 176, margin: 1 })
      .then((url) => {
        if (!cancelled) setQrEntry({ url: effectiveQrUrl, dataUrl: url })
      })
      .catch(() => {
        if (!cancelled) setQrEntry({ url: effectiveQrUrl, dataUrl: '' })
      })
    return () => {
      cancelled = true
    }
  }, [effectiveQrUrl])

  const handleVideoFile = async (file) => {
    if (!file || uploading) return
    setVideoError('')
    setUploading(true)
    setUploadPct(0)
    try {
      const res = await startDemoQuickVideo({
        file,
        onProgress: (pct) => setUploadPct(pct),
      })
      onQuickSourceReady?.(res?.camera_code || 'DEMO-VIDEO')
      await onRefreshDashboard?.()
    } catch (err) {
      setVideoError(err?.message || 'Unable to upload and analyse this video file.')
    } finally {
      setUploading(false)
    }
  }

  const handleClearVideo = async () => {
    setVideoError('')
    setClearing(true)
    try {
      await clearDemoQuickVideo()
      await onRefreshDashboard?.()
    } catch (err) {
      setVideoError(err?.message || 'Unable to clear demo video.')
    } finally {
      setClearing(false)
    }
  }

  const handlePreparePhone = async () => {
    setPhoneError('')
    setPhoneBusy(true)
    try {
      const res = await startDemoQuickPhone()
      setPhoneResult(res)
      onQuickSourceReady?.(res?.camera_code || 'DEMO-PHONE')
      await onRefreshDashboard?.()
    } catch (err) {
      setPhoneError(err?.message || 'Unable to start mobile demo channel.')
    } finally {
      setPhoneBusy(false)
    }
  }

  const handleCopyUrl = async (urlStr) => {
    try {
      await navigator.clipboard.writeText(urlStr)
      setCopiedUrl(urlStr)
      window.setTimeout(() => setCopiedUrl(''), 1800)
    } catch {
      // Ignore clipboard permission failures cleanly
    }
  }

  return (
    <section
      data-testid="quick-start-card"
      className="rounded-xl border border-sky-200 bg-gradient-to-br from-sky-50/80 via-white to-white p-4 shadow-sm space-y-4"
    >
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-start gap-2.5">
          <div className="rounded-lg bg-sky-600 p-2 text-white shrink-0">
            <Rocket className="h-4 w-4" />
          </div>
          <div>
            <h2 className="text-base font-semibold text-slate-900">Quick Start Demo</h2>
            <p className="text-xs text-slate-600">
              Start seeing live face boxes and machine-matched names in seconds from a local video file or a phone camera.
            </p>
          </div>
        </div>

        <div className="flex items-center gap-1 rounded-lg border border-slate-200 bg-white p-1" role="tablist">
          <button
            type="button"
            role="tab"
            aria-selected={activeMode === 'video'}
            onClick={() => setActiveMode('video')}
            className={`inline-flex items-center gap-1.5 rounded-md px-3 py-1.5 text-xs font-semibold transition-colors ${
              activeMode === 'video' ? 'bg-sky-600 text-white' : 'text-slate-700 hover:bg-slate-100'
            }`}
          >
            <Film className="h-3.5 w-3.5" />
            Local Video
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={activeMode === 'phone'}
            onClick={() => setActiveMode('phone')}
            className={`inline-flex items-center gap-1.5 rounded-md px-3 py-1.5 text-xs font-semibold transition-colors ${
              activeMode === 'phone' ? 'bg-sky-600 text-white' : 'text-slate-700 hover:bg-slate-100'
            }`}
          >
            <Smartphone className="h-3.5 w-3.5" />
            Connect Phone
          </button>
        </div>
      </div>

      {effectiveEnrolledCount === 0 && (
        <div
          data-testid="quick-start-no-enrolled-warning"
          className="rounded-lg border border-amber-300 bg-amber-50 px-3 py-2 text-xs text-amber-950 flex flex-wrap items-center justify-between gap-2"
        >
          <span className="flex items-center gap-1.5 font-medium">
            <AlertTriangle className="h-4 w-4 text-amber-700 shrink-0" />
            No enrolled faces yet — boxes will appear as &ldquo;No match&rdquo; until you register a person.
          </span>
          <Link to="/register" className="font-semibold text-sky-700 hover:underline">
            Register a face
          </Link>
        </div>
      )}

      {!canOperate && (
        <p className="text-xs text-slate-600">
          Your account has restricted camera access; ask an administrator to start Quick Start demo sources.
        </p>
      )}

      {activeMode === 'video' ? (
        <div className="space-y-3">
          <div
            onDragOver={(e) => {
              e.preventDefault()
              setDragOver(true)
            }}
            onDragLeave={() => setDragOver(false)}
            onDrop={(e) => {
              e.preventDefault()
              setDragOver(false)
              const dropped = e.dataTransfer?.files?.[0]
              if (dropped) handleVideoFile(dropped)
            }}
            className={`rounded-xl border-2 border-dashed p-5 text-center transition-colors ${
              dragOver ? 'border-sky-500 bg-sky-50' : 'border-slate-300 bg-white'
            }`}
          >
            <input
              ref={fileInputRef}
              type="file"
              data-testid="quick-video-input"
              accept={ACCEPTED_VIDEO_ACCEPT}
              className="hidden"
              onChange={(e) => {
                const picked = e.target.files?.[0]
                if (picked) handleVideoFile(picked)
                e.target.value = ''
              }}
            />

            {uploading ? (
              <div className="space-y-2">
                <Loader2 className="h-6 w-6 animate-spin text-sky-600 mx-auto" />
                <p className="text-xs font-semibold text-slate-800">
                  Uploading &amp; starting demo analysis... {uploadPct}%
                </p>
              </div>
            ) : (
              <div className="space-y-2">
                <Upload className="h-6 w-6 text-sky-600 mx-auto" />
                <p className="text-xs font-medium text-slate-700">
                  Drag &amp; drop a video clip (MP4, MOV, AVI, MKV) or choose a file to start synced analysis immediately.
                </p>
                <div className="flex flex-wrap items-center justify-center gap-2 pt-1">
                  <button
                    type="button"
                    disabled={!canOperate || uploading}
                    onClick={() => fileInputRef.current?.click()}
                    data-testid="quick-video-choose-btn"
                    className="inline-flex items-center gap-1.5 rounded-lg bg-sky-600 px-3.5 py-1.5 text-xs font-semibold text-white hover:bg-sky-700 disabled:opacity-50"
                  >
                    <Upload className="h-3.5 w-3.5" />
                    {quickVideoCam?.is_enabled ? 'Replace demo video' : 'Choose video file'}
                  </button>
                  {quickVideoCam && (quickVideoCam.is_enabled || quickVideoCam.source?.media) && (
                    <button
                      type="button"
                      disabled={!canOperate || clearing}
                      onClick={handleClearVideo}
                      data-testid="quick-video-clear-btn"
                      className="inline-flex items-center gap-1.5 rounded-lg border border-red-300 bg-red-50 px-3 py-1.5 text-xs font-semibold text-red-800 hover:bg-red-100 disabled:opacity-50"
                    >
                      <Trash2 className="h-3.5 w-3.5" />
                      {clearing ? 'Deleting...' : 'Delete demo video'}
                    </button>
                  )}
                </div>
              </div>
            )}
          </div>

          {videoError && (
            <div role="alert" className="rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-800">
              {videoError}
            </div>
          )}

          {quickVideoCam?.is_enabled && (
            <div className="rounded-lg border border-slate-200 bg-white px-3 py-2 text-xs flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-2">
                <span className="font-mono font-bold text-slate-900">{quickVideoCam.camera_id}</span>
                <StatusBadge status={quickVideoProc?.state || quickVideoCam.status} />
                {quickVideoCam.source?.media?.original_filename && (
                  <span className="text-slate-600 truncate max-w-[220px]">
                    {quickVideoCam.source.media.original_filename}
                  </span>
                )}
              </div>
              <span className="text-slate-500">Shown in Panel 1 below with synced boxes</span>
            </div>
          )}
        </div>
      ) : (
        <div className="rounded-xl border border-slate-200 bg-white p-4 space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <p className="text-sm font-semibold text-slate-900 flex items-center gap-1.5">
                <QrCode className="h-4 w-4 text-sky-600" />
                Live Phone Camera (DEMO-PHONE)
              </p>
              <p className="text-xs text-slate-600">
                Put DEMO-PHONE in waiting state, open the QR URL on your phone, sign in with a staff account, and tap Start Streaming.
              </p>
            </div>
            <button
              type="button"
              disabled={!canOperate || phoneBusy}
              onClick={handlePreparePhone}
              data-testid="quick-phone-btn"
              className="inline-flex items-center gap-1.5 rounded-lg bg-sky-600 px-3.5 py-1.5 text-xs font-semibold text-white hover:bg-sky-700 disabled:opacity-50"
            >
              {phoneBusy ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Smartphone className="h-3.5 w-3.5" />}
              {quickPhoneProc?.state === 'waiting_for_source' || quickPhoneProc?.state === 'running'
                ? 'Refresh Phone Link'
                : 'Prepare Phone Camera'}
            </button>
          </div>

          {phoneError && (
            <div role="alert" className="rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-800">
              {phoneError}
            </div>
          )}

          {quickPhoneCam && (
            <div className="flex flex-wrap items-center gap-2 text-xs">
              <span className="font-mono font-bold text-slate-900">DEMO-PHONE</span>
              <StatusBadge status={quickPhoneProc?.state || quickPhoneCam.status} />
              <span className="text-slate-600">
                {quickPhoneProc?.state === 'waiting_for_source'
                  ? 'Waiting for phone to open link and tap Start Streaming...'
                  : quickPhoneProc?.state === 'running'
                    ? 'Streaming & analysing live frames'
                    : 'Configured'}
              </span>
            </div>
          )}

          {effectiveQrUrl && (
            <div className="grid grid-cols-1 gap-4 sm:grid-cols-[auto_1fr] items-start pt-1 border-t border-slate-100">
              <div className="rounded-lg border border-slate-200 bg-slate-50 p-2 text-center">
                {qrDataUrl ? (
                  <img
                    src={qrDataUrl}
                    alt="QR code for mobile camera stream page"
                    data-testid="quick-phone-qr"
                    className="h-36 w-36 object-contain mx-auto"
                  />
                ) : (
                  <div className="h-36 w-36 flex items-center justify-center text-xs text-slate-500">
                    Generating QR...
                  </div>
                )}
                <p className="mt-1 text-[10px] text-slate-500">Scan on same Wi-Fi LAN</p>
              </div>

              <div className="space-y-2 text-xs min-w-0">
                <p className="font-semibold text-slate-800">Phone URLs (requires staff login on phone):</p>
                <div className="space-y-1.5">
                  {effectivePhoneUrls.map((item) => (
                    <div
                      key={item.url}
                      className="flex items-center justify-between gap-2 rounded-lg border border-slate-200 bg-slate-50 px-2.5 py-1.5"
                    >
                      <div className="min-w-0">
                        <p className="text-[11px] font-semibold text-slate-700">{item.label}</p>
                        <p className="font-mono text-[11px] text-sky-800 truncate">{item.url}</p>
                      </div>
                      <button
                        type="button"
                        onClick={() => handleCopyUrl(item.url)}
                        className="inline-flex items-center gap-1 rounded border border-slate-300 bg-white px-2 py-1 text-[11px] font-medium text-slate-700 hover:bg-slate-100 shrink-0"
                      >
                        {copiedUrl === item.url ? <Check className="h-3 w-3 text-emerald-600" /> : <Copy className="h-3 w-3" />}
                        {copiedUrl === item.url ? 'Copied' : 'Copy'}
                      </button>
                    </div>
                  ))}
                </div>
                {effectiveHttpsNote && (
                  <p className="rounded-lg border border-amber-200 bg-amber-50 px-2.5 py-1.5 text-[11px] text-amber-950">
                    {effectiveHttpsNote}
                  </p>
                )}
              </div>
            </div>
          )}
        </div>
      )}
    </section>
  )
}
