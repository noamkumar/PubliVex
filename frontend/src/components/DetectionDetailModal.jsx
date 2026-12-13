import { useContext, useEffect, useState } from 'react'
import { CheckCircle2, ChevronLeft, ChevronRight, GitCompare, Maximize2, ShieldAlert, X, XCircle } from 'lucide-react'
import { AuthContext } from '../context/authContextObject'
import { useAuthedEvidenceImage, useAuthedImage } from '../hooks/useAuthedImage'
import { formatDateTime, formatEventTimestampDisplay } from '../utils/formatters'
import { LoadingSpinner } from './LoadingSpinner'
import { StatusBadge } from './StatusBadge'

function useCanPermission(permission) {
  const auth = useContext(AuthContext)
  if (!auth) return true
  if (typeof auth.hasPermission === 'function') return auth.hasPermission(permission)
  return true
}

function parseCropBox(row) {
  const cb = row?.bbox_json?.crop_bbox_norm
  if (!cb || typeof cb !== 'object') return null
  const x1 = Number(cb.x1)
  const y1 = Number(cb.y1)
  const x2 = Number(cb.x2)
  const y2 = Number(cb.y2)
  if (![x1, y1, x2, y2].every((v) => Number.isFinite(v))) return null
  if (x2 <= x1 || y2 <= y1) return null
  return {
    x1: Math.max(0, Math.min(1, x1)),
    y1: Math.max(0, Math.min(1, y1)),
    x2: Math.max(0, Math.min(1, x2)),
    y2: Math.max(0, Math.min(1, y2)),
  }
}

