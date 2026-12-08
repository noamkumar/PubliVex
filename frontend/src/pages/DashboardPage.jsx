import { useCallback, useContext, useEffect, useMemo, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Link } from 'react-router-dom'
import {
  Activity,
  AlertTriangle,
  Bell,
  Camera,
  CheckCircle2,
  Clock,
  Columns3,
  Eye,
  HelpCircle,
  LayoutGrid,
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
import { LivePanel } from '../components/LivePanel'
import { DetectionDetailModal, EvidenceThumbnail } from '../components/DetectionDetailModal'
import { EmptyState } from '../components/EmptyState'
import { ErrorState } from '../components/ErrorState'
import { LoadingSpinner } from '../components/LoadingSpinner'
import { QuickStartPanel } from '../components/QuickStartPanel'
import { ShortcutsTourModal } from '../components/ShortcutsTourModal'
import { StatCard } from '../components/StatCard'
import { StatusBadge } from '../components/StatusBadge'
import { AuthContext } from '../context/authContextObject'
import { useDetectionReviewModal } from '../hooks/useDetectionReviewModal'
import { useNotifications } from '../hooks/useNotifications'
import { useStreamStatus } from '../hooks/useStreamStatus'
import { useSafeQueryClient } from '../utils/queryClient'
import * as api from '../services/api'
import { getDashboardSummary, getDashboardSeries, getDashboardLatestDetections, getCameras, getSystemHealth } from '../services/api'
import { withRequestSignal } from '../services/requestSignal'
import { formatDateTime, formatEventTimestampDisplay } from '../utils/formatters'

const WALL_STORAGE_KEY = 'publivex_dashboard_wall_cams'
const LEGACY_MONITORING_STORAGE_KEY = 'publivex_monitoring_panels_v2'
const GRID_LAYOUT_STORAGE_KEY = 'publivex_dashboard_grid_layout'

const EMPTY_FALLBACK_SUMMARY = {
  timezone: 'UTC',
  generated_at_local: '',
  calibration: { calibrated: false },
  kpis: {},
  live_candidate_feed: [],
  recent_alerts: [],
  processing_rows: [],
  camera_strip: [],
}

function defaultBrowserTz() {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC'
  } catch {
    return 'UTC'
  }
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
  const [gridLayout, setGridLayout] = useState(() => {
    try {
      return window.localStorage.getItem(GRID_LAYOUT_STORAGE_KEY) === '1+3' ? '1+3' : '2x2'
    } catch {
      return '2x2'
    }
  })
  const [selectedPanel, setSelectedPanel] = useState(1)
  const [enlargedPanel, setEnlargedPanel] = useState(null)
  const [helpOpen, setHelpOpen] = useState(false)
  const [seriesGroup, setSeriesGroup] = useState(() =>
    (authCtx?.reviewPolicy || (deploymentMode === 'operational' ? 'required' : 'off')) === 'off'
      ? 'camera'
      : 'review_status',
  ) // review_status | camera
  const [inViewChips, setInViewChips] = useState([])
  const [wallCamIds, setWallCamIds] = useState(() => {
    try {
      const saved = JSON.parse(window.localStorage.getItem(WALL_STORAGE_KEY) || 'null')
      if (Array.isArray(saved) && saved.length === 4) return saved
      const legacy = JSON.parse(window.localStorage.getItem(LEGACY_MONITORING_STORAGE_KEY) || 'null')
      if (Array.isArray(legacy) && legacy.length === 4) return legacy
    } catch {
      // Ignore storage error
    }
    return [undefined, undefined, undefined, undefined]
  })

  const {
    wsConnected,
    latestAlerts,
    liveDetections,
    lastCameraStatusEvent,
    lastPersonEvent,
    detectionEventSeq,
  } = useNotifications()
  const { streamStates } = useStreamStatus(true)

  const tzOptions = useMemo(() => {
    const b = defaultBrowserTz()
    return Array.from(new Set([b, 'UTC', 'Asia/Kolkata', 'Europe/London', 'America/New_York']))
  }, [])

  const safeQueryClient = useSafeQueryClient()

  const queryFn = useCallback(
    async ({ signal } = {}) => {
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

      if (Object.keys(api).includes('getDashboardBootstrap') && typeof api.getDashboardBootstrap === 'function') {
        try {
          const boot = await withRequestSignal(signal, () =>
            api.getDashboardBootstrap({
              tz: tzName,
              bucket,
              from: fromIso,
              group: seriesGroup,
              limit: 10,
            }),
          )
          if (boot && boot.summary) {
            return {
              summary: boot.summary,
              series: boot.series || null,
              demoStatus: boot.demo_status || null,
              latestDetections: boot.latest_detections || null,
              camerasList: Array.isArray(boot.cameras) ? boot.cameras : null,
              systemHealth: boot.health || null,
            }
          }
        } catch (err) {
          if (err?.name === 'AbortError' || signal?.aborted) throw err
          // Fall back cleanly if mocked/legacy endpoints exist individually
        }
      }

      const [summaryRes, seriesRes, demoRes, latestRes, camsRes, healthRes] = await Promise.allSettled([
        Promise.resolve(getDashboardSummary(tzName)),
        Promise.resolve(
          getDashboardSeries({
            bucket,
            from: fromIso,
            tz: tzName,
            group: seriesGroup,
          }),
        ),
        (async () => {
          if (deploymentMode !== 'demo') return null
          try {
            return typeof api.getDemoStatus === 'function' ? await Promise.resolve(api.getDemoStatus()).catch(() => null) : null
          } catch {
            return null
          }
        })(),
        Promise.resolve(getDashboardLatestDetections({ limit: 10 })).catch(() => null),
        typeof getCameras === 'function' ? Promise.resolve(getCameras()).catch(() => null) : Promise.resolve(null),
        typeof getSystemHealth === 'function' ? Promise.resolve(getSystemHealth()).catch(() => null) : Promise.resolve(null),
      ])

      const summaryVal = summaryRes.status === 'fulfilled' ? summaryRes.value || null : null
      const camsVal = camsRes.status === 'fulfilled' && Array.isArray(camsRes.value) ? camsRes.value : null
      if (!summaryVal && !camsVal && summaryRes.status === 'rejected') {
        throw summaryRes.reason
      }

      return {
        summary: summaryVal || (camsVal ? EMPTY_FALLBACK_SUMMARY : null),
        series: seriesRes.status === 'fulfilled' ? seriesRes.value || null : null,
        demoStatus: demoRes.status === 'fulfilled' ? demoRes.value || null : null,
        latestDetections: latestRes.status === 'fulfilled' ? latestRes.value || null : null,
        camerasList: camsVal,
        systemHealth: healthRes.status === 'fulfilled' ? healthRes.value || null : null,
      }
    },
    [tzName, seriesWindow, seriesGroup, deploymentMode],
  )

  const {
    data = null,
    isLoading: loading,
    error: queryError,
    refetch,
  } = useQuery(
    {
      queryKey: ['dashboard-bootstrap', tzName, seriesWindow, seriesGroup, deploymentMode],
      queryFn,
    },
    safeQueryClient,
  )
  const error = queryError ? queryError.message || 'Failed to load dashboard data.' : ''
  const reload = useCallback(() => refetch(), [refetch])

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
    if (
      !latestAlerts.length &&
      !liveDetections.length &&
      !detectionEventSeq &&
      !lastCameraStatusEvent &&
      !lastPersonEvent
    ) {
      return undefined
    }
    const timer = setTimeout(() => {
      reload()
    }, 250)
    return () => clearTimeout(timer)
  }, [latestAlerts.length, liveDetections.length, detectionEventSeq, lastCameraStatusEvent, lastPersonEvent, reload])

  const reviewModal = useDetectionReviewModal(
    useCallback(async () => {
      await reload()
    }, [reload]),
  )

  const summary = data?.summary || null
  const demoStatus = data?.demoStatus || null

  useEffect(() => {
    if (summary?.calibration && typeof window !== 'undefined') {
      window.dispatchEvent(new CustomEvent('publivex:calibration-updated', { detail: summary.calibration }))
    }
  }, [summary?.calibration])
  const series = data?.series || null
  const kpis = summary?.kpis || {}
  const reviewPolicy = summary?.review_policy || authCtx?.reviewPolicy || (deploymentMode === 'operational' ? 'required' : 'off')
  const effectiveSeriesGroup = reviewPolicy === 'off' ? 'camera' : seriesGroup

  const camerasList = data?.camerasList || null
  const normalizedWallCameras = useMemo(() => {
    const richByCode = new Map()
    if (Array.isArray(camerasList)) {
      for (const cam of camerasList) {
        if (cam?.camera_id) richByCode.set(cam.camera_id, cam)
      }
    }
    if (demoStatus?.quick_phone_camera) {
      richByCode.set(demoStatus.quick_phone_camera.camera_id, demoStatus.quick_phone_camera)
    }
    const mergeProcessing = (wsProc, richProc, stripProc) => {
      const baseProc = wsProc || richProc || stripProc || null
      if (!baseProc) return null
      const resolvedAnalysis =
        wsProc?.analysis ||
        richProc?.analysis ||
        stripProc?.analysis ||
        baseProc.analysis ||
        null
      return resolvedAnalysis && !baseProc.analysis
        ? { ...baseProc, analysis: resolvedAnalysis }
        : baseProc
    }
    const stripRows = summary?.camera_strip || []
    const merged = stripRows.map((c) => {
      const rich = richByCode.get(c.camera_code)
      const camDbId = c.id ?? rich?.id
      const liveWs = camDbId != null ? streamStates[camDbId] || streamStates[String(camDbId)] : null
      return {
        ...(rich || {}),
        ...c,
        camera_id: c.camera_code,
        status: liveWs?.status || c.status || rich?.status,
        source: rich?.source || c.source || null,
        stream: liveWs?.stream || rich?.stream || c.stream || null,
        processing: mergeProcessing(liveWs?.processing, rich?.processing, c.processing),
        location: rich?.location || { path: c.location_path },
      }
    })
    const seenCodes = new Set(merged.map((c) => c.camera_id))
    for (const [code, rich] of richByCode.entries()) {
      if (rich?.is_enabled && !seenCodes.has(code)) {
        const liveWs = rich?.id != null ? streamStates[rich.id] || streamStates[String(rich.id)] : null
        merged.push({
          ...rich,
          camera_id: rich.camera_id || code,
          camera_code: rich.camera_code || code,
          status: liveWs?.status || rich.status,
          stream: liveWs?.stream || rich.stream || null,
          processing: mergeProcessing(liveWs?.processing, rich?.processing, null),
        })
        seenCodes.add(code)
      }
    }
    return merged
  }, [summary, demoStatus, camerasList, streamStates])
  const webrtcUnavailable =
    data?.systemHealth?.webrtc_available === false ||
    data?.systemHealth?.mobile_gateway?.aiortc_importable === false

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
      wallCamIds[idx] !== undefined
        ? wallCamIds[idx]
        : enabledCameras[idx]?.camera_id || enabledCameras[idx]?.camera_code || '',
    )
  }, [wallCamIds, enabledCameras])

  const handleSelectWallCamera = useCallback(
    (panelIdx, camCode) => {
      setWallCamIds((prev) => {
        const next = [0, 1, 2, 3].map((i) => (i === panelIdx ? camCode : prev[i] ?? effectiveWallIds[i]))
        try {
          window.localStorage.setItem(WALL_STORAGE_KEY, JSON.stringify(next))
        } catch {
          // Ignore storage error
        }
        return next
      })
    },
    [effectiveWallIds],
  )

  const handleChangeGridLayout = useCallback((mode) => {
    const next = mode === '1+3' ? '1+3' : '2x2'
    setGridLayout(next)
    if (next === '2x2') setEnlargedPanel(null)
    try {
      window.localStorage.setItem(GRID_LAYOUT_STORAGE_KEY, next)
    } catch {
      // Ignore storage error
    }
  }, [])

  const handleToggleEnlarge = useCallback((panelNum) => {
    setSelectedPanel(panelNum)
    setEnlargedPanel((prev) => (prev === panelNum ? null : panelNum))
  }, [])

  useEffect(() => {
    if (typeof window === 'undefined') return undefined
    const handleOpenHelp = () => setHelpOpen(true)
    const handleKeyDown = (ev) => {
      const targetTag = String(ev.target?.tagName || '').toUpperCase()
      const isEditable =
        targetTag === 'INPUT' ||
        targetTag === 'TEXTAREA' ||
        targetTag === 'SELECT' ||
        ev.target?.isContentEditable
      if (ev.key === 'Escape') {
        if (helpOpen) setHelpOpen(false)
        else if (enlargedPanel !== null) setEnlargedPanel(null)
        return
      }
      if (isEditable || ev.ctrlKey || ev.metaKey || ev.altKey) return
      if (ev.key === '?' || (ev.key === '/' && ev.shiftKey)) {
        ev.preventDefault()
        setHelpOpen((prev) => !prev)
      } else if (['1', '2', '3', '4'].includes(ev.key)) {
        const num = Number(ev.key)
        setSelectedPanel(num)
      } else if (ev.key === 'f' || ev.key === 'F') {
        ev.preventDefault()
        setEnlargedPanel((prev) => (prev === selectedPanel ? null : selectedPanel))
      } else if (ev.key === ' ' && !['BUTTON', 'A'].includes(targetTag)) {
        ev.preventDefault()
        window.dispatchEvent(
          new CustomEvent('publivex:panel-space-action', { detail: { panelNumber: selectedPanel } }),
        )
      }
    }
    window.addEventListener('publivex:open-help', handleOpenHelp)
    window.addEventListener('keydown', handleKeyDown)
    return () => {
      window.removeEventListener('publivex:open-help', handleOpenHelp)
      window.removeEventListener('keydown', handleKeyDown)
    }
  }, [helpOpen, enlargedPanel, selectedPanel])

  if (loading && !data) return <LoadingSpinner label="Loading live dashboard metrics..." />
  if (error) {
    return (
      <ErrorState
        message={error}
        details={queryError ? { status: queryError.status || null, code: queryError.code || null, message: queryError.message } : null}
        onRetry={reload}
      />
    )
  }
  if (!summary) return <EmptyState title="No dashboard metrics" description="No data stored yet." />

  const cal = summary.calibration || {}
  const liveFeed = Array.isArray(data?.latestDetections?.items)
    ? data.latestDetections.items
    : summary.live_candidate_feed || []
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
            onClick={() => setHelpOpen(true)}
            data-testid="dashboard-try-it-btn"
            title="Open Guided Tour & Keyboard Shortcuts (?)"
            className="inline-flex items-center gap-1 rounded-lg border border-sky-300 bg-sky-50 px-2.5 py-1 text-xs font-semibold text-sky-900 hover:bg-sky-100"
          >
            <HelpCircle className="h-3.5 w-3.5" />
            Try it
          </button>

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

      {/* Top Live Panels Grid (merged from Live Monitoring into Dashboard) */}
      <section className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm space-y-3" data-testid="dashboard-live-panels-grid">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h2 className="text-base font-semibold text-slate-900">Live Monitoring Panels</h2>
            <p className="text-xs text-slate-500">
              Monitor up to 4 simultaneous CCTV, mobile, or Offline video (uploaded file) streams directly on the dashboard.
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
            <div
              role="group"
              aria-label="Panel grid layout switcher"
              className="inline-flex rounded-lg border border-slate-300 bg-slate-50 p-0.5 text-xs"
            >
              <button
                type="button"
                data-testid="layout-2x2-btn"
                onClick={() => handleChangeGridLayout('2x2')}
                title="2x2 equal grid"
                className={`inline-flex items-center gap-1 rounded-md px-2 py-1 font-semibold ${
                  gridLayout === '2x2' && enlargedPanel === null
                    ? 'bg-sky-600 text-white shadow-2xs'
                    : 'text-slate-700 hover:bg-slate-100'
                }`}
              >
                <LayoutGrid className="h-3.5 w-3.5" />
                2x2
              </button>
              <button
                type="button"
                data-testid="layout-1plus3-btn"
                onClick={() => handleChangeGridLayout('1+3')}
                title="1 large spotlight + 3 panels"
                className={`inline-flex items-center gap-1 rounded-md px-2 py-1 font-semibold ${
                  gridLayout === '1+3' || enlargedPanel !== null
                    ? 'bg-sky-600 text-white shadow-2xs'
                    : 'text-slate-700 hover:bg-slate-100'
                }`}
              >
                <Columns3 className="h-3.5 w-3.5" />
                1+3
              </button>
            </div>
          </div>
        </div>

        {(() => {
          const spotlightMode = gridLayout === '1+3' || enlargedPanel !== null
          const spotlightIdx = (enlargedPanel ?? selectedPanel) - 1
          return (
            <div
              data-testid="panels-grid-container"
              data-layout-mode={spotlightMode ? '1+3' : '2x2'}
              className={`grid grid-cols-1 gap-4 ${spotlightMode ? 'lg:grid-cols-3' : 'lg:grid-cols-2'}`}
            >
              {[0, 1, 2, 3].map((panelIdx) => {
                const panelNum = panelIdx + 1
                const selectedCode = effectiveWallIds[panelIdx]
                const matchedCam = enabledCameras.find((c) => c.camera_id === selectedCode)
                const isSpot = spotlightMode && panelIdx === spotlightIdx
                return (
                  <LivePanel
                    key={panelIdx}
                    panelNumber={panelNum}
                    enabledCameras={enabledCameras}
                    selectedCameraId={selectedCode}
                    onSelectCamera={(camCode) => handleSelectWallCamera(panelIdx, camCode)}
                    onRefreshCameras={reload}
                    webrtcUnavailable={webrtcUnavailable}
                    preferSyncedVideo={Boolean(matchedCam && matchedCam.source_mode === 'RECORDED')}
                    isSelected={selectedPanel === panelNum}
                    isEnlarged={enlargedPanel === panelNum}
                    onSelectPanel={setSelectedPanel}
                    onToggleEnlarge={handleToggleEnlarge}
                    className={spotlightMode ? (isSpot ? 'order-first lg:col-span-3' : 'order-2') : ''}
                  />
                )
              })}
            </div>
          )
        })()}
        {(deploymentMode === 'operational' || authCtx?.liveOverlay?.show_names) && (
          <p data-testid="dashboard-live-names-footer" className="text-[11px] text-slate-500">
            {deploymentMode === 'operational' || authCtx?.reviewPolicy !== 'off'
              ? 'Names are machine matches from enrolled faces, not human-verified.'
              : 'Names shown are machine matches from enrolled faces.'}
          </p>
        )}
      </section>

      {/* KPI Cards (Zero accuracy/match-rate claims) */}
      <section
        aria-label="Dashboard summary cards"
        className={`grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-3 ${
          reviewPolicy === 'off' ? 'xl:grid-cols-5' : 'xl:grid-cols-6'
        }`}
      >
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
          subtitle={`${kpis.cameras_total ?? 0} registered (no camera cap)`}
          icon={Camera}
          accent="emerald"
        />
        <StatCard
          title="Active Processing"
          value={`${kpis.active_processing_sources ?? 0} / ${kpis.max_concurrent_processing ?? 8}`}
          subtitle={`Panels: ${kpis.live_panel_sessions ?? 0}/${kpis.max_live_panel_sessions ?? 4} • Batch: ${kpis.batch_video_sessions ?? 0}/${kpis.max_batch_video_sessions ?? 4}`}
          icon={Activity}
          accent="slate"
        />
        <StatCard
          title="Candidate Events Today"
          value={kpis.candidate_events_today ?? 0}
          subtitle={
            reviewPolicy === 'off'
              ? `Machine matches today (${kpis.total_detections ?? 0} total)`
              : `V:${kpis.verified_today ?? 0} P:${kpis.pending_today ?? 0} R:${kpis.rejected_today ?? 0}`
          }
          icon={Clock}
          accent="sky"
        />
        {reviewPolicy !== 'off' && (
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
        )}
        <StatCard
          title="Open Alerts"
          value={kpis.open_alerts ?? 0}
          subtitle={
            reviewPolicy === 'off'
              ? 'Camera status alerts'
              : `${kpis.elevated_open_alerts ?? 0} elevated priority`
          }
          icon={Bell}
          accent={(kpis.elevated_open_alerts ?? 0) > 0 && reviewPolicy !== 'off' ? 'amber' : 'slate'}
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
              1. Register at least one face first · 2. Choose &quot;Offline video (uploaded file)&quot; in any panel above or prepare a phone camera below · 3. Watch live machine-match boxes appear!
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

      {/* Series Charts & Review Breakdown */}
      <div className="grid grid-cols-1 gap-6 lg:grid-cols-12">
        <section className="lg:col-span-12 rounded-xl border border-slate-200 bg-white p-4 shadow-sm space-y-4">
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
              {reviewPolicy !== 'off' && (
                <select
                  aria-label="Chart grouping"
                  value={effectiveSeriesGroup}
                  onChange={(e) => setSeriesGroup(e.target.value)}
                  className="rounded-md border border-slate-300 bg-white px-2.5 py-1 text-xs font-medium text-slate-800"
                >
                  <option value="review_status">Stacked by Review Status</option>
                  <option value="camera">Totals by Camera</option>
                </select>
              )}
            </div>
          </div>

          <div className="h-64 w-full" data-testid="dashboard-series-chart">
            {effectiveSeriesGroup === 'camera' ? (
              <ResponsiveContainer width="100%" height={240}>
                <BarChart data={series?.by_camera || []}>
                  <CartesianGrid strokeDasharray="3 3" stroke="#e2e8f0" />
                  <XAxis dataKey="camera_code" tick={{ fontSize: 11 }} />
                  <YAxis allowDecimals={false} tick={{ fontSize: 11 }} />
                  <Tooltip />
                  <Legend />
                  {reviewPolicy === 'off' ? (
                    <Bar dataKey="total" name="Machine Matches" fill="#0284c7" />
                  ) : (
                    <>
                      <Bar dataKey="verified" name="Verified" stackId="c" fill="#10b981" />
                      <Bar dataKey="pending" name="Pending" stackId="c" fill="#f59e0b" />
                      <Bar dataKey="rejected" name="Rejected" stackId="c" fill="#ef4444" />
                    </>
                  )}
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
      </div>

      {/* Live Candidate Feed & Recent Alerts */}
      <div className="grid grid-cols-1 gap-6 lg:grid-cols-12">
        <section className="lg:col-span-7 rounded-xl border border-slate-200 bg-white p-4 shadow-sm space-y-3" data-testid="dashboard-candidate-feed">
          <div className="flex items-center justify-between">
            <div>
              <h2 className="text-base font-semibold text-slate-900">Latest Detections (Top 10)</h2>
              <p className="text-[11px] text-slate-500">
                Most recent machine-matched detections across live and offline video sources (ordered newest-first).
              </p>
            </div>
            <Link to="/history" className="text-xs font-semibold text-sky-700 hover:underline">
              Open Detection History
            </Link>
          </div>

          {liveFeed.length === 0 ? (
            <p className="text-xs text-slate-500 py-6 text-center">No stored candidate detections yet.</p>
          ) : (
            <div className="divide-y divide-slate-100">
              {liveFeed.slice(0, 10).map((cand) => {
                const camCode = cand.camera_code_snapshot || cand.camera_code
                const locPath = cand.location_path_snapshot || cand.location_path
                const caseRef = cand.case_ref_snapshot || cand.case_ref
                const srcLabel = cand.source_label || cand.source?.label
                const videoMeta = cand.source?.video
                const scoreText =
                  cand.score_display ||
                  (cand.similarity_score !== undefined && cand.similarity_score !== null
                    ? `${Number(cand.similarity_score).toFixed(2)} (not a probability)`
                    : '—')
                const timeText =
                  cand.event_time_display ||
                  (cand.event_time || cand.ingested_at ? formatEventTimestampDisplay(cand).primary : 'Time unknown')
                return (
                  <div
                    key={cand.id}
                    className="animate-row-enter py-2.5 flex flex-wrap items-center justify-between gap-3"
                  >
                    <div
                      className="flex items-center gap-3 min-w-0 cursor-pointer"
                      onClick={() => reviewModal.openDetailModal(cand.id)}
                    >
                      <EvidenceThumbnail row={cand} sizeClass="h-14 w-14" />
                      <div className="min-w-0 space-y-0.5 text-xs">
                        <div className="flex flex-wrap items-center gap-1.5">
                          <span className="font-mono font-bold text-slate-900">{cand.detection_ref}</span>
                          <span className="font-mono text-slate-700">{caseRef}</span>
                          {cand.person_display_name && (
                            <span className="font-medium text-slate-900">{cand.person_display_name}</span>
                          )}
                          {reviewPolicy === 'off' ? (
                            <StatusBadge status="machine_match" />
                          ) : (
                            <StatusBadge status={cand.review_status} />
                          )}
                          {cand.uncertain && (
                            <span className="rounded bg-orange-100 border border-orange-300 px-1.5 py-0.5 text-[10px] font-semibold text-orange-900">
                              Uncertain
                            </span>
                          )}
                          {cand.ambiguous && (
                            <span className="rounded bg-amber-100 border border-amber-300 px-1.5 py-0.5 text-[10px] font-semibold text-amber-900">
                              Ambiguous
                            </span>
                          )}
                        </div>
                        <p className="text-slate-600 truncate">
                          {camCode} • {locPath}
                        </p>
                        <div className="flex flex-wrap items-center gap-1.5 text-[11px] text-slate-500">
                          <span>Score: {scoreText}</span>
                          <span>• {timeText}</span>
                          {cand.sighting_count > 1 && <span>• sightings: {cand.sighting_count}</span>}
                          {srcLabel && (
                            <span className="rounded bg-slate-100 border border-slate-200 px-1.5 py-0.5 text-[10px] text-slate-700">
                              {srcLabel}
                            </span>
                          )}
                          {videoMeta?.ref && (
                            <span className="font-mono text-[10px] text-slate-500">
                              {videoMeta.ref}
                              {videoMeta.title ? ` (${videoMeta.title})` : ''}
                            </span>
                          )}
                        </div>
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
                )
              })}
            </div>
          )}
        </section>

        <section className="lg:col-span-5 rounded-xl border border-slate-200 bg-white p-4 shadow-sm space-y-3" data-testid="dashboard-recent-alerts">
          <div className="flex items-center justify-between">
            <div>
              <h2 className="text-base font-semibold text-slate-900">Recent Alerts</h2>
              {reviewPolicy === 'off' && (
                <p className="text-[11px] text-slate-500">Only camera status alerts appear.</p>
              )}
            </div>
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
                    <tr key={`${row.camera_id}:${row.session_id || 'idle'}`}>
                      <td className="px-3 py-2">
                        <p className="font-mono font-semibold text-slate-900">{row.camera_code}</p>
                        <p className="text-[11px] text-slate-500">
                          {row.location_path}
                          {row.source_label ? ` • ${row.source_label}` : ''}
                        </p>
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
                        <StatusBadge status={stripCam?.status || row.session_state || 'configured'} />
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
        hasPrev={(() => {
          const items = liveFeed.slice(0, 10)
          const idx = reviewModal.detail ? items.findIndex((it) => it.id === reviewModal.detail.id) : -1
          return idx > 0
        })()}
        hasNext={(() => {
          const items = liveFeed.slice(0, 10)
          const idx = reviewModal.detail ? items.findIndex((it) => it.id === reviewModal.detail.id) : -1
          return idx >= 0 && idx < items.length - 1
        })()}
        onPrev={() => {
          const items = liveFeed.slice(0, 10)
          const idx = reviewModal.detail ? items.findIndex((it) => it.id === reviewModal.detail.id) : -1
          if (idx > 0) reviewModal.openDetailModal(items[idx - 1].id)
        }}
        onNext={() => {
          const items = liveFeed.slice(0, 10)
          const idx = reviewModal.detail ? items.findIndex((it) => it.id === reviewModal.detail.id) : -1
          if (idx >= 0 && idx < items.length - 1) reviewModal.openDetailModal(items[idx + 1].id)
        }}
        onChangeReason={(val) => reviewModal.setReviewReason(val)}
        onReview={reviewModal.handleReview}
        onClose={reviewModal.closeDetailModal}
      />

      <ShortcutsTourModal
        open={helpOpen}
        onClose={() => setHelpOpen(false)}
        enrolledCount={kpis.registered_faces ?? 0}
        canEnroll={authCtx?.hasPermission ? authCtx.hasPermission('person_enroll') : true}
        onFocusOfflineDrop={() => {
          setSelectedPanel(1)
          handleSelectWallCamera(0, '__offline_video__')
        }}
        onPreparePhoneDemo={
          canOperateDemo
            ? async () => {
                try {
                  const res = Object.keys(api).includes('startDemoQuickPhone')
                    ? await api.startDemoQuickPhone()
                    : null
                  if (res?.camera_code) handleQuickSourceReady(res.camera_code)
                  await reload()
                } catch {
                  // Ignore error cleanly
                }
              }
            : null
        }
      />
    </div>
  )
}
