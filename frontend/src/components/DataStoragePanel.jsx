import { useState } from 'react'
import {
  AlertTriangle,
  Archive,
  CheckCircle2,
  Database,
  HardDrive,
  Play,
  RefreshCw,
  ShieldCheck,
  Trash2,
  Wrench,
  X,
} from 'lucide-react'
import { useToast } from '../hooks/useToast'
import {
  executeRetention,
  runDbMaintenance,
  runIntegrityCheck,
  runRetentionDryRun,
  updateRetentionPolicy,
} from '../services/api'
import { formatBytes, formatDateTimeWithTz, formatUtcIsoDisplay } from '../utils/formatters'
import { FormField } from './FormField'
import { StatusBadge } from './StatusBadge'

function validateRetentionForm(form) {
  const errs = {}
  const checkInt = (key, label, min, max) => {
    const val = Number(form[key])
    if (!Number.isInteger(val) || val < min || val > max) {
      errs[key] = `${label} must be an integer between ${min} and ${max}.`
    }
  }
  checkInt('evidence_unverified_days', 'Unverified evidence days', 1, 3650)
  checkInt('evidence_verified_days', 'Verified evidence days', 1, 3650)
  checkInt('evidence_rejected_days', 'Rejected evidence days', 1, 3650)
  checkInt('uploaded_video_days', 'Uploaded video days', 1, 3650)
  checkInt('audit_log_days', 'Audit log days', 30, 3650)
  checkInt('interval_hours', 'Interval hours', 1, 720)
  return errs
}