export function EvidenceThumbnail({ row, sizeClass = 'h-14 w-14', showBoxTag = true, maxSide = null }) {
  const auth = useContext(AuthContext)
  const canViewBiometric = useCanPermission('biometric_view')
  const evidenceVersion =
    row?.evidence_replacements !== undefined && row?.evidence_replacements !== null
      ? `${row.evidence_replacements}:${row?.evidence_state || 'active'}`
      : `${row?.sighting_count ?? 1}:${row?.evidence_state || 'active'}`
  const { src, loading } = useAuthedEvidenceImage(
    row?.id,
    evidenceVersion,
    Boolean(row?.has_evidence && canViewBiometric),
    maxSide,
  )

  if (!canViewBiometric && row?.has_evidence && row?.evidence_state === 'active') {
    return (
      <div
        data-testid="biometric-view-restricted"
        className="min-h-[3rem] min-w-[7rem] max-w-[11rem] rounded border border-slate-300 bg-slate-100 px-2 py-1 flex items-center justify-center text-center text-[10px] font-medium leading-tight text-slate-600"
      >
        Restricted (no biometric_view permission)
      </div>
    )
  }

  if (row?.evidence_state === 'purged') {
    return (
      <div
        data-testid="evidence-purged-placeholder"
        className="min-h-[3rem] min-w-[7rem] max-w-[11rem] rounded border border-amber-200 bg-amber-50 px-2 py-1 flex items-center justify-center text-center text-[10px] font-medium leading-tight text-amber-900"
      >
        Evidence purged per retention policy
      </div>
    )
  }
  if (row?.evidence_state === 'missing') {
    return (
      <div
        data-testid="evidence-missing-placeholder"
        className="min-h-[3rem] min-w-[7rem] max-w-[11rem] rounded border border-red-200 bg-red-50 px-2 py-1 flex items-center justify-center text-center text-[10px] font-medium leading-tight text-red-800"
      >
        Evidence missing on storage
      </div>
    )
  }
  if (!row?.has_evidence) {
    return (
      <div
        className={`${sizeClass} rounded border border-slate-200 bg-slate-100 flex items-center justify-center text-[10px] text-slate-400`}
      >
        No crop
      </div>
    )
  }
  if (loading) {
    return <div className={`${sizeClass} rounded border border-slate-200 bg-slate-100 animate-pulse`} />
  }
  if (!src) {
    return (
      <div
        className={`${sizeClass} rounded border border-slate-200 bg-slate-100 flex items-center justify-center text-[10px] text-slate-400`}
      >
        Unavailable
      </div>
    )
  }
  const cropBox = parseCropBox(row)
  const isUncertain = Boolean(row?.uncertain || row?.ambiguous)
  const isOperational = auth?.deploymentMode === 'operational'
  const showNames = auth ? Boolean(auth?.liveOverlay?.show_names ?? !isOperational) : true
  const uncertainShowsName = auth
    ? Boolean((auth?.liveOverlay?.uncertain_shows_name ?? true) && !isOperational)
    : true
  const drawSnapshotBox = Boolean(auth?.liveOverlay?.snapshot_draw_box)
  const rawName = row?.person_display_name || row?.display_name || ''
  let boxTagText = ''
  if (drawSnapshotBox && showBoxTag && canViewBiometric && showNames && rawName) {
    if (isUncertain) {
      if (uncertainShowsName) boxTagText = `${rawName}?`
    } else {
      boxTagText = rawName
    }
  }

  // Legacy snapshots had wider margin (e.g. 1.0); zoom around crop_bbox_norm to 0.4 margin client-side
  const rawMargin = Number(row?.bbox_json?.context_margin)
  let legacyImgStyle
  let boxRel = cropBox
  if (cropBox && Number.isFinite(rawMargin) && rawMargin > 0.45) {
    const fw = Math.max(0.01, cropBox.x2 - cropBox.x1)
    const fh = Math.max(0.01, cropBox.y2 - cropBox.y1)
    const cx = (cropBox.x1 + cropBox.x2) / 2
    const cy = (cropBox.y1 + cropBox.y2) / 2
    const targetSpan = 1 / (1 + 2 * 0.4)
    const scale = Math.max(1, Math.min(2.6, targetSpan / Math.max(fw, fh)))
    legacyImgStyle = {
      transform: `scale(${scale.toFixed(3)})`,
      transformOrigin: `${(cx * 100).toFixed(2)}% ${(cy * 100).toFixed(2)}%`,
    }
    boxRel = {
      x1: Math.max(0, Math.min(1, (cropBox.x1 - cx) * scale + cx)),
      y1: Math.max(0, Math.min(1, (cropBox.y1 - cy) * scale + cy)),
      x2: Math.max(0, Math.min(1, (cropBox.x2 - cx) * scale + cx)),
      y2: Math.max(0, Math.min(1, (cropBox.y2 - cy) * scale + cy)),
    }
  }

  return (
    <div
      data-testid={drawSnapshotBox && boxRel ? 'snapshot-with-context-box' : 'snapshot-plain'}
      data-legacy-zoom={legacyImgStyle ? 'true' : 'false'}
      className={`relative inline-flex ${sizeClass} items-center justify-center overflow-hidden rounded border border-slate-200 bg-slate-900 shrink-0`}
    >
      <div className="relative inline-flex max-h-full max-w-full items-center justify-center overflow-hidden">
        <img
          src={src}
          alt={`Evidence crop for ${row.case_ref_snapshot || row.case_ref || 'detection'}`}
          loading="lazy"
          decoding="async"
          style={legacyImgStyle}
          className="block max-h-full max-w-full object-contain bg-slate-900"
        />
        {drawSnapshotBox && boxRel && (
          <svg
            viewBox="0 0 1 1"
            preserveAspectRatio="none"
            data-testid={isUncertain ? 'snapshot-box-uncertain' : 'snapshot-box-candidate'}
            className="pointer-events-none absolute inset-0 h-full w-full"
          >
            <rect
              x={boxRel.x1}
              y={boxRel.y1}
              width={boxRel.x2 - boxRel.x1}
              height={boxRel.y2 - boxRel.y1}
              fill="none"
              stroke={isUncertain ? '#f59e0b' : '#22c55e'}
              strokeWidth="2.5"
              vectorEffect="non-scaling-stroke"
            />
          </svg>
        )}
        {drawSnapshotBox && boxRel && boxTagText && (
          <span
            data-testid="snapshot-box-tag"
            style={{
              left: `${Math.min(72, Math.max(2, boxRel.x1 * 100))}%`,
              top:
                boxRel.y2 <= 0.84
                  ? `${boxRel.y2 * 100 + 2}%`
                  : `${Math.max(2, boxRel.y1 * 100 - 16)}%`,
            }}
            className={`pointer-events-none absolute max-w-[94%] truncate rounded px-1 py-px text-[9px] font-bold leading-tight shadow ${
              isUncertain ? 'bg-amber-400 text-slate-950' : 'bg-emerald-600 text-white'
            }`}
          >
            {boxTagText}
          </span>
        )}
      </div>
    </div>
  )
}

