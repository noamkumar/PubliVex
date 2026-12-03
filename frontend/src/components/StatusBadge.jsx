const STATUS_STYLES = {
  // Camera statuses
  configured: 'bg-sky-50 text-sky-800 border-sky-200',
  online: 'bg-emerald-50 text-emerald-800 border-emerald-200',
  connecting: 'bg-sky-100 text-sky-800 border-sky-300',
  reconnecting: 'bg-amber-100 text-amber-900 border-amber-300',
  offline: 'bg-amber-50 text-amber-800 border-amber-200',
  error: 'bg-red-50 text-red-800 border-red-200',
  disabled: 'bg-slate-100 text-slate-600 border-slate-300',

  // Placement statuses
  placed: 'bg-emerald-50 text-emerald-800 border-emerald-200',
  unplaced: 'bg-slate-100 text-slate-700 border-slate-300',
  stale: 'bg-amber-100 text-amber-900 border-amber-300',

  // Phase 5 processing statuses
  idle: 'bg-slate-100 text-slate-600 border-slate-300',
  off: 'bg-slate-100 text-slate-600 border-slate-300',
  idle_no_enrolled_faces: 'bg-amber-50 text-amber-800 border-amber-200',
  starting: 'bg-sky-100 text-sky-800 border-sky-300',
  running: 'bg-emerald-50 text-emerald-800 border-emerald-200',
  waiting_for_source: 'bg-amber-100 text-amber-900 border-amber-300',
  stopping: 'bg-amber-50 text-amber-800 border-amber-200',
  completed: 'bg-sky-50 text-sky-800 border-sky-200',
  completed_with_errors: 'bg-orange-100 text-orange-900 border-orange-300',
  failed: 'bg-red-100 text-red-800 border-red-300',
  stopped: 'bg-slate-100 text-slate-700 border-slate-300',

  // Review / verification statuses
  pending: 'bg-amber-50 text-amber-800 border-amber-200',
  verified: 'bg-emerald-50 text-emerald-800 border-emerald-200',
  rejected: 'bg-red-50 text-red-800 border-red-200',

  // Person / user statuses
  active: 'bg-emerald-50 text-emerald-800 border-emerald-200',
  inactive: 'bg-slate-100 text-slate-600 border-slate-300',

  // Enrollment statuses (Phase 4)
  enrolled: 'bg-emerald-50 text-emerald-800 border-emerald-200',
  not_enrolled: 'bg-amber-50 text-amber-800 border-amber-200',
  needs_reenrollment: 'bg-orange-50 text-orange-800 border-orange-200',
  'unknown (engine not loaded)': 'bg-sky-50 text-sky-800 border-sky-200',

  // Engine health statuses (Phase 4)
  ready: 'bg-emerald-50 text-emerald-800 border-emerald-200',
  not_loaded: 'bg-amber-50 text-amber-800 border-amber-200',
  loading: 'bg-sky-50 text-sky-800 border-sky-200',

  // Alert statuses & priorities (Phase 9)
  open: 'bg-rose-50 text-rose-800 border-rose-200',
  acknowledged: 'bg-sky-50 text-sky-800 border-sky-200',
  resolved: 'bg-emerald-50 text-emerald-800 border-emerald-200',
  normal: 'bg-slate-100 text-slate-700 border-slate-300',
  elevated: 'bg-amber-100 text-amber-900 border-amber-300',

  // Case types
  'missing child': 'bg-orange-50 text-orange-800 border-orange-200',
  criminal: 'bg-red-50 text-red-800 border-red-200',
  other: 'bg-slate-100 text-slate-700 border-slate-300',
}

export function StatusBadge({ status, label, className = '' }) {
  const key = String(status || '').toLowerCase()
  const style = STATUS_STYLES[key] || 'bg-slate-100 text-slate-700 border-slate-300'

  return (
    <span
      className={`inline-flex items-center rounded-full border px-2.5 py-0.5 text-xs font-semibold capitalize ${style} ${className}`}
    >
      {label || status}
    </span>
  )
}
