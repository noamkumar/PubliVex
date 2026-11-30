import { useCallback, useState } from 'react'
import { Route as RouteIcon } from 'lucide-react'
import { DemoBadge } from '../components/DemoBadge'
import { EmptyState } from '../components/EmptyState'
import { ErrorState } from '../components/ErrorState'
import { FloorMap } from '../components/FloorMap'
import { LoadingSpinner } from '../components/LoadingSpinner'
import { Timeline } from '../components/Timeline'
import { useAsyncData } from '../hooks/useAsyncData'
import { getDemoPersons, getTimeline } from '../services/api'

export function TrackingPage() {
  const personsFetcher = useCallback(() => getDemoPersons(), [])
  const { data: persons, loading: personsLoading, error: personsError, reload: reloadPersons } = useAsyncData(personsFetcher)

  const [selectedPersonId, setSelectedPersonId] = useState('')
  const [selectedFloorId, setSelectedFloorId] = useState('')

  const activePersonId = selectedPersonId || persons?.[0]?.id || ''

  const timelineFetcher = useCallback(
    () => (activePersonId ? getTimeline(activePersonId) : Promise.resolve(null)),
    [activePersonId],
  )
  const { data: trackingData, loading: trackLoading, error: trackError, reload: reloadTrack } = useAsyncData(timelineFetcher)

  if (personsLoading) return <LoadingSpinner label="Loading demo persons..." />
  if (personsError) return <ErrorState message={personsError} onRetry={reloadPersons} />
  if (!persons || persons.length === 0) {
    return <EmptyState title="No persons available" description="Enroll a demo person first to view timeline tracking." />
  }

  const activeFloorId = selectedFloorId || trackingData?.events?.[0]?.floor_id || 'rail-l1'

  return (
    <div className="space-y-6">
      <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm flex flex-wrap items-center justify-between gap-4">
        <div className="flex items-center gap-2.5">
          <RouteIcon className="h-5 w-5 text-sky-600" />
          <div>
            <div className="flex items-center gap-2">
              <h2 className="text-base font-semibold text-slate-900">Person Observation Timeline</h2>
              <DemoBadge />
            </div>
            <p className="text-xs text-slate-500">
              Displays observed demo camera locations in chronological order. Gaps appear as &ldquo;Unknown&rdquo;; no
              route prediction is made. Real person data is used from Phase 6/7.
            </p>
          </div>
        </div>

        <div className="min-w-[260px]">
          <label htmlFor="tracking-person-select" className="block text-xs font-medium text-slate-600 mb-1">
            Select Person
          </label>
          <select
            id="tracking-person-select"
            value={activePersonId}
            onChange={(e) => {
              setSelectedPersonId(e.target.value)
              setSelectedFloorId('')
            }}
            className="w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm font-medium text-slate-900 focus:border-sky-500 focus:outline-none"
          >
            {persons.map((p) => (
              <option key={p.id} value={p.id}>
                {p.reference_id} — {p.name}
              </option>
            ))}
          </select>
        </div>
      </div>

      {trackLoading ? (
        <LoadingSpinner label="Building chronological timeline..." />
      ) : trackError ? (
        <ErrorState message={trackError} onRetry={reloadTrack} />
      ) : !trackingData ? (
        <EmptyState title="Select a person" description="Choose a person to view their chronological demo events." />
      ) : (
        <div className="grid grid-cols-1 gap-6 xl:grid-cols-12">
          <div className="xl:col-span-6">
            <FloorMap
              floorPlans={trackingData.floorPlans}
              selectedFloorId={activeFloorId}
              onSelectFloor={setSelectedFloorId}
              cameras={trackingData.cameras}
              events={trackingData.events}
            />
          </div>
          <div className="xl:col-span-6 rounded-xl border border-slate-200 bg-white p-4 shadow-sm">
            <div className="mb-3 flex items-center justify-between">
              <h3 className="text-sm font-semibold text-slate-900">
                Chronological Events ({trackingData.person?.reference_id})
              </h3>
              <DemoBadge />
            </div>
            <Timeline items={trackingData.timeline} />
          </div>
        </div>
      )}
    </div>
  )
}
