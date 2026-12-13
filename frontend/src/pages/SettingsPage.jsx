import { useCallback, useContext, useState } from 'react'
import { AlertTriangle, BarChart3, Cpu, Eye, Save, Sliders, Users } from 'lucide-react'
import { AuthContext } from '../context/authContextObject'
import {
  AuditLogViewerPanel,
  AuthorizationRecordsPanel,
  SecurityStatusPanel,
  UsersManagementPanel,
} from '../components/AdminManagementPanels'
import { DataStoragePanel } from '../components/DataStoragePanel'
import { DataTable } from '../components/DataTable'
import { PerformanceDiagnosticsPanel } from '../components/PerformanceDiagnosticsPanel'
import { ErrorState } from '../components/ErrorState'
import { FaceOverlay } from '../components/FaceOverlay'
import { FormField } from '../components/FormField'
import { LoadingSpinner } from '../components/LoadingSpinner'
import { StatusBadge } from '../components/StatusBadge'
import { useAsyncData } from '../hooks/useAsyncData'
import { useToast } from '../hooks/useToast'
import * as api from '../services/api'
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
  const detSz = Number(form.det_size)
  if (!Number.isInteger(detSz) || detSz < 320 || detSz > 1280) {
    errs.det_size = 'Detector input size must be between 320 and 1280 px.'
  }
  const mSide = Number(form.max_frame_side)
  if (!Number.isInteger(mSide) || mSide < 640 || mSide > 1920) {
    errs.max_frame_side = 'Max frame side must be between 640 and 1920 px.'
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
      overlayRes,
      reviewStats,
      retentionOverview,
      storageSummary,
      integrityStatus,
      backupInventory,
    ] = await Promise.all([
      getUsers().catch(() => []),
      getSystemHealth(),
      getMatchingSettings(),
      (async () => {
        try {
          return typeof api.getLiveOverlaySettings === 'function'
            ? await api.getLiveOverlaySettings().catch(() => null)
            : null
        } catch {
          return null
        }
      })(),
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
      overlayRes,
      reviewStats,
      retentionOverview,
      storageSummary,
      integrityStatus,
      backupInventory,
    }
  }, [])

  const authCtx = useContext(AuthContext)
  const { data, loading, error, reload } = useAsyncData(fetcher)
  const [activeTab, setActiveTab] = useState('overview')
  const [warmingEngine, setWarmingEngine] = useState(false)
  const [warmupError, setWarmupError] = useState('')
  const [reextracting, setReextracting] = useState(false)
  const [reextractResult, setReextractResult] = useState(null)
  const [reextractError, setReextractError] = useState('')

  const [matchingDraft, setMatchingDraft] = useState(null)
  const [matchingTouched, setMatchingTouched] = useState({})
  const [savingMatching, setSavingMatching] = useState(false)
  const [matchingSaveError, setMatchingSaveError] = useState('')
  const [overlayDraft, setOverlayDraft] = useState(null)
  const [savingOverlay, setSavingOverlay] = useState(false)

  if (loading && !data) return <LoadingSpinner label="Loading admin settings and model status..." />
  if (error) return <ErrorState message={error} onRetry={reload} />

  const deploymentMode =
    data?.health?.deployment_mode || data?.overlayRes?.deployment_mode || authCtx?.deploymentMode || 'demo'
  const isOperationalMode = deploymentMode === 'operational'
  const liveMatching = data?.matchingRes?.settings || {}
  const calibration = data?.matchingRes?.calibration || {}
  const availableProfiles = data?.matchingRes?.available_profiles || {
    strict: {
      label: 'Clear and close CCTV',
      match_threshold: 0.55,
      ambiguity_margin: 0.05,
      uncertain_margin: 0.05,
      probe_min_det_score: 0.6,
      probe_min_face_px: 50,
      det_size: 640,
      max_frame_side: 1280,
    },
    balanced: {
      label: 'Normal CCTV',
      match_threshold: 0.55,
      ambiguity_margin: 0.05,
      uncertain_margin: 0.05,
      probe_min_det_score: 0.5,
      probe_min_face_px: 40,
      det_size: 800,
      max_frame_side: 1280,
    },
    cctv_relaxed: {
      label: 'Distant and low-quality CCTV',
      match_threshold: 0.55,
      ambiguity_margin: 0.06,
      uncertain_margin: 0.06,
      probe_min_det_score: 0.4,
      probe_min_face_px: 32,
      det_size: 960,
      max_frame_side: 1920,
    },
  }
  const matchingForm = matchingDraft ?? {
    match_profile: liveMatching.match_profile ?? (isOperationalMode ? 'strict' : 'balanced'),
    match_threshold: liveMatching.match_threshold ?? 0.55,
    ambiguity_margin: liveMatching.ambiguity_margin ?? 0.05,
    uncertain_margin: liveMatching.uncertain_margin ?? 0.05,
    probe_min_det_score: liveMatching.probe_min_det_score ?? (isOperationalMode ? 0.6 : 0.5),
    probe_min_face_px: liveMatching.probe_min_face_px ?? (isOperationalMode ? 50 : 40),
    det_size: liveMatching.det_size ?? (isOperationalMode ? 640 : 800),
    max_frame_side: liveMatching.max_frame_side ?? 1280,
    dedup_window_seconds: liveMatching.dedup_window_seconds ?? 30,
    review_policy: liveMatching.review_policy ?? (isOperationalMode ? 'required' : 'off'),
  }

  const liveOverlayData = data?.overlayRes || {}
  const overlayForm = overlayDraft ?? {
    show_names: liveOverlayData.show_names ?? !isOperationalMode,
    uncertain_shows_name: liveOverlayData.uncertain_shows_name ?? !isOperationalMode,
    show_score: liveOverlayData.show_score ?? false,
    show_no_match_label: liveOverlayData.show_no_match_label ?? false,
    show_landmarks: liveOverlayData.show_landmarks ?? false,
    overlay_style: liveOverlayData.overlay_style || 'reference',
    name_bar_size: liveOverlayData.name_bar_size || 'standard',
    show_unregistered_boxes: liveOverlayData.show_unregistered_boxes ?? false,
    show_case_type_tag: liveOverlayData.show_case_type_tag ?? false,
    snapshot_draw_box: liveOverlayData.snapshot_draw_box ?? false,
  }
  const effReviewPolicy = liveMatching.review_policy ?? (isOperationalMode ? 'required' : 'off')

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
      det_size: true,
      max_frame_side: true,
      dedup_window_seconds: true,
    })
    setMatchingSaveError('')
    if (!isMatchingValid) return

    setSavingMatching(true)
    try {
      const payload = {
        match_profile: matchingForm.match_profile || undefined,
        match_threshold: Number(matchingForm.match_threshold),
        ambiguity_margin: Number(matchingForm.ambiguity_margin),
        uncertain_margin: Number(matchingForm.uncertain_margin),
        probe_min_det_score: Number(matchingForm.probe_min_det_score),
        probe_min_face_px: Number(matchingForm.probe_min_face_px),
        det_size: Number(matchingForm.det_size),
        max_frame_side: Number(matchingForm.max_frame_side),
        dedup_window_seconds: Number(matchingForm.dedup_window_seconds),
      }
      if (!isOperationalMode && matchingForm.review_policy) {
        payload.review_policy = matchingForm.review_policy
      }
      await updateMatchingSettings(payload)
      addToast('Saved face matching settings (takes effect for new frames only).', 'success')
      setMatchingDraft(null)
      window.dispatchEvent(new CustomEvent('publivex:calibration-updated'))
      window.dispatchEvent(new CustomEvent('publivex:settings-updated'))
      await reload()
    } catch (err) {
      const msg = err?.message || 'Failed to save matching settings.'
      setMatchingSaveError(msg)
      addToast(msg, 'error')
    } finally {
      setSavingMatching(false)
    }
  }

  const handleSaveOverlay = async (e) => {
    e.preventDefault()
    let saveFn = null
    try {
      saveFn = typeof api.updateLiveOverlaySettings === 'function' ? api.updateLiveOverlaySettings : null
    } catch {
      saveFn = null
    }
    if (!saveFn) return
    setSavingOverlay(true)
    try {
      await saveFn({
        show_names: Boolean(overlayForm.show_names),
        uncertain_shows_name: isOperationalMode ? false : Boolean(overlayForm.uncertain_shows_name),
        show_score: Boolean(overlayForm.show_score),
        show_no_match_label: Boolean(overlayForm.show_no_match_label),
        show_landmarks: Boolean(overlayForm.show_landmarks),
        overlay_style: overlayForm.overlay_style || 'reference',
        name_bar_size: overlayForm.name_bar_size || 'standard',
        show_unregistered_boxes: Boolean(overlayForm.show_unregistered_boxes),
        show_case_type_tag: Boolean(overlayForm.show_case_type_tag),
        snapshot_draw_box: Boolean(overlayForm.snapshot_draw_box),
      })
      addToast('Saved live overlay display preferences.', 'success')
      setOverlayDraft(null)
      window.dispatchEvent(new CustomEvent('publivex:settings-updated'))
      await reload()
    } catch (err) {
      addToast(err?.message || 'Failed to save live overlay settings.', 'error')
    } finally {
      setSavingOverlay(false)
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

  const handleReextractEmbeddings = async () => {
    if (reextracting) return
    setReextracting(true)
    setReextractError('')
    setReextractResult(null)
    try {
      const res =
        Object.keys(api).includes('reextractReferenceEmbeddings') &&
        typeof api.reextractReferenceEmbeddings === 'function'
          ? await api.reextractReferenceEmbeddings()
          : null
      setReextractResult(res)
      addToast(
        `Re-extracted ${res?.updated ?? 0} of ${res?.total ?? 0} reference photos cleanly.`,
        Number(res?.failed || 0) > 0 ? 'warning' : 'success',
      )
      await reload()
    } catch (err) {
      const msg = err?.message || 'Failed to re-extract reference photo features.'
      setReextractError(msg)
      addToast(msg, 'error')
    } finally {
      setReextracting(false)
    }
  }

  const faceEngine = data?.health?.face_engine || null
  const isCudaActive = Boolean(faceEngine?.providers_in_use?.includes('CUDAExecutionProvider'))
  const isDirectMlActive = Boolean(faceEngine?.providers_in_use?.includes('DmlExecutionProvider'))
  const activeDeviceLabel = isCudaActive ? 'CUDA GPU' : isDirectMlActive ? 'DirectML GPU' : 'CPU'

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
          { id: 'live-display', label: 'Live display' },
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

      {activeTab === 'live-display' && (
        <div data-testid="settings-live-display-tab-panel" className="space-y-4">
          <p className="text-xs text-slate-600">
            Configure how live highlight boxes, name bars, borderline matches, and snapshots render across Dashboard panels and video replay.
          </p>
          <form
            onSubmit={handleSaveOverlay}
            data-testid="live-overlay-settings-form"
            className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm space-y-4"
          >
            <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-100 pb-3">
              <div>
                <h2 className="text-sm font-semibold text-slate-900 flex items-center gap-2">
                  <Eye className="h-4 w-4 text-sky-600" />
                  Live display — Face Overlay Settings
                </h2>
                <p className="text-xs text-slate-500">
                  Controls labels drawn over live video panels. Names are only transmitted to staff with biometric view permission.
                </p>
              </div>
              {liveOverlayData.updated_by && (
                <span className="text-[11px] text-slate-500">
                  Updated by {liveOverlayData.updated_by}
                  {liveOverlayData.updated_at ? ` (${formatDateTime(liveOverlayData.updated_at)})` : ''}
                </span>
              )}
            </div>

            {isOperationalMode && overlayForm.show_names && (
              <div
                role="alert"
                data-testid="overlay-operational-pii-warning"
                className="rounded-lg border border-amber-300 bg-amber-50 px-3 py-2 text-xs text-amber-950 flex items-start gap-2"
              >
                <AlertTriangle className="h-4 w-4 text-amber-700 shrink-0 mt-0.5" />
                <span>
                  <strong>Privacy Notice (Operational Mode):</strong> Showing names on live video displays personal identity
                  matches directly on screen. Ensure only authorized staff can view the monitor.
                </span>
              </div>
            )}

            <div className="grid grid-cols-1 gap-4 lg:grid-cols-12">
              <div className="lg:col-span-7 space-y-3 text-xs">
                <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                  <div className="rounded-lg border border-slate-200 p-3 space-y-1.5">
                    <p className="font-semibold text-slate-800">Highlight box style</p>
                    <label className="flex items-center gap-2 cursor-pointer">
                      <input
                        type="radio"
                        name="overlay_style_tab"
                        value="reference"
                        checked={(overlayForm.overlay_style || 'reference') === 'reference'}
                        onChange={() => setOverlayDraft({ ...overlayForm, overlay_style: 'reference' })}
                      />
                      <span>Red highlight bar (Reference default)</span>
                    </label>
                    <label className="flex items-center gap-2 cursor-pointer">
                      <input
                        type="radio"
                        name="overlay_style_tab"
                        value="green"
                        checked={overlayForm.overlay_style === 'green'}
                        onChange={() => setOverlayDraft({ ...overlayForm, overlay_style: 'green' })}
                      />
                      <span>Green highlight bar</span>
                    </label>
                  </div>
                  <div className="rounded-lg border border-slate-200 p-3 space-y-1.5">
                    <label className="block font-semibold text-slate-800" htmlFor="name-bar-size-tab">
                      Name bar size
                    </label>
                    <select
                      id="name-bar-size-tab"
                      value={overlayForm.name_bar_size || 'standard'}
                      onChange={(e) => setOverlayDraft({ ...overlayForm, name_bar_size: e.target.value })}
                      className="w-full rounded border border-slate-300 bg-white px-2.5 py-1.5 text-xs"
                    >
                      <option value="compact">Compact (12-14px)</option>
                      <option value="standard">Standard (13-17px)</option>
                      <option value="large">Large (15-20px)</option>
                    </select>
                  </div>
                </div>

                <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2">
                  <label className="flex items-center gap-2 rounded-lg border border-slate-200 px-3 py-2 cursor-pointer hover:bg-slate-50">
                    <input
                      type="checkbox"
                      checked={Boolean(overlayForm.show_names)}
                      onChange={(e) => setOverlayDraft({ ...overlayForm, show_names: e.target.checked })}
                      className="rounded border-slate-300"
                    />
                    <span className="font-medium text-slate-800">Show enrolled names on boxes</span>
                  </label>
                  <label className="flex items-center gap-2 rounded-lg border border-slate-200 px-3 py-2 cursor-pointer hover:bg-slate-50">
                    <input
                      type="checkbox"
                      disabled={isOperationalMode}
                      checked={!isOperationalMode && Boolean(overlayForm.uncertain_shows_name)}
                      onChange={(e) => setOverlayDraft({ ...overlayForm, uncertain_shows_name: e.target.checked })}
                      className="rounded border-slate-300"
                    />
                    <span className="font-medium text-slate-800">Show Name? on borderline matches (Demo)</span>
                  </label>
                  <label className="flex items-center gap-2 rounded-lg border border-slate-200 px-3 py-2 cursor-pointer hover:bg-slate-50">
                    <input
                      type="checkbox"
                      checked={Boolean(overlayForm.show_unregistered_boxes)}
                      onChange={(e) => setOverlayDraft({ ...overlayForm, show_unregistered_boxes: e.target.checked })}
                      className="rounded border-slate-300"
                    />
                    <span className="font-medium text-slate-800">Show boxes for unregistered faces</span>
                  </label>
                  <label className="flex items-center gap-2 rounded-lg border border-slate-200 px-3 py-2 cursor-pointer hover:bg-slate-50">
                    <input
                      type="checkbox"
                      checked={Boolean(overlayForm.show_case_type_tag)}
                      onChange={(e) => setOverlayDraft({ ...overlayForm, show_case_type_tag: e.target.checked })}
                      className="rounded border-slate-300"
                    />
                    <span className="font-medium text-slate-800">Show neutral category tag</span>
                  </label>
                  <label className="flex items-center gap-2 rounded-lg border border-slate-200 px-3 py-2 cursor-pointer hover:bg-slate-50">
                    <input
                      type="checkbox"
                      checked={Boolean(overlayForm.show_score)}
                      onChange={(e) => setOverlayDraft({ ...overlayForm, show_score: e.target.checked })}
                      className="rounded border-slate-300"
                    />
                    <span className="font-medium text-slate-800">Show similarity score</span>
                  </label>
                  <label className="flex items-center gap-2 rounded-lg border border-slate-200 px-3 py-2 cursor-pointer hover:bg-slate-50">
                    <input
                      type="checkbox"
                      checked={Boolean(overlayForm.show_no_match_label)}
                      onChange={(e) => setOverlayDraft({ ...overlayForm, show_no_match_label: e.target.checked })}
                      className="rounded border-slate-300"
                    />
                    <span className="font-medium text-slate-800">Label &ldquo;No match&rdquo; faces</span>
                  </label>
                  <label className="flex items-center gap-2 rounded-lg border border-slate-200 px-3 py-2 cursor-pointer hover:bg-slate-50">
                    <input
                      type="checkbox"
                      checked={Boolean(overlayForm.show_landmarks)}
                      onChange={(e) => setOverlayDraft({ ...overlayForm, show_landmarks: e.target.checked })}
                      className="rounded border-slate-300"
                    />
                    <span className="font-medium text-slate-800">Show facial landmarks</span>
                  </label>
                  <label className="flex items-center gap-2 rounded-lg border border-slate-200 px-3 py-2 cursor-pointer hover:bg-slate-50">
                    <input
                      type="checkbox"
                      checked={Boolean(overlayForm.snapshot_draw_box)}
                      onChange={(e) => setOverlayDraft({ ...overlayForm, snapshot_draw_box: e.target.checked })}
                      className="rounded border-slate-300"
                    />
                    <span className="font-medium text-slate-800">Draw box on saved snapshots</span>
                  </label>
                </div>
              </div>

              <div className="lg:col-span-5 rounded-lg border border-slate-200 bg-slate-950 p-3 space-y-2">
                <p className="text-[11px] font-semibold text-slate-200">Illustrative style preview (synthetic layout)</p>
                <div
                  data-testid="live-display-preview"
                  className="relative mx-auto h-[200px] w-full max-w-[380px] overflow-hidden rounded bg-slate-900"
                >
                  <svg viewBox="0 0 380 200" className="h-full w-full" aria-hidden="true">
                    <rect width="380" height="200" fill="#0f172a" />
                    <circle cx="80" cy="72" r="24" fill="#334155" />
                    <circle cx="195" cy="72" r="24" fill="#334155" />
                    <circle cx="305" cy="72" r="22" fill="#334155" />
                    <text x="190" y="188" textAnchor="middle" fill="#64748b" fontSize="10">
                      Illustrative SVG layout — not a camera feed
                    </text>
                  </svg>
                  <FaceOverlay
                    containerSizeOverride={{ width: 380, height: 200 }}
                    mediaWidth={380}
                    mediaHeight={200}
                    showNames={Boolean(overlayForm.show_names)}
                    uncertainShowsName={!isOperationalMode && Boolean(overlayForm.uncertain_shows_name)}
                    showScore={Boolean(overlayForm.show_score)}
                    showNoMatchLabel={Boolean(overlayForm.show_no_match_label)}
                    showLandmarks={Boolean(overlayForm.show_landmarks)}
                    overlayStyle={overlayForm.overlay_style || 'reference'}
                    nameBarSize={overlayForm.name_bar_size || 'standard'}
                    showUnregisteredBoxes={Boolean(overlayForm.show_unregistered_boxes)}
                    showCaseTypeTag={Boolean(overlayForm.show_case_type_tag)}
                    isOperationalMode={isOperationalMode}
                    showDisclaimer={false}
                    faces={[
                      { kind: 'candidate', label: 'Aarav Patel', case_type: 'missing_child', score: 0.81, bbox_norm: [0.09, 0.16, 0.33, 0.56] },
                      { kind: 'uncertain', label: 'Priya Nair', uncertain: true, score: 0.54, bbox_norm: [0.39, 0.16, 0.63, 0.56] },
                      { kind: 'no_match', bbox_norm: [0.69, 0.18, 0.90, 0.56] },
                    ]}
                  />
                </div>
              </div>
            </div>

            <div className="pt-2 border-t border-slate-100">
              <button
                type="submit"
                disabled={savingOverlay}
                className="inline-flex items-center gap-1.5 rounded-lg bg-sky-600 px-4 py-2 text-xs font-semibold text-white hover:bg-sky-700 disabled:opacity-50"
              >
                <Save className="h-3.5 w-3.5" />
                {savingOverlay ? 'Saving...' : 'Save Live Overlay Settings'}
              </button>
            </div>
          </form>
        </div>
      )}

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
            id="settings-match-profile"
            label="Detector Sensitivity Profile"
            helpText="Pipeline stage: Detection & Probe Capture. Adjusts detector resolution, confidence, and face size for Clear/Close, Normal, or Distant CCTV without lowering identity match threshold."
          >
            <select
              id="settings-match-profile"
              data-testid="settings-match-profile"
              value={matchingForm.match_profile || 'balanced'}
              onChange={(e) => {
                const profKey = e.target.value
                const spec = availableProfiles[profKey]
                setMatchingDraft({
                  ...matchingForm,
                  match_profile: profKey,
                  ...(spec
                    ? {
                        match_threshold: Math.max(
                          Number(matchingForm.match_threshold || 0.55),
                          Number(spec.match_threshold || 0.55),
                        ),
                        ambiguity_margin: spec.ambiguity_margin,
                        uncertain_margin: spec.uncertain_margin,
                        probe_min_det_score: spec.probe_min_det_score,
                        probe_min_face_px: spec.probe_min_face_px,
                        det_size: spec.det_size ?? matchingForm.det_size,
                        max_frame_side: spec.max_frame_side ?? matchingForm.max_frame_side,
                      }
                    : {}),
                })
              }}
              className="w-full rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-sm focus:border-sky-500 focus:outline-none"
            >
              <option value="strict">Clear and close CCTV (strict: det_size 640, min 50 px, score 0.60, thresh 0.55)</option>
              <option value="balanced">Normal CCTV (balanced: det_size 800, min 40 px, score 0.50, thresh 0.55)</option>
              <option value="cctv_relaxed">Distant and low-quality CCTV (relaxed: det_size 960, min 32 px, score 0.40, thresh 0.55)</option>
            </select>
          </FormField>

          {matchingForm.match_profile && matchingForm.match_profile !== 'strict' && (
            <div
              role="status"
              data-testid="profile-provisional-warning"
              className="rounded-lg border border-amber-300 bg-amber-50 px-3 py-2 text-xs text-amber-950"
            >
              {data?.matchingRes?.profile_warning ||
                'Provisional preset: increases detector scale and off-angle probe sensitivity while keeping identity match threshold at 0.55.'}
            </div>
          )}

          <FormField
            id="settings-match-threshold"
            label={`Candidate Match Threshold — Identity Similarity (0.20–0.95): ${Number(matchingForm.match_threshold).toFixed(2)}`}
            error={matchingTouched.match_threshold ? matchingErrors.match_threshold : ''}
            helpText="Pipeline stage: Gallery Identity Matching (ArcFace cosine similarity — NOT a probability %). Status: Provisional. Lowering below 0.55 raises false-match risk on side/distant faces."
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
              helpText="Gallery stage: marks top-2 gap within margin as ambiguous (Provisional)."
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
              helpText="Decision stage: near-threshold hits within margin become Uncertain? (Provisional)."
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
              helpText="Probe gate: min detector confidence to run identity matching; lower keeps tracking as Detected/low-quality."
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
              helpText="Probe gate: min face width/height in pixels before identity matching (Provisional)."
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
              id="settings-det-size"
              label="Detector Input Size (px)"
              error={matchingTouched.det_size ? matchingErrors.det_size : ''}
              helpText="Detector stage: SCRFD inference grid (640 close, 800 normal, 960 distant CCTV). Higher finds smaller faces on CPU."
            >
              <select
                id="settings-det-size"
                data-testid="settings-det-size"
                value={Number(matchingForm.det_size || 800)}
                onChange={(e) => {
                  setMatchingTouched((prev) => ({ ...prev, det_size: true }))
                  setMatchingDraft({ ...matchingForm, det_size: Number(e.target.value) })
                }}
                className="w-full rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-sm font-mono focus:border-sky-500 focus:outline-none"
              >
                <option value={480}>480 (Fast / Close only)</option>
                <option value={640}>640 (Clear &amp; close CCTV)</option>
                <option value={800}>800 (Normal CCTV)</option>
                <option value={960}>960 (Distant CCTV)</option>
              </select>
            </FormField>

            <FormField
              id="settings-max-frame-side"
              label="Max Frame Side (640–1920 px)"
              error={matchingTouched.max_frame_side ? matchingErrors.max_frame_side : ''}
              helpText="Ingest stage: frame downscale ceiling before detection (1280 720p/corridor, 1920 full-HD distant scenes)."
            >
              <select
                id="settings-max-frame-side"
                data-testid="settings-max-frame-side"
                value={Number(matchingForm.max_frame_side || 1280)}
                onChange={(e) => {
                  setMatchingTouched((prev) => ({ ...prev, max_frame_side: true }))
                  setMatchingDraft({ ...matchingForm, max_frame_side: Number(e.target.value) })
                }}
                className="w-full rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-sm font-mono focus:border-sky-500 focus:outline-none"
              >
                <option value={960}>960 px</option>
                <option value={1280}>1280 px (720p standard)</option>
                <option value={1920}>1920 px (1080p full-HD)</option>
              </select>
            </FormField>

            <FormField
              id="settings-dedup-window"
              label="Dedup Window (0–600 sec)"
              error={matchingTouched.dedup_window_seconds ? matchingErrors.dedup_window_seconds : ''}
              helpText="Event Writer stage: groups continuous sightings on the same camera/track into one stored event."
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

            <FormField
              id="settings-review-policy"
              label="Review Policy"
              helpText={
                isOperationalMode
                  ? 'Locked to required in operational mode.'
                  : 'Off hides review queues; Uncertain Only routes uncertain/ambiguous hits to triage while keeping routine matches auto-detected.'
              }
            >
              <select
                id="settings-review-policy"
                data-testid="settings-review-policy"
                disabled={isOperationalMode}
                value={matchingForm.review_policy}
                onChange={(e) => setMatchingDraft({ ...matchingForm, review_policy: e.target.value })}
                className="w-full rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-sm focus:border-sky-500 focus:outline-none disabled:bg-slate-100 disabled:text-slate-500"
              >
                <option value="off">Off (Demo — machine matches only)</option>
                <option value="uncertain_only">Uncertain Only (Safe uncertain-match review)</option>
                <option value="optional">Optional (Demo quick feedback)</option>
                <option value="required">Required (Human verification mandatory)</option>
              </select>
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
                {activeDeviceLabel} (
                {(faceEngine?.providers_in_use || []).join(', ') || 'CPUExecutionProvider'})
              </dd>
            </div>
            <div className="flex justify-between gap-2">
              <dt className="text-slate-500">Pipeline Profile</dt>
              <dd className="font-mono text-slate-900 text-right">
                {faceEngine?.detector_profile || 'balanced'} • det_size{' '}
                {faceEngine?.analysis_det_size ?? 480} • {faceEngine?.workers ?? 2}w
              </dd>
            </div>
            <div className="flex justify-between gap-2">
              <dt className="text-slate-500">Speed Gates</dt>
              <dd className="font-mono text-slate-800 text-right">
                Motion gate: {faceEngine?.frame_gate_enabled === false ? 'Off' : 'On'} • Re-ID cache:{' '}
                {faceEngine?.reid_cache_enabled === false ? 'Off' : 'On'}
              </dd>
            </div>
            <div className="flex justify-between gap-2">
              <dt className="text-slate-500">On-screen Clock OCR</dt>
              <dd className="font-mono font-semibold text-slate-900 text-right">
                {data?.health?.ocr_available || faceEngine?.ocr_available ? 'Available (RapidOCR)' : 'Unavailable'}
              </dd>
            </div>
            {Array.isArray(faceEngine?.onnx_files) && faceEngine.onnx_files.length > 0 && (
              <div className="pt-1 border-t border-slate-100">
                <dt className="text-slate-500 mb-1">ONNX Files &amp; SHA-256</dt>
                <dd className="space-y-1">
                  {faceEngine.onnx_files.map((f) => (
                    <div
                      key={f.name}
                      title={f.sha256}
                      className="flex justify-between gap-2 font-mono text-[11px] text-slate-700"
                    >
                      <span className="truncate">{f.name}</span>
                      <span className="shrink-0 text-slate-500">{String(f.sha256 || '').slice(0, 12)}…</span>
                    </div>
                  ))}
                </dd>
              </div>
            )}
          </dl>

          {(warmupError || faceEngine?.last_error) && (
            <div role="alert" className="rounded-lg border border-red-200 bg-red-50 p-2.5 text-xs text-red-800">
              {warmupError || faceEngine?.last_error}
            </div>
          )}

          {reextractError && (
            <div role="alert" className="rounded-lg border border-red-200 bg-red-50 p-2.5 text-xs text-red-800">
              {reextractError}
            </div>
          )}

          {reextractResult && (
            <div
              data-testid="reextract-embeddings-summary"
              className="rounded-lg border border-emerald-200 bg-emerald-50 p-2.5 text-xs text-emerald-950"
            >
              Re-extracted {reextractResult.updated} of {reextractResult.total} active photos
              {Number(reextractResult.skipped || 0) > 0 ? ` (${reextractResult.skipped} skipped)` : ''}
              {Number(reextractResult.failed || 0) > 0 ? ` (${reextractResult.failed} failed — prior vectors kept)` : ''}.
            </div>
          )}

          <button
            type="button"
            onClick={handleWarmupEngine}
            disabled={warmingEngine || reextracting}
            className="w-full rounded-lg bg-sky-600 px-3.5 py-2 text-xs font-semibold text-white hover:bg-sky-700 disabled:opacity-50"
          >
            {warmingEngine ? 'Loading model in worker...' : 'Load model now'}
          </button>

          <button
            type="button"
            data-testid="reextract-embeddings-btn"
            onClick={handleReextractEmbeddings}
            disabled={reextracting || warmingEngine}
            className="w-full rounded-lg border border-slate-300 bg-white px-3.5 py-2 text-xs font-semibold text-slate-800 hover:bg-slate-50 disabled:opacity-50"
          >
            {reextracting ? 'Re-extracting reference features...' : 'Re-extract features for all reference photos'}
          </button>

          <p className="rounded-lg border border-amber-200 bg-amber-50 p-2.5 text-[11px] text-amber-950 leading-relaxed">
            InsightFace states its pretrained models are for non-commercial research use only. Confirm current license
            terms and choose an approved/licensed model before any real deployment (see{' '}
            <code>docs/face-model-license.md</code>).
          </p>
        </aside>
      </div>

      {/* Live Video Overlay Preferences */}
      <form
        onSubmit={handleSaveOverlay}
        data-testid="live-overlay-settings-form"
        className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm space-y-4"
      >
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-100 pb-3">
          <div>
            <h2 className="text-sm font-semibold text-slate-900 flex items-center gap-2">
              <Eye className="h-4 w-4 text-sky-600" />
              Live display — Face Overlay Settings
            </h2>
            <p className="text-xs text-slate-500">
              Controls labels drawn over live video panels. Names are only transmitted to staff with biometric view permission.
            </p>
          </div>
          {liveOverlayData.updated_by && (
            <span className="text-[11px] text-slate-500">
              Updated by {liveOverlayData.updated_by}
              {liveOverlayData.updated_at ? ` (${formatDateTime(liveOverlayData.updated_at)})` : ''}
            </span>
          )}
        </div>

        {isOperationalMode && overlayForm.show_names && (
          <div
            role="alert"
            data-testid="overlay-operational-pii-warning"
            className="rounded-lg border border-amber-300 bg-amber-50 px-3 py-2 text-xs text-amber-950 flex items-start gap-2"
          >
            <AlertTriangle className="h-4 w-4 text-amber-700 shrink-0 mt-0.5" />
            <span>
              <strong>Privacy Notice (Operational Mode):</strong> Showing names on live video displays personal identity
              matches directly on screen. Ensure only authorized staff can view the monitor.
            </span>
          </div>
        )}

        <div className="grid grid-cols-1 gap-4 lg:grid-cols-12 text-xs">
          <div className="lg:col-span-7 space-y-3">
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
              <div className="rounded-lg border border-slate-200 p-3 space-y-1.5">
                <p className="font-semibold text-slate-800">Highlight box style</p>
                <label className="flex items-center gap-2 cursor-pointer">
                  <input
                    type="radio"
                    name="overlay_style"
                    value="reference"
                    checked={(overlayForm.overlay_style || 'reference') === 'reference'}
                    onChange={() => setOverlayDraft({ ...overlayForm, overlay_style: 'reference' })}
                  />
                  <span>Red highlight bar (Reference default)</span>
                </label>
                <label className="flex items-center gap-2 cursor-pointer">
                  <input
                    type="radio"
                    name="overlay_style"
                    value="green"
                    checked={overlayForm.overlay_style === 'green'}
                    onChange={() => setOverlayDraft({ ...overlayForm, overlay_style: 'green' })}
                  />
                  <span>Green highlight bar</span>
                </label>
              </div>
              <div className="rounded-lg border border-slate-200 p-3 space-y-1.5">
                <label className="block font-semibold text-slate-800" htmlFor="name-bar-size-overview">
                  Name bar size
                </label>
                <select
                  id="name-bar-size-overview"
                  value={overlayForm.name_bar_size || 'standard'}
                  onChange={(e) => setOverlayDraft({ ...overlayForm, name_bar_size: e.target.value })}
                  className="w-full rounded border border-slate-300 bg-white px-2.5 py-1.5 text-xs"
                >
                  <option value="compact">Compact (12-14px)</option>
                  <option value="standard">Standard (13-17px)</option>
                  <option value="large">Large (15-20px)</option>
                </select>
              </div>
            </div>

            <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2 lg:grid-cols-4">
              <label className="flex items-center gap-2 rounded-lg border border-slate-200 px-3 py-2 cursor-pointer hover:bg-slate-50">
                <input
                  type="checkbox"
                  checked={Boolean(overlayForm.show_names)}
                  onChange={(e) => setOverlayDraft({ ...overlayForm, show_names: e.target.checked })}
                  className="rounded border-slate-300"
                />
                <span className="font-medium text-slate-800">Show enrolled names on boxes</span>
              </label>
              <label className="flex items-center gap-2 rounded-lg border border-slate-200 px-3 py-2 cursor-pointer hover:bg-slate-50">
                <input
                  type="checkbox"
                  disabled={isOperationalMode}
                  checked={!isOperationalMode && Boolean(overlayForm.uncertain_shows_name)}
                  onChange={(e) => setOverlayDraft({ ...overlayForm, uncertain_shows_name: e.target.checked })}
                  className="rounded border-slate-300"
                />
                <span className="font-medium text-slate-800">Show Name? on borderline matches (Demo)</span>
              </label>
              <label className="flex items-center gap-2 rounded-lg border border-slate-200 px-3 py-2 cursor-pointer hover:bg-slate-50">
                <input
                  type="checkbox"
                  checked={Boolean(overlayForm.show_unregistered_boxes)}
                  onChange={(e) => setOverlayDraft({ ...overlayForm, show_unregistered_boxes: e.target.checked })}
                  className="rounded border-slate-300"
                />
                <span className="font-medium text-slate-800">Show boxes for unregistered faces</span>
              </label>
              <label className="flex items-center gap-2 rounded-lg border border-slate-200 px-3 py-2 cursor-pointer hover:bg-slate-50">
                <input
                  type="checkbox"
                  checked={Boolean(overlayForm.show_case_type_tag)}
                  onChange={(e) => setOverlayDraft({ ...overlayForm, show_case_type_tag: e.target.checked })}
                  className="rounded border-slate-300"
                />
                <span className="font-medium text-slate-800">Show neutral category tag</span>
              </label>
              <label className="flex items-center gap-2 rounded-lg border border-slate-200 px-3 py-2 cursor-pointer hover:bg-slate-50">
                <input
                  type="checkbox"
                  checked={Boolean(overlayForm.show_score)}
                  onChange={(e) => setOverlayDraft({ ...overlayForm, show_score: e.target.checked })}
                  className="rounded border-slate-300"
                />
                <span className="font-medium text-slate-800">Show similarity score</span>
              </label>
              <label className="flex items-center gap-2 rounded-lg border border-slate-200 px-3 py-2 cursor-pointer hover:bg-slate-50">
                <input
                  type="checkbox"
                  checked={Boolean(overlayForm.show_no_match_label)}
                  onChange={(e) => setOverlayDraft({ ...overlayForm, show_no_match_label: e.target.checked })}
                  className="rounded border-slate-300"
                />
                <span className="font-medium text-slate-800">Label &ldquo;No match&rdquo; faces</span>
              </label>
              <label className="flex items-center gap-2 rounded-lg border border-slate-200 px-3 py-2 cursor-pointer hover:bg-slate-50">
                <input
                  type="checkbox"
                  checked={Boolean(overlayForm.show_landmarks)}
                  onChange={(e) => setOverlayDraft({ ...overlayForm, show_landmarks: e.target.checked })}
                  className="rounded border-slate-300"
                />
                <span className="font-medium text-slate-800">Show facial landmarks</span>
              </label>
              <label className="flex items-center gap-2 rounded-lg border border-slate-200 px-3 py-2 cursor-pointer hover:bg-slate-50">
                <input
                  type="checkbox"
                  checked={Boolean(overlayForm.snapshot_draw_box)}
                  onChange={(e) => setOverlayDraft({ ...overlayForm, snapshot_draw_box: e.target.checked })}
                  className="rounded border-slate-300"
                />
                <span className="font-medium text-slate-800">Draw box on saved snapshots</span>
              </label>
            </div>
          </div>

          <div className="lg:col-span-5 rounded-lg border border-slate-200 bg-slate-950 p-3 space-y-2">
            <p className="text-[11px] font-semibold text-slate-200">Illustrative style preview (synthetic layout)</p>
            <div
              data-testid="live-display-preview"
              className="relative mx-auto h-[180px] w-full max-w-[360px] overflow-hidden rounded bg-slate-900"
            >
              <svg viewBox="0 0 360 180" className="h-full w-full" aria-hidden="true">
                <rect width="360" height="180" fill="#0f172a" />
                <circle cx="76" cy="64" r="22" fill="#334155" />
                <circle cx="185" cy="64" r="22" fill="#334155" />
                <circle cx="290" cy="64" r="20" fill="#334155" />
                <text x="180" y="168" textAnchor="middle" fill="#64748b" fontSize="10">
                  Illustrative SVG layout — not a camera feed
                </text>
              </svg>
              <FaceOverlay
                containerSizeOverride={{ width: 360, height: 180 }}
                mediaWidth={360}
                mediaHeight={180}
                showNames={Boolean(overlayForm.show_names)}
                uncertainShowsName={!isOperationalMode && Boolean(overlayForm.uncertain_shows_name)}
                showScore={Boolean(overlayForm.show_score)}
                showNoMatchLabel={Boolean(overlayForm.show_no_match_label)}
                showLandmarks={Boolean(overlayForm.show_landmarks)}
                overlayStyle={overlayForm.overlay_style || 'reference'}
                nameBarSize={overlayForm.name_bar_size || 'standard'}
                showUnregisteredBoxes={Boolean(overlayForm.show_unregistered_boxes)}
                showCaseTypeTag={Boolean(overlayForm.show_case_type_tag)}
                isOperationalMode={isOperationalMode}
                showDisclaimer={false}
                faces={[
                  { kind: 'candidate', label: 'Aarav Patel', case_type: 'missing_child', score: 0.81, bbox_norm: [0.09, 0.14, 0.33, 0.56] },
                  { kind: 'uncertain', label: 'Priya Nair', uncertain: true, score: 0.54, bbox_norm: [0.39, 0.14, 0.63, 0.56] },
                  { kind: 'no_match', bbox_norm: [0.69, 0.16, 0.90, 0.56] },
                ]}
              />
            </div>
          </div>
        </div>

        <div className="pt-2 border-t border-slate-100">
          <button
            type="submit"
            disabled={savingOverlay}
            className="inline-flex items-center gap-1.5 rounded-lg bg-sky-600 px-4 py-2 text-xs font-semibold text-white hover:bg-sky-700 disabled:opacity-50"
          >
            <Save className="h-3.5 w-3.5" />
            {savingOverlay ? 'Saving...' : 'Save Live Overlay Settings'}
          </button>
        </div>
      </form>

      {/* Reviewed Outcomes by Score Band */}
      {effReviewPolicy !== 'off' && (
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
      )}

      <PerformanceDiagnosticsPanel health={data?.health} onRefresh={reload} />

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
