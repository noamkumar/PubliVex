import { useEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import {
  AlertTriangle,
  CheckCircle2,
  Clock,
  Crop,
  ExternalLink,
  Loader2,
  Play,
  ScanText,
  Square,
  Upload,
  X,
} from 'lucide-react'
import { StatusBadge } from './StatusBadge'
import { buildVideoStreamUrl, createVideoPlaybackTicket } from '../services/api'

const ACCEPTED_VIDEO_ACCEPT = '.mp4,.avi,.mkv,.mov'

const ROI_PRESETS = [
  { label: 'Top-Left', roi: { x: 0.0, y: 0.0, w: 0.5, h: 0.25 } },
  { label: 'Top-Right', roi: { x: 0.5, y: 0.0, w: 0.5, h: 0.25 } },
  { label: 'Bottom-Left', roi: { x: 0.0, y: 0.75, w: 0.5, h: 0.25 } },
  { label: 'Bottom-Right', roi: { x: 0.5, y: 0.75, w: 0.5, h: 0.25 } },
]

function formatDuration(secs) {
  if (secs === null || secs === undefined || !Number.isFinite(Number(secs))) return '--'
  const total = Math.max(0, Math.round(Number(secs)))
  const m = Math.floor(total / 60)
  const s = total % 60
  return m > 0 ? `${m}m ${s}s` : `${s}s`
}

function verdictMeta(ocrResult) {
  if (!ocrResult) return null
  if (ocrResult.ocr_available === false) {
    return { cls: 'border-red-200 bg-red-50 text-red-800', label: 'OCR Unavailable' }
  }
  const v = ocrResult.verdict
  if (v === 'verified') {
    return { cls: 'border-emerald-200 bg-emerald-50 text-emerald-900', label: 'Clock OK' }
  }
  if (v === 'ambiguous_date_format') {
    return { cls: 'border-amber-300 bg-amber-50 text-amber-950', label: 'Ambiguous Date Format' }
  }
  if (v === 'not_advancing' || v === 'inconsistent') {
    return { cls: 'border-amber-300 bg-amber-50 text-amber-950', label: v === 'not_advancing' ? 'Clock Frozen' : 'Clock Inconsistent' }
  }
  return { cls: 'border-slate-300 bg-slate-100 text-slate-800', label: 'No Clock Found' }
}

function OcrRoiSelector({ videoId, roi, onChangeRoi, onApply, busy }) {
  const boxRef = useRef(null)
  const [streamUrl, setStreamUrl] = useState('')
  const [dragStart, setDragStart] = useState(null)

  useEffect(() => {
    if (!videoId) return undefined
    let cancelled = false
    createVideoPlaybackTicket(videoId)
      .then((res) => {
        if (!cancelled && res?.ticket) {
          setStreamUrl(buildVideoStreamUrl(videoId, res.ticket))
        }
      })
      .catch(() => {})
    return () => {
      cancelled = true
    }
  }, [videoId])

  const pointNorm = (clientX, clientY) => {
    const rect = boxRef.current?.getBoundingClientRect()
    if (!rect || rect.width <= 0 || rect.height <= 0) return { x: 0, y: 0 }
    return {
      x: Math.max(0, Math.min(1, (clientX - rect.left) / rect.width)),
      y: Math.max(0, Math.min(1, (clientY - rect.top) / rect.height)),
    }
  }

  const handlePointerDown = (e) => {
    const pt = pointNorm(e.clientX, e.clientY)
    setDragStart(pt)
    onChangeRoi({ x: pt.x, y: pt.y, w: 0.04, h: 0.04 })
  }

  const handlePointerMove = (e) => {
    if (!dragStart) return
    const cur = pointNorm(e.clientX, e.clientY)
    const x = Math.min(dragStart.x, cur.x)
    const y = Math.min(dragStart.y, cur.y)
    const w = Math.max(0.04, Math.abs(cur.x - dragStart.x))
    const h = Math.max(0.04, Math.abs(cur.y - dragStart.y))
    onChangeRoi({
      x: Number(x.toFixed(4)),
      y: Number(y.toFixed(4)),
      w: Number(Math.min(1 - x, w).toFixed(4)),
      h: Number(Math.min(1 - y, h).toFixed(4)),
    })
  }

  const handlePointerUp = () => {
    setDragStart(null)
  }

  const activeBox = roi || { x: 0.0, y: 0.0, w: 0.5, h: 0.25 }

  return (
    <div className="rounded-lg border border-slate-200 bg-white p-2.5 space-y-2 text-[11px]">
      <div className="flex flex-wrap items-center justify-between gap-1.5">
        <span className="font-semibold text-slate-800">Drag on frame to select clock region:</span>
        <div className="flex flex-wrap gap-1">
          {ROI_PRESETS.map((p) => (
            <button
              key={p.label}
              type="button"
              onClick={() => onChangeRoi(p.roi)}
              className="rounded border border-slate-300 bg-slate-50 px-1.5 py-0.5 text-[10px] font-medium text-slate-700 hover:bg-slate-100"
            >
              {p.label}
            </button>
          ))}
          <button
            type="button"
            onClick={() => onChangeRoi(null)}
            className="rounded border border-slate-300 bg-white px-1.5 py-0.5 text-[10px] font-medium text-slate-600 hover:bg-slate-50"
          >
            Auto
          </button>
        </div>
      </div>

      <div
        ref={boxRef}
        role="application"
        aria-label="OCR region selector canvas"
        data-testid={`ocr-roi-canvas-${videoId}`}
        onPointerDown={handlePointerDown}
        onPointerMove={handlePointerMove}
        onPointerUp={handlePointerUp}
        onPointerLeave={handlePointerUp}
        className="relative aspect-video w-full overflow-hidden rounded border border-slate-300 bg-slate-900 select-none cursor-crosshair"
      >
        {streamUrl ? (
          <video
            src={`${streamUrl}#t=0.5`}
            muted
            playsInline
            preload="metadata"
            className="pointer-events-none h-full w-full object-contain"
          />
        ) : (
          <div className="flex h-full w-full items-center justify-center text-[11px] text-slate-400">
            Video frame preview (drag box to place OCR region)
          </div>
        )}
        {roi && (
          <div
            data-testid={`ocr-roi-box-${videoId}`}
            style={{
              left: `${activeBox.x * 100}%`,
              top: `${activeBox.y * 100}%`,
              width: `${activeBox.w * 100}%`,
              height: `${activeBox.h * 100}%`,
            }}
            className="pointer-events-none absolute border-2 border-amber-400 bg-amber-400/20"
          />
        )}
      </div>

      <div className="flex flex-wrap items-center justify-between gap-2">
        <span className="font-mono text-[10px] text-slate-500">
          {roi
            ? `x=${roi.x.toFixed(2)}, y=${roi.y.toFixed(2)}, w=${roi.w.toFixed(2)}, h=${roi.h.toFixed(2)}`
            : 'Using automatic 4-corner discovery'}
        </span>
        <button
          type="button"
          disabled={busy}
          onClick={() => onApply(roi)}
          className="inline-flex items-center gap-1 rounded bg-sky-600 px-2.5 py-1 text-[11px] font-semibold text-white hover:bg-sky-700 disabled:opacity-50"
        >
          {busy ? <Loader2 className="h-3 w-3 animate-spin" /> : <ScanText className="h-3 w-3" />}
          Apply Box &amp; Re-check
        </button>
      </div>
    </div>
  )
}

export function VideoBatchSlotCard({
  slotNumber,
  slot,
  videos = [],
  cameras = [],
  tzOptions = [],
  activeSession = null,
  canControlProcessing = true,
  onUpdateSlot,
  onUploadFileToSlot,
  onDetectOcr,
  onStartSlot,
  onStopSlot,
  onClearSlot,
}) {
  const fileInputRef = useRef(null)
  const [showRoiEditor, setShowRoiEditor] = useState(false)

  const selectedVideo = videos.find((v) => Number(v.id) === Number(slot.videoId)) || null
  const isSlotActive = Boolean(
    activeSession && ['starting', 'running', 'reconnecting', 'waiting_for_source'].includes(activeSession.status),
  )
  const meta = selectedVideo?.metadata_json || {}
  const enabledCameras = cameras.filter((c) => c.is_enabled && !c.is_system)
  const vMeta = verdictMeta(slot.ocrResult)

  const sampled = Number(activeSession?.frames_sampled ?? 0)
  const analyzed = Number(activeSession?.frames_analyzed ?? 0)
  const estTotalFrames =
    selectedVideo?.duration_seconds > 0
      ? Math.max(1, Math.round(Number(selectedVideo.duration_seconds) * Number(slot.sampleFps || 3)))
      : null
  const progressPct =
    activeSession?.status === 'completed'
      ? 100
      : estTotalFrames
        ? Math.min(99, Math.round((sampled / estTotalFrames) * 100))
        : 0

  return (
    <article
      data-testid={`vp-slot-${slotNumber}`}
      className="rounded-xl border border-slate-200 bg-white p-3.5 shadow-sm space-y-3 text-xs flex flex-col justify-between"
    >
      <div className="space-y-3">
        {/* Slot Header */}
        <div className="flex items-center justify-between gap-2 border-b border-slate-100 pb-2">
          <div className="flex items-center gap-2">
            <span className="inline-flex h-5 w-5 items-center justify-center rounded bg-slate-900 text-[11px] font-bold text-white">
              {slotNumber}
            </span>
            <h3 className="text-sm font-semibold text-slate-900">Batch Slot {slotNumber}</h3>
            {activeSession?.status ? (
              <StatusBadge status={activeSession.status} />
            ) : (
              <span className="rounded bg-slate-100 px-2 py-0.5 text-[10px] font-semibold uppercase text-slate-600">
                {selectedVideo ? 'Ready' : 'Empty'}
              </span>
            )}
          </div>

          {selectedVideo && !isSlotActive && (
            <button
              type="button"
              onClick={onClearSlot}
              aria-label={`Clear slot ${slotNumber}`}
              className="rounded p-1 text-slate-400 hover:bg-slate-100 hover:text-slate-700"
            >
              <X className="h-3.5 w-3.5" />
            </button>
          )}
        </div>

        {/* Upload or Pick Video */}
        <div className="flex flex-wrap items-center gap-2">
          <input
            ref={fileInputRef}
            type="file"
            data-testid={`vp-slot-file-input-${slotNumber}`}
            accept={ACCEPTED_VIDEO_ACCEPT}
            className="hidden"
            onChange={(e) => {
              const f = e.target.files?.[0]
              if (f) onUploadFileToSlot(f)
              e.target.value = ''
            }}
          />
          <button
            type="button"
            disabled={!canControlProcessing || slot.uploading || isSlotActive}
            onClick={() => fileInputRef.current?.click()}
            data-testid={`vp-slot-upload-btn-${slotNumber}`}
            className="inline-flex items-center gap-1 rounded-lg border border-sky-300 bg-sky-50 px-2.5 py-1.5 text-xs font-semibold text-sky-900 hover:bg-sky-100 disabled:opacity-50 shrink-0"
          >
            {slot.uploading ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Upload className="h-3.5 w-3.5" />}
            {slot.uploading ? 'Uploading...' : 'Upload Clip'}
          </button>

          <select
            aria-label={`Slot ${slotNumber} video clip`}
            value={slot.videoId ? String(slot.videoId) : ''}
            disabled={!canControlProcessing || isSlotActive}
            onChange={(e) => {
              const vid = e.target.value ? Number(e.target.value) : null
              onUpdateSlot({ videoId: vid, ocrResult: null, ocrError: '', sessionId: '', error: '' })
              setShowRoiEditor(false)
            }}
            className="min-w-0 flex-1 rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 text-xs text-slate-800 disabled:opacity-50"
          >
            <option value="">-- Choose uploaded clip --</option>
            {videos.map((v) => (
              <option key={v.id} value={String(v.id)}>
                {v.title || v.original_filename} ({formatDuration(v.duration_seconds)})
              </option>
            ))}
          </select>
        </div>

        {selectedVideo && (
          <>
            {/* Metadata bar */}
            <div className="rounded-lg bg-slate-50 border border-slate-200 px-2.5 py-1.5 font-mono text-[11px] text-slate-700 flex flex-wrap items-center justify-between gap-2">
              <span className="truncate font-semibold">{selectedVideo.original_filename}</span>
              <span>
                {meta.width && meta.height ? `${meta.width}x${meta.height}` : '--'}
                {meta.fps ? ` • ${Number(meta.fps).toFixed(1)} fps` : ''}
                {` • ${formatDuration(selectedVideo.duration_seconds)}`}
              </span>
            </div>

            {/* Slot Configuration */}
            <div className="grid grid-cols-1 gap-2 sm:grid-cols-3">
              <label className="space-y-0.5">
                <span className="text-[11px] font-medium text-slate-600">Camera Tag</span>
                <select
                  aria-label={`Slot ${slotNumber} camera`}
                  value={slot.cameraId || ''}
                  disabled={isSlotActive}
                  onChange={(e) => onUpdateSlot({ cameraId: e.target.value })}
                  className="w-full rounded border border-slate-300 bg-white px-2 py-1 text-xs"
                >
                  <option value="">Offline video (no camera)</option>
                  {enabledCameras.map((c) => (
                    <option key={c.id} value={String(c.id)}>
                      {c.camera_id} — {c.name}
                    </option>
                  ))}
                </select>
              </label>

              <label className="space-y-0.5">
                <span className="text-[11px] font-medium text-slate-600">Speed &amp; Sample FPS</span>
                <div className="flex gap-1">
                  <select
                    aria-label={`Slot ${slotNumber} speed`}
                    value={slot.playbackSpeed}
                    disabled={isSlotActive}
                    onChange={(e) => onUpdateSlot({ playbackSpeed: e.target.value })}
                    className="w-1/2 rounded border border-slate-300 bg-white px-1.5 py-1 text-xs"
                  >
                    <option value="as_fast_as_possible">Max speed</option>
                    <option value="2">2x</option>
                    <option value="1">1x</option>
                  </select>
                  <select
                    aria-label={`Slot ${slotNumber} FPS`}
                    value={slot.sampleFps}
                    disabled={isSlotActive}
                    onChange={(e) => onUpdateSlot({ sampleFps: e.target.value })}
                    className="w-1/2 rounded border border-slate-300 bg-white px-1.5 py-1 text-xs"
                  >
                    <option value="1">1 fps</option>
                    <option value="2">2 fps</option>
                    <option value="3">3 fps</option>
                    <option value="5">5 fps</option>
                  </select>
                </div>
              </label>

              <label className="space-y-0.5">
                <span className="text-[11px] font-medium text-slate-600">Sensitivity Profile</span>
                <select
                  aria-label={`Slot ${slotNumber} sensitivity profile`}
                  data-testid={`vp-slot-profile-${slotNumber}`}
                  value={slot.matchProfile || ''}
                  disabled={isSlotActive}
                  onChange={(e) => onUpdateSlot({ matchProfile: e.target.value })}
                  className="w-full rounded border border-slate-300 bg-white px-2 py-1 text-xs"
                >
                  <option value="">Server default</option>
                  <option value="strict">Strict</option>
                  <option value="balanced">Balanced (provisional)</option>
                  <option value="cctv_relaxed">Unclear CCTV Relaxed (provisional)</option>
                </select>
              </label>
            </div>

            {['balanced', 'cctv_relaxed'].includes(slot.matchProfile) && (
              <div className="rounded border border-amber-200 bg-amber-50 px-2.5 py-1.5 text-[11px] text-amber-950 flex items-start gap-1.5">
                <AlertTriangle className="h-3.5 w-3.5 text-amber-700 shrink-0 mt-0.5" />
                <span>
                  Threshold values are provisional estimates pending site calibration; lower thresholds increase false candidates on unclear footage.
                </span>
              </div>
            )}

            {/* OCR Time Confirmation Section */}
            <div
              data-testid={`vp-slot-ocr-panel-${slotNumber}`}
              className="rounded-lg border border-slate-200 bg-slate-50/80 p-2.5 space-y-2"
            >
              <div className="flex flex-wrap items-center justify-between gap-2">
                <span className="inline-flex items-center gap-1 font-semibold text-slate-800">
                  <Clock className="h-3.5 w-3.5 text-sky-600" />
                  On-Screen Clock (OCR)
                </span>
                <div className="flex flex-wrap items-center gap-1.5">
                  <button
                    type="button"
                    disabled={slot.ocrBusy || isSlotActive}
                    onClick={() => onDetectOcr(slot.ocrCustomRoi, slot.ocrDateFormat, slot.ocrTimezone)}
                    data-testid={`vp-slot-detect-ocr-${slotNumber}`}
                    className="inline-flex items-center gap-1 rounded border border-sky-300 bg-white px-2 py-1 text-[11px] font-semibold text-sky-800 hover:bg-sky-50 disabled:opacity-50"
                  >
                    {slot.ocrBusy ? <Loader2 className="h-3 w-3 animate-spin" /> : <ScanText className="h-3 w-3" />}
                    {slot.ocrBusy ? 'Reading clock...' : 'Detect on-screen clock'}
                  </button>
                  <button
                    type="button"
                    disabled={isSlotActive}
                    onClick={() => setShowRoiEditor((prev) => !prev)}
                    data-testid={`vp-slot-custom-roi-toggle-${slotNumber}`}
                    className="inline-flex items-center gap-1 rounded border border-slate-300 bg-white px-2 py-1 text-[11px] font-medium text-slate-700 hover:bg-slate-100"
                  >
                    <Crop className="h-3 w-3" />
                    {showRoiEditor ? 'Hide box' : 'Custom box'}
                  </button>
                </div>
              </div>

              {/* Date format, timezone, and Unknown fallback toggle */}
              <div className="grid grid-cols-1 gap-2 sm:grid-cols-3 text-[11px]">
                <label className="space-y-0.5">
                  <span className="text-slate-600">Date format</span>
                  <select
                    aria-label={`Slot ${slotNumber} OCR date format`}
                    value={slot.ocrDateFormat || 'auto'}
                    disabled={isSlotActive}
                    onChange={(e) => onUpdateSlot({ ocrDateFormat: e.target.value })}
                    className="w-full rounded border border-slate-300 bg-white px-1.5 py-1 text-xs"
                  >
                    <option value="auto">Auto detect</option>
                    <option value="MDY">MM/DD/YYYY (US)</option>
                    <option value="DMY">DD/MM/YYYY (INTL)</option>
                    <option value="YMD">YYYY-MM-DD (ISO)</option>
                  </select>
                </label>

                <label className="space-y-0.5">
                  <span className="text-slate-600">Camera clock timezone</span>
                  <select
                    aria-label={`Slot ${slotNumber} OCR timezone`}
                    value={slot.ocrTimezone || tzOptions[0] || 'UTC'}
                    disabled={isSlotActive}
                    onChange={(e) => onUpdateSlot({ ocrTimezone: e.target.value })}
                    className="w-full rounded border border-slate-300 bg-white px-1.5 py-1 text-xs"
                  >
                    {tzOptions.map((tz) => (
                      <option key={tz} value={tz}>
                        {tz}
                      </option>
                    ))}
                  </select>
                </label>

                <label className="flex items-end pb-1 gap-1.5 cursor-pointer font-medium text-slate-700">
                  <input
                    type="checkbox"
                    data-testid={`vp-slot-clock-mode-unknown-${slotNumber}`}
                    checked={slot.timeMode === 'unknown'}
                    disabled={isSlotActive}
                    onChange={(e) => onUpdateSlot({ timeMode: e.target.checked ? 'unknown' : 'auto_ocr' })}
                    className="rounded border-slate-300"
                  />
                  <span>Unknown clock (time unknown)</span>
                </label>
              </div>

              {showRoiEditor && (
                <OcrRoiSelector
                  videoId={selectedVideo.id}
                  roi={slot.ocrCustomRoi}
                  onChangeRoi={(nextRoi) => onUpdateSlot({ ocrCustomRoi: nextRoi })}
                  onApply={(roiToApply) => onDetectOcr(roiToApply, slot.ocrDateFormat, slot.ocrTimezone)}
                  busy={slot.ocrBusy}
                />
              )}

              {slot.ocrError && (
                <p className="rounded border border-red-200 bg-red-50 px-2 py-1 text-[11px] text-red-800">
                  {slot.ocrError}
                </p>
              )}

              {slot.ocrResult && (
                <div className={`rounded-lg border p-2 space-y-1.5 text-[11px] ${vMeta?.cls || ''}`}>
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span className="font-semibold inline-flex items-center gap-1" data-testid={`vp-slot-ocr-verdict-${slotNumber}`}>
                      {slot.ocrResult.verdict === 'verified' ? (
                        <CheckCircle2 className="h-3.5 w-3.5 text-emerald-700" />
                      ) : (
                        <AlertTriangle className="h-3.5 w-3.5" />
                      )}
                      {vMeta?.label}
                    </span>
                    <span className="font-mono text-[10px]">
                      {slot.ocrResult.elapsed_ms ? `${Math.round(slot.ocrResult.elapsed_ms)} ms` : ''}
                      {slot.ocrResult.detected_format ? ` • ${slot.ocrResult.detected_format}` : ''}
                    </span>
                  </div>
                  {slot.ocrResult.reason && <p>{slot.ocrResult.reason}</p>}

                  {slot.ocrResult.roi_preview_data_url && (
                    <div className="flex flex-wrap items-center gap-2 pt-0.5">
                      <img
                        src={slot.ocrResult.roi_preview_data_url}
                        alt="Cropped clock overlay preview"
                        data-testid={`vp-slot-ocr-preview-${slotNumber}`}
                        className="h-10 max-w-[180px] rounded border border-slate-300 bg-black object-contain"
                      />
                      {slot.ocrResult.base_utc && (
                        <span className="font-mono text-[10px]">
                          Fit base: {slot.ocrResult.base_utc}
                          {slot.ocrResult.slope != null ? ` (slope ${Number(slot.ocrResult.slope).toFixed(3)})` : ''}
                        </span>
                      )}
                    </div>
                  )}

                  {Array.isArray(slot.ocrResult.suggested_options) && slot.ocrResult.suggested_options.length > 0 && (
                    <div className="flex flex-wrap items-center gap-1.5 pt-1">
                      <span className="font-semibold">Confirm date order:</span>
                      {slot.ocrResult.suggested_options.map((opt) => (
                        <button
                          key={opt.format}
                          type="button"
                          onClick={() => {
                            onUpdateSlot({ ocrDateFormat: opt.format, timeMode: 'auto_ocr' })
                            onDetectOcr(slot.ocrCustomRoi, opt.format, slot.ocrTimezone)
                          }}
                          data-testid={`vp-slot-ocr-disambig-${slotNumber}-${opt.format}`}
                          className="rounded border border-amber-400 bg-white px-2 py-0.5 text-[11px] font-semibold text-amber-950 hover:bg-amber-100"
                        >
                          Use {opt.label} ({opt.example})
                        </button>
                      ))}
                    </div>
                  )}

                  {slot.ocrResult.verdict === 'not_found' && (
                    <button
                      type="button"
                      onClick={() => onUpdateSlot({ timeMode: 'unknown' })}
                      className="rounded border border-slate-300 bg-white px-2 py-0.5 text-[11px] font-medium text-slate-700 hover:bg-slate-50"
                    >
                      Fall back to time unknown
                    </button>
                  )}
                </div>
              )}
            </div>
          </>
        )}

        {slot.error && (
          <div role="alert" className="rounded border border-red-200 bg-red-50 px-2.5 py-1.5 text-[11px] text-red-800">
            {slot.error}
          </div>
        )}
      </div>

      {/* Slot Footer: Progress & Actions */}
      <div className="space-y-2 border-t border-slate-100 pt-2.5">
        {activeSession && (
          <div className="space-y-1">
            <div className="h-1.5 w-full overflow-hidden rounded-full bg-slate-200">
              <div
                className={`h-full transition-all ${
                  activeSession.status === 'failed'
                    ? 'bg-red-500'
                    : activeSession.status === 'completed'
                      ? 'bg-emerald-600'
                      : 'bg-sky-600'
                }`}
                style={{ width: `${progressPct}%` }}
              />
            </div>
            <div className="flex flex-wrap items-center justify-between text-[11px] font-mono text-slate-600">
              <span>
                Analysed {analyzed} / Sampled {sampled}
              </span>
              <span>Candidates: {activeSession.candidates_created ?? 0}</span>
            </div>
          </div>
        )}

        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            {isSlotActive ? (
              <button
                type="button"
                disabled={slot.busy}
                onClick={onStopSlot}
                data-testid={`vp-slot-stop-${slotNumber}`}
                className="inline-flex items-center gap-1 rounded-lg border border-red-300 bg-red-50 px-3 py-1.5 text-xs font-semibold text-red-800 hover:bg-red-100 disabled:opacity-50"
              >
                <Square className="h-3.5 w-3.5" />
                Stop
              </button>
            ) : (
              <button
                type="button"
                disabled={!canControlProcessing || !selectedVideo || slot.busy || slot.uploading}
                onClick={onStartSlot}
                data-testid={`vp-slot-start-${slotNumber}`}
                className="inline-flex items-center gap-1 rounded-lg bg-sky-600 px-3 py-1.5 text-xs font-semibold text-white hover:bg-sky-700 disabled:opacity-50"
              >
                {slot.busy ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Play className="h-3.5 w-3.5" />}
                Start
              </button>
            )}
          </div>

          {activeSession?.id && (
            <Link
              to={`/history?session_id=${activeSession.id}`}
              data-testid={`vp-slot-results-${slotNumber}`}
              className="inline-flex items-center gap-1 text-xs font-semibold text-sky-700 hover:underline"
            >
              View results
              <ExternalLink className="h-3 w-3" />
            </Link>
          )}
        </div>
      </div>
    </article>
  )
}
