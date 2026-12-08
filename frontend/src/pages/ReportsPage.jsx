import { useCallback, useEffect, useMemo, useState } from 'react'
import {
  AlertTriangle,
  BarChart3,
  Camera,
  Clock,
  Download,
  FileBarChart2,
  FileSpreadsheet,
  FileText,
  History,
  RefreshCw,
  ShieldAlert,
  Users,
} from 'lucide-react'
import {
  Bar,
  BarChart,
  CartesianGrid,
  Legend,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts'
import { EmptyState } from '../components/EmptyState'
import { ErrorState } from '../components/ErrorState'
import { LoadingSpinner } from '../components/LoadingSpinner'
import { StatCard } from '../components/StatCard'
import { StatusBadge } from '../components/StatusBadge'
import { useAsyncData } from '../hooks/useAsyncData'
import { useAuth } from '../hooks/useAuth'
import { useNotifications } from '../hooks/useNotifications'
import { useToast } from '../hooks/useToast'
import {
  exportReport,
  getCameraReport,
  getCameras,
  getDateReport,
  getFirstLastReport,
  getPersonReport,
  getReportExports,
  getTimelinePersons,
} from '../services/api'
import { formatDateTime } from '../utils/formatters'

const TABS = [
  { id: 'person', label: 'Person-wise' },
  { id: 'camera', label: 'Camera-wise' },
  { id: 'date', label: 'Date-wise' },
  { id: 'first_last', label: 'First & Last Detection' },
]

function defaultBrowserTz() {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC'
  } catch {
    return 'UTC'
  }
}

