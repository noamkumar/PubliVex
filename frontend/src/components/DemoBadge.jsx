import { FlaskConical } from 'lucide-react'

export function DemoBadge({ label = 'DEMO DATA', className = '' }) {
  return (
    <span
      className={`inline-flex items-center gap-1 rounded-full border border-amber-300 bg-amber-50 px-2 py-0.5 text-[11px] font-semibold uppercase tracking-wide text-amber-800 ${className}`}
    >
      <FlaskConical className="h-3 w-3 shrink-0" />
      {label}
    </span>
  )
}
