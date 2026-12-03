import { useCallback, useState } from 'react'
import { AlertTriangle, BarChart3, Cpu, Save, Sliders, Users } from 'lucide-react'
import {
  AuditLogViewerPanel,
  AuthorizationRecordsPanel,
  SecurityStatusPanel,
  UsersManagementPanel,
} from '../components/AdminManagementPanels'
import { DataStoragePanel } from '../components/DataStoragePanel'
import { DataTable } from '../components/DataTable'
import { ErrorState } from '../components/ErrorState'
import { FormField } from '../components/FormField'
import { LoadingSpinner } from '../components/LoadingSpinner'
import { StatusBadge } from '../components/StatusBadge'
import { useAsyncData } from '../hooks/useAsyncData'
import { useToast } from '../hooks/useToast'
import {
  getAdminStorageSummary,
  getBackupInventory,
  getDetectionReviewStats,
  getIntegrityStatus,
  getMatchingSettings,
  getRetentionOverview,
  getSystemHealth,
  getUsers,
  updateMatchingSettings,
  warmupEngine,
} from '../services/api'
import { formatDateTime } from '../utils/formatters'

function validateMatchingSettingsForm(form) {
  const errs = {}
  const thr = Number(form.match_threshold)
  if (Number.isNaN(thr) || thr < 0.2 || thr > 0.95) {
    errs.match_threshold = 'Match threshold must be between 0.20 and 0.95.'
  }
  const amb = Number(form.ambiguity_margin)
  if (Number.isNaN(amb) || amb < 0.0 || amb > 0.3) {
    errs.ambiguity_margin = 'Ambiguity margin must be between 0.00 and 0.30.'
  }
  const unc = Number(form.uncertain_margin)
  if (Number.isNaN(unc) || unc < 0.0 || unc > 0.3) {
    errs.uncertain_margin = 'Uncertain margin must be between 0.00 and 0.30.'
  }
  const det = Number(form.probe_min_det_score)
  if (Number.isNaN(det) || det < 0.3 || det > 0.95) {
    errs.probe_min_det_score = 'Probe min detection score must be between 0.30 and 0.95.'
  }
  const px = Number(form.probe_min_face_px)
  if (!Number.isInteger(px) || px < 20 || px > 300) {
    errs.probe_min_face_px = 'Probe min face size must be an integer between 20 and 300 px.'
  }
  const dedup = Number(form.dedup_window_seconds)
  if (Number.isNaN(dedup) || dedup < 0.0 || dedup > 600.0) {
    errs.dedup_window_seconds = 'Dedup window must be between 0 and 600 seconds.'
  }
  return errs
}