export function ReferenceComparisonPhoto({ personId, hasReferenceImage, caseRef }) {
  const canViewBiometric = useCanPermission('biometric_view')
  const { src, loading } = useAuthedImage(
    personId,
    'reference',
    Boolean(personId && hasReferenceImage && canViewBiometric),
  )

  if (!canViewBiometric && hasReferenceImage) {
    return (
      <div
        data-testid="biometric-ref-restricted"
        className="mx-auto h-36 w-36 rounded-lg border border-slate-300 bg-slate-100 flex items-center justify-center text-xs text-slate-600 px-3 text-center"
      >
        Biometric viewing not permitted
      </div>
    )
  }

  if (!hasReferenceImage || !personId) {
    return (
      <div className="mx-auto h-36 w-36 rounded-lg border border-slate-200 bg-slate-100 flex items-center justify-center text-xs text-slate-500 px-3 text-center">
        Reference image not active
      </div>
    )
  }
  if (loading) {
    return <div className="mx-auto h-36 w-36 rounded-lg border border-slate-200 bg-slate-100 animate-pulse" />
  }
  if (!src) {
    return (
      <div className="mx-auto h-36 w-36 rounded-lg border border-slate-200 bg-slate-100 flex items-center justify-center text-xs text-slate-500">
        Reference image unavailable
      </div>
    )
  }
  return (
    <img
      src={src}
      alt={`Reference photo for ${caseRef}`}
      className="mx-auto h-36 w-36 rounded-lg object-cover border border-slate-200 bg-slate-900"
    />
  )
}

