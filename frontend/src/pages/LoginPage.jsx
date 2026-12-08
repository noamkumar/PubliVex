import { useEffect, useState } from 'react'
import { Navigate, useLocation, useNavigate } from 'react-router-dom'
import { AlertTriangle, Lock, ShieldCheck, User } from 'lucide-react'
import { PrototypeNotice } from '../components/PrototypeNotice'
import { FormField } from '../components/FormField'
import { useAuth } from '../hooks/useAuth'
import { useToast } from '../hooks/useToast'
import { getSystemHealth } from '../services/api'
import { resolveSafeRedirectTarget, validateLoginForm } from '../utils/validators'

const DEMO_BANNER_TEXT =
  'DEMONSTRATION MODE - use only with consenting participants. Names shown are machine matches.'

export function LoginPage() {
  const { isAuthenticated, mustChangePassword, login } = useAuth()
  const { addToast } = useToast()
  const navigate = useNavigate()
  const location = useLocation()

  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [touched, setTouched] = useState({ username: false, password: false })
  const [submitError, setSubmitError] = useState('')
  const [lockoutSeconds, setLockoutSeconds] = useState(0)
  const [submitting, setSubmitting] = useState(false)
  const [deploymentMode, setDeploymentMode] = useState('demo')
  const [reviewPolicy, setReviewPolicy] = useState('required')
  const [demoBannerText, setDemoBannerText] = useState(DEMO_BANNER_TEXT)

  useEffect(() => {
    let active = true
    if (typeof getSystemHealth === 'function') {
      Promise.resolve(getSystemHealth())
        .then((res) => {
          if (active && res?.deployment_mode) {
            setDeploymentMode(res.deployment_mode)
          }
          if (active && res?.review_policy) {
            setReviewPolicy(res.review_policy)
          }
          if (active && res?.demo_banner_text) {
            setDemoBannerText(res.demo_banner_text)
          }
        })
        .catch(() => {})
    }
    return () => {
      active = false
    }
  }, [])

  useEffect(() => {
    if (lockoutSeconds <= 0) return undefined
    const timer = setInterval(() => {
      setLockoutSeconds((s) => (s > 1 ? s - 1 : 0))
    }, 1000)
    return () => clearInterval(timer)
  }, [lockoutSeconds])

  const returnTarget = resolveSafeRedirectTarget(location.state?.from, '/')

  if (isAuthenticated) {
    if (mustChangePassword) {
      return <Navigate to="/change-password" state={{ from: returnTarget }} replace />
    }
    return <Navigate to={returnTarget} replace />
  }

  const errors = validateLoginForm({ username, password })
  const isValid = Object.keys(errors).length === 0

  const handleSubmit = async (e) => {
    e.preventDefault()
    setTouched({ username: true, password: true })
    setSubmitError('')
    if (!isValid) return

    setSubmitting(true)
    try {
      const user = await login(username, password)
      addToast(`Signed in as ${user.username} (${user.role})`, 'success')
      if (user?.must_change_password) {
        navigate('/change-password', { state: { from: returnTarget }, replace: true })
      } else {
        navigate(returnTarget, { replace: true })
      }
    } catch (err) {
      const retry = Number(err?.retryAfter || err?.fields?.retry_after_seconds || 0)
      if (err?.status === 429 && retry > 0) {
        setLockoutSeconds(retry)
        setSubmitError(`Too many failed attempts. Login temporarily locked. Retry in ${retry}s.`)
      } else {
        setSubmitError(err?.message || 'Authentication failed.')
      }
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <div className="min-h-screen flex flex-col bg-slate-100">
      {deploymentMode !== 'operational' ? (
        <div
          role="region"
          aria-label="Deployment mode banner"
          data-testid="demo-mode-banner"
          className="border-b border-amber-300 bg-amber-100 px-4 py-2 text-center text-xs sm:text-sm font-semibold text-amber-950"
        >
          {demoBannerText}
        </div>
      ) : (
        <div
          role="region"
          aria-label="Deployment mode indicator"
          data-testid="operational-mode-banner"
          className="border-b border-emerald-200 bg-emerald-50 px-4 py-1.5 text-center text-xs font-semibold text-emerald-900"
        >
          OPERATIONAL MODE — Authorized institutional access only
        </div>
      )}
      <PrototypeNotice reviewPolicy={reviewPolicy} />

      <div className="flex flex-1 items-center justify-center p-4">
        <div className="w-full max-w-md rounded-2xl border border-slate-200 bg-white p-6 sm:p-8 shadow-lg">
          <div className="flex items-center gap-2.5">
            <div className="flex h-10 w-10 items-center justify-center rounded-xl bg-sky-600 text-white">
              <ShieldCheck className="h-6 w-6" />
            </div>
            <div>
              <h1 className="text-xl font-bold text-slate-900">PubliVex</h1>
              <p className="text-xs text-slate-500">Public Safety Monitoring Console</p>
            </div>
          </div>

          <form onSubmit={handleSubmit} noValidate className="mt-6 space-y-4">
            <FormField
              id="login-username"
              label="Username"
              required
              error={touched.username ? errors.username : ''}
            >
              <div className="relative">
                <User className="h-4 w-4 text-slate-400 absolute left-3 top-1/2 -translate-y-1/2" />
                <input
                  id="login-username"
                  type="text"
                  autoComplete="username"
                  value={username}
                  onChange={(e) => {
                    setUsername(e.target.value)
                    setTouched((prev) => ({ ...prev, username: true }))
                    setSubmitError('')
                  }}
                  onBlur={() => setTouched((prev) => ({ ...prev, username: true }))}
                  placeholder="Enter username"
                  className="w-full rounded-lg border border-slate-300 bg-white pl-9 pr-3 py-2 text-sm text-slate-900 focus:border-sky-500 focus:outline-none focus:ring-2 focus:ring-sky-500/20"
                />
              </div>
            </FormField>

            <FormField
              id="login-password"
              label="Password"
              required
              error={touched.password ? errors.password : ''}
            >
              <div className="relative">
                <Lock className="h-4 w-4 text-slate-400 absolute left-3 top-1/2 -translate-y-1/2" />
                <input
                  id="login-password"
                  type="password"
                  autoComplete="current-password"
                  value={password}
                  onChange={(e) => {
                    setPassword(e.target.value)
                    setTouched((prev) => ({ ...prev, password: true }))
                    setSubmitError('')
                  }}
                  onBlur={() => setTouched((prev) => ({ ...prev, password: true }))}
                  placeholder="Enter password"
                  className="w-full rounded-lg border border-slate-300 bg-white pl-9 pr-3 py-2 text-sm text-slate-900 focus:border-sky-500 focus:outline-none focus:ring-2 focus:ring-sky-500/20"
                />
              </div>
            </FormField>

            {submitError && (
              <div role="alert" className="rounded-lg border border-red-200 bg-red-50 px-3.5 py-2.5 text-xs font-medium text-red-700 flex items-start gap-2">
                <AlertTriangle className="h-4 w-4 shrink-0 mt-0.5" />
                <span>
                  {lockoutSeconds > 0
                    ? `Too many failed attempts. Account temporarily locked. Retry in ${lockoutSeconds}s.`
                    : submitError}
                </span>
              </div>
            )}

            <button
              type="submit"
              disabled={!isValid || submitting || lockoutSeconds > 0}
              className="w-full rounded-lg bg-sky-600 px-4 py-2.5 text-sm font-semibold text-white hover:bg-sky-700 transition-colors disabled:cursor-not-allowed disabled:opacity-50"
            >
              {submitting ? 'Signing in...' : lockoutSeconds > 0 ? `Locked (${lockoutSeconds}s)` : 'Sign In'}
            </button>
          </form>
        </div>
      </div>
    </div>
  )
}
