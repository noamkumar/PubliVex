import { useCallback, useContext, useEffect, useMemo, useState } from 'react'
import { AuthContext } from '../context/authContextObject'
import {
  AlertTriangle,
  Check,
  CheckCircle2,
  Clock,
  Eye,
  RefreshCw,
} from 'lucide-react'
import { DetectionDetailModal } from '../components/DetectionDetailModal'
import { EmptyState } from '../components/EmptyState'
import { ErrorState } from '../components/ErrorState'
import { LoadingSpinner } from '../components/LoadingSpinner'
import { StatCard } from '../components/StatCard'
import { StatusBadge } from '../components/StatusBadge'
import { useAsyncData } from '../hooks/useAsyncData'
import { useDetectionReviewModal } from '../hooks/useDetectionReviewModal'
import { useNotifications } from '../hooks/useNotifications'
import { useToast } from '../hooks/useToast'
import * as api from '../services/api'
import {
  acknowledgeAlert,
  getAlerts,
  getAlertsSummary,
  getCameras,
  resolveOfflineAlert,
} from '../services/api'
import { formatDateTime } from '../utils/formatters'

const TABS = [
  { id: 'all', label: 'All Alerts' },
  { id: 'potential_match', label: 'Potential Match' },
  { id: 'camera_offline', label: 'Camera Offline' },
]

function defaultBrowserTz() {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC'
  } catch {
    return 'UTC'
  }
}

