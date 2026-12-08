import { useCallback, useEffect, useMemo, useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import {
  AlertTriangle,
  Camera,
  Clock,
  History,
  MapPin,
  ShieldAlert,
} from 'lucide-react'
import {
  DetectionDetailModal,
  ReferenceComparisonPhoto,
} from '../components/DetectionDetailModal'
import { EmptyState } from '../components/EmptyState'
import { ErrorState } from '../components/ErrorState'
import { LoadingSpinner } from '../components/LoadingSpinner'
import { StatusBadge } from '../components/StatusBadge'
import { Timeline } from '../components/Timeline'
import { useAsyncData } from '../hooks/useAsyncData'
import { useAuth } from '../hooks/useAuth'
import { useDetectionReviewModal } from '../hooks/useDetectionReviewModal'
import { useNotifications } from '../hooks/useNotifications'
import {
  getCameras,
  getPersonTimeline,
  getTimelinePersons,
} from '../services/api'
import { formatDateTime } from '../utils/formatters'

function defaultBrowserTz() {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC'
  } catch {
    return 'UTC'
  }
}

function toUtcRangeIso(dateStr, boundary) {
  if (!dateStr) return ''
  const suffix = boundary === 'end' ? 'T23:59:59.999' : 'T00:00:00.000'
  const dt = new Date(`${dateStr}${suffix}`)
  if (Number.isNaN(dt.getTime())) return ''
  return dt.toISOString()
}

