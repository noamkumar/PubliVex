import { useCallback, useMemo, useState } from 'react'
import { CheckCircle2, AlertCircle, Info, X } from 'lucide-react'
import { ToastContext } from './toastContextObject'
import { getSimulateError, setSimulateError } from '../services/api'

export function ToastProvider({ children }) {
  const [toasts, setToasts] = useState([])
  const [errorSimEnabled, setErrorSimEnabled] = useState(() => getSimulateError())

  const dismissToast = useCallback((id) => {
    setToasts((prev) => prev.filter((t) => t.id !== id))
  }, [])

  const addToast = useCallback(
    (message, type = 'success', duration = 4000) => {
      const id = `${Date.now()}-${Math.random().toString(36).slice(2, 7)}`
      setToasts((prev) => [...prev, { id, message, type }])
      if (duration > 0) {
        setTimeout(() => {
          dismissToast(id)
        }, duration)
      }
      return id
    },
    [dismissToast],
  )

  const toggleSimulateError = useCallback(
    (nextValue) => {
      const resolved = typeof nextValue === 'boolean' ? nextValue : !errorSimEnabled
      setSimulateError(resolved)
      setErrorSimEnabled(resolved)
    },
    [errorSimEnabled],
  )

  const value = useMemo(
    () => ({
      addToast,
      dismissToast,
      errorSimEnabled,
      toggleSimulateError,
    }),
    [addToast, dismissToast, errorSimEnabled, toggleSimulateError],
  )

  return (
    <ToastContext.Provider value={value}>
      {children}
      <div
        aria-live="polite"
        className="fixed bottom-4 right-4 z-50 flex max-w-sm flex-col gap-2 pointer-events-none"
      >
        {toasts.map((toast) => {
          const styles =
            toast.type === 'error'
              ? 'border-red-300 bg-red-50 text-red-900'
              : toast.type === 'info'
                ? 'border-sky-300 bg-sky-50 text-sky-900'
                : 'border-emerald-300 bg-emerald-50 text-emerald-900'
          const Icon = toast.type === 'error' ? AlertCircle : toast.type === 'info' ? Info : CheckCircle2

          return (
            <div
              key={toast.id}
              role="status"
              className={`pointer-events-auto flex items-start gap-2.5 rounded-lg border px-4 py-3 shadow-lg text-sm font-medium ${styles}`}
            >
              <Icon className="h-4 w-4 shrink-0 mt-0.5" />
              <span className="flex-1">{toast.message}</span>
              <button
                type="button"
                onClick={() => dismissToast(toast.id)}
                aria-label="Dismiss notification"
                className="opacity-70 hover:opacity-100"
              >
                <X className="h-4 w-4" />
              </button>
            </div>
          )
        })}
      </div>
    </ToastContext.Provider>
  )
}
