import { Camera, Clock, HelpCircle, MapPin } from 'lucide-react'
import { DemoBadge } from './DemoBadge'
import { StatusBadge } from './StatusBadge'
import { EmptyState } from './EmptyState'
import { formatCameraLocation, formatDateTime } from '../utils/formatters'

export function Timeline({ items = [] }) {
  if (!items || items.length === 0) {
    return (
      <EmptyState
        title="No chronological events"
        description="This demo person has no recorded detection events."
      />
    )
  }

  return (
    <div className="space-y-4">
      <div className="rounded-lg border border-slate-200 bg-slate-50 px-3.5 py-2.5 text-xs text-slate-600 flex flex-wrap items-center justify-between gap-2">
        <span>
          Chronological observation log only — no route or next-camera prediction is performed. A score is not a
          probability; human review is required.
        </span>
        <DemoBadge />
      </div>

      <ol className="relative border-l-2 border-slate-200 ml-3 space-y-4 pl-6">
        {items.map((item) => {
          if (item.type === 'gap') {
            return (
              <li
                key={item.id}
                data-testid="timeline-gap"
                className="relative rounded-xl border border-dashed border-amber-300 bg-amber-50/70 p-3.5"
              >
                <span className="absolute -left-[33px] top-4 flex h-4 w-4 items-center justify-center rounded-full border-2 border-amber-500 bg-white">
                  <HelpCircle className="h-2.5 w-2.5 text-amber-600" />
                </span>
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex items-center gap-2">
                    <span className="rounded bg-amber-200/80 px-2 py-0.5 text-xs font-bold uppercase tracking-wide text-amber-950">
                      Unknown
                    </span>
                    <span className="text-xs font-medium text-amber-900">Unobserved interval / location gap</span>
                  </div>
                  <span className="text-xs text-amber-800">{item.reason}</span>
                </div>
              </li>
            )
          }

          return (
            <li
              key={item.id}
              data-testid="timeline-event"
              className={`relative rounded-xl border p-4 shadow-sm ${
                item.isFirstConfirmed || item.isLastConfirmed
                  ? 'border-sky-300 bg-sky-50/40'
                  : 'border-slate-200 bg-white'
              }`}
            >
              <span
                className={`absolute -left-[33px] top-5 h-4 w-4 rounded-full border-2 border-white ${
                  item.review_status === 'verified'
                    ? 'bg-emerald-500'
                    : item.review_status === 'rejected'
                      ? 'bg-red-500'
                      : 'bg-amber-500'
                }`}
              />

              <div className="flex flex-wrap items-start justify-between gap-2">
                <div>
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="inline-flex items-center gap-1 text-sm font-semibold text-slate-900">
                      <Camera className="h-4 w-4 text-slate-500" />
                      {item.camera_id} — {item.camera_name}
                    </span>
                    {item.isFirstConfirmed && (
                      <span className="rounded-full bg-emerald-600 px-2.5 py-0.5 text-[11px] font-semibold text-white">
                        First Confirmed Detection
                      </span>
                    )}
                    {item.isLastConfirmed && (
                      <span className="rounded-full bg-sky-700 px-2.5 py-0.5 text-[11px] font-semibold text-white">
                        Last Confirmed Detection
                      </span>
                    )}
                  </div>

                  <p className="mt-1 flex items-center gap-1.5 text-xs text-slate-600">
                    <MapPin className="h-3.5 w-3.5 text-slate-400" />
                    {formatCameraLocation(item)}
                  </p>
                </div>

                <div className="flex flex-wrap items-center gap-2">
                  <span className="rounded bg-slate-100 px-2 py-0.5 text-xs font-mono font-semibold text-slate-700">
                    Score: {item.demo_score.toFixed(2)} (demo)
                  </span>
                  <StatusBadge status={item.review_status} />
                </div>
              </div>

              <div className="mt-2 flex flex-wrap items-center justify-between gap-2 text-xs text-slate-500">
                <span className="inline-flex items-center gap-1">
                  <Clock className="h-3.5 w-3.5" />
                  {formatDateTime(item.detected_at)}
                </span>
                <span>Event ID: {item.id}</span>
              </div>
            </li>
          )
        })}
      </ol>
    </div>
  )
}
