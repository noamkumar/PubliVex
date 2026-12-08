import { useState } from 'react'
import { useLocation, useNavigate } from 'react-router-dom'
import { KeyRound, LogOut, ShieldCheck } from 'lucide-react'
import { FormField } from '../components/FormField'
import { useAuth } from '../hooks/useAuth'
import { useToast } from '../hooks/useToast'
import { resolveSafeRedirectTarget } from '../utils/validators'

function utf8ByteLength(str) {
  try {
    return new TextEncoder().encode(str || '').length
  } catch {
    return (str || '').length
  }
}

export function ChangePasswordPage() {
  const { user, changePassword, logout } = useAuth()
  const { addToast } = useToast()
  const navigate = useNavigate()
  const location = useLocation()
  const returnTarget = resolveSafeRedirectTarget(location.state?.from, '/')

  const [currentPassword, setCurrentPassword] = useState('')
  const [newPassword, setNewPassword] = useState('')
  const [confirmPassword, setConfirmPassword] = useState('')
  const [error, setError] = useState('')
  const [submitting, setSubmitting] = useState(false)

  const newBytes = utf8ByteLength(newPassword)
  const checks = {
    minLen: newPassword.length >= 12,
    maxBytes: newBytes <= 72,
    upper: /[A-Z]/.test(newPassword),
    lower: /[a-z]/.test(newPassword),
    digit: /[0-9]/.test(newPassword),
    matches: Boolean(newPassword) && newPassword === confirmPassword,
  }
  const allValid =
    Boolean(currentPassword) &&
    checks.minLen &&
    checks.maxBytes &&
    checks.upper &&
    checks.lower &&
    checks.digit &&
    checks.matches

  const handleSubmit = async (e) => {
    e.preventDefault()
    setError('')
    if (!allValid) {
      setError('Satisfy all password policy requirements before submitting.')
      return
    }
    setSubmitting(true)
    try {
      await changePassword(currentPassword, newPassword)
      addToast('Password updated. Active session unlocked.', 'success')
      navigate(returnTarget, { replace: true })
    } catch (err) {
      setError(err?.message || 'Failed to update password.')
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <div className="min-h-screen flex items-center justify-center bg-slate-100 p-4">
      <div className="w-full max-w-md rounded-2xl border border-slate-200 bg-white p-6 shadow-lg space-y-5">
        <div className="flex items-start justify-between gap-3">
          <div className="flex items-center gap-2.5">
            <div className="flex h-10 w-10 items-center justify-center rounded-xl bg-amber-600 text-white">
              <KeyRound className="h-5 w-5" />
            </div>
            <div>
              <h1 className="text-lg font-bold text-slate-900">Change Required Password</h1>
              <p className="text-xs text-slate-600">
                Account <strong className="font-mono">{user?.username}</strong> must set a personal password before
                continuing.
              </p>
            </div>
          </div>
          <button
            type="button"
            onClick={() => {
              logout()
              navigate('/login', { replace: true })
            }}
            className="inline-flex items-center gap-1 rounded-lg border border-slate-300 px-2.5 py-1 text-xs font-medium text-slate-700 hover:bg-slate-50"
          >
            <LogOut className="h-3.5 w-3.5" />
            Sign Out
          </button>
        </div>

        <form onSubmit={handleSubmit} noValidate className="space-y-4">
          <FormField id="cp-current" label="Current Password" required>
            <input
              id="cp-current"
              type="password"
              autoComplete="current-password"
              value={currentPassword}
              onChange={(e) => setCurrentPassword(e.target.value)}
              className="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm focus:border-sky-500 focus:outline-none"
            />
          </FormField>

          <FormField id="cp-new" label="New Password" required>
            <input
              id="cp-new"
              type="password"
              autoComplete="new-password"
              value={newPassword}
              onChange={(e) => setNewPassword(e.target.value)}
              className="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm focus:border-sky-500 focus:outline-none"
            />
          </FormField>

          <FormField id="cp-confirm" label="Confirm New Password" required>
            <input
              id="cp-confirm"
              type="password"
              autoComplete="new-password"
              value={confirmPassword}
              onChange={(e) => setConfirmPassword(e.target.value)}
              className="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm focus:border-sky-500 focus:outline-none"
            />
          </FormField>

          <ul className="rounded-lg border border-slate-200 bg-slate-50 p-3 text-xs space-y-1 text-slate-700">
            <li className={checks.minLen ? 'text-emerald-700 font-medium' : ''}>
              {checks.minLen ? '✓' : '•'} Minimum 12 characters
            </li>
            <li className={checks.maxBytes ? 'text-emerald-700 font-medium' : 'text-red-600 font-medium'}>
              {checks.maxBytes ? '✓' : '✕'} Maximum 72 UTF-8 bytes ({newBytes}/72 bytes)
            </li>
            <li className={checks.upper && checks.lower && checks.digit ? 'text-emerald-700 font-medium' : ''}>
              {checks.upper && checks.lower && checks.digit ? '✓' : '•'} Contains uppercase, lowercase, and digit
            </li>
            <li className={checks.matches ? 'text-emerald-700 font-medium' : ''}>
              {checks.matches ? '✓' : '•'} Confirmation matches
            </li>
          </ul>

          {error && (
            <div role="alert" className="rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-700">
              {error}
            </div>
          )}

          <button
            type="submit"
            disabled={!allValid || submitting}
            className="w-full inline-flex items-center justify-center gap-2 rounded-lg bg-sky-600 px-4 py-2.5 text-sm font-semibold text-white hover:bg-sky-700 disabled:opacity-50"
          >
            <ShieldCheck className="h-4 w-4" />
            {submitting ? 'Updating password...' : 'Save New Password'}
          </button>
        </form>
      </div>
    </div>
  )
}