export function DataStoragePanel({
  retentionOverview,
  storageSummary,
  integrityStatus,
  backupInventory,
  onReload,
}) {
  const { addToast } = useToast()

  const livePolicy = retentionOverview?.policy || {}
  const [policyDraft, setPolicyDraft] = useState(null)
  const [savingPolicy, setSavingPolicy] = useState(false)
  const [policyError, setPolicyError] = useState('')

  const [dryRunResult, setDryRunResult] = useState(null)
  const [runningDryRun, setRunningDryRun] = useState(false)

  const [executeOpen, setExecuteOpen] = useState(false)
  const [confirmPhrase, setConfirmPhrase] = useState('')
  const [executingRetention, setExecutingRetention] = useState(false)
  const [executeResult, setExecuteResult] = useState(null)

  const [markMissingOnCheck, setMarkMissingOnCheck] = useState(false)
  const [runningIntegrity, setRunningIntegrity] = useState(false)
  const [integrityReport, setIntegrityReport] = useState(null)

  const [runningMaint, setRunningMaint] = useState(false)
  const [maintResult, setMaintResult] = useState(null)
  const [maintError, setMaintError] = useState('')

  const policyForm = policyDraft ?? {
    evidence_unverified_days: livePolicy.evidence_unverified_days ?? 30,
    evidence_verified_days: livePolicy.evidence_verified_days ?? 90,
    evidence_rejected_days: livePolicy.evidence_rejected_days ?? 7,
    uploaded_video_days: livePolicy.uploaded_video_days ?? 7,
    audit_log_days: livePolicy.audit_log_days ?? 365,
    autorun: Boolean(livePolicy.autorun),
    interval_hours: livePolicy.interval_hours ?? 24,
  }

  const policyErrors = validateRetentionForm(policyForm)
  const isPolicyValid = Object.keys(policyErrors).length === 0

  const dbMetrics = storageSummary?.database || {}
  const storeMetrics = storageSummary?.storage || {}
  const warnings = storageSummary?.warnings || []
  const recentRuns = retentionOverview?.recent_runs || []
  const erasures = storageSummary?.recent_erasures || []
  const backups = backupInventory?.items || []
  const activeIntegrity = integrityReport || integrityStatus?.last_run || storageSummary?.last_integrity_run || null

  const updateField = (key, rawValue) => {
    setPolicyError('')
    setPolicyDraft({
      ...policyForm,
      [key]: key === 'autorun' ? Boolean(rawValue) : rawValue === '' ? '' : Number(rawValue),
    })
  }

  const handleSavePolicy = async (e) => {
    e.preventDefault()
    setPolicyError('')
    if (!isPolicyValid) return
    setSavingPolicy(true)
    try {
      await updateRetentionPolicy({
        evidence_unverified_days: Number(policyForm.evidence_unverified_days),
        evidence_verified_days: Number(policyForm.evidence_verified_days),
        evidence_rejected_days: Number(policyForm.evidence_rejected_days),
        uploaded_video_days: Number(policyForm.uploaded_video_days),
        audit_log_days: Number(policyForm.audit_log_days),
        autorun: Boolean(policyForm.autorun),
        interval_hours: Number(policyForm.interval_hours),
      })
      setPolicyDraft(null)
      addToast('Saved retention policy to SQLite settings.', 'success')
      await onReload()
    } catch (err) {
      const msg = err?.message || 'Failed to update retention policy.'
      setPolicyError(msg)
      addToast(msg, 'error')
    } finally {
      setSavingPolicy(false)
    }
  }

  const handleDryRun = async () => {
    setRunningDryRun(true)
    try {
      const res = await runRetentionDryRun()
      setDryRunResult(res)
      addToast('Retention dry-run evaluation finished.', 'success')
      await onReload()
    } catch (err) {
      addToast(err?.message || 'Retention dry-run failed.', 'error')
    } finally {
      setRunningDryRun(false)
    }
  }

  const handleExecuteRetention = async (e) => {
    e.preventDefault()
    if (confirmPhrase.trim() !== 'RUN RETENTION') return
    setExecutingRetention(true)
    try {
      const res = await executeRetention(confirmPhrase.trim())
      setExecuteResult(res)
      setExecuteOpen(false)
      setConfirmPhrase('')
      addToast('Retention purge executed cleanly.', 'success')
      await onReload()
    } catch (err) {
      addToast(err?.message || 'Retention execution failed.', 'error')
    } finally {
      setExecutingRetention(false)
    }
  }

  const handleIntegrityCheck = async (deep) => {
    setRunningIntegrity(true)
    try {
      const rep = await runIntegrityCheck({ deep, mark_missing: markMissingOnCheck })
      setIntegrityReport(rep)
      addToast(
        rep?.healthy ? 'Storage & SQLite integrity check passed.' : 'Integrity check found issues.',
        rep?.healthy ? 'success' : 'error',
      )
      await onReload()
    } catch (err) {
      addToast(err?.message || 'Integrity check failed.', 'error')
    } finally {
      setRunningIntegrity(false)
    }
  }

  const handleMaintenance = async (checkpointOnly) => {
    setRunningMaint(true)
    setMaintError('')
    try {
      const res = await runDbMaintenance({ checkpoint_only: checkpointOnly })
      setMaintResult(res)
      addToast(checkpointOnly ? 'WAL checkpoint & ANALYZE completed.' : 'SQLite VACUUM & ANALYZE completed.', 'success')
      await onReload()
    } catch (err) {
      const msg = err?.message || 'Database maintenance failed.'
      setMaintError(msg)
      addToast(msg, 'error')
    } finally {
      setRunningMaint(false)
    }
  }

  return (
    <section data-testid="admin-data-storage-section" className="space-y-6">
      <div className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-100 pb-3">
          <div>
            <h2 className="text-base font-semibold text-slate-900 flex items-center gap-2">
              <Database className="h-4 w-4 text-sky-600" />
              Data and Storage (SQLite WAL &amp; Protected Media)
            </h2>
            <p className="text-xs text-slate-500">
              Persistent SQLite configuration, WAL health, retention lifecycle, integrity checks, and encrypted backup inventory.
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              disabled={runningMaint}
              onClick={() => handleMaintenance(true)}
              className="inline-flex items-center gap-1.5 rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50"
            >
              <RefreshCw className="h-3.5 w-3.5" />
              Checkpoint &amp; Analyze
            </button>
            <button
              type="button"
              disabled={runningMaint}
              onClick={() => handleMaintenance(false)}
              className="inline-flex items-center gap-1.5 rounded-lg bg-slate-800 px-3 py-1.5 text-xs font-semibold text-white hover:bg-slate-900 disabled:opacity-50"
            >
              <Wrench className="h-3.5 w-3.5" />
              Vacuum &amp; Analyze
            </button>
          </div>
        </div>

        {warnings.length > 0 && (
          <div
            role="alert"
            data-testid="storage-warnings-banner"
            className="rounded-lg border border-amber-300 bg-amber-50 p-3 text-xs text-amber-950 space-y-1"
          >
            {warnings.map((w) => (
              <p key={w} className="flex items-center gap-1.5 font-medium">
                <AlertTriangle className="h-3.5 w-3.5 text-amber-700 shrink-0" />
                {w}
              </p>
            ))}
          </div>
        )}

        {maintError && (
          <div role="alert" className="rounded-lg border border-red-200 bg-red-50 p-3 text-xs text-red-800">
            {maintError}
          </div>
        )}

        {maintResult && (
          <div
            data-testid="db-maintenance-result"
            className="rounded-lg border border-emerald-200 bg-emerald-50 p-3 text-xs text-emerald-900"
          >
            Maintenance completed ({maintResult.vacuumed ? 'VACUUM + ANALYZE' : 'WAL checkpoint + ANALYZE'}): reclaimed{' '}
            <span className="font-mono font-semibold">{formatBytes(maintResult.reclaimed_bytes)}</span> • pages{' '}
            <span className="font-mono">{maintResult.page_count}</span> • freelist{' '}
            <span className="font-mono">{maintResult.freelist_count}</span>.
          </div>
        )}

        <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-4 text-xs">
          <div className="rounded-lg border border-slate-200 bg-slate-50/70 p-3 space-y-1">
            <p className="font-semibold text-slate-700">SQLite Journal &amp; Size</p>
            <p className="font-mono text-slate-900">
              mode: {dbMetrics.journal_mode || '—'} ({dbMetrics.synchronous || 'NORMAL'})
            </p>
            <p className="text-slate-600">
              DB: <span className="font-mono">{formatBytes(dbMetrics.size_bytes ?? 0)}</span> • WAL:{' '}
              <span className="font-mono">{formatBytes(dbMetrics.wal_bytes ?? 0)}</span>
            </p>
            <p className="text-slate-500">
              pages {dbMetrics.page_count ?? 0} / free {dbMetrics.freelist_count ?? 0}
            </p>
          </div>

          <div className="rounded-lg border border-slate-200 bg-slate-50/70 p-3 space-y-1">
            <p className="font-semibold text-slate-700">Locking &amp; Purge Queue</p>
            <p className="text-slate-800">
              busy_timeout: <span className="font-mono">{dbMetrics.busy_timeout_ms ?? 5000}ms</span>
            </p>
            <p className="text-slate-600">
              retries: <span className="font-mono">{dbMetrics.write_retries_total ?? 0}</span> • busy:{' '}
              <span className="font-mono">{dbMetrics.busy_errors_total ?? 0}</span>
            </p>
            <p className="text-slate-600">
              pending purge: <span className="font-mono">{dbMetrics.pending_purge_count ?? 0}</span> • failed:{' '}
              <span className="font-mono">{dbMetrics.failed_purge_count ?? 0}</span>
            </p>
          </div>

          <div className="rounded-lg border border-slate-200 bg-slate-50/70 p-3 space-y-1">
            <p className="font-semibold text-slate-700 flex items-center gap-1">
              <HardDrive className="h-3.5 w-3.5 text-slate-500" />
              Media Store ({storeMetrics.backend || 'local'})
            </p>
            <p className="text-slate-800">
              status: <span className="font-mono">{storeMetrics.readable_writable ? 'read/write' : 'unavailable'}</span>
            </p>
            <p className="text-slate-600">
              files: <span className="font-mono">{storeMetrics.total_files ?? 0}</span> • total{' '}
              <span className="font-mono">{formatBytes(storeMetrics.total_bytes ?? 0)}</span>
            </p>
            <p className="text-slate-500">temp files: {storeMetrics.temp_files ?? 0}</p>
          </div>

          <div className="rounded-lg border border-slate-200 bg-slate-50/70 p-3 space-y-1">
            <p className="font-semibold text-slate-700">Key Fingerprints &amp; Rows</p>
            <p className="font-mono text-[11px] text-slate-700">
              bio: {storageSummary?.key_fingerprints?.biometric || '—'}
            </p>
            <p className="font-mono text-[11px] text-slate-700">
              sec: {storageSummary?.key_fingerprints?.secrets || '—'}
            </p>
            <p className="text-slate-600">
              persons {storageSummary?.table_counts?.persons ?? 0} • detections{' '}
              {storageSummary?.table_counts?.detections ?? 0}
            </p>
          </div>
        </div>
      </div>

      {/* Retention Policy & Dry-Run / Execute */}
      <form
        onSubmit={handleSavePolicy}
        noValidate
        data-testid="retention-policy-form"
        className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm space-y-4"
      >
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-100 pb-3">
          <div>
            <h3 className="text-sm font-semibold text-slate-900 flex items-center gap-2">
              <Trash2 className="h-4 w-4 text-sky-600" />
              Retention Policy &amp; Two-Phase Purge
            </h3>
            <p className="text-xs text-slate-500">
              Detections stay intact as text records (`evidence_state=purged`) when expired evidence crops are deleted.
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              disabled={runningDryRun}
              onClick={handleDryRun}
              className="inline-flex items-center gap-1.5 rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50"
            >
              <Play className="h-3.5 w-3.5" />
              {runningDryRun ? 'Running dry-run...' : 'Dry-Run Retention'}
            </button>
            <button
              type="button"
              onClick={() => {
                setConfirmPhrase('')
                setExecuteOpen(true)
              }}
              className="inline-flex items-center gap-1.5 rounded-lg border border-red-300 bg-red-50 px-3 py-1.5 text-xs font-semibold text-red-800 hover:bg-red-100"
            >
              Execute Retention Purge
            </button>
          </div>
        </div>

        <div className="grid grid-cols-1 gap-4 sm:grid-cols-3 lg:grid-cols-6">
          <FormField
            id="ret-unverified-days"
            label="Unverified Crop (days)"
            error={policyErrors.evidence_unverified_days}
          >
            <input
              id="ret-unverified-days"
              type="number"
              min="1"
              max="3650"
              value={policyForm.evidence_unverified_days}
              onChange={(e) => updateField('evidence_unverified_days', e.target.value)}
              className="rounded-lg border border-slate-300 px-2.5 py-1.5 text-sm font-mono focus:border-sky-500 focus:outline-none"
            />
          </FormField>

          <FormField
            id="ret-verified-days"
            label="Verified Crop (days)"
            error={policyErrors.evidence_verified_days}
          >
            <input
              id="ret-verified-days"
              type="number"
              min="1"
              max="3650"
              value={policyForm.evidence_verified_days}
              onChange={(e) => updateField('evidence_verified_days', e.target.value)}
              className="rounded-lg border border-slate-300 px-2.5 py-1.5 text-sm font-mono focus:border-sky-500 focus:outline-none"
            />
          </FormField>

          <FormField
            id="ret-rejected-days"
            label="Rejected Crop (days)"
            error={policyErrors.evidence_rejected_days}
          >
            <input
              id="ret-rejected-days"
              type="number"
              min="1"
              max="3650"
              value={policyForm.evidence_rejected_days}
              onChange={(e) => updateField('evidence_rejected_days', e.target.value)}
              className="rounded-lg border border-slate-300 px-2.5 py-1.5 text-sm font-mono focus:border-sky-500 focus:outline-none"
            />
          </FormField>

          <FormField
            id="ret-video-days"
            label="Uploaded Video (days)"
            error={policyErrors.uploaded_video_days}
          >
            <input
              id="ret-video-days"
              type="number"
              min="1"
              max="3650"
              value={policyForm.uploaded_video_days}
              onChange={(e) => updateField('uploaded_video_days', e.target.value)}
              className="rounded-lg border border-slate-300 px-2.5 py-1.5 text-sm font-mono focus:border-sky-500 focus:outline-none"
            />
          </FormField>

          <FormField
            id="ret-audit-days"
            label="Audit Log (days)"
            error={policyErrors.audit_log_days}
          >
            <input
              id="ret-audit-days"
              type="number"
              min="30"
              max="3650"
              value={policyForm.audit_log_days}
              onChange={(e) => updateField('audit_log_days', e.target.value)}
              className="rounded-lg border border-slate-300 px-2.5 py-1.5 text-sm font-mono focus:border-sky-500 focus:outline-none"
            />
          </FormField>

          <FormField
            id="ret-interval-hours"
            label="Worker Interval (h)"
            error={policyErrors.interval_hours}
          >
            <input
              id="ret-interval-hours"
              type="number"
              min="1"
              max="720"
              value={policyForm.interval_hours}
              onChange={(e) => updateField('interval_hours', e.target.value)}
              className="rounded-lg border border-slate-300 px-2.5 py-1.5 text-sm font-mono focus:border-sky-500 focus:outline-none"
            />
          </FormField>
        </div>

        <div className="flex flex-wrap items-center justify-between gap-3">
          <label className="inline-flex items-center gap-2 text-xs text-slate-700 cursor-pointer">
            <input
              type="checkbox"
              checked={Boolean(policyForm.autorun)}
              onChange={(e) => updateField('autorun', e.target.checked)}
              className="rounded border-slate-300"
            />
            <span>Enable automatic retention scheduler on server runtime</span>
          </label>

          <button
            type="submit"
            disabled={!isPolicyValid || savingPolicy}
            className="rounded-lg bg-sky-600 px-4 py-2 text-xs font-semibold text-white hover:bg-sky-700 disabled:opacity-50"
          >
            {savingPolicy ? 'Saving...' : 'Save Retention Policy'}
          </button>
        </div>

        {policyError && (
          <div role="alert" className="rounded-lg border border-red-200 bg-red-50 p-2.5 text-xs text-red-800">
            {policyError}
          </div>
        )}

        {dryRunResult && (
          <div
            data-testid="retention-dry-run-result"
            className="rounded-lg border border-sky-200 bg-sky-50/70 p-3 text-xs text-slate-800 space-y-1"
          >
            <p className="font-semibold">
              Dry-Run Candidates (run #{dryRunResult.run_id}) — reclaimable{' '}
              <span className="font-mono">{formatBytes(dryRunResult.reclaimable_bytes ?? 0)}</span>
            </p>
            <p className="font-mono text-[11px] text-slate-700">
              unverified crops: {dryRunResult.candidates?.evidence_unverified ?? 0} • verified crops:{' '}
              {dryRunResult.candidates?.evidence_verified ?? 0} • rejected crops:{' '}
              {dryRunResult.candidates?.evidence_rejected ?? 0} • uploaded videos:{' '}
              {dryRunResult.candidates?.uploaded_videos ?? 0} • audit logs: {dryRunResult.candidates?.audit_logs ?? 0}
            </p>
          </div>
        )}

        {executeResult && (
          <div
            data-testid="retention-execute-result"
            className="rounded-lg border border-emerald-200 bg-emerald-50 p-3 text-xs text-emerald-900"
          >
            Purge run #{executeResult.run_id} finished: purged{' '}
            <span className="font-mono font-bold">{executeResult.purge_result?.purged ?? 0}</span> media files (
            <span className="font-mono">{formatBytes(executeResult.purge_result?.bytes_freed ?? 0)}</span> freed,{' '}
            <span className="font-mono">{executeResult.purge_result?.failed ?? 0}</span> failed).
          </div>
        )}

        {recentRuns.length > 0 && (
          <div className="space-y-1.5 pt-2 border-t border-slate-100">
            <h4 className="text-xs font-semibold uppercase tracking-wide text-slate-600">Recent Retention Runs</h4>
            <div className="overflow-x-auto">
              <table className="min-w-full divide-y divide-slate-200 text-xs">
                <thead className="bg-slate-50 text-left text-slate-600">
                  <tr>
                    <th className="px-2.5 py-1.5 font-semibold">Run</th>
                    <th className="px-2.5 py-1.5 font-semibold">Status</th>
                    <th className="px-2.5 py-1.5 font-semibold">Started (Local / UTC)</th>
                    <th className="px-2.5 py-1.5 font-semibold">Purged Summary</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-100">
                  {recentRuns.slice(0, 5).map((run) => (
                    <tr key={run.id}>
                      <td className="px-2.5 py-1.5 font-mono">
                        #{run.id} ({run.run_type})
                      </td>
                      <td className="px-2.5 py-1.5">
                        <StatusBadge status={run.status} />
                      </td>
                      <td className="px-2.5 py-1.5 text-slate-600">
                        {formatDateTimeWithTz(run.started_at)} ({formatUtcIsoDisplay(run.started_at)})
                      </td>
                      <td className="px-2.5 py-1.5 font-mono text-slate-700">
                        files={run.purged_counts?.media_files_purged ?? 0}, audit=
                        {run.purged_counts?.audit_logs_deleted ?? 0}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        )}
      </form>

      {/* Integrity Verification & Erasure Tombstones & Backups */}
      <div className="grid grid-cols-1 gap-6 lg:grid-cols-2">
        <div
          data-testid="integrity-check-panel"
          className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm space-y-3"
        >
          <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-100 pb-2.5">
            <h3 className="text-sm font-semibold text-slate-900 flex items-center gap-2">
              <ShieldCheck className="h-4 w-4 text-sky-600" />
              SQLite &amp; Media Integrity Check
            </h3>
            {activeIntegrity && (
              <span
                className={`inline-flex items-center gap-1 rounded-full px-2.5 py-0.5 text-[11px] font-semibold ${
                  activeIntegrity.healthy ? 'bg-emerald-100 text-emerald-800' : 'bg-red-100 text-red-800'
                }`}
              >
                {activeIntegrity.healthy ? (
                  <>
                    <CheckCircle2 className="h-3 w-3" /> Healthy
                  </>
                ) : (
                  <>
                    <AlertTriangle className="h-3 w-3" /> Issues Detected
                  </>
                )}
              </span>
            )}
          </div>

          <label className="inline-flex items-center gap-2 text-xs text-slate-700 cursor-pointer">
            <input
              type="checkbox"
              checked={markMissingOnCheck}
              onChange={(e) => setMarkMissingOnCheck(e.target.checked)}
              className="rounded border-slate-300"
            />
            <span>Mark missing evidence crops as missing (`--mark-missing`)</span>
          </label>

          <div className="flex flex-wrap gap-2">
            <button
              type="button"
              disabled={runningIntegrity}
              onClick={() => handleIntegrityCheck(false)}
              className="rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50"
            >
              Run Quick Integrity Check
            </button>
            <button
              type="button"
              disabled={runningIntegrity}
              onClick={() => handleIntegrityCheck(true)}
              className="rounded-lg bg-sky-600 px-3 py-1.5 text-xs font-semibold text-white hover:bg-sky-700 disabled:opacity-50"
            >
              {runningIntegrity ? 'Checking...' : 'Run Deep Decrypt & Hash Check'}
            </button>
          </div>

          {activeIntegrity ? (
            <div className="rounded-lg border border-slate-200 bg-slate-50 p-3 text-xs space-y-1">
              <p className="text-slate-700">
                Checked: {formatDateTimeWithTz(activeIntegrity.checked_at)} (
                <span className="font-mono">{formatUtcIsoDisplay(activeIntegrity.checked_at)}</span>)
              </p>
              <p className="font-mono text-[11px] text-slate-700">
                missing={activeIntegrity.missing_files_count ?? 0} • orphans={activeIntegrity.orphan_files_count ?? 0}{' '}
                • checksum_mismatch={activeIntegrity.checksum_mismatches_count ?? 0} • decrypt_fail=
                {activeIntegrity.decrypt_failures_count ?? 0}
              </p>
            </div>
          ) : (
            <p className="text-xs text-slate-500">No integrity report recorded yet.</p>
          )}
        </div>

        <div
          data-testid="erasure-tombstones-panel"
          className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm space-y-3"
        >
          <h3 className="text-sm font-semibold text-slate-900">Recent Erasure Tombstones (Non-PII)</h3>
          {erasures.length === 0 ? (
            <p className="text-xs text-slate-500">No permanent person erasures recorded.</p>
          ) : (
            <ul className="divide-y divide-slate-100 text-xs">
              {erasures.map((er) => (
                <li key={er.erasure_ref} className="py-2 space-y-0.5">
                  <div className="flex items-center justify-between gap-2">
                    <span className="font-mono font-semibold text-slate-900">{er.erasure_ref}</span>
                    <span className="rounded bg-slate-100 px-1.5 py-0.5 font-mono text-[10px] text-slate-700">
                      {er.reason_category}
                    </span>
                  </div>
                  <p className="text-slate-600">
                    deleted: emb={er.embeddings_deleted}, media={er.media_marked}, det={er.detections_deleted} • DB clean:{' '}
                    <span className="font-mono">
                      {er.db_verified_clean && er.raw_bytes_verified_clean ? 'verified' : 'partial'}
                    </span>
                  </p>
                  <p className="text-[11px] text-slate-400">
                    {formatDateTimeWithTz(er.created_at)} ({formatUtcIsoDisplay(er.created_at)})
                  </p>
                </li>
              ))}
            </ul>
          )}
        </div>
      </div>

      {/* Encrypted Backup Inventory & Offline Restore Instructions */}
      <div
        data-testid="backup-inventory-panel"
        className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm space-y-3"
      >
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-100 pb-2.5">
          <div>
            <h3 className="text-sm font-semibold text-slate-900 flex items-center gap-2">
              <Archive className="h-4 w-4 text-sky-600" />
              Encrypted Backup Inventory
            </h3>
            <p className="text-xs text-slate-500">
              Retention policy: {backupInventory?.retention_count ?? 7} backups • max age{' '}
              {backupInventory?.max_age_hours ?? 24}h. Backups exclude plaintext secrets and keys.
            </p>
          </div>
          {storageSummary?.backup_stale && (
            <span className="rounded-full bg-amber-100 px-2.5 py-0.5 text-[11px] font-semibold text-amber-900">
              Backup attention needed
            </span>
          )}
        </div>

        {backups.length === 0 ? (
          <p className="text-xs text-slate-500">No encrypted backups found in configured backup directory.</p>
        ) : (
          <div className="overflow-x-auto">
            <table className="min-w-full divide-y divide-slate-200 text-xs">
              <thead className="bg-slate-50 text-left text-slate-600">
                <tr>
                  <th className="px-2.5 py-1.5 font-semibold">Backup ID</th>
                  <th className="px-2.5 py-1.5 font-semibold">Created (Local / UTC)</th>
                  <th className="px-2.5 py-1.5 font-semibold">Schema</th>
                  <th className="px-2.5 py-1.5 font-semibold">Files</th>
                  <th className="px-2.5 py-1.5 font-semibold">Cipher Size</th>
                  <th className="px-2.5 py-1.5 font-semibold">SHA-256 Prefix</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {backups.map((b) => (
                  <tr key={b.backup_id}>
                    <td className="px-2.5 py-1.5 font-mono font-semibold text-slate-900">{b.backup_id}</td>
                    <td className="px-2.5 py-1.5 text-slate-600">
                      {formatDateTimeWithTz(b.created_at)} ({formatUtcIsoDisplay(b.created_at)})
                    </td>
                    <td className="px-2.5 py-1.5 font-mono">{b.schema_version || '—'}</td>
                    <td className="px-2.5 py-1.5 font-mono">{b.file_count ?? 0}</td>
                    <td className="px-2.5 py-1.5 font-mono">{formatBytes(b.ciphertext_bytes ?? 0)}</td>
                    <td className="px-2.5 py-1.5 font-mono text-slate-500">
                      {String(b.ciphertext_sha256 || '').slice(0, 12)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}

        <div className="rounded-lg border border-slate-200 bg-slate-50 p-3 text-[11px] text-slate-700 space-y-1">
          <p className="font-semibold text-slate-800">Offline Backup &amp; Restore CLI (stop API server before restore):</p>
          <pre className="overflow-x-auto font-mono text-[11px] text-slate-800">
            {`python -m app.cli backup create\npython -m app.cli backup verify --backup backups/<BACKUP_ID>\npython -m app.cli restore --backup backups/<BACKUP_ID> --database-url sqlite:///./publivex.db --storage-root ./storage --allow-dev-overwrite --force`}
          </pre>
        </div>
      </div>

      {/* Execute Retention Typed Confirmation Modal */}
      {executeOpen && (
        <div
          role="dialog"
          aria-modal="true"
          aria-label="Confirm retention purge"
          data-testid="retention-execute-modal"
          className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/60 p-4"
        >
          <form
            onSubmit={handleExecuteRetention}
            noValidate
            className="w-full max-w-md rounded-xl border border-red-200 bg-white p-5 shadow-xl space-y-4"
          >
            <div className="flex items-center justify-between border-b border-slate-100 pb-3">
              <h3 className="text-base font-bold text-red-900">Execute Retention Purge</h3>
              <button
                type="button"
                onClick={() => setExecuteOpen(false)}
                aria-label="Close execute retention modal"
                className="rounded p-1 text-slate-400 hover:bg-slate-100"
              >
                <X className="h-4 w-4" />
              </button>
            </div>

            <p className="text-xs text-slate-700">
              This will permanently mark and delete expired evidence crops, expired idle uploaded videos, and expired
              audit log entries according to your saved policy. Type{' '}
              <span className="font-mono font-bold text-red-800">RUN RETENTION</span> below to confirm.
            </p>

            <FormField id="retention-confirm-phrase" label="Confirmation Phrase" required>
              <input
                id="retention-confirm-phrase"
                type="text"
                value={confirmPhrase}
                onChange={(e) => setConfirmPhrase(e.target.value)}
                placeholder="RUN RETENTION"
                className="rounded-lg border border-slate-300 px-3 py-2 font-mono text-sm focus:border-red-500 focus:outline-none"
              />
            </FormField>

            <div className="flex justify-end gap-2">
              <button
                type="button"
                onClick={() => setExecuteOpen(false)}
                disabled={executingRetention}
                className="rounded-lg border border-slate-300 px-4 py-2 text-xs font-medium text-slate-700 hover:bg-slate-50"
              >
                Cancel
              </button>
              <button
                type="submit"
                disabled={executingRetention || confirmPhrase.trim() !== 'RUN RETENTION'}
                className="rounded-lg bg-red-700 px-4 py-2 text-xs font-semibold text-white hover:bg-red-800 disabled:opacity-50"
              >
                {executingRetention ? 'Purging...' : 'Confirm Execute Retention'}
              </button>
            </div>
          </form>
        </div>
      )}
    </section>
  )
}
