import { useCallback, useState } from 'react'
import { CheckCircle2, Info, X, XCircle } from 'lucide-react'
import { DataTable } from '../components/DataTable'
import { DemoBadge } from '../components/DemoBadge'
import { ErrorState } from '../components/ErrorState'
import { FilterBar } from '../components/FilterBar'
import { LoadingSpinner } from '../components/LoadingSpinner'
import { StatusBadge } from '../components/StatusBadge'
import { useAsyncData } from '../hooks/useAsyncData'
import { useAuth } from '../hooks/useAuth'
import { useToast } from '../hooks/useToast'
import { getDemoCameras, getDemoPersons, getDetections, reviewDetection } from '../services/api'
import { formatCameraLocation, formatDateTime } from '../utils/formatters'

export function DetectionHistoryPage() {
  const { user } = useAuth()
  const { addToast } = useToast()

  const [filters, setFilters] = useState({
    personId: 'all',
    cameraId: 'all',
    dateFrom: '',
    dateTo: '',
    minScore: '',
    maxScore: '',
    reviewStatus: 'all',
  })

  const [selectedDetection, setSelectedDetection] = useState(null)
  const [rejectReason, setRejectReason] = useState('')
  const [reasonError, setReasonError] = useState('')
  const [reviewing, setReviewing] = useState(false)

  const fetcher = useCallback(async () => {
    const [detResult, persons, cameras] = await Promise.all([
      getDetections(filters),
      getDemoPersons(),
      getDemoCameras(),
    ])
    return { ...detResult, persons, cameras }
  }, [filters])

  const { data, loading, error, reload } = useAsyncData(fetcher)

  const personsById = Object.fromEntries((data?.persons || []).map((p) => [p.id, p]))

  const handleReview = async (decision) => {
    if (!selectedDetection) return
    if (decision === 'rejected' && !rejectReason.trim()) {
      setReasonError('Please enter a brief reason when rejecting a detection.')
      return
    }
    setReasonError('')
    setReviewing(true)
    try {
      const updated = await reviewDetection(
        selectedDetection.id,
        decision,
        decision === 'rejected' ? rejectReason : 'Confirmed in human review.',
        user?.username || 'operator',
      )
      addToast(`Marked detection ${updated.id} as ${decision}.`, 'success')
      setSelectedDetection(null)
      setRejectReason('')
      await reload()
    } catch (err) {
      addToast(err?.message || 'Failed to save review.', 'error')
    } finally {
      setReviewing(false)
    }
  }

  const columns = [
    {
      key: 'evidence',
      header: 'Evidence (Demo)',
      render: (row) => (
        <img
          src={row.evidence_image}
          alt={`Demo evidence for ${row.person_reference_id}`}
          className="h-12 w-20 rounded border border-slate-200 object-cover bg-slate-900"
        />
      ),
    },
    {
      key: 'person',
      header: 'Person',
      render: (row) => (
        <div>
          <p className="font-semibold text-slate-900">{row.person_reference_id}</p>
          <p className="text-xs text-slate-500">{row.person_name}</p>
        </div>
      ),
    },
    {
      key: 'camera',
      header: 'Camera & Location',
      render: (row) => (
        <div>
          <p className="font-medium text-slate-900">
            {row.camera_id} • {row.camera_name}
          </p>
          <p className="text-xs text-slate-500">{formatCameraLocation(row)}</p>
        </div>
      ),
    },
    {
      key: 'detected_at',
      header: 'Date / Time',
      render: (row) => <span className="text-xs text-slate-700">{formatDateTime(row.detected_at)}</span>,
    },
    {
      key: 'demo_score',
      header: 'Demo Score',
      render: (row) => (
        <span className="font-mono text-xs font-semibold text-slate-800">{row.demo_score.toFixed(2)} (demo)</span>
      ),
    },
    {
      key: 'review_status',
      header: 'Review Status',
      render: (row) => <StatusBadge status={row.review_status} />,
    },
  ]

  const personOptions = [
    { value: 'all', label: 'All persons' },
    ...(data?.persons || []).map((p) => ({ value: p.id, label: `${p.reference_id} — ${p.name}` })),
  ]
  const cameraOptions = [
    { value: 'all', label: 'All cameras' },
    ...(data?.cameras || []).map((c) => ({ value: c.camera_id, label: `${c.camera_id} — ${c.camera_name}` })),
  ]

  return (
    <div className="space-y-4">
      <div className="rounded-xl border border-amber-200 bg-amber-50/70 px-4 py-3 text-xs text-amber-950 flex flex-wrap items-center justify-between gap-2">
        <span className="flex items-center gap-2 font-medium">
          <Info className="h-4 w-4 text-amber-700 shrink-0" />
          A score is not a probability; human review is required. Click any row to compare reference vs evidence placeholders.
        </span>
        <DemoBadge />
      </div>

      <FilterBar
        filters={[
          {
            key: 'personId',
            label: 'Person',
            type: 'select',
            value: filters.personId,
            onChange: (val) => setFilters((prev) => ({ ...prev, personId: val })),
            options: personOptions,
          },
          {
            key: 'cameraId',
            label: 'Camera',
            type: 'select',
            value: filters.cameraId,
            onChange: (val) => setFilters((prev) => ({ ...prev, cameraId: val })),
            options: cameraOptions,
          },
          {
            key: 'reviewStatus',
            label: 'Review Status',
            type: 'select',
            value: filters.reviewStatus,
            onChange: (val) => setFilters((prev) => ({ ...prev, reviewStatus: val })),
            options: [
              { value: 'all', label: 'All statuses' },
              { value: 'pending', label: 'Pending' },
              { value: 'verified', label: 'Verified' },
              { value: 'rejected', label: 'Rejected' },
            ],
          },
          {
            key: 'dateFrom',
            label: 'From Date',
            type: 'date',
            value: filters.dateFrom,
            onChange: (val) => setFilters((prev) => ({ ...prev, dateFrom: val })),
          },
          {
            key: 'dateTo',
            label: 'To Date',
            type: 'date',
            value: filters.dateTo,
            onChange: (val) => setFilters((prev) => ({ ...prev, dateTo: val })),
          },
          {
            key: 'minScore',
            label: 'Min Score',
            type: 'number',
            min: 0,
            max: 1,
            step: 0.01,
            placeholder: '0.50',
            value: filters.minScore,
            onChange: (val) => setFilters((prev) => ({ ...prev, minScore: val })),
          },
          {
            key: 'maxScore',
            label: 'Max Score',
            type: 'number',
            min: 0,
            max: 1,
            step: 0.01,
            placeholder: '0.99',
            value: filters.maxScore,
            onChange: (val) => setFilters((prev) => ({ ...prev, maxScore: val })),
          },
        ]}
        onReset={() =>
          setFilters({
            personId: 'all',
            cameraId: 'all',
            dateFrom: '',
            dateTo: '',
            minScore: '',
            maxScore: '',
            reviewStatus: 'all',
          })
        }
      />

      {loading ? (
        <LoadingSpinner label="Loading demo detection history..." />
      ) : error ? (
        <ErrorState message={error} onRetry={reload} />
      ) : (
        <>
          {/* First & Latest Detection Bounds Per Person */}
          {data?.personBounds && data.personBounds.length > 0 && (
            <section aria-label="First and latest detection summary" className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm space-y-3">
              <div className="flex items-center justify-between">
                <h2 className="text-sm font-semibold text-slate-900">First & Latest Detection per Person</h2>
                <DemoBadge />
              </div>
              <div className="grid grid-cols-1 gap-3 md:grid-cols-2 xl:grid-cols-3">
                {data.personBounds.map((bound) => (
                  <div key={bound.person_id} className="rounded-lg border border-slate-200 bg-slate-50 p-3 text-xs space-y-1">
                    <div className="flex items-center justify-between font-semibold text-slate-900">
                      <span>{bound.person_reference_id}</span>
                      <span className="text-slate-500">{bound.totalCount} events</span>
                    </div>
                    <p className="text-slate-700 truncate">{bound.person_name}</p>
                    <p className="text-slate-600">
                      <span className="font-semibold">First:</span> {bound.firstDetection.camera_id} ({formatDateTime(bound.firstDetection.detected_at)})
                    </p>
                    <p className="text-slate-600">
                      <span className="font-semibold">Latest:</span> {bound.latestDetection.camera_id} ({formatDateTime(bound.latestDetection.detected_at)})
                    </p>
                  </div>
                ))}
              </div>
            </section>
          )}

          <DataTable
            columns={columns}
            data={data?.detections || []}
            keyField="id"
            onRowClick={(row) => {
              setSelectedDetection(row)
              setRejectReason(row.review_reason || '')
              setReasonError('')
            }}
          />
        </>
      )}

      {/* Detail Review Modal */}
      {selectedDetection && (
        <div
          role="dialog"
          aria-modal="true"
          aria-label="Detection detail comparison"
          className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/50 p-4"
        >
          <div className="w-full max-w-2xl rounded-xl border border-slate-200 bg-white p-5 shadow-xl space-y-4 max-h-[90vh] overflow-y-auto">
            <div className="flex items-center justify-between border-b border-slate-100 pb-3">
              <div className="flex items-center gap-2">
                <h3 className="text-base font-bold text-slate-900">
                  Detection {selectedDetection.id} — {selectedDetection.person_reference_id}
                </h3>
                <DemoBadge />
              </div>
              <button
                type="button"
                onClick={() => setSelectedDetection(null)}
                aria-label="Close detection detail"
                className="rounded p-1 text-slate-400 hover:bg-slate-100"
              >
                <X className="h-4 w-4" />
              </button>
            </div>

            <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
              <div className="rounded-lg border border-slate-200 p-3 text-center space-y-2">
                <p className="text-xs font-semibold uppercase tracking-wide text-slate-600">Reference Photo (Demo)</p>
                <img
                  src={personsById[selectedDetection.person_id]?.photo_url}
                  alt={selectedDetection.person_name}
                  className="mx-auto h-36 w-36 rounded-lg object-cover border border-slate-200"
                />
                <p className="text-xs text-slate-700 font-medium">{selectedDetection.person_name}</p>
              </div>
              <div className="rounded-lg border border-slate-200 p-3 text-center space-y-2">
                <p className="text-xs font-semibold uppercase tracking-wide text-slate-600">Evidence Frame (Demo)</p>
                <img
                  src={selectedDetection.evidence_image}
                  alt={`Evidence ${selectedDetection.id}`}
                  className="mx-auto h-36 w-56 rounded-lg object-cover border border-slate-200 bg-slate-900"
                />
                <p className="text-xs text-slate-700 font-medium">
                  {selectedDetection.camera_id} • {formatDateTime(selectedDetection.detected_at)}
                </p>
              </div>
            </div>

            <div className="rounded-lg bg-slate-50 p-3 text-xs space-y-1 text-slate-700">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <span>
                  <span className="font-semibold">Demo Score:</span>{' '}
                  <span className="font-mono font-bold">{selectedDetection.demo_score.toFixed(2)} (demo)</span>
                </span>
                <StatusBadge status={selectedDetection.review_status} />
              </div>
              <p className="text-amber-900 font-medium">A score is not a probability; human review is required.</p>
              <p>Location: {formatCameraLocation(selectedDetection)}</p>
              {selectedDetection.review_reason && (
                <p>Review notes: {selectedDetection.review_reason}</p>
              )}
            </div>

            <div className="space-y-2">
              <label htmlFor="detection-reject-reason" className="block text-xs font-medium text-slate-700">
                Verification / Rejection Reason (required to reject)
              </label>
              <input
                id="detection-reject-reason"
                type="text"
                value={rejectReason}
                onChange={(e) => {
                  setRejectReason(e.target.value)
                  setReasonError('')
                }}
                placeholder="Enter operator verification note or mismatch reason..."
                className="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm focus:border-sky-500 focus:outline-none"
              />
              {reasonError && (
                <p role="alert" className="text-xs font-medium text-red-600">
                  {reasonError}
                </p>
              )}
            </div>

            <div className="flex flex-wrap justify-end gap-2 border-t border-slate-100 pt-3">
              <button
                type="button"
                disabled={reviewing}
                onClick={() => handleReview('rejected')}
                className="inline-flex items-center gap-1.5 rounded-lg border border-red-300 bg-red-50 px-4 py-2 text-sm font-semibold text-red-700 hover:bg-red-100 disabled:opacity-50"
              >
                <XCircle className="h-4 w-4" />
                Reject
              </button>
              <button
                type="button"
                disabled={reviewing}
                onClick={() => handleReview('verified')}
                className="inline-flex items-center gap-1.5 rounded-lg bg-emerald-600 px-4 py-2 text-sm font-semibold text-white hover:bg-emerald-700 disabled:opacity-50"
              >
                <CheckCircle2 className="h-4 w-4" />
                Verify Match
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  )
}