export function SettingsPage() {
  const { addToast } = useToast()

  const fetcher = useCallback(async () => {
    const [
      users,
      health,
      matchingRes,
      reviewStats,
      retentionOverview,
      storageSummary,
      integrityStatus,
      backupInventory,
    ] = await Promise.all([
      getUsers().catch(() => []),
      getSystemHealth(),
      getMatchingSettings(),
      getDetectionReviewStats().catch(() => null),
      getRetentionOverview().catch(() => null),
      getAdminStorageSummary().catch(() => null),
      getIntegrityStatus().catch(() => null),
      getBackupInventory().catch(() => null),
    ])
    return {
      users: Array.isArray(users) ? users : [],
      health,
      matchingRes,
      reviewStats,
      retentionOverview,
      storageSummary,
      integrityStatus,
      backupInventory,
    }
  }, [])

  const { data, loading, error, reload } = useAsyncData(fetcher)
  const [activeTab, setActiveTab] = useState('overview')
  const [warmingEngine, setWarmingEngine] = useState(false)
  const [warmupError, setWarmupError] = useState('')

  const [matchingDraft, setMatchingDraft] = useState(null)
  const [matchingTouched, setMatchingTouched] = useState({})
  const [savingMatching, setSavingMatching] = useState(false)
  const [matchingSaveError, setMatchingSaveError] = useState('')

  if (loading && !data) return <LoadingSpinner label="Loading admin settings and model status..." />
  if (error) return <ErrorState message={error} onRetry={reload} />

  const liveMatching = data?.matchingRes?.settings || {}
  const calibration = data?.matchingRes?.calibration || {}
  const matchingForm = matchingDraft ?? {
    match_threshold: liveMatching.match_threshold ?? 0.55,
    ambiguity_margin: liveMatching.ambiguity_margin ?? 0.05,
    uncertain_margin: liveMatching.uncertain_margin ?? 0.05,
    probe_min_det_score: liveMatching.probe_min_det_score ?? 0.6,
    probe_min_face_px: liveMatching.probe_min_face_px ?? 50,
    dedup_window_seconds: liveMatching.dedup_window_seconds ?? 30,
  }

  const users = data?.users || []
  const reviewStats = data?.reviewStats || null

  const matchingErrors = validateMatchingSettingsForm(matchingForm)
  const isMatchingValid = Object.keys(matchingErrors).length === 0

  const handleSaveMatching = async (e) => {
    e.preventDefault()
    setMatchingTouched({
      match_threshold: true,
      ambiguity_margin: true,
      uncertain_margin: true,
      probe_min_det_score: true,
      probe_min_face_px: true,
      dedup_window_seconds: true,
    })
    setMatchingSaveError('')
    if (!isMatchingValid) return

    setSavingMatching(true)
    try {
      await updateMatchingSettings({
        match_threshold: Number(matchingForm.match_threshold),
        ambiguity_margin: Number(matchingForm.ambiguity_margin),
        uncertain_margin: Number(matchingForm.uncertain_margin),
        probe_min_det_score: Number(matchingForm.probe_min_det_score),
        probe_min_face_px: Number(matchingForm.probe_min_face_px),
        dedup_window_seconds: Number(matchingForm.dedup_window_seconds),
      })
      addToast('Saved face matching settings (takes effect for new frames only).', 'success')
      setMatchingDraft(null)
      window.dispatchEvent(new CustomEvent('publivex:calibration-updated'))
      await reload()
    } catch (err) {
      const msg = err?.message || 'Failed to save matching settings.'
      setMatchingSaveError(msg)
      addToast(msg, 'error')
    } finally {
      setSavingMatching(false)
    }
  }

  const handleWarmupEngine = async () => {
    setWarmingEngine(true)
    setWarmupError('')
    try {
      await warmupEngine()
      addToast('Face recognition engine loaded and ready.', 'success')
      await reload()
    } catch (err) {
      const msg = err?.message || 'Failed to load face engine.'
      setWarmupError(msg)
      addToast(msg, 'error')
      await reload()
    } finally {
      setWarmingEngine(false)
    }
  }

  const faceEngine = data?.health?.face_engine || null
  const isCudaActive = Boolean(faceEngine?.providers_in_use?.includes('CUDAExecutionProvider'))

  const userColumns = [
    {
      key: 'username',
      header: 'Username',
      render: (row) => <span className="font-mono font-semibold text-slate-900">{row.username}</span>,
    },
    {
      key: 'display_name',
      header: 'Display Name',
      render: (row) => <span>{row.display_name || row.displayName || row.username}</span>,
    },
    {
      key: 'role',
      header: 'Role',
      render: (row) => <span className="uppercase text-xs font-bold text-slate-700">{row.role}</span>,
    },
    {
      key: 'is_active',
      header: 'Status',
      render: (row) => (
        <StatusBadge status={(row.is_active ?? row.active ?? true) ? 'active' : 'inactive'} />
      ),
    },
  ]

  return (
    <div className="space-y-6">
      <div role="tablist" aria-label="Settings sections" className="flex flex-wrap gap-2 border-b border-slate-200 pb-3">
        {[
          { id: 'overview', label: 'Matching, Engine & Storage' },
          { id: 'users', label: 'Users & Permissions' },
          { id: 'authorization', label: 'Authorization Records' },
          { id: 'audit', label: 'Audit Log' },
          { id: 'security', label: 'Security Check' },
        ].map((tab) => (
          <button
            key={tab.id}
            type="button"
            role="tab"
            aria-selected={activeTab === tab.id}
            onClick={() => setActiveTab(tab.id)}
            className={`rounded-lg px-3.5 py-1.5 text-xs sm:text-sm font-semibold transition-colors ${
              activeTab === tab.id
                ? 'bg-sky-600 text-white'
                : 'border border-slate-300 bg-white text-slate-700 hover:bg-slate-50'
            }`}
          >
            {tab.label}
          </button>
        ))}
      </div>

      {activeTab === 'users' && <UsersManagementPanel onReload={reload} />}
      {activeTab === 'authorization' && <AuthorizationRecordsPanel />}
      {activeTab === 'audit' && <AuditLogViewerPanel />}
      {activeTab === 'security' && <SecurityStatusPanel />}

      {activeTab === 'overview' && (
        <div className="space-y-6">
      {/* Real Matching Policy & Model Status Row */}
      <div className="grid grid-cols-1 gap-6 lg:grid-cols-3">
        <form
          onSubmit={handleSaveMatching}
          noValidate
          data-testid="real-matching-settings-form"
          className="lg:col-span-2 rounded-xl border border-slate-200 bg-white p-5 shadow-sm space-y-4"
        >
          <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-100 pb-3">
            <h2 className="text-base font-semibold text-slate-900 flex items-center gap-2">
              <Sliders className="h-4 w-4 text-sky-600" />
              Face Matching &amp; Candidate Threshold Settings
            </h2>
            {calibration?.calibrated ? (
              <span className="rounded-full border border-emerald-200 bg-emerald-50 px-2.5 py-0.5 text-[11px] font-semibold text-emerald-800">
                Calibrated on {calibration.genuine_comparisons} genuine / {calibration.impostor_comparisons} impostor
                comparisons on {calibration.recorded_at ? formatDateTime(calibration.recorded_at) : '—'} - provisional
              </span>
            ) : (
              <span className="rounded-full border border-amber-300 bg-amber-100 px-2.5 py-0.5 text-[11px] font-bold text-amber-950">
                NOT CALIBRATED — provisional threshold defaults
              </span>
            )}
          </div>

          <div className="rounded-lg border border-amber-200 bg-amber-50/70 px-3 py-2 text-xs text-amber-950 flex items-start gap-2">
            <AlertTriangle className="h-4 w-4 text-amber-700 shrink-0 mt-0.5" />
            <span>
              Changes affect new candidate events only; historical events preserve their stored threshold_used. A
              similarity score is not a probability.
            </span>
          </div>

          {calibration?.calibrated && (
            <div className="rounded-lg border border-slate-200 bg-slate-50 px-3 py-2 text-xs text-slate-700 flex flex-wrap gap-4">
              <span>
                Zero-FA threshold:{' '}
                <strong className="font-mono">
                  {calibration.zero_fa_threshold != null ? Number(calibration.zero_fa_threshold).toFixed(2) : '—'}
                </strong>
              </span>
              <span>
                EER threshold:{' '}
                <strong className="font-mono">
                  {calibration.eer_threshold != null ? Number(calibration.eer_threshold).toFixed(2) : '—'}
                </strong>
              </span>
              <span>
                FAR 95% upper bound:{' '}
                <strong className="font-mono">
                  {calibration.far_95_upper_bound != null ? Number(calibration.far_95_upper_bound).toFixed(4) : '—'}
                </strong>
              </span>
            </div>
          )}

          {matchingSaveError && (
            <div role="alert" className="rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-800">
              {matchingSaveError}
            </div>
          )}

          <FormField
            id="settings-match-threshold"
            label={`Candidate Match Threshold (0.20–0.95): ${Number(matchingForm.match_threshold).toFixed(2)}`}
            error={matchingTouched.match_threshold ? matchingErrors.match_threshold : ''}
            helpText="Provisional cosine similarity threshold. Higher values reduce false candidates."
          >
            <div className="flex items-center gap-3">
              <input
                aria-label="Match Threshold Slider"
                type="range"
                min="0.20"
                max="0.95"
                step="0.01"
                value={matchingForm.match_threshold}
                onChange={(e) => {
                  setMatchingTouched((prev) => ({ ...prev, match_threshold: true }))
                  setMatchingDraft({ ...matchingForm, match_threshold: Number(e.target.value) })
                }}
                className="flex-1 accent-sky-600"
              />
              <input
                id="settings-match-threshold"
                type="number"
                min="0.20"
                max="0.95"
                step="0.01"
                value={matchingForm.match_threshold}
                onChange={(e) => {
                  setMatchingTouched((prev) => ({ ...prev, match_threshold: true }))
                  setMatchingDraft({ ...matchingForm, match_threshold: e.target.value })
                }}
                className="w-24 rounded-lg border border-slate-300 px-2.5 py-1.5 text-sm font-mono focus:border-sky-500 focus:outline-none"
              />
            </div>
          </FormField>

          <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-3">
            <FormField
              id="settings-ambiguity-margin"
              label="Ambiguity Margin (0.00–0.30)"
              error={matchingTouched.ambiguity_margin ? matchingErrors.ambiguity_margin : ''}
            >
              <input
                id="settings-ambiguity-margin"
                type="number"
                step="0.01"
                min={0}
                max={0.3}
                value={matchingForm.ambiguity_margin}
                onChange={(e) => {
                  setMatchingTouched((prev) => ({ ...prev, ambiguity_margin: true }))
                  setMatchingDraft({ ...matchingForm, ambiguity_margin: e.target.value })
                }}
                className="w-full rounded-lg border border-slate-300 px-3 py-1.5 text-sm font-mono focus:border-sky-500 focus:outline-none"
              />
            </FormField>

            <FormField
              id="settings-uncertain-margin"
              label="Uncertain Margin (0.00–0.30)"
              error={matchingTouched.uncertain_margin ? matchingErrors.uncertain_margin : ''}
            >
              <input
                id="settings-uncertain-margin"
                type="number"
                step="0.01"
                min={0}
                max={0.3}
                value={matchingForm.uncertain_margin}
                onChange={(e) => {
                  setMatchingTouched((prev) => ({ ...prev, uncertain_margin: true }))
                  setMatchingDraft({ ...matchingForm, uncertain_margin: e.target.value })
                }}
                className="w-full rounded-lg border border-slate-300 px-3 py-1.5 text-sm font-mono focus:border-sky-500 focus:outline-none"
              />
            </FormField>

            <FormField
              id="settings-probe-det"
              label="Probe Min Det Score (0.30–0.95)"
              error={matchingTouched.probe_min_det_score ? matchingErrors.probe_min_det_score : ''}
            >
              <input
                id="settings-probe-det"
                type="number"
                step="0.01"
                min={0.3}
                max={0.95}
                value={matchingForm.probe_min_det_score}
                onChange={(e) => {
                  setMatchingTouched((prev) => ({ ...prev, probe_min_det_score: true }))
                  setMatchingDraft({ ...matchingForm, probe_min_det_score: e.target.value })
                }}
                className="w-full rounded-lg border border-slate-300 px-3 py-1.5 text-sm font-mono focus:border-sky-500 focus:outline-none"
              />
            </FormField>

            <FormField
              id="settings-probe-px"
              label="Probe Min Face Side (20–300 px)"
              error={matchingTouched.probe_min_face_px ? matchingErrors.probe_min_face_px : ''}
            >
              <input
                id="settings-probe-px"
                type="number"
                step="1"
                min={20}
                max={300}
                value={matchingForm.probe_min_face_px}
                onChange={(e) => {
                  setMatchingTouched((prev) => ({ ...prev, probe_min_face_px: true }))
                  setMatchingDraft({ ...matchingForm, probe_min_face_px: Number(e.target.value) })
                }}
                className="w-full rounded-lg border border-slate-300 px-3 py-1.5 text-sm font-mono focus:border-sky-500 focus:outline-none"
              />
            </FormField>

            <FormField
              id="settings-dedup-window"
              label="Dedup Window (0–600 sec)"
              error={matchingTouched.dedup_window_seconds ? matchingErrors.dedup_window_seconds : ''}
            >
              <input
                id="settings-dedup-window"
                type="number"
                step="1"
                min={0}
                max={600}
                value={matchingForm.dedup_window_seconds}
                onChange={(e) => {
                  setMatchingTouched((prev) => ({ ...prev, dedup_window_seconds: true }))
                  setMatchingDraft({ ...matchingForm, dedup_window_seconds: e.target.value })
                }}
                className="w-full rounded-lg border border-slate-300 px-3 py-1.5 text-sm font-mono focus:border-sky-500 focus:outline-none"
              />
            </FormField>
          </div>

          <div className="flex flex-wrap items-center justify-between gap-2 pt-2 border-t border-slate-100">
            <button
              type="submit"
              disabled={!isMatchingValid || savingMatching}
              className="inline-flex items-center gap-1.5 rounded-lg bg-sky-600 px-4 py-2 text-sm font-semibold text-white hover:bg-sky-700 disabled:opacity-50"
            >
              <Save className="h-4 w-4" />
              {savingMatching ? 'Saving...' : 'Save Matching Settings'}
            </button>
            <span className="text-[11px] text-slate-500">
              v{liveMatching.settings_version ?? 1}
              {liveMatching.updated_by ? ` • updated by ${liveMatching.updated_by}` : ''}
              {liveMatching.updated_at ? ` (${formatDateTime(liveMatching.updated_at)})` : ''}
            </span>
          </div>
        </form>

        {/* Real Face Engine Model Status Card */}
        <aside className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm space-y-3 h-fit">
          <div className="flex items-center justify-between gap-2">
            <h2 className="text-sm font-semibold text-slate-900 flex items-center gap-2">
              <Cpu className="h-4 w-4 text-sky-600" />
              Face Engine Model Status
            </h2>
            <StatusBadge status={faceEngine?.state || 'not_loaded'} />
          </div>

          <dl className="space-y-1.5 text-xs border-t border-slate-100 pt-2">
            <div className="flex justify-between gap-2">
              <dt className="text-slate-500">Model</dt>
              <dd className="font-mono font-semibold text-slate-900 text-right">{faceEngine?.model_name || '—'}</dd>
            </div>
            <div className="flex justify-between gap-2">
              <dt className="text-slate-500">Version</dt>
              <dd className="font-mono text-slate-800 text-right">{faceEngine?.model_version || 'Not loaded yet'}</dd>
            </div>
            <div className="flex justify-between gap-2">
              <dt className="text-slate-500">Dimension</dt>
              <dd className="font-mono text-slate-900">
                {faceEngine?.dimension ? `${faceEngine.dimension}-D` : '—'}
              </dd>
            </div>
            <div className="flex justify-between gap-2">
              <dt className="text-slate-500">Detector</dt>
              <dd className="font-mono text-slate-800 text-right">{faceEngine?.detector || '—'}</dd>
            </div>
            <div className="flex justify-between gap-2">
              <dt className="text-slate-500">Device / Providers</dt>
              <dd className="font-mono font-semibold text-slate-900 text-right">
                {isCudaActive ? 'CUDA GPU' : 'CPU'} (
                {(faceEngine?.providers_in_use || []).join(', ') || 'CPUExecutionProvider'})
              </dd>
            </div>
          </dl>

          {(warmupError || faceEngine?.last_error) && (
            <div role="alert" className="rounded-lg border border-red-200 bg-red-50 p-2.5 text-xs text-red-800">
              {warmupError || faceEngine?.last_error}
            </div>
          )}

          <button
            type="button"
            onClick={handleWarmupEngine}
            disabled={warmingEngine}
            className="w-full rounded-lg bg-sky-600 px-3.5 py-2 text-xs font-semibold text-white hover:bg-sky-700 disabled:opacity-50"
          >
            {warmingEngine ? 'Loading model in worker...' : 'Load model now'}
          </button>

          <p className="rounded-lg border border-amber-200 bg-amber-50 p-2.5 text-[11px] text-amber-950 leading-relaxed">
            InsightFace states its pretrained models are for non-commercial research use only. Confirm current license
            terms and choose an approved/licensed model before any real deployment (see{' '}
            <code>docs/face-model-license.md</code>).
          </p>
        </aside>
      </div>

      {/* Reviewed Outcomes by Score Band */}
      <section
        data-testid="review-stats-section"
        className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm space-y-3"
      >
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h2 className="text-sm font-semibold text-slate-900 flex items-center gap-2">
              <BarChart3 className="h-4 w-4 text-sky-600" />
              Reviewed Outcomes by Score Band
            </h2>
            <p className="text-xs text-slate-500">
              Small numbers are not statistically meaningful; use alongside offline evaluation curves rather than as a
              probability.
            </p>
          </div>
          <span className="text-xs font-mono text-slate-600">
            Total reviewed: {reviewStats?.total_reviewed ?? 0}
          </span>
        </div>

        {reviewStats?.bands?.length > 0 ? (
          <div className="overflow-x-auto">
            <table className="min-w-full divide-y divide-slate-200 text-xs">
              <thead className="bg-slate-50 text-left text-slate-600">
                <tr>
                  <th className="px-3 py-2 font-semibold">Score Band</th>
                  <th className="px-3 py-2 font-semibold">Pending</th>
                  <th className="px-3 py-2 font-semibold">Verified</th>
                  <th className="px-3 py-2 font-semibold">Rejected</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {reviewStats.bands.map((b) => (
                  <tr key={b.label}>
                    <td className="px-3 py-1.5 font-mono font-semibold text-slate-900">{b.label}</td>
                    <td className="px-3 py-1.5 font-mono text-amber-800">{b.pending}</td>
                    <td className="px-3 py-1.5 font-mono text-emerald-700">{b.verified}</td>
                    <td className="px-3 py-1.5 font-mono text-red-700">{b.rejected}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <p className="text-xs text-slate-500">No detection events recorded yet.</p>
        )}
      </section>

      <DataStoragePanel
        retentionOverview={data?.retentionOverview}
        storageSummary={data?.storageSummary}
        integrityStatus={data?.integrityStatus}
        backupInventory={data?.backupInventory}
        onReload={reload}
      />

      {/* Authorized Staff Accounts (SQLite users table) */}
      <section className="space-y-3" data-testid="registered-staff-accounts">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h2 className="text-base font-semibold text-slate-900 flex items-center gap-2">
              <Users className="h-4 w-4 text-sky-600" />
              Authorized Staff Accounts
            </h2>
            <p className="text-xs text-slate-500">
              Accounts are stored in SQLite and managed via the server CLI (
              <code className="font-mono text-[11px]">python -m app.cli create-user</code>).
            </p>
          </div>
        </div>

        <DataTable
          columns={userColumns}
          data={users}
          keyField="id"
          emptyTitle="No staff accounts loaded"
          emptyDescription="Use CLI user management or check backend connectivity."
        />
      </section>
        </div>
      )}
    </div>
  )
}
