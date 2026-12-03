import { useContext } from 'react'
import { CheckCircle2, GitCompare, ShieldAlert, X, XCircle } from 'lucide-react'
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

export function EvidenceThumbnail({ row, sizeClass = 'h-14 w-14' }) {
  const canViewBiometric = useCanPermission('biometric_view')
  const { src, loading } = useAuthedEvidenceImage(
    row?.id,
    row?.sighting_count ?? 1,
    Boolean(row?.has_evidence && canViewBiometric),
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
  return (
    <img
      src={src}
      alt={`Evidence crop for ${row.case_ref_snapshot}`}
      className={`${sizeClass} rounded border border-slate-200 object-cover bg-slate-900`}
    />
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
}) {
  const canReview = useCanPermission('review')
  if (!detail && !detailLoading) return null

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-label="Candidate detection detail and verification"
      className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/50 p-4"
    >
      <div className="w-full max-w-3xl rounded-xl border border-slate-200 bg-white p-5 shadow-xl space-y-4 max-h-[92vh] overflow-y-auto">
        {detailLoading && !detail ? (
          <LoadingSpinner label="Loading candidate evidence..." />
        ) : detail ? (
          <>
            <div className="flex items-center justify-between border-b border-slate-100 pb-3">
              <div>
                <h3 className="text-base font-bold text-slate-900">
                  Candidate Event {detail.detection_ref || `#${detail.id}`} — {detail.case_ref_snapshot}
                </h3>
                <p className="text-xs text-slate-500">
                  {detail.person_display_name || 'Archived profile'} •{' '}
                  {detail.review_status === 'pending'
                    ? 'Candidate - needs review'
                    : `Reviewed (${detail.review_status})`}
                </p>
              </div>
              <button
                type="button"
                onClick={onClose}
                aria-label="Close detection detail"
                className="rounded p-1 text-slate-400 hover:bg-slate-100"
              >
                <X className="h-4 w-4" />
              </button>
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
                  Track conflict: this within-camera session track produced conflicting candidate matches across frames.
                  Verify carefully before relying on this local track.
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
                <p className="text-xs font-semibold uppercase tracking-wide text-slate-600">
                  Evidence Crop (Encrypted Storage)
                </p>
                <div className="flex justify-center">
                  <EvidenceThumbnail row={detail} sizeClass="h-36 w-36" />
                </div>
                <p className="text-xs text-slate-700 font-medium">
                  {detail.camera_code_snapshot} • {formatEventTimestampDisplay(detail).primary}
                </p>
                <p className="text-[11px] font-mono text-slate-500">
                  {formatEventTimestampDisplay(detail).utcPrimary}
                </p>
              </div>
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
                  <StatusBadge status={detail.review_status} />
                  <span className="text-[10px] font-medium text-slate-600">
                    {detail.review_status === 'verified'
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
                <div>
                  <dt className="inline font-semibold">Review State:</dt>{' '}
                  <dd className="inline font-mono">
                    {detail.stored_record?.review_status || detail.review_status} (
                    {detail.stored_record?.review_history_count ?? (detail.reviews || []).length} reviews)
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

            {detail.reviews && detail.reviews.length > 0 && (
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

            <div
              role="note"
              data-testid="human-verification-policy-notice"
              className="rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-950 font-medium"
            >
              A candidate is not an identity decision and does not trigger police or security action. Follow your
              organisation&apos;s verification procedure.
            </div>

            {!canReview && (
              <p className="text-xs font-medium text-amber-800">
                Missing <code className="font-mono">review</code> permission: verification actions are disabled.
              </p>
            )}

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
          </>
        ) : null}
      </div>
    </div>
  )
}
