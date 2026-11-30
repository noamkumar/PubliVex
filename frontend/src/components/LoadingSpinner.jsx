import { Loader2 } from 'lucide-react'

export function LoadingSpinner({ label = 'Loading demo data...' }) {
  return (
    <div
      role="status"
      className="flex flex-col items-center justify-center gap-3 rounded-xl border border-slate-200 bg-white p-10 text-slate-600"
    >
      <Loader2 className="h-7 w-7 animate-spin text-sky-600" />
      <p className="text-sm font-medium">{label}</p>
    </div>
  )
}
