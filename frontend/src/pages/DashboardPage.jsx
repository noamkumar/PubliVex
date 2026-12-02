import { useCallback } from 'react'
import { Activity, Bell, Camera, Clock, Users } from 'lucide-react'
import {
  Bar,
  BarChart,
  CartesianGrid,
  Line,
  LineChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts'
import { DemoBadge } from '../components/DemoBadge'
import { EmptyState } from '../components/EmptyState'
import { ErrorState } from '../components/ErrorState'
import { LoadingSpinner } from '../components/LoadingSpinner'
import { StatCard } from '../components/StatCard'
import { StatusBadge } from '../components/StatusBadge'
import { StreamStatusBadge } from '../components/StreamStatusBadge'
import { useAsyncData } from '../hooks/useAsyncData'
import { useStreamStatus } from '../hooks/useStreamStatus'
import { getCameras, getDashboardSummary, getDetectionsSummary, getPersons } from '../services/api'
import { formatDateTime, formatRelativeTime } from '../utils/formatters'

export function DashboardPage() {
  const { streamStates } = useStreamStatus(true)
  const fetcher = useCallback(async () => {
    const [demoSummary, realCameras, realEnrolledRes, realDetSummary] = await Promise.all([
      getDashboardSummary(),
      getCameras(),
      getPersons({ status: 'active', enrollment_status: 'enrolled', page_size: 1 }),
      getDetectionsSummary().catch(() => null),
    ])
    const enabledCameras = realCameras.filter((c) => c.is_enabled).length
    const realRegisteredFaces = Number(realEnrolledRes?.total ?? 0)
    const cameraStatusList = realCameras.map((c) => ({
      id: c.id,
      camera_id: c.camera_id,
      camera_name: c.name,
      source_type: c.source_type,
      source_mode: c.source_mode,
      location_path: c.location?.path || '',
      status: c.status,
      stream: c.stream || null,
      processing: c.processing || null,
      is_enabled: c.is_enabled,
      last_tested_at: c.last_tested_at,
    }))
    return {
      ...demoSummary,
      cards: {
        ...demoSummary.cards,
        registeredFaces: realRegisteredFaces,
        enabledCameras,
        totalRegisteredCameras: realCameras.length,
        detectionsLast15Min:
          realDetSummary != null ? Number(realDetSummary.detections_last_15m ?? 0) : demoSummary.cards.detectionsLast15Min,
        totalDetections:
          realDetSummary != null ? Number(realDetSummary.total_detections ?? 0) : demoSummary.cards.totalDetections,
        pendingReviews:
          realDetSummary != null ? Number(realDetSummary.pending_reviews ?? 0) : demoSummary.cards.pendingReviews,
        detectionsAreReal: realDetSummary != null,
      },
      cameraStatusList,
    }
  }, [])
  const { data, loading, error, reload } = useAsyncData(fetcher)

  if (loading) return <LoadingSpinner label="Loading dashboard metrics..." />
  if (error) return <ErrorState message={error} onRetry={reload} />
  if (!data) return <EmptyState title="No dashboard data" description="No dashboard summary available." />

  const { cards, detectionsPerCamera, detectionsOverTime, latestActivity, recentAlerts, cameraStatusList } = data
  const mergedCameraStatusList = cameraStatusList.map((cam) => {
    const live = streamStates[cam.id]
    if (!live) return cam
    return {
      ...cam,
      status: live.status || cam.status,
      stream: live.stream || cam.stream,
      processing: live.processing || cam.processing,
    }
  })
  const activeProcessingCount = mergedCameraStatusList.filter(
    (cam) =>
      cam.processing &&
      ['starting', 'running', 'reconnecting', 'waiting_for_source'].includes(cam.processing.state),
  ).length

  return (
    <div className="space-y-6">
      {/* Top KPI Cards */}
      <section aria-label="Dashboard summary cards" className="grid grid-cols-1 gap-4 sm:grid-cols-2 xl:grid-cols-5">
        <StatCard
          title="Registered Faces"
          value={cards.registeredFaces}
          subtitle="Active enrolled in DB"
          icon={Users}
          showDemoBadge={false}
          accent="sky"
        />
        <StatCard
          title="Enabled Cameras"
          value={`${cards.enabledCameras} / ${cards.maxCameras}`}
          subtitle={`${activeProcessingCount} processing • ${cards.totalRegisteredCameras} registered`}
          icon={Camera}
          showDemoBadge={false}
          accent="emerald"
        />
        <StatCard
          title="Candidate events (last 15 min)"
          value={cards.detectionsLast15Min}
          subtitle={cards.detectionsAreReal ? 'Real events in last 15m' : 'Demo events in last 15m'}
          showDemoBadge={!cards.detectionsAreReal}
          icon={Clock}
          accent="amber"
        />
        <StatCard
          title="Total Detection Events"
          value={cards.totalDetections}
          subtitle={cards.detectionsAreReal ? 'Stored candidate events' : 'Seeded sample dataset'}
          showDemoBadge={!cards.detectionsAreReal}
          icon={Activity}
          accent="slate"
        />
        <StatCard
          title="Pending Reviews"
          value={cards.pendingReviews}
          subtitle="Human verification required"
          showDemoBadge={!cards.detectionsAreReal}
          icon={Bell}
          accent="rose"
        />
      </section>

      {/* Recharts Visualizations */}
      <section className="grid grid-cols-1 gap-6 lg:grid-cols-2">
        <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm">
          <div className="mb-3 flex items-center justify-between gap-2">
            <div>
              <h2 className="text-sm font-semibold text-slate-900">Detections per Camera (Demo)</h2>
              <p className="text-xs text-slate-500">Sample event distribution across demo cameras</p>
            </div>
            <DemoBadge />
          </div>
          <div className="h-60 w-full min-w-0">
            <ResponsiveContainer width="100%" height={240} minWidth={200}>
              <BarChart data={detectionsPerCamera} margin={{ top: 8, right: 12, left: -12, bottom: 0 }}>
                <CartesianGrid strokeDasharray="3 3" stroke="#e2e8f0" />
                <XAxis dataKey="camera_id" tick={{ fontSize: 11 }} />
                <YAxis allowDecimals={false} tick={{ fontSize: 12 }} />
                <Tooltip />
                <Bar dataKey="detections" fill="#0284c7" radius={[4, 4, 0, 0]} />
              </BarChart>
            </ResponsiveContainer>
          </div>
        </div>

        <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm">
          <div className="mb-3 flex items-center justify-between gap-2">
            <div>
              <h2 className="text-sm font-semibold text-slate-900">Detections Over Time (Demo)</h2>
              <p className="text-xs text-slate-500">Sample detection activity trend across time buckets</p>
            </div>
            <DemoBadge />
          </div>
          <div className="h-60 w-full min-w-0">
            <ResponsiveContainer width="100%" height={240} minWidth={200}>
              <LineChart data={detectionsOverTime} margin={{ top: 8, right: 12, left: -12, bottom: 0 }}>
                <CartesianGrid strokeDasharray="3 3" stroke="#e2e8f0" />
                <XAxis dataKey="time" tick={{ fontSize: 12 }} />
                <YAxis allowDecimals={false} tick={{ fontSize: 12 }} />
                <Tooltip />
                <Line type="monotone" dataKey="detections" stroke="#d97706" strokeWidth={2.5} dot={{ r: 4 }} />
              </LineChart>
            </ResponsiveContainer>
          </div>
        </div>
      </section>

      {/* Activity, Alerts, Real Camera Status */}
      <section className="grid grid-cols-1 gap-6 lg:grid-cols-3">
        {/* Latest Camera Activity (Demo) */}
        <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm flex flex-col gap-3">
          <div className="flex items-center justify-between gap-2">
            <h2 className="text-sm font-semibold text-slate-900">Latest Camera Activity</h2>
            <DemoBadge />
          </div>
          <p className="text-[11px] text-slate-500">A score is not a probability; human review is required.</p>
          <ul className="divide-y divide-slate-100">
            {latestActivity.map((item) => (
              <li key={item.id} className="py-2.5 flex items-start justify-between gap-2 text-xs">
                <div className="min-w-0">
                  <p className="font-semibold text-slate-900 truncate">
                    {item.person_reference_id} — {item.camera_id}
                  </p>
                  <p className="text-slate-500 truncate">{item.zone}</p>
                  <p className="text-[11px] text-slate-400">{formatDateTime(item.detected_at)}</p>
                </div>
                <div className="flex flex-col items-end gap-1 shrink-0">
                  <StatusBadge status={item.review_status} />
                  <span className="font-mono text-[11px] text-slate-600">{item.demo_score.toFixed(2)} (demo)</span>
                </div>
              </li>
            ))}
          </ul>
        </div>

        {/* Recent Alerts (Demo) */}
        <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm flex flex-col gap-3">
          <div className="flex items-center justify-between gap-2">
            <h2 className="text-sm font-semibold text-slate-900">Recent Alerts</h2>
            <DemoBadge />
          </div>
          <ul className="divide-y divide-slate-100">
            {recentAlerts.map((alert) => (
              <li key={alert.id} className="py-2.5 flex items-start justify-between gap-2 text-xs">
                <div className="min-w-0">
                  <p className="font-semibold text-slate-900 truncate">{alert.title}</p>
                  <p className="text-slate-500 truncate">{alert.location}</p>
                  <p className="text-[11px] text-slate-400">{formatDateTime(alert.created_at)}</p>
                </div>
                <div className="flex flex-col items-end gap-1 shrink-0">
                  <StatusBadge status={alert.acknowledged ? 'acknowledged' : 'unacknowledged'} />
                  {alert.type === 'potential_match' && <StatusBadge status={alert.verification_status} />}
                </div>
              </li>
            ))}
          </ul>
        </div>

        {/* Real Camera Registry Status List (No DEMO badge) */}
        <div
          data-testid="dashboard-camera-status"
          className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm flex flex-col gap-3"
        >
          <div className="flex items-center justify-between gap-2">
            <h2 className="text-sm font-semibold text-slate-900">Camera Status</h2>
            <span className="text-[11px] font-medium text-emerald-700 bg-emerald-50 border border-emerald-200 rounded-full px-2 py-0.5">
              Registry API
            </span>
          </div>
          {mergedCameraStatusList.length === 0 ? (
            <p className="text-xs text-slate-500 py-4">No cameras registered in the backend yet.</p>
          ) : (
            <ul className="divide-y divide-slate-100">
              {mergedCameraStatusList.map((cam) => (
                <li key={cam.camera_id} className="py-2.5 flex items-center justify-between gap-2 text-xs">
                  <div className="min-w-0">
                    <p className="font-semibold text-slate-900 truncate">
                      {cam.camera_id} • {cam.camera_name}
                    </p>
                    <p className="text-slate-500 truncate">{cam.location_path}</p>
                    <p className="text-[11px] text-slate-400">
                      {cam.last_tested_at ? `Tested ${formatRelativeTime(cam.last_tested_at)}` : 'Never tested'}
                    </p>
                  </div>
                  <StreamStatusBadge camera={cam} />
                </li>
              ))}
            </ul>
          )}
        </div>
      </section>
    </div>
  )
}
