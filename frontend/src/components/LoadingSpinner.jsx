import { Loader2 } from 'lucide-react'

export function LoadingSpinner({ label = 'Loading...', variant = 'skeleton' }) {
  return (
    <div
      role="status"
      aria-label={label}
      className="rounded-xl border border-slate-200 bg-white p-5 text-slate-600 shadow-sm space-y-4"
    >
      <div className="flex items-center justify-center gap-2.5">
        <Loader2 className="h-5 w-5 animate-spin text-sky-500 shrink-0" />
        <p className="text-sm font-medium">{label}</p>
      </div>
      {variant === 'skeleton' && (
        <div className="space-y-3 pt-1" aria-hidden="true">
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <div className="h-24 rounded-lg bg-slate-100 animate-pulse" />
            <div className="h-24 rounded-lg bg-slate-100 animate-pulse" />
          </div>
          <div className="h-10 rounded-lg bg-slate-100 animate-pulse" />
          <div className="h-10 w-5/6 rounded-lg bg-slate-100 animate-pulse" />
        </div>
      )}
    </div>
  )
}
