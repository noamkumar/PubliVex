import { Link } from 'react-router-dom'
import { ShieldAlert } from 'lucide-react'
import { useAuth } from '../hooks/useAuth'

export function AccessDeniedPage() {
  const { role } = useAuth()

  return (
    <div className="mx-auto max-w-lg rounded-2xl border border-red-200 bg-white p-8 text-center shadow-sm mt-8">
      <div className="mx-auto flex h-14 w-14 items-center justify-center rounded-full bg-red-100 text-red-600">
        <ShieldAlert className="h-7 w-7" />
      </div>
      <h2 className="mt-4 text-xl font-bold text-slate-900">Access denied</h2>
      <p className="mt-2 text-sm text-slate-600">
        Your current demo role (<span className="font-semibold uppercase">{role || 'unknown'}</span>) does not have
        permission to view this page. Administrator privileges are required.
      </p>
      <div className="mt-6">
        <Link
          to="/"
          className="inline-flex items-center justify-center rounded-lg bg-sky-600 px-4 py-2 text-sm font-semibold text-white hover:bg-sky-700"
        >
          Return to Dashboard
        </Link>
      </div>
    </div>
  )
}
