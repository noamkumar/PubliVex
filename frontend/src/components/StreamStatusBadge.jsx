import { StatusBadge } from './StatusBadge'

export function StreamStatusBadge({ camera }) {
  if (!camera) return null
  const stream = camera.stream
  const processing = camera.processing
  const effectiveStatus = camera.status
  const isProcActive = Boolean(
    processing && ['starting', 'running', 'reconnecting', 'waiting_for_source'].includes(processing.state),
  )

  return (
    <div className="flex flex-wrap items-center gap-1.5">
      <StatusBadge status={effectiveStatus} />
      {stream && ['connecting', 'connected', 'reconnecting'].includes(stream.state) && (
        <span className="text-[11px] font-medium text-slate-600">
          {stream.operator_username ? `@${stream.operator_username}` : ''}
          {stream.state === 'connected' ? ` • ${Number(stream.fps || 0).toFixed(1)} fps` : ''}
          {stream.width && stream.height ? ` • ${stream.width}x${stream.height}` : ''}
        </span>
      )}
      {isProcActive && (
        <span className="inline-flex items-center gap-1 rounded bg-sky-50 border border-sky-200 px-1.5 py-0.5 text-[10px] font-semibold text-sky-800">
          Ingest: {processing.state}
          {processing.frames_sampled ? ` • ${processing.frames_sampled} frames` : ''}
        </span>
      )}
    </div>
  )
}
