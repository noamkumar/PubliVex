import { useCallback, useContext, useEffect, useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import {
  Activity,
  AlertTriangle,
  Bell,
  Camera,
  CheckCircle2,
  Clock,
  Eye,
  Layers,
  RefreshCw,
  ShieldAlert,
  Sparkles,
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
import { CameraPlayer } from '../components/CameraPlayer'
import { DetectionDetailModal, EvidenceThumbnail } from '../components/DetectionDetailModal'
import { EmptyState } from '../components/EmptyState'
import { ErrorState } from '../components/ErrorState'
import { LoadingSpinner } from '../components/LoadingSpinner'
import { QuickStartPanel } from '../components/QuickStartPanel'
import { StatCard } from '../components/StatCard'
import { StatusBadge } from '../components/StatusBadge'
import { AuthContext } from '../context/authContextObject'
import { useAsyncData } from '../hooks/useAsyncData'
import { useAuthedFloorPlanImage } from '../hooks/useAuthedImage'
import { useDetectionReviewModal } from '../hooks/useDetectionReviewModal'
import { useNotifications } from '../hooks/useNotifications'
import * as api from '../services/api'
import { getDashboardSeries, getDashboardSummary } from '../services/api'
import { formatDateTime } from '../utils/formatters'

const WALL_STORAGE_KEY = 'publivex_dashboard_wall_cams'

function defaultBrowserTz() {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC'
  } catch {
    return 'UTC'
  }
}

function markerStatusClass(status) {
  if (status === 'online') return 'bg-emerald-600 text-white border-white'
  if (status === 'offline' || status === 'error') return 'bg-red-600 text-white border-white'
  if (status === 'connecting') return 'bg-amber-500 text-slate-950 border-white'
  return 'bg-slate-600 text-white border-white'
}

function CompactPlanView({ plan }) {
  const { src, loading } = useAuthedFloorPlanImage(plan?.image_url)
  if (!plan) return null
  return (
    <div
      data-testid="dashboard-compact-floorplan"
      style={{ aspectRatio: `${plan.width_px} / ${plan.height_px}` }}
      className="relative w-full overflow-hidden rounded-lg border border-slate-200 bg-slate-100"
    >
      {src ? (
        <img src={src} alt={plan.name} className="h-full w-full object-fill select-none" />
      ) : (
        <div className="flex h-full w-full items-center justify-center text-xs text-slate-500">
          {loading ? 'Loading floor plan...' : 'Floor plan unavailable'}
        </div>
      )}
      {(plan.markers || []).map((mk) => (
        <span
          key={mk.camera_id}
          style={{ left: `${mk.x_norm * 100}%`, top: `${mk.y_norm * 100}%` }}
          title={`${mk.camera_code} — ${mk.status}`}
          className={`absolute -translate-x-1/2 -translate-y-1/2 rounded-full border px-1.5 py-0.5 font-mono text-[10px] font-bold shadow ${markerStatusClass(mk.status)}`}
        >
          {mk.camera_code}
        </span>
      ))}
    </div>
  )
}

export function DashboardPage() {
  const authCtx = useContext(AuthContext)
  const deploymentMode = authCtx?.deploymentMode || 'demo'
  const userObj = authCtx?.user || null
  const isUnrestrictedScope =
    !userObj || userObj.role === 'admin' || !userObj.camera_scope || userObj.camera_scope === 'all'
  const canOperateDemo =
    deploymentMode === 'demo' &&
    isUnrestrictedScope &&
    (authCtx?.hasPermission ? authCtx.hasPermission('processing_control') : true)

  const [tzName, setTzName] = useState(() => defaultBrowserTz())
  const [seriesWindow, setSeriesWindow] = useState('24h') // 24h | 7d | 30d
  const [seriesGroup, setSeriesGroup] = useState('review_status') // review_status | camera
  const [selectedCompactPlanId, setSelectedCompactPlanId] = useState('')
  const [inViewChips, setInViewChips] = useState([])
  const [wallCamIds, setWallCamIds] = useState(() => {
    try {
      const saved = JSON.parse(window.localStorage.getItem(WALL_STORAGE_KEY) || 'null')
      if (Array.isArray(saved) && saved.length === 4) return saved
    } catch {
      // Ignore storage error
    }
    return [undefined, undefined, undefined, undefined]
  })

  const { wsConnected, latestAlerts, liveDetections, lastCameraStatusEvent } = useNotifications()

  const tzOptions = useMemo(() => {
    const b = defaultBrowserTz()
    return Array.from(new Set([b, 'UTC', 'Asia/Kolkata', 'Europe/London', 'America/New_York']))
  }, [])

  const fetcher = useCallback(async () => {
    const nowDt = new Date()
    let bucket = 'hour'
    let fromIso = ''
    if (seriesWindow === '7d') {
      bucket = 'day'
      fromIso = new Date(nowDt.getTime() - 6 * 86400_000).toISOString()
    } else if (seriesWindow === '30d') {
      bucket = 'day'
      fromIso = new Date(nowDt.getTime() - 29 * 86400_000).toISOString()
    }
    const [summary, series, demoStatus] = await Promise.all([
      getDashboardSummary(tzName),
      getDashboardSeries({
        bucket,
        from: fromIso,
        tz: tzName,
        group: seriesGroup,
      }),
      (async () => {
        if (deploymentMode !== 'demo') return null
        try {
          return typeof api.getDemoStatus === 'function' ? await api.getDemoStatus().catch(() => null) : null
        } catch {
          return null
        }
      })(),
    ])
    return { summary, series, demoStatus }
  }, [tzName, seriesWindow, seriesGroup, deploymentMode])

  const { data, loading, error, reload } = useAsyncData(fetcher)

  useEffect(() => {
    const onSeen = (ev) => {
      const detail = ev?.detail
      if (!detail || !Array.isArray(detail.faces)) return
      const nowMs = Date.now()
      const nextEntries = detail.faces.map((f, idx) => ({
        key: `${detail.camera_code}:${f.person_ref || f.case_ref || f.label || idx}`,
        display: f.label || f.person_ref || f.case_ref || 'Candidate',
        camera_code: detail.camera_code || '',
        score: f.score ?? null,
        expiresAt: nowMs + 3000,
      }))
      setInViewChips((prev) => {
        const merged = new Map(prev.filter((item) => item.expiresAt > nowMs).map((item) => [item.key, item]))
        for (const item of nextEntries) {
          merged.set(item.key, item)
        }
        return Array.from(merged.values()).slice(0, 8)
      })
    }
    window.addEventListener('publivex:live-candidates-seen', onSeen)
    const pruneTimer = window.setInterval(() => {
      const nowMs = Date.now()
      setInViewChips((prev) => {
        if (!prev.length) return prev
        const kept = prev.filter((item) => item.expiresAt > nowMs)
        return kept.length === prev.length ? prev : kept
      })
    }, 500)
    return () => {
      window.removeEventListener('publivex:live-candidates-seen', onSeen)
      window.clearInterval(pruneTimer)
    }
  }, [])

  useEffect(() => {
    if (!latestAlerts.length && !liveDetections.length && !lastCameraStatusEvent) return undefined
    const timer = setTimeout(() => {
      reload()
    }, 650)
    return () => clearTimeout(timer)
  }, [latestAlerts.length, liveDetections.length, lastCameraStatusEvent, reload])

  const reviewModal = useDetectionReviewModal(
    useCallback(async () => {
      await reload()
    }, [reload]),
  )

  const summary = data?.summary || null
  const demoStatus = data?.demoStatus || null
  const series = data?.series || null
  const kpis = summary?.kpis || {}
  const reviewPolicy = summary?.review_policy || authCtx?.reviewPolicy || (deploymentMode === 'operational' ? 'required' : 'optional')

  const normalizedWallCameras = useMemo(() => {
    const richByCode = new Map()
    if (demoStatus?.quick_video_camera) {
      richByCode.set(demoStatus.quick_video_camera.camera_id, demoStatus.quick_video_camera)
    }
    if (demoStatus?.quick_phone_camera) {
      richByCode.set(demoStatus.quick_phone_camera.camera_id, demoStatus.quick_phone_camera)
    }
    const stripRows = summary?.camera_strip || []
    const merged = stripRows.map((c) => {
      const rich = richByCode.get(c.camera_code)
      return {
        ...(rich || {}),
        ...c,
        camera_id: c.camera_code,
        source: rich?.source || c.source || null,
        stream: rich?.stream || c.stream || null,
        processing: rich?.processing || c.processing || null,
        location: rich?.location || { path: c.location_path },
      }
    })
    const seenCodes = new Set(merged.map((c) => c.camera_id))
    for (const [code, rich] of richByCode.entries()) {
      if (rich?.is_enabled && !seenCodes.has(code)) {
        merged.unshift(rich)
        seenCodes.add(code)
      }
    }
    return merged
  }, [summary, demoStatus])

  const enabledCameras = useMemo(
    () => normalizedWallCameras.filter((c) => c.is_enabled),
    [normalizedWallCameras],
  )

  const handleQuickSourceReady = useCallback(
    (camCode) => {
      if (!camCode) return
      setWallCamIds((prev) => {
        const next = [camCode, prev[1], prev[2], prev[3]]
        try {
          window.localStorage.setItem(WALL_STORAGE_KEY, JSON.stringify(next))
        } catch {
          // Ignore storage error
        }
        return next
      })
    },
    [],
  )

  const effectiveWallIds = useMemo(() => {
    return [0, 1, 2, 3].map((idx) =>
      wallCamIds[idx] !== undefined ? wallCamIds[idx] : enabledCameras[idx]?.camera_code || '',
    )
  }, [wallCamIds, enabledCameras])

  const handleSelectWallCamera = (panelIdx, camCode) => {
    setWallCamIds((prev) => {
      const next = [0, 1, 2, 3].map((i) => (i === panelIdx ? camCode : prev[i] ?? effectiveWallIds[i]))
      try {
        window.localStorage.setItem(WALL_STORAGE_KEY, JSON.stringify(next))
      } catch {
        // Ignore storage error
      }
      return next
    })
  }

  const compactPlans = useMemo(() => summary?.compact_floor_plans || [], [summary])
  const activeCompactPlan = useMemo(() => {
    if (!compactPlans.length) return null
    if (selectedCompactPlanId) {
      return compactPlans.find((p) => String(p.id) === String(selectedCompactPlanId)) || compactPlans[0]
    }
    return compactPlans[0]
  }, [compactPlans, selectedCompactPlanId])

  if (loading && !data) return <LoadingSpinner label="Loading live dashboard metrics..." />
  if (error) return <ErrorState message={error} onRetry={reload} />
  if (!summary) return <EmptyState title="No dashboard metrics" description="No data stored yet." />

  const cal = summary.calibration || {}
  const liveFeed = summary.live_candidate_feed || []
  const recentAlerts = summary.recent_alerts || []
  const processingRows = summary.processing_rows || []
  const cameraStrip = summary.camera_strip || []

  return (
    <div className="space-y-6">
      {/* Top Toolbar: Calibration Chip + Timezone + Refresh */}
      <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm flex flex-wrap items-center justify-between gap-3">
        <div className="flex flex-wrap items-center gap-3">
          <Link
            to="/settings"
            data-testid="dashboard-calibration-chip"
            className={`inline-flex items-center gap-1.5 rounded-full border px-3 py-1 text-xs font-semibold ${
              cal.calibrated
                ? 'border-emerald-200 bg-emerald-50 text-emerald-900'
                : 'border-amber-300 bg-amber-50 text-amber-950'
            }`}
          >
            <ShieldAlert className="h-3.5 w-3.5" />
            <span>{cal.calibrated ? cal.label : 'Calibration: NOT CALIBRATED (provisional defaults)'}</span>
          </Link>

          <span className="text-xs text-slate-500">
            Updated: {summary.generated_at_local} ({summary.timezone}) •{' '}
            {wsConnected ? 'WebSocket Live' : 'Polling Fallback'}
          </span>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <label htmlFor="dashboard-tz-select" className="text-xs font-medium text-slate-600">
            Timezone:
          </label>
          <select
            id="dashboard-tz-select"
            value={tzName}
            onChange={(e) => setTzName(e.target.value)}
            className="rounded-lg border border-slate-300 bg-white px-2.5 py-1 text-xs font-medium text-slate-900"
          >
            {tzOptions.map((tz) => (
              <option key={tz} value={tz}>
                {tz}
              </option>
            ))}
          </select>

          <button
            type="button"
            onClick={reload}
            className="inline-flex items-center gap-1 rounded-lg border border-slate-300 bg-white px-2.5 py-1 text-xs font-medium text-slate-700 hover:bg-slate-50"
          >
            <RefreshCw className="h-3.5 w-3.5" />
            Refresh
          </button>
        </div>
      </div>

      {/* KPI Cards (Zero accuracy/match-rate claims) */}
      <section aria-label="Dashboard summary cards" className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-6">
        <StatCard
          title="Registered Faces"
          value={kpis.registered_faces ?? 0}
          subtitle={`${kpis.total_active_persons ?? 0} active profiles`}
          icon={Users}
          accent="sky"
        />
        <StatCard
          title="Cameras Online"
          value={`${kpis.cameras_online ?? 0} / ${kpis.cameras_enabled ?? 0}`}
          subtitle={`${kpis.cameras_total ?? 0} total (max ${kpis.max_active_sources ?? 4} active)`}
          icon={Camera}
          accent="emerald"
        />
        <StatCard
          title="Active Processing"
          value={`${kpis.active_processing_sources ?? 0} / ${kpis.max_concurrent_processing ?? 4}`}
          subtitle="Concurrent ingestion workers"
          icon={Activity}
          accent="slate"
        />
        <StatCard
          title="Candidate Events Today"
          value={kpis.candidate_events_today ?? 0}
          subtitle={`V:${kpis.verified_today ?? 0} P:${kpis.pending_today ?? 0} R:${kpis.rejected_today ?? 0}`}
          icon={Clock}
          accent="sky"
        />
        <StatCard
          title="Pending Reviews"
          value={kpis.pending_reviews ?? 0}
          subtitle={
            reviewPolicy === 'optional'
              ? `Review optional in demo • ${kpis.reviewed_today ?? 0} reviewed (${kpis.total_detections ?? 0} total)`
              : `${kpis.reviewed_today ?? 0} reviewed today (${kpis.total_detections ?? 0} total)`
          }
          icon={CheckCircle2}
          accent={(kpis.pending_reviews ?? 0) > 0 && reviewPolicy !== 'optional' ? 'amber' : 'slate'}
        />
        <StatCard
          title="Open Alerts"
          value={kpis.open_alerts ?? 0}
          subtitle={`${kpis.elevated_open_alerts ?? 0} elevated priority`}
          icon={Bell}
          accent={(kpis.elevated_open_alerts ?? 0) > 0 ? 'amber' : 'slate'}
        />
      </section>

      {deploymentMode === 'demo' && (kpis.registered_faces ?? 0) === 0 && (
        <section
          data-testid="getting-started-card"
          className="rounded-xl border border-indigo-200 bg-indigo-50/70 p-4 text-xs text-indigo-950 flex flex-wrap items-center justify-between gap-3"
        >
          <div className="space-y-1">
            <p className="font-semibold text-sm flex items-center gap-1.5 text-indigo-950">
              <Sparkles className="h-4 w-4 text-indigo-600" />
              Getting started with PubliVex Demo
            </p>
            <p>
              1. Register at least one face first · 2. Drop a local video clip or prepare a phone camera below · 3. Watch live machine-match boxes appear!
            </p>
          </div>
          <Link
            to="/register"
            className="rounded-lg bg-indigo-600 px-3.5 py-2 text-xs font-semibold text-white hover:bg-indigo-700 shrink-0"
          >
            Register First Face
          </Link>
        </section>
      )}

      {deploymentMode === 'demo' && (
        <QuickStartPanel
          demoStatus={demoStatus}
          enrolledCount={kpis.registered_faces ?? 0}
          canOperate={canOperateDemo}
          onQuickSourceReady={handleQuickSourceReady}
          onRefreshDashboard={reload}
        />
      )}

      {/* Live Camera Wall (Reuses CameraPlayer, Never Auto-Starts Ingestion) */}
      <section className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h2 className="text-base font-semibold text-slate-900">Camera Preview Wall</h2>
            <p className="text-xs text-slate-500">
              Processed frames, sampled. Select cameras to preview active feeds or monitor idle state; ingestion is never started automatically from the dashboard.
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            {inViewChips.length > 0 && (
              <div data-testid="in-view-now-strip" className="flex flex-wrap items-center gap-1.5">
                <span className="text-[11px] font-semibold text-slate-500">In view now:</span>
                {inViewChips.map((chip) => (
                  <span
                    key={chip.key}
                    className="rounded-full border border-emerald-300 bg-emerald-50 px-2.5 py-0.5 text-[11px] font-semibold text-emerald-900"
                  >
                    {chip.display} {chip.camera_code ? `(${chip.camera_code})` : ''}
                  </span>
                ))}
              </div>
            )}
            <Link to="/monitoring" className="text-xs font-semibold text-sky-700 hover:underline">
              Full Monitoring Grid
            </Link>
          </div>
        </div>

        <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
          {[0, 1, 2, 3].map((panelIdx) => (
            <CameraPlayer
              key={panelIdx}
              panelNumber={panelIdx + 1}
              enabledCameras={enabledCameras}
              selectedCameraId={effectiveWallIds[panelIdx]}
              onSelectCamera={(camCode) => handleSelectWallCamera(panelIdx, camCode)}
              onRefreshCameras={reload}
              preferSyncedVideo={effectiveWallIds[panelIdx] === 'DEMO-VIDEO'}
            />
          ))}
        </div>
      </section>

      {/* Series Charts & Review Breakdown */}
      <div className="grid grid-cols-1 gap-6 lg:grid-cols-12">
        <section className="lg:col-span-8 rounded-xl border border-slate-200 bg-white p-4 shadow-sm space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <h2 className="text-base font-semibold text-slate-900">Candidate Events Series</h2>
              <p className="text-xs text-slate-500">
                Bucketed by event timestamp in {series?.timezone || tzName}
                {(series?.totals?.time_unknown_count ?? 0) > 0
                  ? ` • Time unknown: ${series.totals.time_unknown_count} events`
                  : ''}
              </p>
            </div>

            <div className="flex flex-wrap items-center gap-2">
              {['24h', '7d', '30d'].map((win) => (
                <button
                  key={win}
                  type="button"
                  onClick={() => setSeriesWindow(win)}
                  className={`rounded-md px-2.5 py-1 text-xs font-semibold ${
                    seriesWindow === win
                      ? 'bg-sky-600 text-white'
                      : 'border border-slate-300 bg-white text-slate-700 hover:bg-slate-50'
                  }`}
                >
                  {win}
                </button>
              ))}
              <select
                aria-label="Chart grouping"
                value={seriesGroup}
                onChange={(e) => setSeriesGroup(e.target.value)}
                className="rounded-md border border-slate-300 bg-white px-2.5 py-1 text-xs font-medium text-slate-800"
              >
                <option value="review_status">Stacked by Review Status</option>
                <option value="camera">Totals by Camera</option>
              </select>
            </div>
          </div>

          <div className="h-64 w-full" data-testid="dashboard-series-chart">
            {seriesGroup === 'camera' ? (
              <ResponsiveContainer width="100%" height={240}>
                <BarChart data={series?.by_camera || []}>
                  <CartesianGrid strokeDasharray="3 3" stroke="#e2e8f0" />
                  <XAxis dataKey="camera_code" tick={{ fontSize: 11 }} />
                  <YAxis allowDecimals={false} tick={{ fontSize: 11 }} />
                  <Tooltip />
                  <Legend />
                  <Bar dataKey="verified" name="Verified" stackId="c" fill="#10b981" />
                  <Bar dataKey="pending" name="Pending" stackId="c" fill="#f59e0b" />
                  <Bar dataKey="rejected" name="Rejected" stackId="c" fill="#ef4444" />
                </BarChart>
              </ResponsiveContainer>
            ) : (
              <ResponsiveContainer width="100%" height={240}>
                <BarChart data={series?.buckets || []}>
                  <CartesianGrid strokeDasharray="3 3" stroke="#e2e8f0" />
                  <XAxis dataKey="bucket" tick={{ fontSize: 10 }} />
                  <YAxis allowDecimals={false} tick={{ fontSize: 11 }} />
                  <Tooltip />
                  <Legend />
                  <Bar dataKey="verified" name="Verified" stackId="s" fill="#10b981" />
                  <Bar dataKey="pending" name="Pending" stackId="s" fill="#f59e0b" />
                  <Bar dataKey="rejected" name="Rejected" stackId="s" fill="#ef4444" />
                </BarChart>
              </ResponsiveContainer>
            )}
          </div>
        </section>

        {/* Compact Floor Plan Operational Status Card */}
        <section className="lg:col-span-4 rounded-xl border border-slate-200 bg-white p-4 shadow-sm space-y-3">
          <div className="flex items-center justify-between gap-2">
            <h2 className="text-sm font-semibold text-slate-900 flex items-center gap-1.5">
              <Layers className="h-4 w-4 text-sky-600" />
              Floor Plan Status
            </h2>
            {compactPlans.length > 1 && (
              <select
                aria-label="Compact floor plan selector"
                value={activeCompactPlan?.id || ''}
                onChange={(e) => setSelectedCompactPlanId(e.target.value)}
                className="rounded border border-slate-300 bg-white px-2 py-1 text-xs"
              >
                {compactPlans.map((pl) => (
                  <option key={pl.id} value={String(pl.id)}>
                    {pl.name}
                  </option>
                ))}
              </select>
            )}
          </div>
          <p className="text-[11px] text-slate-500">
            Operational camera status markers only. View individual sighting maps under Tracking.
          </p>
          {activeCompactPlan ? (
            <CompactPlanView plan={activeCompactPlan} />
          ) : (
            <p className="text-xs text-slate-500 py-8 text-center">No active floor plans placed yet.</p>
          )}
        </section>
      </div>

      {/* Live Candidate Feed & Recent Alerts */}
      <div className="grid grid-cols-1 gap-6 lg:grid-cols-12">
        <section className="lg:col-span-7 rounded-xl border border-slate-200 bg-white p-4 shadow-sm space-y-3" data-testid="dashboard-candidate-feed">
          <div className="flex items-center justify-between">
            <h2 className="text-base font-semibold text-slate-900">Latest Candidates &amp; Review Feed</h2>
            <Link to="/history" className="text-xs font-semibold text-sky-700 hover:underline">
              Open Detection History
            </Link>
          </div>

          {liveFeed.length === 0 ? (
            <p className="text-xs text-slate-500 py-6 text-center">No stored candidate detections yet.</p>
          ) : (
            <div className="divide-y divide-slate-100">
              {liveFeed.map((cand) => (
                <div key={cand.id} className="py-2.5 flex flex-wrap items-center justify-between gap-3">
                  <div className="flex items-center gap-3 min-w-0">
                    <EvidenceThumbnail row={cand} sizeClass="h-12 w-12" />
                    <div className="min-w-0 space-y-0.5 text-xs">
                      <div className="flex flex-wrap items-center gap-1.5">
                        <span className="font-mono font-bold text-slate-900">{cand.detection_ref}</span>
                        <span className="font-mono text-slate-700">{cand.case_ref}</span>
                        <StatusBadge status={cand.review_status} />
                      </div>
                      <p className="text-slate-600 truncate">
                        {cand.camera_code} • {cand.location_path}
                      </p>
                      <p className="text-[11px] text-slate-500">
                        Score: {cand.score_display} • {cand.event_time_display}
                      </p>
                    </div>
                  </div>

                  <button
                    type="button"
                    onClick={() => reviewModal.openDetailModal(cand.id)}
                    className="inline-flex items-center gap-1 rounded-lg border border-sky-300 bg-sky-50 px-2.5 py-1 text-xs font-semibold text-sky-900 hover:bg-sky-100"
                  >
                    <Eye className="h-3.5 w-3.5" />
                    Inspect
                  </button>
                </div>
              ))}
            </div>
          )}
        </section>

        <section className="lg:col-span-5 rounded-xl border border-slate-200 bg-white p-4 shadow-sm space-y-3" data-testid="dashboard-recent-alerts">
          <div className="flex items-center justify-between">
            <h2 className="text-base font-semibold text-slate-900">Recent Alerts</h2>
            <Link to="/alerts" className="text-xs font-semibold text-sky-700 hover:underline">
              Open Alerts
            </Link>
          </div>
          {recentAlerts.length === 0 ? (
            <p className="text-xs text-slate-500 py-6 text-center">No alerts recorded yet.</p>
          ) : (
            <div className="space-y-2">
              {recentAlerts.slice(0, 8).map((al) => (
                <div
                  key={al.id}
                  className={`rounded-lg border p-2.5 text-xs space-y-1 ${
                    al.is_unacked_warn ? 'border-red-300 bg-red-50/50' : 'border-slate-200 bg-slate-50/60'
                  }`}
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="font-semibold text-slate-900">
                      {al.alert_type === 'camera_offline' ? 'Camera Offline' : 'Potential Match'} • {al.camera_code}
                    </span>
                    <StatusBadge status={al.status} />
                  </div>
                  <p className="text-[11px] text-slate-600 truncate">
                    {al.location_path} • Priority: {al.priority}
                    {al.occurrence_count > 1 ? ` • ${al.occurrence_count - 1} more sightings since` : ''}
                  </p>
                  <p className="text-[10px] text-slate-500">
                    {al.created_at_display || formatDateTime(al.created_at)}
                    {al.status === 'open' ? ` • Unacknowledged for ${Math.floor((al.age_seconds || 0) / 60)} min` : ''}
                  </p>
                </div>
              ))}
            </div>
          )}
        </section>
      </div>

      {/* Processing Status Table & Camera Status Strip */}
      <section className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm space-y-3">
        <h2 className="text-base font-semibold text-slate-900">Processing Coverage &amp; Camera Strip</h2>
        {processingRows.length === 0 ? (
          <p className="text-xs text-slate-500">No cameras registered.</p>
        ) : (
          <div className="overflow-x-auto">
            <table className="min-w-full divide-y divide-slate-200 text-xs">
              <thead className="bg-slate-50 text-left text-slate-600">
                <tr>
                  <th className="px-3 py-2 font-semibold">Camera</th>
                  <th className="px-3 py-2 font-semibold">Session State</th>
                  <th className="px-3 py-2 font-semibold">Analysis State</th>
                  <th className="px-3 py-2 font-semibold">Coverage Ratio</th>
                  <th className="px-3 py-2 font-semibold">Last Frame Age</th>
                  <th className="px-3 py-2 font-semibold">Operational Status</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {processingRows.map((row) => {
                  const stripCam = cameraStrip.find((c) => c.id === row.camera_id)
                  return (
                    <tr key={row.camera_id}>
                      <td className="px-3 py-2">
                        <p className="font-mono font-semibold text-slate-900">{row.camera_code}</p>
                        <p className="text-[11px] text-slate-500">{row.location_path}</p>
                      </td>
                      <td className="px-3 py-2">{row.session_state}</td>
                      <td className="px-3 py-2">{row.analysis_state}</td>
                      <td className="px-3 py-2 font-mono">
                        <span>{Number(row.coverage_ratio || 0).toFixed(2)}</span>
                        {row.low_coverage_warning && (
                          <span className="ml-2 inline-flex items-center gap-0.5 rounded bg-amber-100 px-1.5 py-0.5 text-[10px] font-semibold text-amber-900">
                            <AlertTriangle className="h-3 w-3" /> Low coverage
                          </span>
                        )}
                      </td>
                      <td className="px-3 py-2 font-mono">
                        {row.last_frame_age_seconds !== null && row.last_frame_age_seconds !== undefined
                          ? `${row.last_frame_age_seconds}s`
                          : '—'}
                      </td>
                      <td className="px-3 py-2">
                        <StatusBadge status={stripCam?.status || 'configured'} />
                      </td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
        )}
      </section>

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
