import { useState } from 'react'
import {
  AlertTriangle,
  Camera,
  ChevronDown,
  ChevronUp,
  Clock,
  Eye,
  GitCompare,
  HelpCircle,
  MapPin,
} from 'lucide-react'
import {
  formatDateTimeWithTz,
  formatDurationMinutes,
  formatUtcIsoDisplay,
  formatVideoClock,
} from '../utils/formatters'
import { EvidenceThumbnail } from './DetectionDetailModal'
import { EmptyState } from './EmptyState'
import { StatusBadge } from './StatusBadge'

const DEFAULT_DISCLAIMER =
  'Chronological candidate/confirmed sightings across registered cameras only. Unobserved intervals are shown as Unknown; no next-camera estimation is performed.'

function formatDurationSeconds(sec) {
  const s = Math.max(0, Number(sec || 0))
  if (s >= 60) {
    return `${formatDurationMinutes(s * 1000)} (${s.toFixed(0)}s)`
  }
  return `${s.toFixed(1)}s`
}

function buildInterleavedEntries(visits = [], gaps = []) {
  const usedGapIds = new Set()
  const entries = []

  visits.forEach((visit, idx) => {
    entries.push({ kind: 'visit', key: visit.visit_id || `visit-${idx}`, visit })
    const expectedGapId = `gap-${idx + 1}`
    const matchedGap =
      gaps.find((g) => g.gap_id === expectedGapId && !usedGapIds.has(g.gap_id)) ||
      gaps.find(
        (g) =>
          !usedGapIds.has(g.gap_id) &&
          g.from_camera_id === visit.camera_id &&
          g.gap_start === visit.last_seen_at,
      )
    if (matchedGap) {
      usedGapIds.add(matchedGap.gap_id)
      entries.push({ kind: 'gap', key: matchedGap.gap_id, gap: matchedGap })
    }
  })

  gaps.forEach((gap, idx) => {
    if (!usedGapIds.has(gap.gap_id)) {
      entries.push({ kind: 'gap', key: gap.gap_id || `extra-gap-${idx}`, gap })
    }
  })

  return entries
}

function GapCoveragePanel({ gap }) {
  const [expanded, setExpanded] = useState(false)
  const coverageRows = gap.camera_coverage || []

  return (
    <li
      data-testid="timeline-gap"
      className="relative rounded-xl border border-dashed border-amber-300 bg-amber-50/70 p-3.5 space-y-2"
    >
      <span className="absolute -left-[33px] top-4 flex h-4 w-4 items-center justify-center rounded-full border-2 border-amber-500 bg-white">
        <HelpCircle className="h-2.5 w-2.5 text-amber-600" />
      </span>

      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2">
          <span className="rounded bg-amber-200/90 px-2 py-0.5 text-xs font-bold uppercase tracking-wide text-amber-950">
            {gap.label || 'Unknown'}
          </span>
          <span className="text-xs font-medium text-amber-950">
            Unobserved interval ({gap.from_camera_code} &rarr; {gap.to_camera_code})
          </span>
        </div>
        <span className="font-mono text-xs font-semibold text-amber-900">
          {formatDurationSeconds(gap.duration_seconds)}
        </span>
      </div>

      <p className="text-xs text-amber-900">{gap.note}</p>

      <div className="flex flex-wrap items-center gap-2">
        {gap.unknown_clock_sessions_count > 0 && (
          <span
            data-testid="gap-unknown-clock-badge"
            className="rounded border border-amber-400 bg-white px-2 py-0.5 text-[11px] font-medium text-amber-900"
          >
            {gap.unknown_clock_sessions_count} session(s) with unknown clock time
          </span>
        )}
        {gap.low_coverage_count > 0 && (
          <span
            data-testid="gap-low-coverage-badge"
            className="rounded border border-red-300 bg-red-50 px-2 py-0.5 text-[11px] font-medium text-red-800"
          >
            {gap.low_coverage_count} low-coverage session(s)
          </span>
        )}
        <button
          type="button"
          aria-expanded={expanded}
          onClick={() => setExpanded((prev) => !prev)}
          className="inline-flex items-center gap-1 rounded border border-amber-300 bg-white px-2 py-0.5 text-[11px] font-medium text-amber-950 hover:bg-amber-100/60"
        >
          Camera coverage ({coverageRows.length})
          {expanded ? <ChevronUp className="h-3 w-3" /> : <ChevronDown className="h-3 w-3" />}
        </button>
      </div>

      {expanded && (
        <div className="rounded-lg border border-amber-200 bg-white p-2.5 text-[11px] text-slate-700 space-y-1.5">
          {coverageRows.length === 0 ? (
            <p className="text-slate-500">No active timestamped processing sessions overlapped this window.</p>
          ) : (
            coverageRows.map((cov) => (
              <div
                key={`${gap.gap_id}-${cov.session_id}`}
                className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-100 last:border-b-0 pb-1 last:pb-0"
              >
                <div>
                  <span className="font-mono font-semibold text-slate-900">{cov.camera_code}</span>{' '}
                  <span>({cov.source_mode})</span> • <span className="text-slate-500">{cov.location_path}</span>
                </div>
                <div className="flex items-center gap-2 font-mono">
                  <span>
                    {cov.frames_analyzed}/{cov.frames_sampled} frames ({Math.round(Number(cov.coverage || 0) * 100)}%)
                  </span>
                  {cov.low_coverage && (
                    <span className="rounded bg-red-100 px-1.5 py-0.5 text-[10px] font-sans font-semibold text-red-800">
                      Low coverage
                    </span>
                  )}
                </div>
              </div>
            ))
          )}
        </div>
      )}
    </li>
  )
}