export function DetectionDetailModal({
  detail,
  detailLoading,
  conflictNotice,
  reasonError,
  reviewReason,
  reviewing,
  onChangeReason,
  onReview,
  onClose,
  hasPrev = false,
  hasNext = false,
  onPrev = null,
  onNext = null,
}) {
  const auth = useContext(AuthContext)
  const canReview = useCanPermission('review')
  const reviewPolicy = auth?.reviewPolicy || 'required'
  const reviewOff = reviewPolicy === 'off'
  const reviewUncertainOnly = reviewPolicy === 'uncertain_only'
  const needsUncertainReview = Boolean(detail?.uncertain || detail?.ambiguous || detail?.track_conflict)
  const showReviewControls = !reviewOff && (!reviewUncertainOnly || needsUncertainReview)
  const [lightboxOpen, setLightboxOpen] = useState(false)

  useEffect(() => {
    if (!detail && !detailLoading) return undefined
    const handleKeyDown = (ev) => {
      const tag = String(ev.target?.tagName || '').toUpperCase()
      if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT') {
        if (ev.key === 'Escape') {
          if (lightboxOpen) setLightboxOpen(false)
          else onClose?.()
        }
        return
      }
      if (ev.key === 'Escape') {
        if (lightboxOpen) setLightboxOpen(false)
        else onClose?.()
      } else if (ev.key === 'ArrowLeft' && hasPrev && onPrev) {
        ev.preventDefault()
        onPrev()
      } else if (ev.key === 'ArrowRight' && hasNext && onNext) {
        ev.preventDefault()
        onNext()
      }
    }
    window.addEventListener('keydown', handleKeyDown)
    return () => window.removeEventListener('keydown', handleKeyDown)
  }, [detail, detailLoading, lightboxOpen, hasPrev, hasNext, onPrev, onNext, onClose])

  if (!detail && !detailLoading) return null

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-label={reviewOff ? 'Candidate detection detail' : 'Candidate detection detail and verification'}
      className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/60 p-4"
    >
      <div className="w-full max-w-3xl rounded-xl border border-slate-200 bg-white p-5 shadow-xl space-y-4 max-h-[92vh] overflow-y-auto">
        {detailLoading && !detail ? (
          <LoadingSpinner label="Loading candidate evidence..." />
        ) : detail ? (
          <>
            <div className="flex items-center justify-between gap-2 border-b border-slate-100 pb-3">
              <div>
                <h3 className="text-base font-bold text-slate-900">
                  Candidate Event {detail.detection_ref || `#${detail.id}`} — {detail.case_ref_snapshot}
                </h3>
                <p className="text-xs text-slate-500">
                  {detail.person_display_name || 'Archived profile'} •{' '}
                  {reviewOff
                    ? (detail.uncertain || detail.ambiguous ? 'Uncertain match' : 'Detected')
                    : reviewUncertainOnly && !needsUncertainReview
                      ? 'Auto-detected match'
                      : detail.review_status === 'pending'
                        ? 'Candidate - needs review'
                        : `Reviewed (${detail.review_status})`}
                </p>
              </div>
              <div className="flex items-center gap-1.5">
                {(onPrev || onNext) && (
                  <div className="flex items-center gap-1 mr-1">
                    <button
                      type="button"
                      disabled={!hasPrev}
                      onClick={() => onPrev?.()}
                      data-testid="detail-prev-btn"
                      aria-label="Previous snapshot (Left Arrow)"
                      title="Previous (←)"
                      className="rounded border border-slate-200 p-1 text-slate-600 hover:bg-slate-100 disabled:opacity-35"
                    >
                      <ChevronLeft className="h-4 w-4" />
                    </button>
                    <button
                      type="button"
                      disabled={!hasNext}
                      onClick={() => onNext?.()}
                      data-testid="detail-next-btn"
                      aria-label="Next snapshot (Right Arrow)"
                      title="Next (→)"
                      className="rounded border border-slate-200 p-1 text-slate-600 hover:bg-slate-100 disabled:opacity-35"
                    >
                      <ChevronRight className="h-4 w-4" />
                    </button>
                  </div>
                )}
                <button
                  type="button"
                  onClick={() => {
                    setLightboxOpen(false)
                    onClose?.()
                  }}
                  aria-label="Close detection detail"
                  className="rounded p-1 text-slate-400 hover:bg-slate-100"
                >
                  <X className="h-4 w-4" />
                </button>
              </div>
            </div>

            {conflictNotice && (
              <div
                role="alert"
                className="rounded-lg border border-amber-300 bg-amber-50 px-3 py-2 text-xs font-medium text-amber-950 flex items-start gap-2"
              >
                <ShieldAlert className="h-4 w-4 shrink-0 text-amber-700 mt-0.5" />
                <span>{conflictNotice}</span>
              </div>
            )}

            {detail.track_conflict && (
              <div
                role="alert"
                data-testid="detail-track-conflict-banner"
                className="rounded-lg border border-red-300 bg-red-50 px-3 py-2 text-xs font-medium text-red-900 flex items-start gap-2"
              >
                <GitCompare className="h-4 w-4 shrink-0 text-red-700 mt-0.5" />
                <span>
                  {reviewOff ? (
                    <>
                      Detected track conflict: this within-camera session track produced conflicting candidate matches across frames.
                    </>
                  ) : (
                    <>
                      Track conflict: this within-camera session track produced conflicting candidate matches across frames.
                      Verify carefully before relying on this local track.
                    </>
                  )}
                </span>
              </div>
            )}

            <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
              <div className="rounded-lg border border-slate-200 p-3 text-center space-y-2">
                <p className="text-xs font-semibold uppercase tracking-wide text-slate-600">
                  Reference Photo (Enrolled)
                </p>
                <ReferenceComparisonPhoto
                  personId={detail.person_id}
                  hasReferenceImage={detail.has_reference_image}
                  caseRef={detail.case_ref_snapshot}
                />
                <p className="text-xs text-slate-700 font-medium">
                  {detail.case_ref_snapshot} {detail.person_display_name ? `• ${detail.person_display_name}` : ''}
                </p>
              </div>
              <div className="rounded-lg border border-slate-200 p-3 text-center space-y-2">
                <div className="flex items-center justify-center gap-1.5">
                  <p className="text-xs font-semibold uppercase tracking-wide text-slate-600">
                    Evidence Crop (Encrypted Storage)
                  </p>
                  {detail.has_evidence && (
                    <button
                      type="button"
                      data-testid="evidence-lightbox-btn"
                      onClick={() => setLightboxOpen(true)}
                      title="Open large lightbox view"
                      aria-label="Open large snapshot lightbox"
                      className="rounded border border-slate-200 p-0.5 text-slate-500 hover:bg-slate-100 hover:text-slate-800"
                    >
                      <Maximize2 className="h-3.5 w-3.5" />
                    </button>
                  )}
                </div>
                <div
                  className={`flex justify-center ${detail.has_evidence ? 'cursor-zoom-in' : ''}`}
                  onClick={() => detail.has_evidence && setLightboxOpen(true)}
                >
                  <EvidenceThumbnail row={detail} sizeClass="h-36 w-36" />
                </div>
                <p className="text-xs text-slate-700 font-medium">
                  {detail.camera_code_snapshot} • {formatEventTimestampDisplay(detail).primary}
                </p>
                <p className="text-[11px] font-mono text-slate-500">
                  {formatEventTimestampDisplay(detail).utcPrimary}
                </p>
              </div>

              {lightboxOpen && (
                <div
                  data-testid="snapshot-lightbox-overlay"
                  role="dialog"
                  aria-modal="true"
                  aria-label="Full snapshot lightbox"
                  onClick={() => setLightboxOpen(false)}
                  className="fixed inset-0 z-[60] flex flex-col items-center justify-center bg-slate-950/90 p-4 gap-3"
                >
                  <div
                    onClick={(ev) => ev.stopPropagation()}
                    className="relative flex flex-col items-center gap-3 rounded-xl border border-slate-700 bg-slate-900 p-4 shadow-2xl max-w-3xl w-full"
                  >
                    <div className="w-full flex items-center justify-between gap-2 text-slate-200 text-xs">
                      <span className="font-mono font-semibold">
                        {detail.camera_code_snapshot} • {formatEventTimestampDisplay(detail).primary} •{' '}
                        {detail.source_label || detail.source?.label || 'Camera stream'}
                      </span>
                      <div className="flex items-center gap-1.5">
                        {hasPrev && onPrev && (
                          <button
                            type="button"
                            onClick={() => onPrev()}
                            className="rounded border border-slate-700 px-2 py-1 hover:bg-slate-800"
                          >
                            Prev
                          </button>
                        )}
                        {hasNext && onNext && (
                          <button
                            type="button"
                            onClick={() => onNext()}
                            className="rounded border border-slate-700 px-2 py-1 hover:bg-slate-800"
                          >
                            Next
                          </button>
                        )}
                        <button
                          type="button"
                          onClick={() => setLightboxOpen(false)}
                          aria-label="Close snapshot lightbox"
                          className="rounded p-1 text-slate-300 hover:bg-slate-800"
                        >
                          <X className="h-4 w-4" />
                        </button>
                      </div>
                    </div>
                    <EvidenceThumbnail row={detail} sizeClass="h-96 w-full max-w-2xl" />
                  </div>
                </div>
              )}
            </div>

            <div className="rounded-lg border border-slate-200 bg-slate-50 p-3.5 text-xs space-y-2 text-slate-700">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="space-y-0.5">
                  <span className="font-semibold">Cosine Similarity Score:</span>{' '}
                  <span className="font-mono font-bold text-slate-900">
                    {Number(detail.similarity_score).toFixed(3)}
                  </span>{' '}
                  <span className="text-slate-500">(similarity score (not a probability))</span>
                </div>
                <div className="flex items-center gap-1.5">
                  {detail.ambiguous && (
                    <span className="rounded bg-amber-100 border border-amber-300 px-2 py-0.5 text-[10px] font-semibold text-amber-900">
                      Ambiguous
                    </span>
                  )}
                  {detail.uncertain && (
                    <span className="rounded bg-orange-100 border border-orange-300 px-2 py-0.5 text-[10px] font-semibold text-orange-900">
                      Uncertain
                    </span>
                  )}
                  {detail.track_conflict && (
                    <span className="rounded bg-red-100 border border-red-300 px-2 py-0.5 text-[10px] font-semibold text-red-900">
                      Track Conflict
                    </span>
                  )}
                  <StatusBadge status={reviewOff ? 'detected' : detail.review_status} label={reviewOff ? 'Detected' : undefined} />
                  <span className="text-[10px] font-medium text-slate-600">
                    {reviewOff
                      ? 'Detected (machine match)'
                      : detail.review_status === 'verified'
                        ? 'Human-verified'
                        : detail.review_status === 'rejected'
                          ? 'Rejected by reviewer'
                          : 'Machine match'}
                  </span>
                </div>
              </div>

              <div className="grid grid-cols-1 sm:grid-cols-2 gap-1.5 pt-1 border-t border-slate-200">
                <p>
                  <span className="font-semibold">Threshold used:</span>{' '}
                  <span className="font-mono">{Number(detail.threshold_used).toFixed(2)}</span>
                </p>
                <p>
                  <span className="font-semibold">Second-best score:</span>{' '}
                  <span className="font-mono">
                    {detail.second_best_score !== null && detail.second_best_score !== undefined
                      ? Number(detail.second_best_score).toFixed(3)
                      : '—'}
                  </span>
                </p>
                <p>
                  <span className="font-semibold">Model:</span>{' '}
                  <span className="font-mono">
                    {detail.model_name} ({detail.model_version})
                  </span>
                </p>
                <p>
                  <span className="font-semibold">Probe quality:</span>{' '}
                  <span className="font-mono">
                    det {Number(detail.det_score).toFixed(2)} • {Math.round(Number(detail.face_px || 0))}px
                  </span>
                </p>
                <p>
                  <span className="font-semibold">Location:</span>{' '}
                  {detail.location_path_snapshot || detail.facility_snapshot || 'Unknown'}
                </p>
                <p data-testid="detail-source-label">
                  <span className="font-semibold">Source:</span>{' '}
                  <span className="font-medium text-slate-900">
                    {detail.source_label || detail.source?.label || 'Unknown source'}
                  </span>
                </p>
                {detail.source?.video && (
                  <p className="sm:col-span-2" data-testid="detail-source-video">
                    <span className="font-semibold">Recorded Video File:</span>{' '}
                    <span className="font-mono">{detail.source.video.ref || '—'}</span>
                    {detail.source.video.title ? ` — ${detail.source.video.title}` : ''}
                    {detail.source.video.original_filename &&
                    detail.source.video.original_filename !== detail.source.video.title
                      ? ` (${detail.source.video.original_filename})`
                      : ''}
                    {!detail.source.video.available && (
                      <span className="ml-1.5 rounded bg-amber-100 px-1.5 py-0.5 text-[10px] font-semibold text-amber-900">
                        file unavailable
                      </span>
                    )}
                  </p>
                )}
                <p>
                  <span className="font-semibold">Sightings in window:</span>{' '}
                  <span className="font-mono">{detail.sighting_count}</span> (session{' '}
                  <span className="font-mono">{detail.processing_session_id}</span>)
                </p>
                <p className="sm:col-span-2" data-testid="detail-local-track">
                  <span className="font-semibold">Local track:</span>{' '}
                  {detail.local_track_id !== null && detail.local_track_id !== undefined ? (
                    <>
                      <span className="font-mono font-semibold text-slate-900">#{detail.local_track_id}</span>{' '}
                      <span className="text-slate-500">
                        (within-camera session{' '}
                        <span className="font-mono">{detail.local_track_session_id || detail.processing_session_id}</span>
                        ; never an identity)
                      </span>
                    </>
                  ) : (
                    <span className="text-slate-500">None assigned</span>
                  )}
                </p>
              </div>

              <div
                data-testid="score-context-box"
                className="rounded border border-slate-200 bg-white px-2.5 py-2 text-[11px]"
              >
                <p className="font-semibold text-slate-800">
                  Score context: <span className="font-mono">{detail.score_context?.note || 'not calibrated'}</span>
                </p>
                {detail.score_context?.calibrated && (
                  <p className="text-slate-600 mt-0.5">
                    Impostors &ge; score: {detail.score_context.impostor_at_or_above ?? 0} /{' '}
                    {detail.score_context.impostor_comparisons ?? 0} • Genuines &lt; score:{' '}
                    {detail.score_context.genuine_below ?? 0} / {detail.score_context.genuine_comparisons ?? 0}
                  </p>
                )}
              </div>
            </div>

            <section
              data-testid="detail-stored-record"
              className="rounded-lg border border-slate-200 bg-slate-50/70 p-3 text-xs space-y-1.5"
            >
              <div className="flex items-center justify-between gap-2">
                <h4 className="font-semibold uppercase tracking-wide text-slate-700">Stored Record</h4>
                <span className="font-mono text-[11px] text-slate-600">
                  {detail.stored_record?.detection_ref ||
                    detail.detection_ref ||
                    `DET-${String(detail.id).padStart(6, '0')}`}
                </span>
              </div>
              <dl className="grid grid-cols-1 sm:grid-cols-2 gap-x-4 gap-y-1 text-[11px] text-slate-700">
                <div>
                  <dt className="inline font-semibold">Person Ref:</dt>{' '}
                  <dd className="inline font-mono">
                    {detail.stored_record?.person_ref || detail.case_ref_snapshot}
                  </dd>
                </div>
                <div>
                  <dt className="inline font-semibold">Storage / Evidence:</dt>{' '}
                  <dd className="inline font-mono">
                    {detail.stored_record?.storage_backend || 'local'} /{' '}
                    {detail.stored_record?.evidence_state || detail.evidence_state || (detail.has_evidence ? 'active' : 'purged')}
                  </dd>
                </div>
                <div>
                  <dt className="inline font-semibold">Timestamp (Local):</dt>{' '}
                  <dd className="inline">{formatEventTimestampDisplay(detail).primary}</dd>
                </div>
                <div>
                  <dt className="inline font-semibold">Timestamp (UTC):</dt>{' '}
                  <dd className="inline font-mono">
                    {detail.stored_record?.timestamp_utc || formatEventTimestampDisplay(detail).utcPrimary} (
                    {detail.stored_record?.timestamp_source || detail.timestamp_source})
                  </dd>
                </div>
                <div>
                  <dt className="inline font-semibold">Stored Score:</dt>{' '}
                  <dd className="inline font-mono">
                    {Number(detail.stored_record?.similarity_score ?? detail.similarity_score).toFixed(3)} (not a
                    probability) • thresh{' '}
                    {Number(detail.stored_record?.threshold_used ?? detail.threshold_used).toFixed(2)}
                  </dd>
                </div>
                {!reviewOff && (
                  <div>
                    <dt className="inline font-semibold">Review State:</dt>{' '}
                    <dd className="inline font-mono">
                      {detail.stored_record?.review_status || detail.review_status} (
                      {detail.stored_record?.review_history_count ?? (detail.reviews || []).length} reviews)
                    </dd>
                  </div>
                )}
                <div className="sm:col-span-2">
                  <dt className="inline font-semibold">Source / Video:</dt>{' '}
                  <dd className="inline">
                    {detail.source_label || detail.source?.label || 'Unknown source'}
                    {detail.source?.video
                      ? ` • ${detail.source.video.ref || 'No file'}${detail.source.video.title ? ` (${detail.source.video.title})` : ''} • ${detail.source.video.available ? 'file available' : 'file unavailable'}`
                      : ''}
                  </dd>
                </div>
                <div className="sm:col-span-2 text-slate-600">
                  <dt className="inline font-semibold">Track Scope:</dt>{' '}
                  <dd className="inline">
                    {detail.stored_record?.track_scope_note ||
                      'Within-camera session track only; never a person identity.'}
                  </dd>
                </div>
              </dl>
            </section>

            {!reviewOff && detail.reviews && detail.reviews.length > 0 && (
              <div className="space-y-1.5">
                <h4 className="text-xs font-semibold uppercase tracking-wide text-slate-600">Review History</h4>
                <ul className="divide-y divide-slate-100 rounded-lg border border-slate-200 bg-slate-50/50 text-xs">
                  {detail.reviews.map((rev) => (
                    <li key={rev.id} className="px-3 py-2 flex flex-wrap items-center justify-between gap-2">
                      <div>
                        <StatusBadge status={rev.decision} />{' '}
                        <span className="font-mono font-semibold text-slate-800 ml-1">@{rev.reviewer_username}</span>
                        <span className="text-slate-500"> (from {rev.previous_status})</span>: {rev.reason}
                      </div>
                      <span className="text-[11px] text-slate-400">{formatDateTime(rev.created_at)}</span>
                    </li>
                  ))}
                </ul>
              </div>
            )}

            {showReviewControls && (
              <div className="space-y-2">
                <label htmlFor="detection-review-reason" className="block text-xs font-medium text-slate-700">
                  Human Review Reason (required, min 3 characters)
                </label>
                <input
                  id="detection-review-reason"
                  type="text"
                  value={reviewReason}
                  onChange={(e) => onChangeReason(e.target.value)}
                  placeholder="Document visual comparison notes (minimum 3 characters)..."
                  className="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm focus:border-sky-500 focus:outline-none"
                />
                {reasonError && (
                  <p role="alert" className="text-xs font-medium text-red-600">
                    {reasonError}
                  </p>
                )}
              </div>
            )}

            <div
              role="note"
              data-testid="human-verification-policy-notice"
              className="rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-950 font-medium"
            >
              A candidate is not an identity decision and does not trigger police or security action. Follow your
              organisation&apos;s verification procedure.
            </div>

            {showReviewControls && !canReview && (
              <p className="text-xs font-medium text-amber-800">
                Missing <code className="font-mono">review</code> permission: verification actions are disabled.
              </p>
            )}

            {showReviewControls && (
              <div className="flex flex-wrap justify-end gap-2 border-t border-slate-100 pt-3">
                <button
                  type="button"
                  disabled={reviewing || !canReview}
                  onClick={() => onReview('rejected')}
                  className="inline-flex items-center gap-1.5 rounded-lg border border-red-300 bg-red-50 px-4 py-2 text-sm font-semibold text-red-700 hover:bg-red-100 disabled:opacity-50"
                >
                  <XCircle className="h-4 w-4" />
                  Reject
                </button>
                <button
                  type="button"
                  disabled={reviewing || !canReview}
                  onClick={() => onReview('verified')}
                  className="inline-flex items-center gap-1.5 rounded-lg bg-emerald-600 px-4 py-2 text-sm font-semibold text-white hover:bg-emerald-700 disabled:opacity-50"
                >
                  <CheckCircle2 className="h-4 w-4" />
                  Verify Candidate
                </button>
              </div>
            )}
          </>
        ) : null}
      </div>
    </div>
  )
}
