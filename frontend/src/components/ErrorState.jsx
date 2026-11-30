import { AlertOctagon, RefreshCw } from 'lucide-react'

export function ErrorState({
  title = 'Unable to load demo data',
  message = 'An unexpected error occurred.',
  onRetry = null,
}) {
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
      {onRetry && (
        <button
          type="button"
          onClick={onRetry}
          className="mt-4 inline-flex items-center gap-1.5 rounded-lg bg-red-600 px-3.5 py-2 text-xs font-semibold text-white hover:bg-red-700 transition-colors"
        >
          <RefreshCw className="h-3.5 w-3.5" />
          Retry
        </button>
      )}
    </div>
  )
}
