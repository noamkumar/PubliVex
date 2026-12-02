import { AlertTriangle, Bug } from 'lucide-react'
import { useToast } from '../hooks/useToast'

export function DemoBanner() {
  const { errorSimEnabled, toggleSimulateError } = useToast()

  return (
    <div
      role="region"
      aria-label="Demo mode notice"
      className="bg-amber-500 text-slate-950 px-4 py-2 text-xs sm:text-sm font-semibold border-b border-amber-600/40 flex flex-wrap items-center justify-between gap-2"
    >
      <div className="flex items-center gap-2">
        <AlertTriangle className="h-4 w-4 shrink-0" />
        <span>
          Camera registry, mobile streaming, face enrollment, video ingestion, face matching, within-camera tracking,
          sighting timeline and SQLite/storage retention & erasure are real (Phases 2-8). Alerts and reports are still
          DEMO data. Matches are candidates that need human review.
        </span>
      </div>
      <button
        type="button"
        onClick={() => toggleSimulateError()}
        className={`inline-flex items-center gap-1.5 rounded px-2.5 py-0.5 text-xs font-medium border transition-colors ${
          errorSimEnabled
            ? 'bg-red-700 text-white border-red-800 hover:bg-red-800'
            : 'bg-amber-950/15 text-slate-950 border-amber-900/30 hover:bg-amber-950/25'
        }`}
        title="Developer toggle to test error states across demo pages"
      >
        <Bug className="h-3.5 w-3.5" />
        {errorSimEnabled ? 'Error Sim: ON' : 'Simulate API Error'}
      </button>
    </div>
  )
}
