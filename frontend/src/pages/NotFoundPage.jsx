import { Link } from 'react-router-dom'
import { FileQuestion } from 'lucide-react'
import { PrototypeNotice } from '../components/PrototypeNotice'
import { useAuth } from '../hooks/useAuth'

export function NotFoundPage() {
  const { isAuthenticated } = useAuth()

  return (
    <div className="min-h-screen flex flex-col bg-slate-50">
      <PrototypeNotice />
      <div className="flex flex-1 items-center justify-center p-4">
        <div className="w-full max-w-md rounded-2xl border border-slate-200 bg-white p-8 text-center shadow-sm">
          <div className="mx-auto flex h-14 w-14 items-center justify-center rounded-full bg-slate-100 text-slate-600">
            <FileQuestion className="h-7 w-7" />
          </div>
          <h1 className="mt-4 text-2xl font-bold text-slate-900">Page not found</h1>
          <p className="mt-2 text-sm text-slate-600">
            The requested route does not exist in PubliVex Phase 1.
          </p>
          <div className="mt-6">
            <Link
              to={isAuthenticated ? '/' : '/login'}
              className="inline-flex items-center justify-center rounded-lg bg-sky-600 px-4 py-2 text-sm font-semibold text-white hover:bg-sky-700"
            >
              {isAuthenticated ? 'Back to Dashboard' : 'Go to Login'}
            </Link>
          </div>
        </div>
      </div>
    </div>
  )
}
