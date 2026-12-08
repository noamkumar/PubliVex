import { useState } from 'react'
import { AlertOctagon, ChevronDown, ChevronRight, RefreshCw } from 'lucide-react'

export function ErrorState({
  title = 'Unable to load data',
  message = 'An unexpected error occurred.',
  details = null,
  onRetry = null,
}) {
  const [showDetails, setShowDetails] = useState(false)
  const detailText =
    details === null || details === undefined || details === ''
      ? ''
      : typeof details === 'string'
        ? details
        : JSON.stringify(details, null, 2)

  return (
    <div
      role="alert"
      className="flex flex-col items-center justify-center rounded-xl border border-red-200 bg-red-50/70 px-6 py-8 text-center"
    >
      <div className="rounded-full bg-red-100 p-3 text-red-600">
        <AlertOctagon className="h-6 w-6" />
      </div>
      <h3 className="mt-3 text-sm font-semibold text-red-950">{title}</h3>
      <p className="mt-1 max-w-md text-xs sm:text-sm text-red-700">{message}</p>

      <div className="mt-4 flex flex-wrap items-center justify-center gap-2">
        {onRetry && (
          <button
            type="button"
            onClick={onRetry}
            className="inline-flex items-center gap-1.5 rounded-lg bg-red-600 px-3.5 py-2 text-xs font-semibold text-white hover:bg-red-700 transition-colors"
          >
            <RefreshCw className="h-3.5 w-3.5" />
            Retry
          </button>
        )}
        {detailText && (
          <button
            type="button"
            data-testid="error-details-toggle"
            aria-expanded={showDetails}
            onClick={() => setShowDetails((prev) => !prev)}
            className="inline-flex items-center gap-1 rounded-lg border border-red-300 bg-white px-3 py-2 text-xs font-medium text-red-900 hover:bg-red-100"
          >
            {showDetails ? <ChevronDown className="h-3.5 w-3.5" /> : <ChevronRight className="h-3.5 w-3.5" />}
            Technical details
          </button>
        )}
      </div>

      {showDetails && detailText && (
        <pre
          data-testid="error-details-body"
          className="mt-3 w-full max-w-xl overflow-x-auto rounded-lg border border-red-200 bg-slate-950 p-3 text-left font-mono text-[11px] text-red-200"
        >
          {detailText}
        </pre>
      )}
    </div>
  )
}