export function ReportsPage() {
  const { role, reviewPolicy: authReviewPolicy } = useAuth()
  const { addToast } = useToast()
  const { detectionEventSeq, lastPersonEvent } = useNotifications()
  const [autoRefresh, setAutoRefresh] = useState(false)
  const isAdmin = role === 'admin'

  const [activeTab, setActiveTab] = useState('person')
  const [personIdFilter, setPersonIdFilter] = useState('all')
  const [cameraIdFilter, setCameraIdFilter] = useState('all')
  const [fromDate, setFromDate] = useState('')
  const [toDate, setToDate] = useState('')
  const [tzName, setTzName] = useState(() => defaultBrowserTz())
  const [policy, setPolicy] = useState('confirmed_and_pending')
  const [includeNames, setIncludeNames] = useState(false)

  // Export modal state
  const [exportOpen, setExportOpen] = useState(false)
  const [exportFormat, setExportFormat] = useState('csv')
  const [reasonCategory, setReasonCategory] = useState('')
  const [exportNote, setExportNote] = useState('')
  const [exportIncludeNames, setExportIncludeNames] = useState(false)
  const [exportIncludePhotos, setExportIncludePhotos] = useState(false)
  const [exportError, setExportError] = useState('')
  const [exporting, setExporting] = useState(false)

  const tzOptions = useMemo(() => {
    const b = defaultBrowserTz()
    return Array.from(new Set([b, 'UTC', 'Asia/Kolkata', 'Europe/London', 'America/New_York']))
  }, [])

  const fetcher = useCallback(async () => {
    const reqFilters = {
      person_id: personIdFilter !== 'all' ? Number(personIdFilter) : undefined,
      camera_id: cameraIdFilter !== 'all' ? Number(cameraIdFilter) : undefined,
      from: fromDate || undefined,
      to: toDate || undefined,
      policy,
      tz: tzName,
      include_names: isAdmin && includeNames,
    }

    const reportPromise =
      activeTab === 'person'
        ? getPersonReport(reqFilters)
        : activeTab === 'camera'
          ? getCameraReport(reqFilters)
          : activeTab === 'date'
            ? getDateReport(reqFilters)
            : getFirstLastReport(reqFilters)

    const [report, personsRes, camerasRes, exportsRes] = await Promise.all([
      reportPromise,
      getTimelinePersons(),
      getCameras(),
      isAdmin ? getReportExports({ limit: 25, offset: 0 }).catch(() => ({ items: [] })) : Promise.resolve(null),
    ])

    return {
      report,
      persons: personsRes?.items || [],
      cameras: camerasRes || [],
      exportHistory: exportsRes?.items || [],
    }
  }, [activeTab, personIdFilter, cameraIdFilter, fromDate, toDate, tzName, policy, includeNames, isAdmin])

  const { data, loading, error, reload } = useAsyncData(fetcher)

  useEffect(() => {
    if (!autoRefresh) return undefined
    if (!detectionEventSeq && !lastPersonEvent) return undefined
    const timer = setTimeout(() => {
      reload()
    }, 300)
    return () => clearTimeout(timer)
  }, [autoRefresh, detectionEventSeq, lastPersonEvent, reload])

  const openExportModal = () => {
    setExportFormat('csv')
    setReasonCategory('')
    setExportNote('')
    setExportIncludeNames(isAdmin && includeNames)
    setExportIncludePhotos(false)
    setExportError('')
    setExportOpen(true)
  }

  const handleExportSubmit = async (e) => {
    e.preventDefault()
    if (!reasonCategory) {
      setExportError('Please select a reason category before exporting.')
      return
    }
    setExportError('')
    setExporting(true)
    try {
      const filtersPayload = {
        policy,
      }
      if (personIdFilter !== 'all') filtersPayload.person_ids = [Number(personIdFilter)]
      if (cameraIdFilter !== 'all') filtersPayload.camera_ids = [Number(cameraIdFilter)]
      if (fromDate) filtersPayload.from = fromDate
      if (toDate) filtersPayload.to = toDate

      const { blob, filename } = await exportReport({
        report_type: activeTab,
        filters: filtersPayload,
        format: exportFormat,
        tz: tzName,
        reason_category: reasonCategory,
        note: exportNote.trim() || null,
        include_photos: exportFormat === 'pdf' ? exportIncludePhotos : false,
        include_names: exportIncludeNames,
      })

      const url = URL.createObjectURL(blob)
      const link = document.createElement('a')
      link.href = url
      link.setAttribute('download', filename)
      document.body.appendChild(link)
      link.click()
      document.body.removeChild(link)
      URL.revokeObjectURL(url)

      addToast(`Exported ${filename}.`, 'success')
      setExportOpen(false)
      await reload()
    } catch (err) {
      setExportError(err?.message || 'Report export failed.')
    } finally {
      setExporting(false)
    }
  }

  if (loading && !data) return <LoadingSpinner label="Loading reports..." />

  const report = data?.report?.header?.report_type === activeTab ? data.report : null
  const header = report?.header || null
  const effReviewPolicy = header?.review_policy || authReviewPolicy || 'off'
  const reviewOff = effReviewPolicy === 'off'
  const persons = data?.persons || []
  const cameras = data?.cameras || []
  const exportHistory = data?.exportHistory || []

  return (
    <div className="space-y-5">
      {/* Header & Controlled Export Trigger */}
      <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-start gap-2.5">
          <FileBarChart2 className="h-5 w-5 text-sky-600 mt-0.5 shrink-0" />
          <div>
            <h2 className="text-base font-semibold text-slate-900">
              {reviewOff ? 'Sighting & Audit Reports' : 'Operational Sighting & Audit Reports'}
            </h2>
            <p className="text-xs text-slate-500">
              {reviewOff
                ? 'All counts and milestones reflect stored SQLite records. Scores are similarity values, not identity probabilities.'
                : 'All counts and milestones reflect stored SQLite records and configured verification policies. Scores are similarity values, not identity probabilities.'}
            </p>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <label className="inline-flex items-center gap-1.5 rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 text-xs font-medium text-slate-700 cursor-pointer hover:bg-slate-50">
            <input
              type="checkbox"
              checked={autoRefresh}
              onChange={(e) => setAutoRefresh(e.target.checked)}
              data-testid="reports-auto-refresh-toggle"
              className="rounded border-slate-300 text-sky-600 focus:ring-sky-500"
            />
            Auto-refresh
          </label>
          <button
            type="button"
            onClick={reload}
            disabled={loading}
            data-testid="reports-refresh-btn"
            className="inline-flex items-center gap-1.5 rounded-lg border border-slate-300 bg-white px-3 py-2 text-xs font-semibold text-slate-700 hover:bg-slate-50 disabled:opacity-50"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${loading ? 'animate-spin motion-reduce:animate-none' : ''}`} />
            Refresh
          </button>
          <button
            type="button"
            disabled={!isAdmin}
            onClick={openExportModal}
            data-testid="reports-export-button"
            title={isAdmin ? 'Export CSV or PDF report' : 'Export requires an administrator'}
            className="inline-flex items-center gap-1.5 rounded-lg bg-slate-900 px-3.5 py-2 text-xs font-semibold text-white hover:bg-slate-800 disabled:cursor-not-allowed disabled:opacity-45"
          >
            <Download className="h-4 w-4" />
            Export Report
          </button>
          {!isAdmin && (
            <span data-testid="export-admin-only-note" className="text-[11px] font-medium text-amber-800 bg-amber-50 border border-amber-200 rounded px-2 py-1">
              Export requires an administrator
            </span>
          )}
        </div>
      </div>

      {/* Report Tabs */}
      <div className="flex flex-wrap gap-2 border-b border-slate-200 pb-2" role="tablist" aria-label="Report types">
        {TABS.map((tab) => {
          const active = activeTab === tab.id
          return (
            <button
              key={tab.id}
              type="button"
              role="tab"
              aria-selected={active}
              onClick={() => setActiveTab(tab.id)}
              className={`rounded-lg px-3.5 py-1.5 text-xs sm:text-sm font-semibold transition-colors ${
                active ? 'bg-sky-600 text-white' : 'bg-white border border-slate-300 text-slate-700 hover:bg-slate-50'
              }`}
            >
              {tab.label}
            </button>
          )
        })}
      </div>

      {/* Shared Filters */}
      <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-6">
        <div>
          <label htmlFor="rep-person" className="block text-[11px] font-medium text-slate-600 mb-1">
            Person Profile
          </label>
          <select
            id="rep-person"
            value={personIdFilter}
            onChange={(e) => setPersonIdFilter(e.target.value)}
            className="w-full rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 text-xs"
          >
            <option value="all">All Enrolled Persons</option>
            {persons.map((p) => (
              <option key={p.person_id} value={String(p.person_id)}>
                {p.case_ref} — {p.display_name}
              </option>
            ))}
          </select>
        </div>

        <div>
          <label htmlFor="rep-camera" className="block text-[11px] font-medium text-slate-600 mb-1">
            Camera
          </label>
          <select
            id="rep-camera"
            value={cameraIdFilter}
            onChange={(e) => setCameraIdFilter(e.target.value)}
            className="w-full rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 text-xs"
          >
            <option value="all">All Cameras</option>
            {cameras.map((c) => (
              <option key={c.id} value={String(c.id)}>
                {c.camera_id} — {c.name}
              </option>
            ))}
          </select>
        </div>

        <div>
          <label htmlFor="rep-from" className="block text-[11px] font-medium text-slate-600 mb-1">
            From Date
          </label>
          <input
            id="rep-from"
            type="date"
            value={fromDate}
            onChange={(e) => setFromDate(e.target.value)}
            className="w-full rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 text-xs"
          />
        </div>

        <div>
          <label htmlFor="rep-to" className="block text-[11px] font-medium text-slate-600 mb-1">
            To Date
          </label>
          <input
            id="rep-to"
            type="date"
            value={toDate}
            onChange={(e) => setToDate(e.target.value)}
            className="w-full rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 text-xs"
          />
        </div>

        {!reviewOff && (
          <div>
            <label htmlFor="rep-policy" className="block text-[11px] font-medium text-slate-600 mb-1">
              Verification Policy
            </label>
            <select
              id="rep-policy"
              value={policy}
              onChange={(e) => setPolicy(e.target.value)}
              className="w-full rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 text-xs"
            >
              <option value="confirmed_and_pending">Confirmed + Pending</option>
              <option value="confirmed_only">Confirmed Only (Verified)</option>
              <option value="include_rejected">All (Include Rejected)</option>
            </select>
          </div>
        )}

        <div>
          <label htmlFor="rep-tz" className="block text-[11px] font-medium text-slate-600 mb-1">
            Timezone
          </label>
          <select
            id="rep-tz"
            value={tzName}
            onChange={(e) => setTzName(e.target.value)}
            className="w-full rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 text-xs"
          >
            {tzOptions.map((tz) => (
              <option key={tz} value={tz}>
                {tz}
              </option>
            ))}
          </select>
        </div>

        {isAdmin && (
          <div className="sm:col-span-2 lg:col-span-6 border-t border-slate-100 pt-2 flex flex-wrap items-center justify-between gap-2 text-xs">
            <label className="inline-flex items-center gap-2 font-medium text-slate-700 cursor-pointer">
              <input
                type="checkbox"
                checked={includeNames}
                onChange={(e) => setIncludeNames(e.target.checked)}
                className="h-4 w-4 rounded border-slate-300 text-sky-600"
              />
              <span>Include Person Names in View (Admin Only — PII hidden by default)</span>
            </label>
            <span className="text-[11px] text-slate-500">Default reports use case references only.</span>
          </div>
        )}
      </div>

      {/* Report Metadata Header & Disclaimers */}
      {header && (
        <div
          data-testid="report-metadata-header"
          className="rounded-xl border border-slate-200 bg-slate-50 p-3.5 text-xs text-slate-700 space-y-1.5"
        >
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span>
              <strong>Generated:</strong> {header.generated_at_local} ({header.timezone}) by{' '}
              <span className="font-mono">{header.generated_by}</span> • <strong>Policy:</strong> {header.policy}
            </span>
            <span
              className={`rounded-full border px-2 py-0.5 text-[11px] font-semibold ${
                header.calibration?.calibrated
                  ? 'border-emerald-200 bg-emerald-50 text-emerald-900'
                  : 'border-amber-300 bg-amber-100 text-amber-950'
              }`}
            >
              {header.calibration?.label || 'NOT CALIBRATED'}
            </span>
          </div>
          <p className="text-[11px] text-slate-600">{header.disclaimer}</p>
        </div>
      )}

      {loading && !data ? (
        <LoadingSpinner label="Generating report from stored data..." />
      ) : error ? (
        <ErrorState message={error} onRetry={reload} />
      ) : !report ? (
        <EmptyState title="No report data" description="Adjust filters and try again." />
      ) : (
        <>
          {/* PERSON-WISE TAB */}
          {activeTab === 'person' && (
            <div data-testid="report-person-view" className="space-y-4">
              <div className={`grid grid-cols-1 gap-3 sm:grid-cols-2 ${reviewOff ? 'lg:grid-cols-3' : 'lg:grid-cols-5'}`}>
                <StatCard title="Persons Included" value={report.totals?.persons ?? 0} icon={Users} accent="sky" />
                <StatCard title={reviewOff ? 'Total Detected Events' : 'Total Candidate Events'} value={report.totals?.total_events ?? 0} accent="slate" />
                {!reviewOff && <StatCard title="Verified" value={report.totals?.verified ?? 0} accent="emerald" />}
                {!reviewOff && <StatCard title="Pending" value={report.totals?.pending ?? 0} accent="amber" />}
                <StatCard title="Time Unknown Events" value={report.totals?.unplaced_events ?? 0} accent="slate" />
              </div>

              {(report.sections || []).length === 0 ? (
                <EmptyState
                  title="No person sightings match current filters"
                  description={reviewOff ? 'Try broadening filters.' : 'Try broadening filters or verification policy.'}
                />
              ) : (
                <div className="space-y-4">
                  {report.sections.map((sec) => (
                    <div key={sec.person.person_id} className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm space-y-3">
                      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-100 pb-2">
                        <div>
                          <span className="font-mono text-sm font-bold text-slate-900">{sec.person.case_ref}</span>
                          {sec.person.display_name && (
                            <span className="ml-2 text-sm font-medium text-slate-700">{sec.person.display_name}</span>
                          )}
                          <span className="ml-2 text-xs text-slate-500">({sec.person.case_type})</span>
                        </div>
                        <div className="text-xs text-slate-600">
                          {reviewOff ? (
                            <span>Detected: <strong>{sec.counts.total}</strong></span>
                          ) : (
                            <>
                              Total: <strong>{sec.counts.total}</strong> • V: <strong className="text-emerald-700">{sec.counts.verified}</strong> • P: <strong className="text-amber-700">{sec.counts.pending}</strong> • R: {sec.counts.rejected}
                            </>
                          )}
                        </div>
                      </div>

                      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 text-xs">
                        <div className="rounded-lg bg-slate-50 p-2.5">
                          <p className="font-semibold text-slate-600">First Sighting</p>
                          {sec.first_sighting ? (
                            <p className="text-slate-900 mt-0.5">
                              {sec.first_sighting.camera_code}
                              {sec.first_sighting.source_label ? ` (${sec.first_sighting.source_label})` : ''} —{' '}
                              {sec.first_sighting.event_time_local} ({sec.first_sighting.location_path})
                            </p>
                          ) : (
                            <p className="text-slate-500 mt-0.5">None in range</p>
                          )}
                        </div>
                        <div className="rounded-lg bg-slate-50 p-2.5">
                          <p className="font-semibold text-slate-600">
                            {reviewOff ? 'Last Detected Sighting' : 'Last Confirmed Sighting'}
                          </p>
                          {reviewOff ? (
                            sec.last_machine_matched_event ? (
                              <p className="text-slate-900 mt-0.5">
                                {sec.last_machine_matched_event.camera_code}
                                {sec.last_machine_matched_event.source_label
                                  ? ` (${sec.last_machine_matched_event.source_label})`
                                  : ''}{' '}
                                — {sec.last_machine_matched_event.event_time_local}
                              </p>
                            ) : (
                              <p className="text-slate-500 mt-0.5">None in range</p>
                            )
                          ) : sec.last_confirmed_sighting ? (
                            <p className="text-emerald-900 mt-0.5">
                              {sec.last_confirmed_sighting.camera_code}
                              {sec.last_confirmed_sighting.source_label ? ` (${sec.last_confirmed_sighting.source_label})` : ''} —{' '}
                              {sec.last_confirmed_sighting.event_time_local}
                            </p>
                          ) : header?.review_policy === 'optional' && sec.counts?.total > 0 ? (
                            <div className="mt-0.5 space-y-0.5">
                              <p className="text-slate-700 font-medium">
                                {sec.last_confirmed_caption || 'No human-verified sighting (review is optional in demo mode)'}
                              </p>
                              {sec.last_machine_matched_event && (
                                <p className="text-[11px] text-sky-900">
                                  Last machine-matched:{' '}
                                  {sec.last_machine_matched_event.camera_code} —{' '}
                                  {sec.last_machine_matched_event.event_time_local}
                                </p>
                              )}
                            </div>
                          ) : (
                            <p className="text-slate-500 mt-0.5">None confirmed yet</p>
                          )}
                        </div>
                      </div>

                      {sec.visits?.length > 0 && (
                        <div className="overflow-x-auto">
                          <table className="min-w-full divide-y divide-slate-200 text-xs">
                            <thead className="bg-slate-50 text-left text-slate-600">
                              <tr>
                                <th className="px-2.5 py-1.5">#</th>
                                <th className="px-2.5 py-1.5">Camera &amp; Location</th>
                                <th className="px-2.5 py-1.5">Start ({header?.timezone})</th>
                                <th className="px-2.5 py-1.5">End ({header?.timezone})</th>
                                <th className="px-2.5 py-1.5">Basis</th>
                                <th className="px-2.5 py-1.5">{reviewOff ? 'Detected' : 'Events (V/P/R)'}</th>
                                <th className="px-2.5 py-1.5">Best Score</th>
                              </tr>
                            </thead>
                            <tbody className="divide-y divide-slate-100">
                              {sec.visits.map((v) => (
                                <tr key={v.order}>
                                  <td className="px-2.5 py-1.5 font-mono font-semibold">{v.order}</td>
                                  <td className="px-2.5 py-1.5">
                                    <span className="font-mono font-semibold">{v.camera_code}</span> • {v.location_path}
                                    {v.source_label && (
                                      <p className="text-[10px] text-slate-500">{v.source_label}</p>
                                    )}
                                  </td>
                                  <td className="px-2.5 py-1.5">{v.first_seen_local}</td>
                                  <td className="px-2.5 py-1.5">{v.last_seen_local}</td>
                                  <td className="px-2.5 py-1.5 font-mono text-[11px]">{v.time_basis}</td>
                                  <td className="px-2.5 py-1.5 font-mono">
                                    {reviewOff
                                      ? v.event_count
                                      : `${v.event_count} (${v.verified_count}/${v.pending_count}/${v.rejected_count})`}
                                  </td>
                                  <td className="px-2.5 py-1.5 font-mono">{Number(v.best_similarity_score).toFixed(4)}</td>
                                </tr>
                              ))}
                            </tbody>
                          </table>
                        </div>
                      )}
                    </div>
                  ))}
                </div>
              )}
            </div>
          )}

          {/* CAMERA-WISE TAB */}
          {activeTab === 'camera' && (
            <div data-testid="report-camera-view" className="space-y-4">
              <div className={`grid grid-cols-1 gap-3 sm:grid-cols-2 ${reviewOff ? 'lg:grid-cols-3' : 'lg:grid-cols-4'}`}>
                <StatCard title="Registered Cameras" value={report.totals?.cameras ?? 0} icon={Camera} accent="sky" />
                <StatCard title={reviewOff ? 'Total Detected Events' : 'Total Events'} value={report.totals?.total ?? 0} accent="slate" />
                {!reviewOff && <StatCard title="Verified Events" value={report.totals?.verified ?? 0} accent="emerald" />}
                <StatCard title="Distinct Profiles" value={report.totals?.distinct_persons ?? 0} accent="sky" />
              </div>

              <div className="rounded-xl border border-slate-200 bg-white shadow-sm overflow-x-auto">
                <table className="min-w-full divide-y divide-slate-200 text-xs">
                  <thead className="bg-slate-50 text-left text-slate-600">
                    <tr>
                      <th className="px-3 py-2 font-semibold">Camera</th>
                      <th className="px-3 py-2 font-semibold">Location</th>
                      <th className="px-3 py-2 font-semibold">{reviewOff ? 'Detected' : 'Events (V / P / R)'}</th>
                      <th className="px-3 py-2 font-semibold">Distinct Persons</th>
                      <th className="px-3 py-2 font-semibold">Coverage Caveat Metrics</th>
                      <th className="px-3 py-2 font-semibold">Flags</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-100">
                    {(report.rows || []).map((r) => (
                      <tr key={r.camera_id}>
                        <td className="px-3 py-2">
                          <p className="font-mono font-bold text-slate-900">{r.camera_code}</p>
                          <p className="text-[11px] text-slate-500">{r.camera_name}</p>
                          {r.source_label && (
                            <span className="mt-0.5 inline-block rounded bg-slate-100 border border-slate-200 px-1.5 py-0.5 text-[10px] font-medium text-slate-700">
                              {r.source_label}
                            </span>
                          )}
                        </td>
                        <td className="px-3 py-2">{r.location_path}</td>
                        <td className="px-3 py-2 font-mono">
                          <strong>{r.total}</strong>
                          {!reviewOff ? ` (${r.verified} / ${r.pending} / ${r.rejected})` : ''}
                        </td>
                        <td className="px-3 py-2 font-mono">{r.distinct_persons}</td>
                        <td className="px-3 py-2 text-[11px] text-slate-700 space-y-0.5">
                          <p className="font-mono">
                            {r.coverage.processed_seconds}s processed • ratio {Number(r.coverage.ratio || 0).toFixed(2)} ({r.coverage.frames_analyzed}/{r.coverage.frames_sampled})
                          </p>
                          <p className="text-slate-500">
                            Low-cov sessions: {r.coverage.low_coverage_sessions} • Offline alerts: {r.coverage.offline_alerts_count}
                          </p>
                          <p className="text-[10px] text-slate-500 italic">{r.coverage.caveat}</p>
                        </td>
                        <td className="px-3 py-2 text-[11px] font-mono">{(r.flags || []).join(', ') || '—'}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          )}

          {/* DATE-WISE TAB */}
          {activeTab === 'date' && (
            <div data-testid="report-date-view" className="space-y-4">
              <div className={`grid grid-cols-1 gap-3 sm:grid-cols-2 ${reviewOff ? 'lg:grid-cols-2' : 'lg:grid-cols-4'}`}>
                <StatCard title="Timestamped Total" value={report.totals?.placed_total ?? 0} icon={BarChart3} accent="sky" />
                <StatCard title="Time Unknown Total" value={report.totals?.time_unknown_count ?? 0} icon={Clock} accent="amber" />
                {!reviewOff && <StatCard title="Verified" value={report.totals?.verified ?? 0} accent="emerald" />}
                {!reviewOff && <StatCard title="Pending" value={report.totals?.pending ?? 0} accent="amber" />}
              </div>

              <div
                data-testid="date-report-time-unknown-banner"
                className="rounded-lg border border-amber-200 bg-amber-50 px-3.5 py-2 text-xs font-medium text-amber-950"
              >
                {report.time_unknown_row?.label || `time unknown: ${report.totals?.time_unknown_count ?? 0} events`} — Events without reliable frame or source timestamps are listed separately and excluded from daily chronology.
              </div>

              {(report.rows || []).length > 0 && (
                <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm">
                  <h3 className="text-sm font-semibold text-slate-900 mb-3">
                    {reviewOff ? 'Daily Detected Breakdown' : 'Daily Candidate Breakdown'}
                  </h3>
                  <div className="h-64 w-full">
                    <ResponsiveContainer width="100%" height={240}>
                      <BarChart data={report.rows}>
                        <CartesianGrid strokeDasharray="3 3" stroke="#e2e8f0" />
                        <XAxis dataKey="date" tick={{ fontSize: 11 }} />
                        <YAxis allowDecimals={false} tick={{ fontSize: 11 }} />
                        <Tooltip />
                        <Legend />
                        {reviewOff ? (
                          <Bar dataKey="total" name="Detected" fill="#0284c7" />
                        ) : (
                          <>
                            <Bar dataKey="verified" name="Verified" stackId="d" fill="#10b981" />
                            <Bar dataKey="pending" name="Pending" stackId="d" fill="#f59e0b" />
                            <Bar dataKey="rejected" name="Rejected" stackId="d" fill="#ef4444" />
                          </>
                        )}
                      </BarChart>
                    </ResponsiveContainer>
                  </div>
                </div>
              )}

              <div className="rounded-xl border border-slate-200 bg-white shadow-sm overflow-x-auto">
                <table className="min-w-full divide-y divide-slate-200 text-xs">
                  <thead className="bg-slate-50 text-left text-slate-600">
                    <tr>
                      <th className="px-3 py-2 font-semibold">Local Date</th>
                      <th className="px-3 py-2 font-semibold">{reviewOff ? 'Detected' : 'Total'}</th>
                      {!reviewOff && <th className="px-3 py-2 font-semibold">Verified</th>}
                      {!reviewOff && <th className="px-3 py-2 font-semibold">Pending</th>}
                      {!reviewOff && <th className="px-3 py-2 font-semibold">Rejected</th>}
                      <th className="px-3 py-2 font-semibold">Distinct Persons</th>
                      <th className="px-3 py-2 font-semibold">Active Cameras</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-100">
                    {(report.rows || []).map((r) => (
                      <tr key={r.date}>
                        <td className="px-3 py-2 font-mono font-semibold">{r.date}</td>
                        <td className="px-3 py-2 font-mono font-bold">{r.total}</td>
                        {!reviewOff && <td className="px-3 py-2 font-mono text-emerald-700">{r.verified}</td>}
                        {!reviewOff && <td className="px-3 py-2 font-mono text-amber-700">{r.pending}</td>}
                        {!reviewOff && <td className="px-3 py-2 font-mono text-slate-600">{r.rejected}</td>}
                        <td className="px-3 py-2 font-mono">{r.distinct_persons}</td>
                        <td className="px-3 py-2 font-mono">{r.active_cameras}</td>
                      </tr>
                    ))}
                    <tr key="time-unknown-summary-row" className="bg-amber-50/50 font-medium text-amber-950">
                      <td className="px-3 py-2 font-mono">time unknown</td>
                      <td className="px-3 py-2 font-mono font-bold">{report.time_unknown_row?.count ?? 0}</td>
                      <td colSpan={reviewOff ? 2 : 5} className="px-3 py-2 text-[11px]">
                        {report.time_unknown_row?.label || `time unknown: 0 events`}
                      </td>
                    </tr>
                  </tbody>
                </table>
              </div>
            </div>
          )}

          {/* FIRST & LAST DETECTION TAB */}
          {activeTab === 'first_last' && (
            <div data-testid="report-first-last-view" className="space-y-4">
              <div className={`grid grid-cols-1 gap-3 sm:grid-cols-2 ${reviewOff ? 'lg:grid-cols-2' : 'lg:grid-cols-4'}`}>
                <StatCard title="Profiles Evaluated" value={report.totals?.persons ?? 0} icon={Users} accent="sky" />
                {!reviewOff && <StatCard title="With Confirmed Sighting" value={report.totals?.with_confirmed ?? 0} accent="emerald" />}
                <StatCard title={reviewOff ? 'Total Detected Events' : 'Total Events'} value={report.totals?.total_events ?? 0} accent="slate" />
                {!reviewOff && <StatCard title="Pending Events" value={report.totals?.pending ?? 0} accent="amber" />}
              </div>

              <div className="rounded-xl border border-slate-200 bg-white shadow-sm overflow-x-auto">
                <table className="min-w-full divide-y divide-slate-200 text-xs">
                  <thead className="bg-slate-50 text-left text-slate-600">
                    <tr>
                      <th className="px-3 py-2 font-semibold">Case Ref</th>
                      {isAdmin && includeNames && <th className="px-3 py-2 font-semibold">Name</th>}
                      <th className="px-3 py-2 font-semibold">First Sighting</th>
                      <th className="px-3 py-2 font-semibold">
                        {reviewOff ? 'Last Detected Sighting' : 'Last Confirmed Sighting'}
                      </th>
                      <th className="px-3 py-2 font-semibold">{reviewOff ? 'Detected' : 'Events (V/P/R)'}</th>
                      {!reviewOff && <th className="px-3 py-2 font-semibold">Newer Unreviewed</th>}
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-100">
                    {(report.rows || []).map((row) => (
                      <tr key={row.person_id}>
                        <td className="px-3 py-2">
                          <span className="font-mono font-bold text-slate-900">{row.case_ref}</span>
                          <span className="ml-1.5 text-[11px] text-slate-500">{row.case_type}</span>
                        </td>
                        {isAdmin && includeNames && <td className="px-3 py-2">{row.display_name || '—'}</td>}
                        <td className="px-3 py-2">
                          {row.first_sighting ? (
                            <div>
                              <span className="font-mono font-semibold">{row.first_sighting.camera_code}</span>{' '}
                              <span>{row.first_sighting.event_time_local}</span>
                              {row.first_sighting.source_label && (
                                <p className="text-[10px] font-medium text-slate-600">{row.first_sighting.source_label}</p>
                              )}
                              <p className="text-[11px] text-slate-500">{row.first_sighting.location_path}</p>
                            </div>
                          ) : (
                            <span className="text-slate-400">None</span>
                          )}
                        </td>
                        <td className="px-3 py-2">
                          {reviewOff ? (
                            row.last_machine_matched_event ? (
                              <div className="text-slate-900">
                                <span className="font-mono font-semibold">
                                  {row.last_machine_matched_event.camera_code}
                                </span>{' '}
                                <span>{row.last_machine_matched_event.event_time_local}</span>
                                {row.last_machine_matched_event.source_label && (
                                  <p className="text-[10px] font-medium text-slate-600">
                                    {row.last_machine_matched_event.source_label}
                                  </p>
                                )}
                                <p className="text-[11px] text-slate-500">
                                  {row.last_machine_matched_event.location_path}
                                </p>
                              </div>
                            ) : (
                              <span className="text-slate-400">None</span>
                            )
                          ) : row.last_confirmed_sighting ? (
                            <div className="text-emerald-900">
                              <span className="font-mono font-semibold">{row.last_confirmed_sighting.camera_code}</span>{' '}
                              <span>{row.last_confirmed_sighting.event_time_local}</span>
                              {row.last_confirmed_sighting.source_label && (
                                <p className="text-[10px] font-medium text-emerald-700">
                                  {row.last_confirmed_sighting.source_label}
                                </p>
                              )}
                              <p className="text-[11px] text-slate-500">{row.last_confirmed_sighting.location_path}</p>
                            </div>
                          ) : header?.review_policy === 'optional' && row.total > 0 ? (
                            <div className="space-y-0.5">
                              <span className="font-medium text-slate-700">
                                {row.last_confirmed_caption || 'No human-verified sighting (review is optional in demo mode)'}
                              </span>
                              {row.last_machine_matched_event && (
                                <p className="text-[11px] text-sky-900">
                                  Last machine-matched:{' '}
                                  <span className="font-mono font-semibold">
                                    {row.last_machine_matched_event.camera_code}
                                  </span>{' '}
                                  {row.last_machine_matched_event.event_time_local}
                                </p>
                              )}
                            </div>
                          ) : (
                            <span className="font-medium text-amber-800">None confirmed yet</span>
                          )}
                        </td>
                        <td className="px-3 py-2 font-mono">
                          <strong>{row.total}</strong>
                          {!reviewOff ? ` (${row.verified}/${row.pending}/${row.rejected})` : ''}
                        </td>
                        {!reviewOff && (
                          <td className="px-3 py-2">
                            {row.newer_unreviewed_candidate ? (
                              <span className="rounded bg-amber-100 px-2 py-0.5 text-[11px] font-semibold text-amber-900">
                                {row.newer_unreviewed_candidate.camera_code} @ {row.newer_unreviewed_candidate.event_time_local}
                              </span>
                            ) : (
                              <span className="text-slate-400">No</span>
                            )}
                          </td>
                        )}
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          )}
        </>
      )}

      {/* Admin Export History Table */}
      {isAdmin && (
        <section data-testid="report-export-history" className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm space-y-3">
          <div className="flex items-center justify-between">
            <h3 className="text-sm font-semibold text-slate-900 flex items-center gap-2">
              <History className="h-4 w-4 text-sky-600" />
              Export Audit History (Admin Only)
            </h3>
          </div>
          {exportHistory.length === 0 ? (
            <p className="text-xs text-slate-500">No CSV/PDF exports recorded yet.</p>
          ) : (
            <div className="overflow-x-auto">
              <table className="min-w-full divide-y divide-slate-200 text-xs">
                <thead className="bg-slate-50 text-left text-slate-600">
                  <tr>
                    <th className="px-2.5 py-1.5">Timestamp</th>
                    <th className="px-2.5 py-1.5">Admin</th>
                    <th className="px-2.5 py-1.5">Report / Format</th>
                    <th className="px-2.5 py-1.5">Rows</th>
                    <th className="px-2.5 py-1.5">Reason</th>
                    <th className="px-2.5 py-1.5">Flags</th>
                    <th className="px-2.5 py-1.5">SHA-256</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-100">
                  {exportHistory.map((ex) => (
                    <tr key={ex.id}>
                      <td className="px-2.5 py-1.5">{formatDateTime(ex.created_at)}</td>
                      <td className="px-2.5 py-1.5 font-mono">{ex.username}</td>
                      <td className="px-2.5 py-1.5 font-mono uppercase">
                        {ex.report_type} ({ex.format})
                      </td>
                      <td className="px-2.5 py-1.5 font-mono">{ex.row_count}</td>
                      <td className="px-2.5 py-1.5">{ex.reason_category}</td>
                      <td className="px-2.5 py-1.5">
                        {ex.include_names ? 'names ' : ''}
                        {ex.include_photos ? 'photos ' : ''}
                        {!ex.include_names && !ex.include_photos ? 'redacted' : ''}
                      </td>
                      <td className="px-2.5 py-1.5 font-mono text-[11px]">{String(ex.file_sha256 || '').slice(0, 12)}…</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </section>
      )}

      {/* Controlled Admin Export Modal */}
      {exportOpen && (
        <div
          role="dialog"
          aria-modal="true"
          aria-label="Export controlled report"
          data-testid="report-export-modal"
          className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/60 p-4"
        >
          <form onSubmit={handleExportSubmit} className="w-full max-w-lg rounded-xl bg-white p-5 shadow-xl space-y-4">
            <div className="flex items-center justify-between border-b border-slate-100 pb-2">
              <h3 className="text-base font-semibold text-slate-900">Export {activeTab.replace('_', ' ')} Report</h3>
              <StatusBadge status="admin" />
            </div>

            <div className="grid grid-cols-2 gap-3">
              <label
                className={`flex items-center gap-2 rounded-lg border p-3 cursor-pointer text-xs font-semibold ${
                  exportFormat === 'csv' ? 'border-sky-600 bg-sky-50 text-sky-900' : 'border-slate-200'
                }`}
              >
                <input
                  type="radio"
                  name="exportFormat"
                  value="csv"
                  checked={exportFormat === 'csv'}
                  onChange={() => setExportFormat('csv')}
                />
                <FileSpreadsheet className="h-4 w-4" />
                CSV (UTF-8 BOM)
              </label>

              <label
                className={`flex items-center gap-2 rounded-lg border p-3 cursor-pointer text-xs font-semibold ${
                  exportFormat === 'pdf' ? 'border-sky-600 bg-sky-50 text-sky-900' : 'border-slate-200'
                }`}
              >
                <input
                  type="radio"
                  name="exportFormat"
                  value="pdf"
                  checked={exportFormat === 'pdf'}
                  onChange={() => setExportFormat('pdf')}
                />
                <FileText className="h-4 w-4" />
                PDF (Confidential)
              </label>
            </div>

            <div>
              <label htmlFor="export-reason-cat" className="block text-xs font-medium text-slate-700 mb-1">
                Reason Category (required)
              </label>
              <select
                id="export-reason-cat"
                value={reasonCategory}
                onChange={(e) => {
                  setReasonCategory(e.target.value)
                  setExportError('')
                }}
                className="w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm"
              >
                <option value="">Select reason category...</option>
                <option value="case_investigation">Case Investigation</option>
                <option value="supervisor_request">Supervisor Request</option>
                <option value="audit">Compliance / Audit</option>
                <option value="other">Other Authorized Reason</option>
              </select>
            </div>

            <div>
              <label htmlFor="export-note" className="block text-xs font-medium text-slate-700 mb-1">
                Audit Note (optional, max 100 chars)
              </label>
              <input
                id="export-note"
                type="text"
                maxLength={100}
                value={exportNote}
                onChange={(e) => setExportNote(e.target.value)}
                placeholder="Ticket or shift log ref only"
                className="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm"
              />
              <p className="mt-1 text-[11px] font-medium text-amber-800">
                Do not enter names or case details in the export note.
              </p>
            </div>

            <div className="space-y-2 rounded-lg border border-amber-200 bg-amber-50/70 p-3 text-xs">
              <label className="flex items-start gap-2 cursor-pointer">
                <input
                  type="checkbox"
                  checked={exportIncludeNames}
                  onChange={(e) => setExportIncludeNames(e.target.checked)}
                  className="mt-0.5 h-4 w-4 rounded border-slate-300 text-sky-600"
                />
                <span>
                  <strong>Include Person Names:</strong> Adds enrolled display names to exported output (default is redacted case references only).
                </span>
              </label>

              {exportFormat === 'pdf' && (
                <label className="flex items-start gap-2 cursor-pointer">
                  <input
                    type="checkbox"
                    checked={exportIncludePhotos}
                    onChange={(e) => setExportIncludePhotos(e.target.checked)}
                    className="mt-0.5 h-4 w-4 rounded border-slate-300 text-sky-600"
                  />
                  <span>
                    <strong>Include Evidence Photos (up to 200):</strong> Decrypts and embeds evidence crops into a CONFIDENTIAL watermarked PDF.
                  </span>
                </label>
              )}
            </div>

            {exportError && (
              <div role="alert" className="rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-800 flex items-center gap-1.5">
                <AlertTriangle className="h-4 w-4 shrink-0" />
                <span>{exportError}</span>
              </div>
            )}

            <div className="flex justify-end gap-2 pt-2 border-t border-slate-100">
              <button
                type="button"
                onClick={() => setExportOpen(false)}
                className="rounded-lg border border-slate-300 bg-white px-3.5 py-1.5 text-xs font-semibold text-slate-700"
              >
                Cancel
              </button>
              <button
                type="submit"
                disabled={exporting}
                className="inline-flex items-center gap-1.5 rounded-lg bg-slate-900 px-4 py-1.5 text-xs font-semibold text-white hover:bg-slate-800 disabled:opacity-50"
              >
                <ShieldAlert className="h-3.5 w-3.5" />
                {exporting ? 'Generating Export...' : `Download ${exportFormat.toUpperCase()}`}
              </button>
            </div>
          </form>
        </div>
      )}
    </div>
  )
}
