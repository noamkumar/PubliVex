import { useCallback, useMemo, useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import {
  AlertTriangle,
  Camera,
  Clock,
  Eye,
  History,
  Layers,
  MapPin,
  ShieldAlert,
} from 'lucide-react'
import {
  DetectionDetailModal,
  EvidenceThumbnail,
  ReferenceComparisonPhoto,
} from '../components/DetectionDetailModal'
import { EmptyState } from '../components/EmptyState'
import { ErrorState } from '../components/ErrorState'
import { LoadingSpinner } from '../components/LoadingSpinner'
import { StatusBadge } from '../components/StatusBadge'
import { Timeline } from '../components/Timeline'
import { useAsyncData } from '../hooks/useAsyncData'
import { useAuthedFloorPlanImage } from '../hooks/useAuthedImage'
import { useDetectionReviewModal } from '../hooks/useDetectionReviewModal'
import {
  getCameras,
  getPersonTimeline,
  getPersonTimelineMap,
  getTimelinePersons,
} from '../services/api'
import { formatDateTime } from '../utils/formatters'

const SIGHTING_MAP_LEGEND = 'Numbers show the order of sightings, not a route. Gaps are unknown.'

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

function FloorPlanMapImage({ imageUrl, planName }) {
  const { src, loading, error } = useAuthedFloorPlanImage(imageUrl)
  if (src) {
    return <img src={src} alt={planName} draggable={false} className="h-full w-full object-fill select-none" />
  }
  return (
    <div className="flex h-full w-full items-center justify-center bg-slate-100 text-xs text-slate-500">
      {loading ? 'Loading floor plan schematic...' : error || 'Floor plan image unavailable'}
    </div>
  )
}

export function TrackingPage() {
  const [searchParams, setSearchParams] = useSearchParams()
  const queryPersonId = searchParams.get('person') || ''

  const [personSearch, setPersonSearch] = useState('')
  const [withEventsOnly, setWithEventsOnly] = useState(false)
  const [selectedPersonId, setSelectedPersonId] = useState(queryPersonId)
  const [statusFilter, setStatusFilter] = useState('confirmed_and_pending')
  const [cameraFilter, setCameraFilter] = useState('all')
  const [fromDate, setFromDate] = useState('')
  const [toDate, setToDate] = useState('')
  const [tzName, setTzName] = useState(() => defaultBrowserTz())
  const [activeTab, setActiveTab] = useState('timeline')
  const [selectedPlanId, setSelectedPlanId] = useState('')
  const [selectedMarkerCamId, setSelectedMarkerCamId] = useState(null)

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

  const filteredPersons = useMemo(() => {
    const items = metaData?.persons || []
    const needle = personSearch.trim().toLowerCase()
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
  }, [metaData, personSearch])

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

  const mapFetcher = useCallback(async () => {
    if (!activePersonId) return null
    return getPersonTimelineMap(activePersonId, {
      status_filter: statusFilter,
      camera_id: cameraFilter !== 'all' ? cameraFilter : '',
      from_ts: toUtcRangeIso(fromDate, 'start'),
      to_ts: toUtcRangeIso(toDate, 'end'),
      tz: tzName,
    })
  }, [activePersonId, statusFilter, cameraFilter, fromDate, toDate, tzName])

  const {
    data: mapData,
    loading: mapLoading,
    error: mapError,
    reload: reloadMap,
  } = useAsyncData(mapFetcher)

  const reviewModal = useDetectionReviewModal(
    useCallback(async () => {
      await Promise.all([reloadTimeline(), reloadMap(), reloadMeta()])
    }, [reloadTimeline, reloadMap, reloadMeta]),
  )

  const mapPlans = useMemo(() => mapData?.plans || [], [mapData])
  const activePlanEntry = useMemo(() => {
    if (!mapPlans.length) return null
    if (selectedPlanId) {
      const hit = mapPlans.find((p) => String(p.plan?.id) === String(selectedPlanId))
      if (hit) return hit
    }
    return mapPlans.find((p) => (p.markers || []).length > 0) || mapPlans[0]
  }, [mapPlans, selectedPlanId])

  const selectedMarker = useMemo(() => {
    if (!activePlanEntry || selectedMarkerCamId === null) return null
    return (activePlanEntry.markers || []).find((m) => m.camera?.camera_id === selectedMarkerCamId) || null
  }, [activePlanEntry, selectedMarkerCamId])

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

  const selectedSummary =
    timelineData?.person ||
    persons.find((p) => String(p.person_id) === String(activePersonId)) ||
    null

  const totalMappedMarkers = mapPlans.reduce((acc, p) => acc + (p.markers?.length || 0), 0)

  return (
    <div className="space-y-6">
      {/* Header & Controls */}
      <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm space-y-4">
        <div className="flex flex-wrap items-start justify-between gap-4">
          <div className="flex items-start gap-2.5">
            <History className="h-5 w-5 text-sky-600 mt-0.5 shrink-0" />
            <div>
              <h2 className="text-base font-semibold text-slate-900">Cross-Camera Sighting Timeline &amp; Map</h2>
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
                  Last Confirmed Sighting
                </p>
                {timelineData.last_confirmed_sighting ? (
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
                    <p className="text-[11px] text-slate-500 truncate">
                      {timelineData.last_confirmed_sighting.location_path_snapshot}
                    </p>
                  </div>
                ) : (
                  <div className="mt-1 text-xs text-slate-500">
                    {(timelineData.review_policy || 'required') === 'optional' &&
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
                <p className="text-[11px] font-semibold uppercase tracking-wide text-slate-500">Review Breakdown</p>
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
                offsets and uncertainty intervals. Review raw and adjusted timestamps below.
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
                Overlapping camera detections detected for the same profile across distinct cameras within uncertainty windows. Verify camera clock calibration and review candidate matches for possible false positive.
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
            {/* Main Timeline / By-Camera / Sighting Map Tabs */}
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
                  <button
                    type="button"
                    role="tab"
                    aria-selected={activeTab === 'map'}
                    onClick={() => setActiveTab('map')}
                    className={`rounded-lg px-3.5 py-1.5 text-xs sm:text-sm font-semibold transition-colors ${
                      activeTab === 'map'
                        ? 'bg-sky-600 text-white shadow-sm'
                        : 'bg-slate-100 text-slate-700 hover:bg-slate-200'
                    }`}
                  >
                    Sighting Map ({totalMappedMarkers} placed)
                  </button>
                </div>

                <span className="text-[11px] font-mono text-slate-500">
                  {timelineData.person.case_ref} • {statusFilter}
                </span>
              </div>

              {activeTab === 'timeline' && (
                <Timeline
                  visits={timelineData.visits}
                  gaps={timelineData.gaps}
                  unplacedEvents={timelineData.unplaced_events}
                  disclaimer={timelineData.disclaimer}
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
                          <p className="text-[11px] text-slate-500">
                            Verified: <strong>{rec.verified_count}</strong> • Pending: <strong>{rec.pending_count}</strong> •
                            Rejected: <strong>{rec.rejected_count}</strong>
                            {rec.unplaced_count > 0 ? ` • Unplaced: ${rec.unplaced_count}` : ''}
                          </p>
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

              {activeTab === 'map' && (
                <div data-testid="tracking-sighting-map-view" className="space-y-4">
                  {/* Required Verbatim Non-Route Legend */}
                  <div
                    data-testid="sighting-map-legend"
                    className="rounded-lg border border-sky-200 bg-sky-50 px-3.5 py-2.5 text-xs text-sky-950 space-y-1"
                  >
                    <p className="font-semibold">{mapData?.legend || SIGHTING_MAP_LEGEND}</p>
                    <p className="text-[11px] text-sky-800">
                      Numbered markers show chronological observation sequence at placed cameras only. Blue ring = First Sighting; Emerald ring = Last Confirmed Sighting.
                    </p>
                  </div>

                  {mapLoading && !mapData ? (
                    <LoadingSpinner label="Loading floor plan sighting map..." />
                  ) : mapError ? (
                    <ErrorState message={mapError} onRetry={reloadMap} />
                  ) : (
                    <>
                      {mapPlans.length === 0 ? (
                        <EmptyState
                          title="No active floor plans configured"
                          description="Administrators can upload floor plans and place cameras under Floor Plans."
                        />
                      ) : (
                        <>
                          {/* Plan Switcher */}
                          <div className="flex flex-wrap gap-2" role="group" aria-label="Floor plan switcher">
                            {mapPlans.map((entry) => {
                              const p = entry.plan
                              const active = activePlanEntry?.plan?.id === p.id
                              return (
                                <button
                                  key={p.id}
                                  type="button"
                                  onClick={() => {
                                    setSelectedPlanId(String(p.id))
                                    setSelectedMarkerCamId(null)
                                  }}
                                  className={`rounded-lg border px-3 py-1.5 text-xs font-semibold transition-colors ${
                                    active
                                      ? 'border-sky-600 bg-sky-600 text-white'
                                      : 'border-slate-300 bg-white text-slate-700 hover:bg-slate-50'
                                  }`}
                                >
                                  {p.name} ({p.visit_count ?? 0} visits)
                                </button>
                              )
                            })}
                          </div>

                          {/* Aspect-Ratio-Locked Sighting Map Container (No Lines/Routes) */}
                          {activePlanEntry && (
                            <div className="rounded-xl border border-slate-300 bg-slate-100 p-2">
                              <div
                                data-testid="sighting-map-canvas"
                                style={{
                                  aspectRatio: `${activePlanEntry.plan.width_px} / ${activePlanEntry.plan.height_px}`,
                                }}
                                className="relative w-full overflow-hidden rounded-lg bg-slate-200"
                              >
                                <FloorPlanMapImage
                                  imageUrl={activePlanEntry.plan.image_url}
                                  planName={activePlanEntry.plan.name}
                                />

                                {(activePlanEntry.markers || []).map((mk) => {
                                  const orderLabel = (mk.visits || []).map((v) => v.order).join(', ')
                                  const isSel = selectedMarkerCamId === mk.camera?.camera_id
                                  const ringClass = mk.has_last_confirmed_sighting
                                    ? 'ring-4 ring-emerald-400 border-emerald-900 bg-emerald-700 text-white'
                                    : mk.has_first_sighting
                                      ? 'ring-4 ring-sky-300 border-sky-900 bg-sky-700 text-white'
                                      : 'ring-2 ring-amber-300 border-amber-900 bg-amber-600 text-white'

                                  return (
                                    <button
                                      key={mk.camera?.camera_id}
                                      type="button"
                                      data-testid={`map-marker-${mk.camera?.camera_code}`}
                                      onClick={() => setSelectedMarkerCamId(mk.camera?.camera_id)}
                                      style={{ left: `${mk.x_norm * 100}%`, top: `${mk.y_norm * 100}%` }}
                                      aria-label={`Camera ${mk.camera?.camera_code} sightings ${orderLabel}`}
                                      className={`absolute -translate-x-1/2 -translate-y-1/2 flex flex-col items-center gap-0.5 rounded-lg border px-2 py-1 text-[10px] font-mono font-bold shadow-md transition-transform ${ringClass} ${
                                        isSel ? 'scale-110 z-20' : 'z-10 hover:scale-105'
                                      }`}
                                    >
                                      <span>#{orderLabel}</span>
                                      <span className="text-[9px] opacity-90">{mk.camera?.camera_code}</span>
                                    </button>
                                  )
                                })}
                              </div>
                            </div>
                          )}

                          {/* Selected Marker Visits Drawer/Panel */}
                          {selectedMarker && (
                            <div
                              data-testid="selected-marker-panel"
                              className="rounded-xl border border-sky-200 bg-sky-50/40 p-4 space-y-3"
                            >
                              <div className="flex flex-wrap items-center justify-between gap-2 border-b border-sky-100 pb-2">
                                <div>
                                  <p className="text-sm font-bold text-slate-900">
                                    {selectedMarker.camera?.camera_code} — {selectedMarker.camera?.camera_name}
                                  </p>
                                  <p className="text-xs text-slate-600">{selectedMarker.camera?.location_path}</p>
                                </div>
                                <button
                                  type="button"
                                  onClick={() => setSelectedMarkerCamId(null)}
                                  className="rounded border border-slate-300 bg-white px-2 py-0.5 text-xs text-slate-700"
                                >
                                  Close
                                </button>
                              </div>

                              <div className="space-y-2">
                                {(selectedMarker.visits || []).map((v) => (
                                  <div
                                    key={v.visit_id || v.order}
                                    className="rounded-lg border border-slate-200 bg-white p-3 flex flex-wrap items-center justify-between gap-3 text-xs"
                                  >
                                    <div className="flex items-center gap-3">
                                      <EvidenceThumbnail
                                        sizeClass="h-12 w-12"
                                        row={{
                                          id: v.thumbnail_detection_id,
                                          sighting_count: v.sighting_count,
                                          has_evidence: Boolean(v.thumbnail_detection_id),
                                        }}
                                      />
                                      <div className="space-y-0.5">
                                        <div className="flex flex-wrap items-center gap-1.5">
                                          <span className="font-mono font-bold text-slate-900">Sighting #{v.order}</span>
                                          {v.is_first_sighting && (
                                            <span className="rounded bg-sky-100 px-1.5 py-0.5 text-[10px] font-semibold text-sky-900">
                                              First Sighting
                                            </span>
                                          )}
                                          {v.is_last_confirmed_sighting && (
                                            <span className="rounded bg-emerald-100 px-1.5 py-0.5 text-[10px] font-semibold text-emerald-900">
                                              Last Confirmed
                                            </span>
                                          )}
                                        </div>
                                        <p className="text-slate-700">
                                          {v.first_time_local} — {v.last_time_local}
                                        </p>
                                        <p className="text-[11px] text-slate-500">
                                          Score: {Number(v.best_similarity_score || 0).toFixed(4)} (not a probability) •
                                          Verified: {v.status_counts?.verified ?? 0} • Pending:{' '}
                                          {v.status_counts?.pending ?? 0} • Rejected: {v.status_counts?.rejected ?? 0}
                                        </p>
                                      </div>
                                    </div>

                                    {v.thumbnail_detection_id && (
                                      <button
                                        type="button"
                                        onClick={() => reviewModal.openDetailModal(v.thumbnail_detection_id)}
                                        className="inline-flex items-center gap-1 rounded-lg border border-sky-300 bg-sky-50 px-3 py-1.5 text-xs font-semibold text-sky-900 hover:bg-sky-100"
                                      >
                                        <Eye className="h-3.5 w-3.5" />
                                        Inspect / Review
                                      </button>
                                    )}
                                  </div>
                                ))}
                              </div>
                            </div>
                          )}
                        </>
                      )}

                      {/* Unplaced Cameras, Stale Placements & Time-Unknown Events */}
                      <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
                        <div className="rounded-xl border border-slate-200 bg-slate-50 p-3 space-y-2">
                          <h4 className="text-xs font-semibold text-slate-900">
                            Unplaced Cameras in Timeline ({mapData?.unplaced_cameras?.length || 0})
                          </h4>
                          {(mapData?.unplaced_cameras || []).length === 0 ? (
                            <p className="text-[11px] text-slate-500">All observed cameras are placed on active floor plans.</p>
                          ) : (
                            <ul className="space-y-1.5 text-xs">
                              {mapData.unplaced_cameras.map((u) => (
                                <li key={u.camera?.camera_id} className="rounded bg-white border border-slate-200 p-2">
                                  <span className="font-mono font-semibold">{u.camera?.camera_code}</span> —{' '}
                                  {u.camera?.location_path} ({u.visits?.length || 0} visits; {u.reason})
                                </li>
                              ))}
                            </ul>
                          )}
                        </div>

                        <div className="rounded-xl border border-amber-200 bg-amber-50/50 p-3 space-y-2">
                          <h4 className="text-xs font-semibold text-amber-950">
                            Stale Placements ({mapData?.stale_placements?.length || 0}) &amp; Time Unknown ({mapData?.unplaced_events?.length || 0})
                          </h4>
                          {(mapData?.stale_placements || []).map((s) => (
                            <div key={s.camera?.camera_id} className="rounded bg-white border border-amber-200 p-2 text-xs">
                              <span className="font-mono font-semibold text-amber-900">{s.camera?.camera_code}</span> —{' '}
                              Needs re-placement ({s.reason})
                            </div>
                          ))}
                          {(mapData?.unplaced_events || []).map((ev) => (
                            <div
                              key={ev.id}
                              className="rounded bg-white border border-slate-200 p-2 text-xs flex items-center justify-between gap-2"
                            >
                              <span>
                                <strong className="font-mono">{ev.camera_code_snapshot}</strong> • Time unknown (
                                {ev.timestamp_source})
                              </span>
                              <button
                                type="button"
                                onClick={() => reviewModal.openDetailModal(ev.id)}
                                className="text-[11px] font-semibold text-sky-700 hover:underline"
                              >
                                Inspect
                              </button>
                            </div>
                          ))}
                          {(mapData?.stale_placements?.length || 0) === 0 &&
                            (mapData?.unplaced_events?.length || 0) === 0 && (
                              <p className="text-[11px] text-slate-500">No stale placements or time-unknown events.</p>
                            )}
                        </div>
                      </div>
                    </>
                  )}
                </div>
              )}
            </div>

            {/* Right Sidebar: Floor Plan Coverage Summary & Within-Camera Track Policy */}
            <aside className="xl:col-span-4 space-y-4">
              <div
                data-testid="tracking-map-summary-card"
                className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm space-y-2.5"
              >
                <div className="flex items-center gap-2">
                  <Layers className="h-4 w-4 text-sky-600" />
                  <h3 className="text-sm font-semibold text-slate-900">Spatial Floor &amp; Area Sighting Map</h3>
                </div>
                <p className="text-xs leading-relaxed text-slate-600">{SIGHTING_MAP_LEGEND}</p>
                <div className="text-xs text-slate-700 space-y-0.5 border-t border-slate-100 pt-2">
                  <p>
                    Placed camera nodes: <strong className="font-mono">{totalMappedMarkers}</strong>
                  </p>
                  <p>
                    Unplaced observed cameras:{' '}
                    <strong className="font-mono">{mapData?.unplaced_cameras?.length || 0}</strong>
                  </p>
                  <p>
                    Stale placements: <strong className="font-mono">{mapData?.stale_placements?.length || 0}</strong>
                  </p>
                </div>
                <button
                  type="button"
                  onClick={() => setActiveTab('map')}
                  className="w-full rounded-lg border border-sky-300 bg-sky-50 px-3 py-1.5 text-xs font-semibold text-sky-900 hover:bg-sky-100"
                >
                  Open Sighting Map
                </button>
              </div>

              <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm space-y-3">
                <h3 className="text-sm font-semibold text-slate-900">Within-Camera Track Policy</h3>
                <p className="text-xs leading-relaxed text-slate-600">
                  ByteTrack maintains continuity strictly within a single camera and processing session. Cross-camera
                  associations use enrolled CNN face embeddings and require human review verification.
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