export function AlertsPage() {
  const { addToast } = useToast()
  const { latestAlerts, refreshSummary } = useNotifications()
  const authCtx = useContext(AuthContext)
  const userRole = authCtx?.role || 'operator'
  const reviewPolicy = authCtx?.reviewPolicy || 'off'
  const [ackAllBusy, setAckAllBusy] = useState(false)

  const [activeTab, setActiveTab] = useState('all')
  const [statusFilter, setStatusFilter] = useState('all')
  const [priorityFilter, setPriorityFilter] = useState('all')
  const [cameraFilter, setCameraFilter] = useState('all')
  const [fromDate, setFromDate] = useState('')
  const [toDate, setToDate] = useState('')
  const [tzName, setTzName] = useState(() => defaultBrowserTz())
  const [page, setPage] = useState(1)
  const [busyId, setBusyId] = useState(null)

  const [resolveTarget, setResolveTarget] = useState(null)
  const [resolveNote, setResolveNote] = useState('')
  const [resolveError, setResolveError] = useState('')

  const tzOptions = useMemo(() => {
    const b = defaultBrowserTz()
    return Array.from(new Set([b, 'UTC', 'Asia/Kolkata', 'Europe/London', 'America/New_York']))
  }, [])

  const visibleTabs = useMemo(() => {
    if (reviewPolicy === 'off') {
      return TABS.filter((tab) => tab.id !== 'potential_match')
    }
    return TABS
  }, [reviewPolicy])
  const effectiveTab = reviewPolicy === 'off' && activeTab === 'potential_match' ? 'all' : activeTab

  const fetcher = useCallback(async () => {
    const [alertsRes, summaryRes, camerasRes] = await Promise.all([
      getAlerts({
        alert_type: effectiveTab,
        status: statusFilter,
        priority: priorityFilter,
        camera_id: cameraFilter,
        from_ts: fromDate || '',
        to_ts: toDate || '',
        tz: tzName,
        page,
        page_size: 25,
      }),
      getAlertsSummary(),
      getCameras(),
    ])
    return {
      alertsRes: alertsRes || { items: [], total: 0, page: 1, page_size: 25 },
      summary: summaryRes || {},
      cameras: camerasRes || [],
    }
  }, [effectiveTab, statusFilter, priorityFilter, cameraFilter, fromDate, toDate, tzName, page])

  const { data, loading, error, reload } = useAsyncData(fetcher)

  useEffect(() => {
    if (!latestAlerts.length) return undefined
    const timer = setTimeout(() => {
      reload()
    }, 500)
    return () => clearTimeout(timer)
  }, [latestAlerts.length, reload])

  const reviewModal = useDetectionReviewModal(
    useCallback(async () => {
      await Promise.all([reload(), refreshSummary()])
    }, [reload, refreshSummary]),
  )

  const handleAcknowledge = async (alertObj) => {
    setBusyId(alertObj.id)
    try {
      await acknowledgeAlert(alertObj.id, null, tzName)
      addToast(`Alert #${alertObj.id} acknowledged.`, 'success')
      await Promise.all([reload(), refreshSummary()])
    } catch (err) {
      addToast(err?.message || 'Failed to acknowledge alert.', 'error')
    } finally {
      setBusyId(null)
    }
  }

  const handleResolveSubmit = async (e) => {
    e.preventDefault()
    if (!resolveTarget) return
    const clean = resolveNote.trim()
    if (clean.length < 3) {
      setResolveError('A resolution note of at least 3 characters is required.')
      return
    }
    setBusyId(resolveTarget.id)
    setResolveError('')
    try {
      await resolveOfflineAlert(resolveTarget.id, clean, tzName)
      addToast(`Camera offline alert #${resolveTarget.id} resolved.`, 'success')
      setResolveTarget(null)
      setResolveNote('')
      await Promise.all([reload(), refreshSummary()])
    } catch (err) {
      setResolveError(err?.message || 'Failed to resolve offline alert.')
    } finally {
      setBusyId(null)
    }
  }

  const handleAcknowledgeAll = async () => {
    setAckAllBusy(true)
    try {
      const ackFn = typeof api.acknowledgeAllAlerts === 'function' ? api.acknowledgeAllAlerts : null
      if (!ackFn) return
      const res = await ackFn({ alertType: effectiveTab !== 'all' ? effectiveTab : 'all' })
      addToast(`Marked ${res?.acknowledged_count ?? 0} alert(s) as seen.`, 'success')
      await Promise.all([reload(), refreshSummary()])
    } catch (err) {
      addToast(err?.message || 'Failed to mark alerts as seen.', 'error')
    } finally {
      setAckAllBusy(false)
    }
  }

  const summary = data?.summary || {}
  const items = data?.alertsRes?.items || []
  const total = Number(data?.alertsRes?.total || 0)
  const pageSize = Number(data?.alertsRes?.page_size || 25)
  const totalPages = Math.max(1, Math.ceil(total / pageSize))
  const cameras = data?.cameras || []

  return (
    <div className="space-y-5">
      {/* Honesty Notice */}
      <div className="rounded-xl border border-amber-200 bg-amber-50/70 p-4 text-xs text-amber-950 flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-start gap-2">
          <AlertTriangle className="h-4 w-4 shrink-0 text-amber-700 mt-0.5" />
          <p>
            Similarity scores are not probabilities; human verification is required for every potential match.{' '}
            <strong>
              A candidate is not an identity decision and does not trigger police or security action. Follow your
              organisation&apos;s verification procedure.
            </strong>{' '}
            Alert notifications contain generic metadata only; open individual candidate records to inspect crops.
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {(userRole === 'admin' || userRole === 'operator') && (summary.open_total ?? 0) > 0 && (
            <button
              type="button"
              disabled={ackAllBusy}
              onClick={handleAcknowledgeAll}
              data-testid="alerts-ack-all-btn"
              className="inline-flex items-center gap-1 rounded-md border border-sky-300 bg-sky-50 px-2.5 py-1 text-xs font-semibold text-sky-900 hover:bg-sky-100 disabled:opacity-50"
            >
              <Check className="h-3.5 w-3.5" />
              {ackAllBusy ? 'Marking seen...' : 'Mark all as seen'}
            </button>
          )}
          <button
            type="button"
            onClick={reload}
            className="inline-flex items-center gap-1 rounded-md border border-amber-300 bg-white px-2.5 py-1 text-xs font-semibold text-amber-950 hover:bg-amber-100"
          >
            <RefreshCw className="h-3.5 w-3.5" />
            Refresh
          </button>
        </div>
      </div>

      {/* Summary Strip */}
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-4">
        <StatCard title="Open Alerts" value={summary.open_total ?? 0} accent={(summary.open_total ?? 0) > 0 ? 'amber' : 'slate'} />
        <StatCard title="Elevated Priority Open" value={summary.elevated_open ?? 0} accent={(summary.elevated_open ?? 0) > 0 ? 'amber' : 'slate'} />
        <StatCard title="Acknowledged Active" value={summary.acknowledged_total ?? 0} accent="sky" />
        <StatCard title="Unacked Escalation Due" value={summary.unacked_warn_count ?? 0} accent={(summary.unacked_warn_count ?? 0) > 0 ? 'amber' : 'emerald'} />
      </div>

      {reviewPolicy === 'off' && (
        <div
          data-testid="alerts-review-off-notice"
          className="rounded-xl border border-slate-200 bg-slate-50 px-4 py-3 text-xs text-slate-700"
        >
          Potential-match alerts are disabled here. Only camera status alerts appear.
        </div>
      )}

      {/* Tabs */}
      <div className="flex flex-wrap gap-2 border-b border-slate-200 pb-2" role="tablist" aria-label="Alert types">
        {visibleTabs.map((tab) => {
          const active = effectiveTab === tab.id
          return (
            <button
              key={tab.id}
              type="button"
              role="tab"
              aria-selected={active}
              onClick={() => {
                setActiveTab(tab.id)
                setPage(1)
              }}
              className={`rounded-lg px-3.5 py-1.5 text-xs sm:text-sm font-semibold transition-colors ${
                active ? 'bg-sky-600 text-white' : 'bg-white border border-slate-300 text-slate-700 hover:bg-slate-50'
              }`}
            >
              {tab.label}
            </button>
          )
        })}
      </div>

      {/* Filters */}
      <div className="rounded-xl border border-slate-200 bg-white p-3.5 shadow-sm grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-6">
        <div>
          <label htmlFor="alerts-status" className="block text-[11px] font-medium text-slate-600 mb-1">
            Status
          </label>
          <select
            id="alerts-status"
            value={statusFilter}
            onChange={(e) => {
              setStatusFilter(e.target.value)
              setPage(1)
            }}
            className="w-full rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 text-xs"
          >
            <option value="all">All Statuses</option>
            <option value="open">open</option>
            <option value="acknowledged">acknowledged</option>
            <option value="resolved">resolved</option>
          </select>
        </div>

        <div>
          <label htmlFor="alerts-priority" className="block text-[11px] font-medium text-slate-600 mb-1">
            Priority
          </label>
          <select
            id="alerts-priority"
            value={priorityFilter}
            onChange={(e) => {
              setPriorityFilter(e.target.value)
              setPage(1)
            }}
            className="w-full rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 text-xs"
          >
            <option value="all">All Priorities</option>
            <option value="elevated">elevated</option>
            <option value="normal">normal</option>
          </select>
        </div>

        <div>
          <label htmlFor="alerts-camera" className="block text-[11px] font-medium text-slate-600 mb-1">
            Camera
          </label>
          <select
            id="alerts-camera"
            value={cameraFilter}
            onChange={(e) => {
              setCameraFilter(e.target.value)
              setPage(1)
            }}
            className="w-full rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 text-xs"
          >
            <option value="all">All Cameras</option>
            {cameras.map((cam) => (
              <option key={cam.id} value={String(cam.id)}>
                {cam.camera_id} — {cam.name}
              </option>
            ))}
          </select>
        </div>

        <div>
          <label htmlFor="alerts-from" className="block text-[11px] font-medium text-slate-600 mb-1">
            From Date
          </label>
          <input
            id="alerts-from"
            type="date"
            value={fromDate}
            onChange={(e) => {
              setFromDate(e.target.value)
              setPage(1)
            }}
            className="w-full rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 text-xs"
          />
        </div>

        <div>
          <label htmlFor="alerts-to" className="block text-[11px] font-medium text-slate-600 mb-1">
            To Date
          </label>
          <input
            id="alerts-to"
            type="date"
            value={toDate}
            onChange={(e) => {
              setToDate(e.target.value)
              setPage(1)
            }}
            className="w-full rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 text-xs"
          />
        </div>

        <div>
          <label htmlFor="alerts-tz" className="block text-[11px] font-medium text-slate-600 mb-1">
            Timezone
          </label>
          <select
            id="alerts-tz"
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
      </div>

      {/* Alerts List */}
      {loading && !data ? (
        <LoadingSpinner label="Loading alerts queue..." />
      ) : error ? (
        <ErrorState message={error} onRetry={reload} />
      ) : items.length === 0 ? (
        <EmptyState title="No alerts match the selected filters" description="Adjust filters or await new alerts." />
      ) : (
        <div className="space-y-3" data-testid="alerts-list">
          {items.map((al) => {
            const ageMins = Math.floor(Number(al.age_seconds || 0) / 60)
            const moreCount = Math.max(0, Number(al.occurrence_count || 1) - 1)
            const isElevated = al.priority === 'elevated'
            const isWarnAge = Boolean(al.is_unacked_warn && al.status === 'open')

            return (
              <article
                key={al.id}
                data-testid={`alert-card-${al.id}`}
                className={`rounded-xl border p-4 shadow-sm space-y-2.5 ${
                  isWarnAge
                    ? 'border-red-300 bg-red-50/40'
                    : isElevated && al.status !== 'resolved'
                      ? 'border-amber-300 bg-amber-50/30'
                      : 'border-slate-200 bg-white'
                }`}
              >
                <div className="flex flex-wrap items-start justify-between gap-3">
                  <div className="space-y-1">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="font-mono text-xs font-bold text-slate-900">ALT-{String(al.id).padStart(5, '0')}</span>
                      <span
                        className={`rounded-full px-2 py-0.5 text-[11px] font-semibold ${
                          al.alert_type === 'camera_offline'
                            ? 'bg-orange-100 text-orange-900'
                            : 'bg-sky-100 text-sky-900'
                        }`}
                      >
                        {al.alert_type === 'camera_offline' ? 'Camera Offline' : 'Potential Match'}
                      </span>
                      <span
                        className={`rounded-full px-2 py-0.5 text-[11px] font-bold uppercase ${
                          isElevated ? 'bg-red-100 text-red-900' : 'bg-slate-100 text-slate-700'
                        }`}
                      >
                        {al.priority}
                      </span>
                      <StatusBadge status={al.status} />
                      {al.resolution && <StatusBadge status={al.resolution} />}
                      {al.status === 'open' && (
                        <span
                          data-testid={`alert-unacked-age-${al.id}`}
                          className={`inline-flex items-center gap-1 rounded px-2 py-0.5 text-[11px] font-semibold ${
                            isWarnAge && reviewPolicy !== 'optional' && reviewPolicy !== 'off'
                              ? 'bg-red-100 text-red-900'
                              : 'bg-slate-100 text-slate-700'
                          }`}
                        >
                          <Clock className="h-3 w-3" />
                          {reviewPolicy === 'off'
                            ? `Unacknowledged for ${ageMins} min`
                            : reviewPolicy === 'optional'
                              ? `Unacknowledged for ${ageMins} min (optional in demo)`
                              : `Unacknowledged for ${ageMins} min`}
                        </span>
                      )}
                      {moreCount > 0 && (
                        <span className="rounded bg-amber-100 px-2 py-0.5 text-[11px] font-semibold text-amber-900">
                          {moreCount} more sightings since
                        </span>
                      )}
                    </div>

                    <p className="text-xs text-slate-800 flex flex-wrap items-center gap-1.5">
                      <span>
                        <strong className="font-mono">{al.camera_code || 'Camera'}</strong> — {al.camera_name} •{' '}
                        {al.location_path}
                      </span>
                      {al.source_label && (
                        <span className="rounded bg-slate-100 border border-slate-200 px-1.5 py-0.5 text-[10px] font-medium text-slate-700">
                          {al.source_label}
                        </span>
                      )}
                    </p>
                    <p className="text-[11px] text-slate-500">
                      Created: {al.created_at_display || formatDateTime(al.created_at)}
                      {al.last_occurrence_local && moreCount > 0 ? ` • Latest: ${al.last_occurrence_local}` : ''}
                      {al.detection_ref ? ` • Candidate Ref: ${al.detection_ref}` : ''}
                    </p>
                    {al.payload_json?.recovered_at && (
                      <p className="text-[11px] text-emerald-700 font-medium">
                        Stream recovered at {formatDateTime(al.payload_json.recovered_at)}
                      </p>
                    )}
                    {al.notes && <p className="text-[11px] text-slate-600 italic">Note: {al.notes}</p>}
                  </div>

                  {/* Actions */}
                  <div className="flex flex-wrap items-center gap-2">
                    {al.status === 'open' && (
                      <button
                        type="button"
                        disabled={busyId === al.id}
                        onClick={() => handleAcknowledge(al)}
                        className="inline-flex items-center gap-1 rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-xs font-semibold text-slate-800 hover:bg-slate-50 disabled:opacity-50"
                      >
                        <Check className="h-3.5 w-3.5" />
                        Acknowledge
                      </button>
                    )}

                    {al.alert_type === 'potential_match' && al.detection_id && (
                      <button
                        type="button"
                        onClick={() => reviewModal.openDetailModal(al.detection_id)}
                        className="inline-flex items-center gap-1 rounded-lg bg-sky-600 px-3 py-1.5 text-xs font-semibold text-white hover:bg-sky-700"
                      >
                        <Eye className="h-3.5 w-3.5" />
                        {reviewPolicy === 'off' ? 'Inspect' : 'Inspect & Review'}
                      </button>
                    )}

                    {al.alert_type === 'camera_offline' && al.status !== 'resolved' && (
                      <button
                        type="button"
                        disabled={busyId === al.id}
                        onClick={() => {
                          setResolveTarget(al)
                          setResolveNote('')
                          setResolveError('')
                        }}
                        className="inline-flex items-center gap-1 rounded-lg bg-emerald-600 px-3 py-1.5 text-xs font-semibold text-white hover:bg-emerald-700 disabled:opacity-50"
                      >
                        <CheckCircle2 className="h-3.5 w-3.5" />
                        Resolve with Note
                      </button>
                    )}
                  </div>
                </div>
              </article>
            )
          })}

          {totalPages > 1 && (
            <div className="flex items-center justify-between pt-2 text-xs text-slate-600">
              <span>
                Page {page} of {totalPages} ({total} alerts)
              </span>
              <div className="flex gap-2">
                <button
                  type="button"
                  disabled={page <= 1}
                  onClick={() => setPage((p) => Math.max(1, p - 1))}
                  className="rounded border border-slate-300 bg-white px-2.5 py-1 disabled:opacity-40"
                >
                  Previous
                </button>
                <button
                  type="button"
                  disabled={page >= totalPages}
                  onClick={() => setPage((p) => Math.min(totalPages, p + 1))}
                  className="rounded border border-slate-300 bg-white px-2.5 py-1 disabled:opacity-40"
                >
                  Next
                </button>
              </div>
            </div>
          )}
        </div>
      )}

      {/* Resolve Offline Alert Modal */}
      {resolveTarget && (
        <div
          role="dialog"
          aria-modal="true"
          aria-label="Resolve camera offline alert"
          className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/60 p-4"
        >
          <form onSubmit={handleResolveSubmit} className="w-full max-w-md rounded-xl bg-white p-5 shadow-xl space-y-4">
            <h3 className="text-base font-semibold text-slate-900">
              Resolve Offline Alert ({resolveTarget.camera_code})
            </h3>
            <p className="text-xs text-slate-600">
              Record the corrective action taken before marking this camera outage resolved.
            </p>
            <div>
              <label htmlFor="resolve-alert-note" className="block text-xs font-medium text-slate-700 mb-1">
                Resolution Note (required, min 3 characters)
              </label>
              <textarea
                id="resolve-alert-note"
                rows={3}
                value={resolveNote}
                onChange={(e) => {
                  setResolveNote(e.target.value)
                  setResolveError('')
                }}
                placeholder="e.g. Checked PoE injector and restored RTSP feed"
                className="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm focus:border-sky-500 focus:outline-none"
              />
              {resolveError && <p className="mt-1 text-xs text-red-700">{resolveError}</p>}
            </div>
            <div className="flex justify-end gap-2">
              <button
                type="button"
                onClick={() => setResolveTarget(null)}
                className="rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-xs font-semibold text-slate-700"
              >
                Cancel
              </button>
              <button
                type="submit"
                disabled={busyId === resolveTarget.id}
                className="rounded-lg bg-emerald-600 px-4 py-1.5 text-xs font-semibold text-white hover:bg-emerald-700 disabled:opacity-50"
              >
                {busyId === resolveTarget.id ? 'Saving...' : 'Confirm Resolve'}
              </button>
            </div>
          </form>
        </div>
      )}

      <DetectionDetailModal
        detail={reviewModal.detail}
        detailLoading={reviewModal.detailLoading}
        conflictNotice={reviewModal.conflictNotice}
        reasonError={reviewModal.reasonError}
        reviewReason={reviewModal.reviewReason}
        reviewing={reviewModal.reviewing}
        onChangeReason={(val) => reviewModal.setReviewReason(val)}
        onReview={reviewModal.handleReview}
        onClose={reviewModal.closeDetailModal}
      />
    </div>
  )
}
