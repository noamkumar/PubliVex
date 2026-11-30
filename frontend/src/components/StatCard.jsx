import { DemoBadge } from './DemoBadge'

export function StatCard({ title, value, subtitle, icon: Icon, showDemoBadge = true, accent = 'slate' }) {
  const accentMap = {
    slate: 'bg-slate-100 text-slate-700',
    sky: 'bg-sky-50 text-sky-700',
    emerald: 'bg-emerald-50 text-emerald-700',
    amber: 'bg-amber-50 text-amber-700',
    rose: 'bg-rose-50 text-rose-700',
  }

  return (
    <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm flex flex-col justify-between gap-3">
      <div className="flex items-start justify-between gap-2">
        <div>
          <p className="text-xs font-medium uppercase tracking-wider text-slate-500">{title}</p>
          <p className="mt-1 text-2xl font-bold text-slate-900">{value}</p>
        </div>
        {Icon && (
          <div className={`rounded-lg p-2 ${accentMap[accent] || accentMap.slate}`}>
            <Icon className="h-5 w-5" />
          </div>
        )}
      </div>
      <div className="flex items-center justify-between gap-2">
        <span className="text-xs text-slate-500">{subtitle || 'Sample dataset metrics'}</span>
        {showDemoBadge && <DemoBadge />}
      </div>
    </div>
  )
}
