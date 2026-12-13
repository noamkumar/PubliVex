import { useEffect, useState } from 'react'
import { Activity, RefreshCw } from 'lucide-react'

function fmtMs(val) {
  if (val === null || val === undefined || !Number.isFinite(Number(val))) return '—'
  return `${Number(val).toFixed(1)} ms`
}

function fmtNum(val, suffix = '') {
  if (val === null || val === undefined || !Number.isFinite(Number(val))) return '—'
  return `${val}${suffix}`
}

/**
 * Displays real measured hardware, provider, latency, queue, and per-camera
 * pipeline metrics reported by `/api/system/health`.
 */
export function PerformanceDiagnosticsPanel({ health = null, onRefresh = null }) {
  const [autoRefresh, setAutoRefresh] = useState(false)
  const [refreshing, setRefreshing] = useState(false)

  useEffect(() => {
    if (!autoRefresh || typeof onRefresh !== 'function') return undefined
    const timer = window.setInterval(() => {
      onRefresh()
    }, 3000)
    return () => window.clearInterval(timer)
  }, [autoRefresh, onRefresh])

  const hw = health?.hardware || null
  const fe = health?.face_engine || null
  const analysis = health?.analysis || null
  const rtProfile = health?.runtime_profile || analysis?.runtime_profile || null
  const trackingTotals = analysis?.tracking_totals || null
  const queues = analysis?.scheduler_queue_depths || null
  const perCamera = Array.isArray(analysis?.per_camera) ? analysis.per_camera : []

  const providers = Array.isArray(fe?.providers_in_use) && fe.providers_in_use.length > 0
    ? fe.providers_in_use.join(', ')
    : fe?.device || hw?.preferred_device || 'CPUExecutionProvider'

  const handleManualRefresh = async () => {
    if (typeof onRefresh !== 'function' || refreshing) return
    setRefreshing(true)
    try {
      await onRefresh()
    } finally {
      setRefreshing(false)
    }
  }

  return (
    <section
      data-testid="performance-diagnostics-panel"
      className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm space-y-4"
    >
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-100 pb-3">
        <div>
          <h2 className="text-sm font-semibold text-slate-900 flex items-center gap-2">
            <Activity className="h-4 w-4 text-sky-600" />
            Real-Time AI &amp; Stream Performance Diagnostics
          </h2>
          <p className="text-xs text-slate-500">
            Live measured execution provider, system load, scheduler queues, track totals, and per-camera FPS / latency.
          </p>
        </div>

        <div className="flex items-center gap-3 text-xs">
          <label className="inline-flex items-center gap-1.5 text-slate-700 cursor-pointer">
            <input
              type="checkbox"
              checked={autoRefresh}
              onChange={(e) => setAutoRefresh(e.target.checked)}
              className="h-3.5 w-3.5 rounded border-slate-300 text-sky-600"
            />
            Auto-refresh (3s)
          </label>
          {typeof onRefresh === 'function' && (
            <button
              type="button"
              data-testid="diagnostics-refresh-btn"
              onClick={handleManualRefresh}
              disabled={refreshing}
              className="inline-flex items-center gap-1.5 rounded-lg border border-slate-300 bg-white px-3 py-1.5 font-semibold text-slate-700 hover:bg-slate-50 disabled:opacity-50"
            >
              <RefreshCw className={`h-3.5 w-3.5 ${refreshing ? 'animate-spin' : ''}`} />
              Refresh metrics
            </button>
          )}
        </div>
      </div>

      <div className="grid grid-cols-2 gap-3 sm:grid-cols-4 text-xs">
        <div className="rounded-lg border border-slate-200 bg-slate-50/70 p-3">
          <p className="text-[11px] font-medium text-slate-500">Execution Provider</p>
          <p className="mt-1 font-mono font-semibold text-slate-900 truncate" title={providers}>
            {providers}
          </p>
          <p className="mt-0.5 text-[11px] text-slate-600">
            Profile: <span className="font-mono font-semibold">{rtProfile?.profile || 'auto'}</span> •{' '}
            {health?.workers ?? fe?.workers ?? 1}w
          </p>
        </div>

        <div className="rounded-lg border border-slate-200 bg-slate-50/70 p-3">
          <p className="text-[11px] font-medium text-slate-500">Model Initialization</p>
          <p className="mt-1 font-mono font-semibold text-slate-900">{fmtMs(fe?.init_ms)}</p>
          <p className="mt-0.5 text-[11px] text-slate-600">
            Load {fmtMs(fe?.load_ms)} • Warmup {fmtMs(fe?.warmup_ms)}
          </p>
        </div>

        <div className="rounded-lg border border-slate-200 bg-slate-50/70 p-3">
          <p className="text-[11px] font-medium text-slate-500">CPU &amp; RAM Usage</p>
          <p className="mt-1 font-mono font-semibold text-slate-900">
            CPU {fmtNum(hw?.cpu_percent, '%')} • RAM {fmtNum(hw?.ram_percent, '%')}
          </p>
          <p className="mt-0.5 text-[11px] text-slate-600">
            {hw?.ram_used_gb != null && hw?.ram_total_gb != null
              ? `${hw.ram_used_gb} / ${hw.ram_total_gb} GB`
              : `${hw?.cpu_logical ?? '—'} threads`}
          </p>
        </div>

        <div className="rounded-lg border border-slate-200 bg-slate-50/70 p-3">
          <p className="text-[11px] font-medium text-slate-500">GPU &amp; Queues</p>
          <p className="mt-1 font-mono font-semibold text-slate-900 truncate" title={hw?.gpu_name || ''}>
            {hw?.gpu_name
              ? `${hw.gpu_name}${hw?.gpu_util_percent != null ? ` (${hw.gpu_util_percent}%)` : ''}`
              : 'CPU / No discrete GPU reported'}
          </p>
          <p className="mt-0.5 text-[11px] text-slate-600">
            DB writer queue: {queues?.writer_queue_depth ?? 0} • Drops: {trackingTotals?.dropped_frames ?? 0}
          </p>
        </div>
      </div>

      <div className="grid grid-cols-2 gap-3 sm:grid-cols-6 text-xs">
        <div className="rounded-lg border border-slate-200 p-2.5">
          <span className="text-[11px] text-slate-500">Detect p50</span>
          <p className="font-mono font-semibold text-slate-900">{fmtMs(rtProfile?.detect_p50_ms)}</p>
        </div>
        <div className="rounded-lg border border-slate-200 p-2.5">
          <span className="text-[11px] text-slate-500">Embed p50</span>
          <p className="font-mono font-semibold text-slate-900">{fmtMs(rtProfile?.embed_p50_ms)}</p>
        </div>
        <div className="rounded-lg border border-slate-200 p-2.5">
          <span className="text-[11px] text-slate-500">Engine p50</span>
          <p className="font-mono font-semibold text-slate-900">{fmtMs(rtProfile?.engine_p50_ms)}</p>
        </div>
        <div className="rounded-lg border border-slate-200 p-2.5">
          <span className="text-[11px] text-slate-500">Active Tracks</span>
          <p className="font-mono font-semibold text-slate-900">{trackingTotals?.active_tracks ?? 0}</p>
        </div>
        <div className="rounded-lg border border-slate-200 p-2.5">
          <span className="text-[11px] text-slate-500">Recognized</span>
          <p className="font-mono font-semibold text-emerald-700">{trackingTotals?.recognized_tracks ?? 0}</p>
        </div>
        <div className="rounded-lg border border-slate-200 p-2.5">
          <span className="text-[11px] text-slate-500">Uncertain / Unknown</span>
          <p className="font-mono font-semibold text-amber-700">
            {trackingTotals?.uncertain_tracks ?? 0} / {trackingTotals?.unknown_faces ?? 0}
          </p>
        </div>
      </div>

      {perCamera.length > 0 ? (
        <div className="overflow-x-auto">
          <table className="min-w-full divide-y divide-slate-200 text-xs" data-testid="diagnostics-per-camera-table">
            <thead className="bg-slate-50 text-left text-slate-600">
              <tr>
                <th className="px-3 py-2 font-semibold">Camera</th>
                <th className="px-3 py-2 font-semibold">Cam FPS</th>
                <th className="px-3 py-2 font-semibold">AI FPS</th>
                <th className="px-3 py-2 font-semibold">Detect p50</th>
                <th className="px-3 py-2 font-semibold">Embed p50</th>
                <th className="px-3 py-2 font-semibold">Pipeline p50</th>
                <th className="px-3 py-2 font-semibold">Queue / Drops</th>
                <th className="px-3 py-2 font-semibold">Tracks (Rec / Unc / Unk)</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100 font-mono">
              {perCamera.map((cam) => (
                <tr key={cam.session_id || cam.camera_code}>
                  <td className="px-3 py-1.5 font-semibold text-slate-900">{cam.camera_code}</td>
                  <td className="px-3 py-1.5 text-slate-700">{Number(cam.camera_fps || 0).toFixed(1)}</td>
                  <td className="px-3 py-1.5 text-sky-700 font-semibold">{Number(cam.ai_fps || 0).toFixed(2)}</td>
                  <td className="px-3 py-1.5 text-slate-700">{fmtMs(cam.detect_p50_ms)}</td>
                  <td className="px-3 py-1.5 text-slate-700">{fmtMs(cam.embed_p50_ms)}</td>
                  <td className="px-3 py-1.5 text-slate-900">{fmtMs(cam.end_to_end_p50_ms)}</td>
                  <td className="px-3 py-1.5 text-slate-700">
                    q:{cam.queue_depth ?? 0} / d:{cam.frames_dropped ?? 0}
                  </td>
                  <td className="px-3 py-1.5 text-slate-700">
                    {cam.active_tracks ?? 0} ({cam.recognized_tracks ?? 0} / {cam.uncertain_tracks ?? 0} /{' '}
                    {cam.unknown_faces ?? 0})
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <p className="text-xs text-slate-500">
          No active camera analysis streams running right now — start a live panel or video session to view live per-camera FPS and latency.
        </p>
      )}
    </section>
  )
}
