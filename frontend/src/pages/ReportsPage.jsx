import { useCallback, useState } from 'react'
import { CheckCircle2, Clock, Download, FileBarChart2, FileText, Users, XCircle } from 'lucide-react'
import { DataTable } from '../components/DataTable'
import { DemoBadge } from '../components/DemoBadge'
import { ErrorState } from '../components/ErrorState'
import { FilterBar } from '../components/FilterBar'
import { LoadingSpinner } from '../components/LoadingSpinner'
import { StatCard } from '../components/StatCard'
import { useAsyncData } from '../hooks/useAsyncData'
import { useToast } from '../hooks/useToast'
import { getDemoCameras, getDemoPersons, getReportData } from '../services/api'
import { buildDemoReportCsv, formatDateTime } from '../utils/formatters'

export function ReportsPage() {
  const { addToast } = useToast()
  const [filters, setFilters] = useState({
    personId: 'all',
    cameraId: 'all',
    dateFrom: '',
    dateTo: '',
  })

  const fetcher = useCallback(async () => {
    const [report, persons, cameras] = await Promise.all([
      getReportData(filters),
      getDemoPersons(),
      getDemoCameras(),
    ])
    return { ...report, persons, cameras }
  }, [filters])

  const { data, loading, error, reload } = useAsyncData(fetcher)

  const handleExportCsv = () => {
    if (!data?.rows || data.rows.length === 0) return
    const csvContent = buildDemoReportCsv(data.rows)
    const blob = new Blob([csvContent], { type: 'text/csv;charset=utf-8;' })
    const url = URL.createObjectURL(blob)
    const dateStamp = new Date().toISOString().slice(0, 10)
    const filename = `DEMO_publivex_report_${dateStamp}.csv`

    const link = document.createElement('a')
    link.href = url
    link.setAttribute('download', filename)
    document.body.appendChild(link)
    link.click()
    document.body.removeChild(link)
    URL.revokeObjectURL(url)

    addToast(`Exported ${filename} with DEMO column.`, 'success')
  }

  const columns = [
    {
      key: 'reference_id',
      header: 'Person Ref ID',
      render: (row) => (
        <div className="flex flex-col gap-1">
          <span className="font-mono font-semibold text-slate-900">{row.reference_id}</span>
          <DemoBadge className="w-fit" />
        </div>
      ),
    },
    {
      key: 'person_name',
      header: 'Person Name / Case',
      render: (row) => (
        <div>
          <p className="font-medium text-slate-900">{row.person_name}</p>
          <p className="text-xs text-slate-500 capitalize">{row.case_type}</p>
        </div>
      ),
    },
    {
      key: 'total_detections',
      header: 'Events',
      render: (row) => <span className="font-semibold">{row.total_detections}</span>,
    },
    {
      key: 'first_detection_at',
      header: 'First Detection',
      render: (row) => (
        <div className="text-xs">
          <p className="font-semibold text-slate-800">{row.first_camera_id}</p>
          <p className="text-slate-500">{formatDateTime(row.first_detection_at)}</p>
        </div>
      ),
    },
    {
      key: 'latest_detection_at',
      header: 'Latest Detection',
      render: (row) => (
        <div className="text-xs">
          <p className="font-semibold text-slate-800">{row.latest_camera_id}</p>
          <p className="text-slate-500">{formatDateTime(row.latest_detection_at)}</p>
        </div>
      ),
    },
    {
      key: 'breakdown',
      header: 'Review Breakdown',
      render: (row) => (
        <div className="text-xs text-slate-700 space-y-0.5">
          <p>Verified: {row.verified_count}</p>
          <p>Pending: {row.pending_count}</p>
          <p>Rejected: {row.rejected_count}</p>
        </div>
      ),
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
    <div className="space-y-5">
      <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm flex flex-wrap items-center justify-between gap-3">
        <div>
          <div className="flex items-center gap-2">
            <FileBarChart2 className="h-5 w-5 text-sky-600" />
            <h2 className="text-base font-semibold text-slate-900">Demo Incident & Detection Reports</h2>
            <DemoBadge />
          </div>
          <p className="text-xs text-slate-500">
            CSV exports include a DEMO column and are prefixed &ldquo;DEMO_&rdquo;. PDF generation arrives in Phase 9.
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            onClick={handleExportCsv}
            disabled={loading || !data?.rows?.length}
            className="inline-flex items-center gap-1.5 rounded-lg bg-sky-600 px-4 py-2 text-xs sm:text-sm font-semibold text-white hover:bg-sky-700 disabled:opacity-50"
          >
            <Download className="h-4 w-4" />
            Export CSV (DEMO_)
          </button>
          <button
            type="button"
            disabled
            title="Phase 9"
            className="inline-flex items-center gap-1.5 rounded-lg border border-slate-300 bg-slate-100 px-4 py-2 text-xs sm:text-sm font-medium text-slate-400 cursor-not-allowed"
          >
            <FileText className="h-4 w-4" />
            Export PDF (Phase 9)
          </button>
        </div>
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
        ]}
        onReset={() => setFilters({ personId: 'all', cameraId: 'all', dateFrom: '', dateTo: '' })}
      />

      {loading ? (
        <LoadingSpinner label="Generating demo report totals..." />
      ) : error ? (
        <ErrorState message={error} onRetry={reload} />
      ) : (
        <>
          <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-4">
            <StatCard title="Filtered Events" value={data.summary.totalEvents} icon={FileBarChart2} accent="sky" />
            <StatCard title="Unique Persons" value={data.summary.uniquePersons} icon={Users} accent="slate" />
            <StatCard title="Verified Matches" value={data.summary.verifiedMatches} icon={CheckCircle2} accent="emerald" />
            <StatCard
              title="Pending / Rejected"
              value={`${data.summary.pendingReviews} / ${data.summary.rejectedMatches}`}
              icon={data.summary.pendingReviews > 0 ? Clock : XCircle}
              accent="amber"
            />
          </div>

          <DataTable columns={columns} data={data.rows} keyField="person_id" />
        </>
      )}
    </div>
  )
}