export function TrackingPage() {
  const { reviewPolicy: authReviewPolicy } = useAuth()
  const { wsConnected, detectionEventSeq, lastPersonEvent } = useNotifications()
  const [searchParams, setSearchParams] = useSearchParams()
  const queryPersonId = searchParams.get('person') || ''

  const [personSearch, setPersonSearch] = useState('')
  const [debouncedPersonSearch, setDebouncedPersonSearch] = useState('')
  const [withEventsOnly, setWithEventsOnly] = useState(false)
  const [selectedPersonId, setSelectedPersonId] = useState(queryPersonId)
  const [statusFilter, setStatusFilter] = useState('confirmed_and_pending')
  const [cameraFilter, setCameraFilter] = useState('all')
  const [fromDate, setFromDate] = useState('')
  const [toDate, setToDate] = useState('')
  const [tzName, setTzName] = useState(() => defaultBrowserTz())
  const [activeTab, setActiveTab] = useState('timeline')

  const tzOptions = useMemo(() => {
    const browserTz = defaultBrowserTz()
    return Array.from(new Set([browserTz, 'UTC', 'Asia/Kolkata', 'Europe/London', 'America/New_York']))
  }, [])

  const metaFetcher = useCallback(async () => {
    const [personsRes, camerasRes] = await Promise.all([
      getTimelinePersons({ with_events_only: withEventsOnly }),
      getCameras(),
    ])
    return {
      persons: personsRes?.items || [],
      cameras: camerasRes || [],
    }
  }, [withEventsOnly])

  const {
    data: metaData,
    loading: personsLoading,
    error: personsError,
    reload: reloadMeta,
  } = useAsyncData(metaFetcher)

  useEffect(() => {
    const timer = setTimeout(() => {
      setDebouncedPersonSearch(personSearch)
    }, 250)
    return () => clearTimeout(timer)
  }, [personSearch])

  const filteredPersons = useMemo(() => {
    const items = metaData?.persons || []
    const needle = debouncedPersonSearch.trim().toLowerCase()
    if (!needle) return items
    return items.filter(
      (p) =>
        String(p.case_ref || '')
          .toLowerCase()
          .includes(needle) ||
        String(p.display_name || '')
          .toLowerCase()
          .includes(needle),
    )
  }, [metaData, debouncedPersonSearch])

  const effectiveSelectedPersonId = queryPersonId || selectedPersonId
  const activePersonId = useMemo(() => {
    const allPersons = metaData?.persons || []
    if (
      effectiveSelectedPersonId &&
      allPersons.some((p) => String(p.person_id) === String(effectiveSelectedPersonId))
    ) {
      return String(effectiveSelectedPersonId)
    }
    if (filteredPersons[0]) return String(filteredPersons[0].person_id)
    if (allPersons[0]) return String(allPersons[0].person_id)
    return ''
  }, [effectiveSelectedPersonId, filteredPersons, metaData])

  const handleSelectPerson = (nextId) => {
    setSelectedPersonId(nextId)
    setSelectedMarkerCamId(null)
    const nextParams = new URLSearchParams(searchParams)
    if (nextId) {
      nextParams.set('person', nextId)
    } else {
      nextParams.delete('person')
    }
    setSearchParams(nextParams, { replace: true })
  }

  const timelineFetcher = useCallback(async () => {
    if (!activePersonId) return null
    return getPersonTimeline(activePersonId, {
      status_filter: statusFilter,
      camera_id: cameraFilter !== 'all' ? cameraFilter : '',
      from_ts: toUtcRangeIso(fromDate, 'start'),
      to_ts: toUtcRangeIso(toDate, 'end'),
    })
  }, [activePersonId, statusFilter, cameraFilter, fromDate, toDate])

  const {
    data: timelineData,
    loading: timelineLoading,
    error: timelineError,
    reload: reloadTimeline,
  } = useAsyncData(timelineFetcher)

  useEffect(() => {
    if (!detectionEventSeq && !lastPersonEvent) return undefined
    const timer = setTimeout(() => {
      reloadMeta()
      if (activePersonId) {
        reloadTimeline()
      }
    }, 250)
    return () => clearTimeout(timer)
  }, [detectionEventSeq, lastPersonEvent, activePersonId, reloadMeta, reloadTimeline])

  const reviewModal = useDetectionReviewModal(
    useCallback(async () => {
      await Promise.all([reloadTimeline(), reloadMeta()])
    }, [reloadTimeline, reloadMeta]),
  )

  if (personsLoading && !metaData) return <LoadingSpinner label="Loading enrolled persons for timeline..." />
  if (personsError) return <ErrorState message={personsError} onRetry={reloadMeta} />

  const persons = metaData?.persons || []
  const cameras = metaData?.cameras || []

  if (persons.length === 0) {
    return (
      <EmptyState
        title="No enrolled persons available"
        description="Register a person face profile first, then process camera streams to view sighting history."
      />
    )
  }

  const effReviewPolicy = timelineData?.review_policy || authReviewPolicy || 'off'
  const reviewOff = effReviewPolicy === 'off'
  const selectedSummary =
    timelineData?.person ||
    persons.find((p) => String(p.person_id) === String(activePersonId)) ||
    null

  return (
    <div className="space-y-6">
      {/* Header & Controls */}
      <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm space-y-4">
        <div className="flex flex-wrap items-start justify-between gap-4">
          <div className="flex items-start gap-2.5">
            <History className="h-5 w-5 text-sky-600 mt-0.5 shrink-0" />
            <div>
              <div className="flex flex-wrap items-center gap-2">
                <h2 className="text-base font-semibold text-slate-900">Cross-Camera Sighting Timeline</h2>
                {wsConnected && (
                  <span
                    data-testid="tracking-live-badge"
                    className="inline-flex items-center gap-1.5 rounded-full border border-emerald-200 bg-emerald-50 px-2 py-0.5 text-[11px] font-semibold text-emerald-800"
                  >
                    <span className="h-2 w-2 rounded-full bg-emerald-500 animate-pulse motion-reduce:animate-none" />
                    Live
                  </span>
                )}
              </div>
              <p className="text-xs text-slate-500">
                Chronological history of face-embedding candidate and confirmed sightings per enrolled person across
                registered cameras. Gaps are labeled &ldquo;Unknown&rdquo;; within-camera local track IDs are never
                cross-camera identities.
              </p>
            </div>
          </div>

          <div className="flex flex-wrap items-end gap-3">
            <div>
              <label htmlFor="tracking-person-search" className="block text-xs font-medium text-slate-600 mb-1">
                Filter Persons
              </label>
              <input
                id="tracking-person-search"
                type="text"
                value={personSearch}
                onChange={(e) => setPersonSearch(e.target.value)}
                placeholder="Case ref or name..."
                className="w-44 rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 text-sm focus:border-sky-500 focus:outline-none"
              />
            </div>

            <div className="min-w-[270px]">
              <label htmlFor="tracking-person-select" className="block text-xs font-medium text-slate-600 mb-1">
                Select Enrolled Person
              </label>
              <select
                id="tracking-person-select"
                value={activePersonId}
                onChange={(e) => handleSelectPerson(e.target.value)}
                className="w-full rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-sm font-medium text-slate-900 focus:border-sky-500 focus:outline-none"
              >
                {(filteredPersons.length > 0 ? filteredPersons : persons).map((p) => (
                  <option key={p.person_id} value={String(p.person_id)}>
                    {p.case_ref} — {p.display_name} ({p.total_events} events{p.status !== 'active' ? `, ${p.status}` : ''})
                  </option>
                ))}
              </select>
            </div>
          </div>
        </div>

        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-6 gap-3 border-t border-slate-100 pt-3">
          {!reviewOff && (
            <div>
              <label htmlFor="tracking-status-filter" className="block text-xs font-medium text-slate-600 mb-1">
                Review Policy Filter
              </label>
              <select
                id="tracking-status-filter"
                value={statusFilter}
                onChange={(e) => setStatusFilter(e.target.value)}
                className="w-full rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 text-xs font-medium text-slate-900 focus:border-sky-500 focus:outline-none"
              >
                <option value="confirmed_and_pending">Confirmed + Pending (Default)</option>
                <option value="confirmed_only">Confirmed Only (Verified)</option>
                <option value="all">All (incl. Rejected)</option>
              </select>
            </div>
          )}

          <div>
            <label htmlFor="tracking-camera-filter" className="block text-xs font-medium text-slate-600 mb-1">
              Camera Filter
            </label>
            <select
              id="tracking-camera-filter"
              value={cameraFilter}
              onChange={(e) => setCameraFilter(e.target.value)}
              className="w-full rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 text-xs font-medium text-slate-900 focus:border-sky-500 focus:outline-none"
            >
              <option value="all">All registered cameras</option>
              {cameras.map((cam) => (
                <option key={cam.id} value={String(cam.id)}>
                  {cam.camera_id} — {cam.name}
                </option>
              ))}
            </select>
          </div>

          <div>
            <label htmlFor="tracking-date-from" className="block text-xs font-medium text-slate-600 mb-1">
              From Date
            </label>
            <input
              id="tracking-date-from"
              type="date"
              value={fromDate}
              onChange={(e) => setFromDate(e.target.value)}
              className="w-full rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 text-xs focus:border-sky-500 focus:outline-none"
            />
          </div>

          <div>
            <label htmlFor="tracking-date-to" className="block text-xs font-medium text-slate-600 mb-1">
              To Date
            </label>
            <input
              id="tracking-date-to"
              type="date"
              value={toDate}
              onChange={(e) => setToDate(e.target.value)}
              className="w-full rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 text-xs focus:border-sky-500 focus:outline-none"
            />
          </div>

          <div>
            <label htmlFor="tracking-tz-select" className="block text-xs font-medium text-slate-600 mb-1">
              Display Timezone
            </label>
            <select
              id="tracking-tz-select"
              value={tzName}
              onChange={(e) => setTzName(e.target.value)}
              className="w-full rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 text-xs font-medium text-slate-900"
            >
              {tzOptions.map((tz) => (
                <option key={tz} value={tz}>
                  {tz}
                </option>
              ))}
            </select>
          </div>

          <div className="flex items-end pb-1">
            <label className="inline-flex items-center gap-2 text-xs font-medium text-slate-700 cursor-pointer">
              <input
                type="checkbox"
                checked={withEventsOnly}
                onChange={(e) => setWithEventsOnly(e.target.checked)}
                className="h-4 w-4 rounded border-slate-300 text-sky-600 focus:ring-sky-500"
              />
              <span>With detections only</span>
            </label>
          </div>
        </div>
      </div>

      {selectedSummary && selectedSummary.status !== 'active' && (
        <div
          role="status"
          data-testid="timeline-readonly-banner"
          className="rounded-xl border border-amber-300 bg-amber-50 px-4 py-3 text-xs font-medium text-amber-950 flex items-center gap-2"
        >
          <ShieldAlert className="h-4 w-4 shrink-0 text-amber-700" />
          <span>
            Profile status is <strong>{selectedSummary.status}</strong> (read-only historical record). Archived/resolved
            profiles are excluded from active live matching.
          </span>
        </div>
      )}

      {timelineLoading && !timelineData ? (
        <LoadingSpinner label="Building cross-camera timeline..." />
      ) : timelineError ? (
        <ErrorState message={timelineError} onRetry={reloadTimeline} />
      ) : !timelineData ? (
        <EmptyState title="Select a person" description="Choose an enrolled person to view their sighting timeline." />
      ) : (
        <>
          {/* Person Overview + KPI Cards */}
          <div className="grid grid-cols-1 gap-4 lg:grid-cols-12">
            <div className="lg:col-span-4 rounded-xl border border-slate-200 bg-white p-4 shadow-sm flex items-center gap-4">
              <div className="shrink-0">
                <ReferenceComparisonPhoto
                  personId={timelineData.person.person_id}
                  hasReferenceImage={timelineData.person.has_reference_image}
                  caseRef={timelineData.person.case_ref}
                />
              </div>
              <div className="space-y-1 min-w-0">
                <div className="flex flex-wrap items-center gap-1.5">
                  <span className="font-mono text-sm font-bold text-slate-900">{timelineData.person.case_ref}</span>
                  <StatusBadge status={timelineData.person.status} />
                </div>
                <p className="text-sm font-medium text-slate-800 truncate">{timelineData.person.display_name}</p>
                <p className="text-xs text-slate-500">Type: {timelineData.person.case_type}</p>
                <p className="text-xs text-slate-600 pt-1">
                  Matching events: <strong>{timelineData.total_matching_events}</strong>
                </p>
              </div>
            </div>

            <div className="lg:col-span-8 grid grid-cols-1 sm:grid-cols-2 xl:grid-cols-4 gap-3">
              <div data-testid="kpi-first-sighting" className="rounded-xl border border-slate-200 bg-white p-3.5 shadow-sm">
                <p className="text-[11px] font-semibold uppercase tracking-wide text-slate-500">First Sighting</p>
                {timelineData.first_sighting ? (
                  <div className="mt-1 space-y-0.5 text-xs">
                    <p className="font-semibold text-slate-900">
                      {formatDateTime(
                        timelineData.first_sighting.adjusted_event_time || timelineData.first_sighting.event_time,
                      )}
                    </p>
                    <p className="font-mono text-slate-700">{timelineData.first_sighting.camera_code_snapshot}</p>
                    {timelineData.first_sighting.source_label && (
                      <p className="text-[11px] font-medium text-slate-600">{timelineData.first_sighting.source_label}</p>
                    )}
                    <p className="text-[11px] text-slate-500 truncate">
                      {timelineData.first_sighting.location_path_snapshot}
                    </p>
                  </div>
                ) : (
                  <p className="mt-1 text-xs text-slate-500">None in current filter</p>
                )}
              </div>

              <div data-testid="kpi-last-confirmed" className="rounded-xl border border-slate-200 bg-white p-3.5 shadow-sm">
                <p className="text-[11px] font-semibold uppercase tracking-wide text-slate-500">
                  {reviewOff ? 'Last Detected Sighting' : 'Last Confirmed Sighting'}
                </p>
                {reviewOff ? (
                  timelineData.last_machine_matched_event ? (
                    <div className="mt-1 space-y-0.5 text-xs">
                      <p className="font-semibold text-slate-900">
                        {formatDateTime(
                          timelineData.last_machine_matched_event.adjusted_event_time ||
                            timelineData.last_machine_matched_event.event_time,
                        )}
                      </p>
                      <p className="font-mono text-slate-700">
                        {timelineData.last_machine_matched_event.camera_code_snapshot}
                      </p>
                      {timelineData.last_machine_matched_event.source_label && (
                        <p className="text-[11px] font-medium text-slate-600">
                          {timelineData.last_machine_matched_event.source_label}
                        </p>
                      )}
                      <p className="text-[11px] text-slate-500 truncate">
                        {timelineData.last_machine_matched_event.location_path_snapshot}
                      </p>
                    </div>
                  ) : (
                    <div className="mt-1 text-xs text-slate-500">
                      <p className="font-medium text-slate-700">None detected yet</p>
                    </div>
                  )
                ) : timelineData.last_confirmed_sighting ? (
                  <div className="mt-1 space-y-0.5 text-xs">
                    <p className="font-semibold text-emerald-800">
                      {formatDateTime(
                        timelineData.last_confirmed_sighting.adjusted_event_time ||
                          timelineData.last_confirmed_sighting.event_time,
                      )}
                    </p>
                    <p className="font-mono text-slate-700">
                      {timelineData.last_confirmed_sighting.camera_code_snapshot}
                    </p>
                    {timelineData.last_confirmed_sighting.source_label && (
                      <p className="text-[11px] font-medium text-slate-600">
                        {timelineData.last_confirmed_sighting.source_label}
                      </p>
                    )}
                    <p className="text-[11px] text-slate-500 truncate">
                      {timelineData.last_confirmed_sighting.location_path_snapshot}
                    </p>
                  </div>
                ) : (
                  <div className="mt-1 text-xs text-slate-500">
                    {timelineData.review_policy === 'optional' &&
                    timelineData.total_matching_events > 0 ? (
                      <>
                        <p className="font-medium text-slate-700">
                          {timelineData.last_confirmed_caption ||
                            'No human-verified sighting (review is optional in demo mode)'}
                        </p>
                        {timelineData.last_machine_matched_event && (
                          <p className="mt-1 text-[11px] text-sky-900">
                            Last machine-matched:{' '}
                            <span className="font-mono font-semibold">
                              {timelineData.last_machine_matched_event.camera_code_snapshot}
                            </span>{' '}
                            @{' '}
                            {formatDateTime(
                              timelineData.last_machine_matched_event.adjusted_event_time ||
                                timelineData.last_machine_matched_event.event_time,
                            )}
                          </p>
                        )}
                      </>
                    ) : (
                      <>
                        <p className="font-medium text-slate-700">None confirmed yet</p>
                        <p className="text-[11px]">Requires human verification</p>
                      </>
                    )}
                  </div>
                )}
              </div>

              <div className="rounded-xl border border-slate-200 bg-white p-3.5 shadow-sm">
                <p className="text-[11px] font-semibold uppercase tracking-wide text-slate-500">
                  {reviewOff ? 'Detected Events' : 'Review Breakdown'}
                </p>
                {reviewOff ? (
                  <div className="mt-1 space-y-0.5 text-xs text-slate-700">
                    <p>
                      Detected: <strong className="font-mono text-slate-900">{timelineData.total_matching_events}</strong>
                    </p>
                    {timelineData.track_conflict_count > 0 && (
                      <p className="text-[11px] text-slate-500">Conflicts: {timelineData.track_conflict_count}</p>
                    )}
                  </div>
                ) : (
                  <div className="mt-1 space-y-0.5 text-xs text-slate-700">
                    <p>
                      Verified: <strong className="font-mono text-emerald-700">{timelineData.confirmed_count}</strong>
                    </p>
                    <p>
                      Pending: <strong className="font-mono text-amber-700">{timelineData.pending_count}</strong>
                    </p>
                    <p className="text-[11px] text-slate-500">
                      Rejected: {timelineData.rejected_count}
                      {timelineData.track_conflict_count > 0 ? ` • Conflicts: ${timelineData.track_conflict_count}` : ''}
                    </p>
                  </div>
                )}
              </div>

              <div className="rounded-xl border border-slate-200 bg-white p-3.5 shadow-sm">
                <p className="text-[11px] font-semibold uppercase tracking-wide text-slate-500">Cameras Observed</p>
                <p className="mt-1 text-lg font-bold font-mono text-slate-900">
                  {timelineData.camera_records?.length ?? 0}
                </p>
                <p className="text-[11px] text-slate-500">
                  Unplaced (clock unknown): {timelineData.unplaced_count ?? 0}
                </p>
              </div>
            </div>
          </div>

          {timelineData.camera_scope_notice && (
            <div
              role="status"
              data-testid="timeline-camera-scope-notice"
              className="rounded-xl border border-amber-200 bg-amber-50 px-4 py-2.5 text-xs font-medium text-amber-950 flex items-center gap-2"
            >
              <ShieldAlert className="h-4 w-4 shrink-0 text-amber-700" />
              <span>{timelineData.camera_scope_notice}</span>
            </div>
          )}

          {timelineData.has_order_uncertainty && (
            <div
              role="alert"
              data-testid="timeline-order-uncertainty-banner"
              className="rounded-xl border border-amber-300 bg-amber-50 px-4 py-3 text-xs text-amber-950 flex items-start gap-2"
            >
              <AlertTriangle className="h-4 w-4 shrink-0 text-amber-700 mt-0.5" />
              <span>
                Chronological order uncertainty: one or more sighting windows overlap across cameras after applying clock
                offsets and uncertainty intervals. Inspect raw and adjusted timestamps below.
              </span>
            </div>
          )}

          {timelineData.has_same_person_overlap && (
            <div
              role="alert"
              data-testid="timeline-same-person-overlap-banner"
              className="rounded-xl border border-orange-300 bg-orange-50 px-4 py-3 text-xs text-orange-950 flex items-start gap-2"
            >
              <AlertTriangle className="h-4 w-4 shrink-0 text-orange-700 mt-0.5" />
              <span>
                {reviewOff
                  ? 'Overlapping camera detections detected for the same profile across distinct cameras within uncertainty windows. Check camera clock calibration and inspect candidate matches for possible false positive.'
                  : 'Overlapping camera detections detected for the same profile across distinct cameras within uncertainty windows. Verify camera clock calibration and review candidate matches for possible false positive.'}
              </span>
            </div>
          )}

          {timelineData.truncated && (
            <div
              role="status"
              data-testid="timeline-truncated-banner"
              className="rounded-xl border border-sky-300 bg-sky-50 px-4 py-3 text-xs text-sky-950 flex items-start gap-2"
            >
              <ShieldAlert className="h-4 w-4 shrink-0 text-sky-700 mt-0.5" />
              <span>
                {timelineData.truncation_message ||
                  'Timeline results reached the query display cap; narrow the camera or date range to inspect earlier records.'}
              </span>
            </div>
          )}

          <div className="grid grid-cols-1 gap-6 xl:grid-cols-12">
            {/* Main Timeline / By-Camera Tabs */}
            <div className="xl:col-span-8 rounded-xl border border-slate-200 bg-white p-4 shadow-sm space-y-4">
              <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-100 pb-3">
                <div role="tablist" aria-label="Timeline views" className="flex flex-wrap gap-2">
                  <button
                    type="button"
                    role="tab"
                    aria-selected={activeTab === 'timeline'}
                    onClick={() => setActiveTab('timeline')}
                    className={`rounded-lg px-3.5 py-1.5 text-xs sm:text-sm font-semibold transition-colors ${
                      activeTab === 'timeline'
                        ? 'bg-sky-600 text-white shadow-sm'
                        : 'bg-slate-100 text-slate-700 hover:bg-slate-200'
                    }`}
                  >
                    Chronological Timeline ({timelineData.visits?.length ?? 0} visits)
                  </button>
                  <button
                    type="button"
                    role="tab"
                    aria-selected={activeTab === 'cameras'}
                    onClick={() => setActiveTab('cameras')}
                    className={`rounded-lg px-3.5 py-1.5 text-xs sm:text-sm font-semibold transition-colors ${
                      activeTab === 'cameras'
                        ? 'bg-sky-600 text-white shadow-sm'
                        : 'bg-slate-100 text-slate-700 hover:bg-slate-200'
                    }`}
                  >
                    By-Camera Records ({timelineData.camera_records?.length ?? 0})
                  </button>
                </div>

                <span className="text-[11px] font-mono text-slate-500">
                  {timelineData.person.case_ref}
                  {!reviewOff ? ` • ${statusFilter}` : ''}
                </span>
              </div>

              {activeTab === 'timeline' && (
                <Timeline
                  visits={timelineData.visits}
                  gaps={timelineData.gaps}
                  unplacedEvents={timelineData.unplaced_events}
                  disclaimer={timelineData.disclaimer}
                  reviewPolicy={effReviewPolicy}
                  onInspectDetection={reviewModal.openDetailModal}
                />
              )}

              {activeTab === 'cameras' && (
                <div data-testid="timeline-by-camera-view" className="space-y-3">
                  {!timelineData.camera_records || timelineData.camera_records.length === 0 ? (
                    <EmptyState
                      title="No camera records"
                      description="No sightings matched the selected filters across registered cameras."
                    />
                  ) : (
                    timelineData.camera_records.map((rec) => (
                      <div
                        key={rec.camera_id}
                        className="rounded-xl border border-slate-200 bg-slate-50/70 p-4 flex flex-wrap items-center justify-between gap-3"
                      >
                        <div className="space-y-1">
                          <div className="flex flex-wrap items-center gap-2">
                            <Camera className="h-4 w-4 text-slate-500" />
                            <span className="font-mono text-xs font-bold text-slate-900">{rec.camera_code}</span>
                            <span className="text-sm font-semibold text-slate-900">{rec.camera_name}</span>
                            {rec.source_label && (
                              <span className="rounded bg-white border border-slate-200 px-1.5 py-0.5 text-[10px] font-medium text-slate-700">
                                {rec.source_label}
                              </span>
                            )}
                            {rec.clock_offset_seconds !== 0 && (
                              <span className="inline-flex items-center gap-1 rounded bg-amber-100 px-1.5 py-0.5 font-mono text-[10px] font-semibold text-amber-900">
                                <Clock className="h-3 w-3" />
                                offset {rec.clock_offset_seconds > 0 ? '+' : ''}
                                {rec.clock_offset_seconds}s
                              </span>
                            )}
                          </div>
                          <p className="flex items-center gap-1 text-xs text-slate-600">
                            <MapPin className="h-3.5 w-3.5 text-slate-400" />
                            {rec.location_path}
                          </p>
                          {rec.clock_note && <p className="text-[11px] text-slate-500">Clock note: {rec.clock_note}</p>}
                          {!reviewOff ? (
                            <p className="text-[11px] text-slate-500">
                              Verified: <strong>{rec.verified_count}</strong> • Pending: <strong>{rec.pending_count}</strong> •
                              Rejected: <strong>{rec.rejected_count}</strong>
                              {rec.unplaced_count > 0 ? ` • Unplaced: ${rec.unplaced_count}` : ''}
                            </p>
                          ) : (
                            <p className="text-[11px] text-slate-500">
                              Detected: <strong>{rec.event_count}</strong>
                              {rec.unplaced_count > 0 ? ` • Unplaced: ${rec.unplaced_count}` : ''}
                            </p>
                          )}
                        </div>

                        <div className="text-right space-y-1 text-xs">
                          <p className="font-mono font-semibold text-slate-900">
                            Best score: {Number(rec.best_similarity_score).toFixed(3)}
                          </p>
                          <p className="text-[11px] text-slate-600">
                            {rec.first_seen_at ? `First: ${formatDateTime(rec.first_seen_at)}` : 'No timestamped sightings'}
                          </p>
                          {rec.last_seen_at && (
                            <p className="text-[11px] text-slate-600">Last: {formatDateTime(rec.last_seen_at)}</p>
                          )}
                          <button
                            type="button"
                            onClick={() => {
                              setCameraFilter(String(rec.camera_id))
                              setActiveTab('timeline')
                            }}
                            className="rounded-md border border-slate-300 bg-white px-2.5 py-1 text-[11px] font-semibold text-slate-700 hover:bg-slate-100"
                          >
                            Filter timeline to camera
                          </button>
                        </div>
                      </div>
                    ))
                  )}
                </div>
              )}
            </div>

            {/* Right Sidebar: Within-Camera Track Policy */}
            <aside className="xl:col-span-4 space-y-4">
              <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm space-y-3">
                <h3 className="text-sm font-semibold text-slate-900">Within-Camera Track Policy</h3>
                <p className="text-xs leading-relaxed text-slate-600">
                  ByteTrack maintains continuity strictly within a single camera and processing session. Cross-camera
                  associations use enrolled CNN face embeddings
                  {reviewOff ? ' and represent machine matches from enrolled faces.' : ' and require human review verification.'}
                </p>
              </div>
            </aside>
          </div>
        </>
      )}

      <DetectionDetailModal
        detail={reviewModal.detail}
        detailLoading={reviewModal.detailLoading}
        conflictNotice={reviewModal.conflictNotice}
        reasonError={reviewModal.reasonError}
        reviewReason={reviewModal.reviewReason}
        reviewing={reviewModal.reviewing}
        onChangeReason={(val) => {
          reviewModal.setReviewReason(val)
        }}
        onReview={reviewModal.handleReview}
        onClose={reviewModal.closeDetailModal}
      />
    </div>
  )
}
