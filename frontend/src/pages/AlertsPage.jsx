import { useCallback, useState } from 'react'
import { AlertTriangle, Bell, Check, CheckCircle2, XCircle } from 'lucide-react'
import { DemoBadge } from '../components/DemoBadge'
import { EmptyState } from '../components/EmptyState'
import { ErrorState } from '../components/ErrorState'
import { LoadingSpinner } from '../components/LoadingSpinner'
import { StatusBadge } from '../components/StatusBadge'
import { useAsyncData } from '../hooks/useAsyncData'
import { useAuth } from '../hooks/useAuth'
import { useToast } from '../hooks/useToast'
import { acknowledgeAlert, getAlerts, reviewAlert } from '../services/api'
import { formatDateTime } from '../utils/formatters'

const TABS = [
  { id: 'potential_match', label: 'Potential match' },
  { id: 'camera_disconnected', label: 'Camera disconnected' },
  { id: 'all', label: 'All' },
]

export function AlertsPage() {
  const { user } = useAuth()
  const { addToast } = useToast()

  const [activeTab, setActiveTab] = useState('potential_match')
  const [rejectingAlertId, setRejectingAlertId] = useState(null)
  const [rejectReason, setRejectReason] = useState('')
  const [reasonError, setReasonError] = useState('')
  const [busyId, setBusyId] = useState('')

  const fetcher = useCallback(() => getAlerts(activeTab), [activeTab])
  const { data: alerts, loading, error, reload } = useAsyncData(fetcher)

  const handleAcknowledge = async (alertId) => {
    setBusyId(alertId)
    try {
      await acknowledgeAlert(alertId, user?.username || 'operator')
      addToast(`Alert ${alertId} acknowledged.`, 'success')
      await reload()
    } catch (err) {
      addToast(err?.message || 'Failed to acknowledge alert.', 'error')
    } finally {
      setBusyId('')
    }
  }

  const handleVerify = async (alertId) => {
    setBusyId(alertId)
    try {
      await reviewAlert(alertId, 'verified', 'Confirmed in human verification queue.', user?.username || 'operator')
      addToast(`Alert ${alertId} marked as verified.`, 'success')
      await reload()
    } catch (err) {
      addToast(err?.message || 'Failed to verify alert.', 'error')
    } finally {
      setBusyId('')
    }
  }

  const handleRejectSubmit = async (e, alertId) => {
    e.preventDefault()
    if (!rejectReason.trim()) {
      setReasonError('A rejection reason is required.')
      return
    }
    setBusyId(alertId)
    try {
      await reviewAlert(alertId, 'rejected', rejectReason, user?.username || 'operator')
      addToast(`Alert ${alertId} rejected.`, 'success')
      setRejectingAlertId(null)
      setRejectReason('')
      setReasonError('')
      await reload()
    } catch (err) {
      setReasonError(err?.message || 'Failed to reject alert.')
    } finally {
      setBusyId('')
    }
  }

  return (
    <div className="space-y-4">
      {/* Notices */}
      <div className="rounded-xl border border-amber-200 bg-amber-50/70 p-4 text-xs text-amber-950 flex flex-wrap items-center justify-between gap-2">
        <div className="space-y-1">
          <p className="font-semibold flex items-center gap-1.5">
            <AlertTriangle className="h-4 w-4 text-amber-700" />
            Camera-disconnect alerts are demo only (no real CCTV connection).
          </p>
          <p>A score is not a probability; human review is required for every potential match.</p>
        </div>
        <DemoBadge />
      </div>

      {/* Tabs */}
      <div className="flex flex-wrap gap-2 border-b border-slate-200 pb-2" role="tablist" aria-label="Alert categories">
        {TABS.map((tab) => {
          const isActive = activeTab === tab.id
          return (
            <button
              key={tab.id}
              type="button"
              role="tab"
              aria-selected={isActive}
              onClick={() => setActiveTab(tab.id)}
              className={`rounded-lg px-4 py-2 text-sm font-semibold transition-colors ${
                isActive
                  ? 'bg-sky-600 text-white shadow-sm'
                  : 'bg-white border border-slate-200 text-slate-700 hover:bg-slate-50'
              }`}
            >
              {tab.label}
            </button>
          )
        })}
      </div>

      {loading ? (
        <LoadingSpinner label="Loading demo alerts..." />
      ) : error ? (
        <ErrorState message={error} onRetry={reload} />
      ) : !alerts || alerts.length === 0 ? (
        <EmptyState icon={Bell} title="No alerts in this category" description="All demo alerts for this tab have been cleared." />
      ) : (
        <div className="space-y-3">
          {alerts.map((alert) => {
            const isMatch = alert.type === 'potential_match'
            const isRejecting = rejectingAlertId === alert.id

            return (
              <article
                key={alert.id}
                className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm space-y-3"
              >
                <div className="flex flex-wrap items-start justify-between gap-3">
                  <div className="space-y-1">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="font-mono text-xs font-semibold text-slate-500">{alert.id}</span>
                      <h2 className="text-sm sm:text-base font-semibold text-slate-900">{alert.title}</h2>
                    </div>
                    <p className="text-xs text-slate-600">
                      {alert.location} • {formatDateTime(alert.created_at)}
                    </p>
                    {isMatch && alert.demo_score !== null && (
                      <p className="text-xs font-mono font-semibold text-slate-700">
                        Demo Score: {alert.demo_score.toFixed(2)} (demo — not a probability)
                      </p>
                    )}
                    <p className="text-xs text-slate-500">{alert.note}</p>
                    {alert.verification_reason && (
                      <p className="text-xs text-slate-700 bg-slate-50 rounded px-2.5 py-1 border border-slate-200 w-fit">
                        Decision reason: {alert.verification_reason}
                      </p>
                    )}
                  </div>

                  {/* Status Chips */}
                  <div className="flex flex-wrap items-center gap-1.5">
                    <StatusBadge status="demo_only" label="Demo Only" />
                    <StatusBadge
                      status={alert.acknowledged ? 'acknowledged' : 'unacknowledged'}
                      label={alert.acknowledged ? 'Acknowledged' : 'Unacknowledged'}
                    />
                    {isMatch && <StatusBadge status={alert.verification_status} />}
                  </div>
                </div>

                {/* Action Buttons */}
                <div className="flex flex-wrap items-center gap-2 border-t border-slate-100 pt-3">
                  {!alert.acknowledged && (
                    <button
                      type="button"
                      disabled={busyId === alert.id}
                      onClick={() => handleAcknowledge(alert.id)}
                      className="inline-flex items-center gap-1.5 rounded-lg border border-sky-300 bg-sky-50 px-3 py-1.5 text-xs font-semibold text-sky-800 hover:bg-sky-100 disabled:opacity-50"
                    >
                      <Check className="h-3.5 w-3.5" />
                      Acknowledge
                    </button>
                  )}

                  {isMatch && (
                    <>
                      <button
                        type="button"
                        disabled={busyId === alert.id}
                        onClick={() => handleVerify(alert.id)}
                        className="inline-flex items-center gap-1.5 rounded-lg bg-emerald-600 px-3 py-1.5 text-xs font-semibold text-white hover:bg-emerald-700 disabled:opacity-50"
                      >
                        <CheckCircle2 className="h-3.5 w-3.5" />
                        Verify
                      </button>
                      <button
                        type="button"
                        disabled={busyId === alert.id}
                        onClick={() => {
                          setRejectingAlertId(isRejecting ? null : alert.id)
                          setRejectReason(alert.verification_reason || '')
                          setReasonError('')
                        }}
                        className="inline-flex items-center gap-1.5 rounded-lg border border-red-300 bg-red-50 px-3 py-1.5 text-xs font-semibold text-red-700 hover:bg-red-100 disabled:opacity-50"
                      >
                        <XCircle className="h-3.5 w-3.5" />
                        Reject
                      </button>
                    </>
                  )}
                </div>

                {isRejecting && (
                  <form onSubmit={(e) => handleRejectSubmit(e, alert.id)} className="rounded-lg border border-red-200 bg-red-50/50 p-3 space-y-2">
                    <label htmlFor={`reject-reason-${alert.id}`} className="block text-xs font-semibold text-red-900">
                      Rejection Reason (required)
                    </label>
                    <div className="flex flex-wrap gap-2">
                      <input
                        id={`reject-reason-${alert.id}`}
                        type="text"
                        value={rejectReason}
                        onChange={(e) => {
                          setRejectReason(e.target.value)
                          setReasonError('')
                        }}
                        placeholder="State reason for rejecting potential match..."
                        className="flex-1 min-w-[220px] rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-xs focus:border-red-500 focus:outline-none"
                      />
                      <button
                        type="submit"
                        disabled={busyId === alert.id}
                        className="rounded-lg bg-red-600 px-3 py-1.5 text-xs font-semibold text-white hover:bg-red-700"
                      >
                        Confirm Rejection
                      </button>
                    </div>
                    {reasonError && (
                      <p role="alert" className="text-xs font-medium text-red-700">
                        {reasonError}
                      </p>
                    )}
                  </form>
                )}
              </article>
            )
          })}
        </div>
      )}
    </div>
  )
}