export function Timeline({
  visits = [],
  gaps = [],
  unplacedEvents = [],
  disclaimer = '',
  onInspectDetection = null,
  reviewPolicy = 'required',
}) {
  const reviewOff = reviewPolicy === 'off'
  const hasTimestampedVisits = visits && visits.length > 0
  const hasUnplaced = unplacedEvents && unplacedEvents.length > 0

  if (!hasTimestampedVisits && !hasUnplaced) {
    return (
      <EmptyState
        title="No chronological sightings"
        description="No candidate or confirmed events match the current filters for this enrolled person."
      />
    )
  }

  const entries = buildInterleavedEntries(visits, gaps)

  return (
    <div className="space-y-5">
      <div className="rounded-lg border border-slate-200 bg-slate-50 px-3.5 py-2.5 text-xs text-slate-700">
        {disclaimer || DEFAULT_DISCLAIMER}{' '}
        {reviewOff ? 'A cosine similarity score is not a probability.' : 'A cosine similarity score is not a probability; human review is required.'}
      </div>

      {hasTimestampedVisits && (
        <ol className="relative border-l-2 border-slate-200 ml-3 space-y-4 pl-6">
          {entries.map((entry) => {
            if (entry.kind === 'gap') {
              return <GapCoveragePanel key={entry.key} gap={entry.gap} />
            }

            const visit = entry.visit
            const hasConfirmed = Number(visit.verified_count || 0) > 0
            const hasPending = Number(visit.pending_count || 0) > 0

            return (
              <li
                key={entry.key}
                data-testid="timeline-visit"
                className={`relative rounded-xl border p-4 shadow-sm space-y-3 ${
                  visit.is_first_sighting || visit.is_last_confirmed_sighting
                    ? 'border-sky-300 bg-sky-50/30'
                    : 'border-slate-200 bg-white'
                }`}
              >
                <span
                  className={`absolute -left-[33px] top-5 h-4 w-4 rounded-full border-2 border-white ${
                    reviewOff ? 'bg-sky-500' : hasConfirmed ? 'bg-emerald-500' : hasPending ? 'bg-amber-500' : 'bg-slate-400'
                  }`}
                />

                <div className="flex flex-wrap items-start justify-between gap-2">
                  <div className="space-y-1">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="inline-flex items-center gap-1 text-sm font-semibold text-slate-900">
                        <Camera className="h-4 w-4 text-slate-500" />
                        {visit.camera_code} — {visit.camera_name}
                      </span>
                      {(visit.source_label || (visit.source_type && visit.source_mode)) && (
                        <span className="rounded bg-slate-100 border border-slate-200 px-1.5 py-0.5 text-[10px] font-medium text-slate-700">
                          {visit.source_label || `${visit.source_type}/${visit.source_mode}`}
                        </span>
                      )}
                      {visit.is_first_sighting && (
                        <span className="rounded-full bg-indigo-600 px-2.5 py-0.5 text-[11px] font-semibold text-white">
                          First Sighting
                        </span>
                      )}
                      {!reviewOff && visit.is_last_confirmed_sighting && (
                        <span className="rounded-full bg-emerald-600 px-2.5 py-0.5 text-[11px] font-semibold text-white">
                          Last Confirmed Sighting
                        </span>
                      )}
                      {visit.order_uncertain && (
                        <span className="inline-flex items-center gap-1 rounded-full border border-amber-300 bg-amber-100 px-2 py-0.5 text-[11px] font-semibold text-amber-950">
                          <AlertTriangle className="h-3 w-3" />
                          Order Uncertain
                        </span>
                      )}
                      {visit.track_conflict && (
                        <span className="inline-flex items-center gap-1 rounded-full border border-red-300 bg-red-100 px-2 py-0.5 text-[11px] font-semibold text-red-900">
                          <GitCompare className="h-3 w-3" />
                          Track Conflict
                        </span>
                      )}
                      {visit.same_person_overlap && (
                        <span
                          data-testid="visit-same-person-overlap-badge"
                          className="inline-flex items-center gap-1 rounded-full border border-orange-300 bg-orange-100 px-2 py-0.5 text-[11px] font-semibold text-orange-950"
                        >
                          <AlertTriangle className="h-3 w-3" />
                          Overlapping Cameras
                        </span>
                      )}
                      {visit.camera_relocated && (
                        <span
                          data-testid="visit-camera-relocated-badge"
                          title={
                            visit.current_camera_location_path
                              ? `Camera reassigned since capture; registered camera site is now ${visit.current_camera_location_path}`
                              : 'Camera location updated since capture'
                          }
                          className="inline-flex items-center gap-1 rounded-full border border-sky-300 bg-sky-100 px-2 py-0.5 text-[11px] font-semibold text-sky-900"
                        >
                          <MapPin className="h-3 w-3" />
                          Camera Reassigned
                        </span>
                      )}
                    </div>

                    <p className="flex items-center gap-1.5 text-xs text-slate-600">
                      <MapPin className="h-3.5 w-3.5 text-slate-400" />
                      {visit.location_path || visit.facility_name}
                      {visit.camera_relocated && visit.current_camera_location_path && (
                        <span className="text-[11px] text-sky-800">
                          (camera now assigned to: {visit.current_camera_location_path})
                        </span>
                      )}
                    </p>
                  </div>

                  <div className="text-right text-xs">
                    <p className="inline-flex items-center gap-1 font-medium text-slate-900">
                      <Clock className="h-3.5 w-3.5 text-slate-500" />
                      {formatDateTimeWithTz(visit.first_seen_at)}
                      {visit.last_seen_at && visit.last_seen_at !== visit.first_seen_at
                        ? ` → ${formatDateTimeWithTz(visit.last_seen_at)}`
                        : ''}
                    </p>
                    <p className="text-[10px] font-mono text-slate-400">
                      {formatUtcIsoDisplay(visit.first_seen_at)}
                      {visit.last_seen_at && visit.last_seen_at !== visit.first_seen_at
                        ? ` → ${formatUtcIsoDisplay(visit.last_seen_at)}`
                        : ''}
                    </p>
                    <p className="text-[11px] text-slate-500">
                      Best score: <span className="font-mono font-semibold">{Number(visit.best_similarity_score).toFixed(3)}</span>{' '}
                      (not a probability) • {visit.sighting_count_sum} sighting(s)
                    </p>
                  </div>
                </div>

                {(visit.clock_adjusted || Number(visit.uncertainty_seconds || 0) > 0) && (
                  <div className="flex flex-wrap gap-2 text-[11px] text-slate-600 bg-slate-50 border border-slate-200 rounded px-2.5 py-1.5">
                    {visit.clock_adjusted && (
                      <span className="font-mono">
                        Raw time: {formatDateTimeWithTz(visit.raw_first_seen_at)} • Offset:{' '}
                        {visit.clock_offset_seconds > 0 ? '+' : ''}
                        {visit.clock_offset_seconds}s (adjusted = raw + offset)
                      </span>
                    )}
                    {Number(visit.uncertainty_seconds || 0) > 0 && (
                      <span className="font-mono text-amber-800">
                        Window uncertainty: &plusmn;{Number(visit.uncertainty_seconds).toFixed(1)}s
                      </span>
                    )}
                  </div>
                )}

                <div className="space-y-2 border-t border-slate-100 pt-2.5">
                  {(visit.detections || []).map((det) => (
                    <div
                      key={det.id}
                      data-testid="timeline-detection-item"
                      className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-slate-200 bg-slate-50/60 px-3 py-2 text-xs"
                    >
                      <div className="flex items-center gap-3">
                        <EvidenceThumbnail row={det} sizeClass="h-12 w-12" />
                        <div className="space-y-0.5">
                          <div className="flex flex-wrap items-center gap-1.5">
                            <span className="font-mono font-bold text-slate-900">
                              Score {Number(det.similarity_score).toFixed(3)}
                            </span>
                            <span className="text-[11px] text-slate-500">
                              (similarity score, not a probability • thresh {Number(det.threshold_used).toFixed(2)})
                            </span>
                            {reviewOff ? (
                              <StatusBadge status="detected" label="Detected" />
                            ) : (
                              <StatusBadge status={det.review_status} />
                            )}
                          </div>

                          <div className="flex flex-wrap items-center gap-1.5 text-[11px] text-slate-600">
                            <span>
                              {formatDateTimeWithTz(det.adjusted_event_time || det.event_time)} (
                              {formatUtcIsoDisplay(det.adjusted_event_time || det.event_time)})
                            </span>
                            {det.detection_ref && <span className="font-mono text-slate-500">• {det.detection_ref}</span>}
                            <span>• sightings: {det.sighting_count}</span>
                            {det.source_label && (
                              <span className="rounded bg-slate-100 border border-slate-200 px-1.5 py-0.5 text-[10px] text-slate-700">
                                {det.source_label}
                              </span>
                            )}
                            {det.local_track_id !== null && det.local_track_id !== undefined && (
                              <span
                                className="rounded bg-slate-200/80 px-1.5 py-0.5 font-mono text-[10px] text-slate-800"
                                title={det.local_track_scope_note || 'Within-camera session track only; never an identity.'}
                              >
                                Local Track #{det.local_track_id} (session only)
                              </span>
                            )}
                            {det.ambiguous && (
                              <span className="rounded bg-amber-100 px-1.5 py-0.5 text-[10px] font-semibold text-amber-900">
                                Ambiguous
                              </span>
                            )}
                            {det.uncertain && (
                              <span className="rounded bg-orange-100 px-1.5 py-0.5 text-[10px] font-semibold text-orange-900">
                                Uncertain
                              </span>
                            )}
                            {det.track_conflict && (
                              <span className="rounded bg-red-100 px-1.5 py-0.5 text-[10px] font-semibold text-red-900">
                                Track conflict
                              </span>
                            )}
                            {det.same_person_overlap && (
                              <span className="rounded bg-orange-100 px-1.5 py-0.5 text-[10px] font-semibold text-orange-950">
                                Camera overlap
                              </span>
                            )}
                          </div>
                        </div>
                      </div>

                      {onInspectDetection && (
                        <button
                          type="button"
                          onClick={() => onInspectDetection(det.id)}
                          className="inline-flex items-center gap-1 rounded-md border border-slate-300 bg-white px-2.5 py-1.5 text-xs font-semibold text-slate-700 hover:bg-slate-100"
                        >
                          <Eye className="h-3.5 w-3.5" />
                          {reviewOff ? 'Inspect' : 'Inspect / Review'}
                        </button>
                      )}
                    </div>
                  ))}
                </div>
              </li>
            )
          })}
        </ol>
      )}

      {hasUnplaced && (
        <section
          data-testid="timeline-unplaced-section"
          className="rounded-xl border border-amber-300 bg-amber-50/70 p-4 space-y-3"
        >
          <div>
            <h4 className="text-xs font-bold uppercase tracking-wide text-amber-950">
              Unplaced Events (Clock Unknown) — {unplacedEvents.length}
            </h4>
            <p className="text-xs text-amber-900 mt-0.5">
              Recorded video events processed with unknown wall-clock time are listed with relative video PTS offset and
              never interpolated onto the wall-clock timeline.
            </p>
          </div>
          <div className="space-y-2">
            {unplacedEvents.map((det) => (
              <div
                key={`unplaced-${det.id}`}
                data-testid="timeline-unplaced-item"
                className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-amber-200 bg-white px-3 py-2.5 text-xs"
              >
                <div className="flex items-center gap-3">
                  <EvidenceThumbnail row={det} sizeClass="h-12 w-12" />
                  <div className="space-y-0.5">
                    <div className="flex flex-wrap items-center gap-1.5">
                      <span className="font-mono font-bold text-slate-900">{det.camera_code_snapshot}</span>
                      <span className="text-slate-700">{det.camera_name_snapshot}</span>
                      {reviewOff ? (
                        <StatusBadge status="detected" label="Detected" />
                      ) : (
                        <StatusBadge status={det.review_status} />
                      )}
                    </div>
                    <p className="text-[11px] text-slate-600">{det.location_path_snapshot}</p>
                    <p className="text-[11px] font-mono text-amber-900">
                      {formatVideoClock(det.video_pts_ms_first)} • Score {Number(det.similarity_score).toFixed(3)} (not a
                      probability)
                      {det.local_track_id !== null && det.local_track_id !== undefined
                        ? ` • Local Track #${det.local_track_id}`
                        : ''}
                    </p>
                  </div>
                </div>
                {onInspectDetection && (
                  <button
                    type="button"
                    onClick={() => onInspectDetection(det.id)}
                    className="inline-flex items-center gap-1 rounded-md border border-slate-300 bg-white px-2.5 py-1.5 text-xs font-semibold text-slate-700 hover:bg-slate-50"
                  >
                    <Eye className="h-3.5 w-3.5" />
                    {reviewOff ? 'Inspect' : 'Inspect / Review'}
                  </button>
                )}
              </div>
            ))}
          </div>
        </section>
      )}
    </div>
  )
}
