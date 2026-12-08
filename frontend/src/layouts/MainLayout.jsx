import { useEffect, useState } from 'react'
import { Outlet, useLocation } from 'react-router-dom'
import { PrototypeNotice } from '../components/PrototypeNotice'
import { Navbar } from '../components/Navbar'
import { Sidebar } from '../components/Sidebar'
import { useAuth } from '../hooks/useAuth'
import { NotificationsProvider } from '../hooks/useNotifications'
import { getDashboardSummary } from '../services/api'
import { applyTheme, getStoredTheme } from '../utils/theme'

const ROUTE_TITLES = {
  '/': 'Dashboard',
  '/mobile-camera': 'Mobile Camera',
  '/register': 'Face Registration',
  '/faces': 'Registered Faces',
  '/cameras': 'Camera Management',
  '/processing': 'Video Processing',
  '/history': 'Detection History',
  '/tracking': 'Tracking',
  '/alerts': 'Alerts',
  '/reports': 'Reports',
  '/settings': 'Settings',
}

export function MainLayout({ titleOverride = '' }) {
  const { user, deploymentMode, reviewPolicy, idleWarningSeconds, continueSession, logout } = useAuth()
  const [mobileOpen, setMobileOpen] = useState(false)
  const [calibration, setCalibration] = useState(null)
  const { pathname } = useLocation()
  const pageTitle = titleOverride || ROUTE_TITLES[pathname] || 'PubliVex'

  useEffect(() => {
    applyTheme(getStoredTheme())
  }, [])

  const shouldLoadCalibration = (deploymentMode === 'operational' || reviewPolicy !== 'off') && pathname !== '/'

  useEffect(() => {
    let cancelled = false
    const loadCalibration = async () => {
      try {
        const tz = Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC'
        const res = await getDashboardSummary(tz)
        if (!cancelled && res?.calibration) {
          setCalibration(res.calibration)
        }
      } catch {
        // Fallback to default uncalibrated prototype notice
      }
    }
    if (user && shouldLoadCalibration) {
      loadCalibration()
    }
    const handler = (ev) => {
      if (ev?.detail) {
        setCalibration(ev.detail)
      } else if (shouldLoadCalibration) {
        loadCalibration()
      }
    }
    window.addEventListener('publivex:calibration-updated', handler)
    return () => {
      cancelled = true
      window.removeEventListener('publivex:calibration-updated', handler)
    }
  }, [user, shouldLoadCalibration])

  return (
    <NotificationsProvider enabled={Boolean(user)}>
      <div className="min-h-screen flex bg-slate-50 text-slate-900">
        <Sidebar mobileOpen={mobileOpen} onClose={() => setMobileOpen(false)} />

        <div className="flex flex-1 flex-col min-w-0">
          {(deploymentMode === 'operational' || reviewPolicy !== 'off') && (
            <PrototypeNotice calibration={calibration} reviewPolicy={reviewPolicy} />
          )}
          <Navbar pageTitle={pageTitle} onOpenMobileMenu={() => setMobileOpen(true)} />
          {idleWarningSeconds !== null && (
            <div
              role="alert"
              data-testid="idle-timeout-warning"
              className="border-b border-amber-300 bg-amber-50 px-4 py-2 text-xs text-amber-950 flex flex-wrap items-center justify-between gap-2"
            >
              <span className="font-semibold">
                Session expiring in {idleWarningSeconds}s due to inactivity.
              </span>
              <div className="flex items-center gap-2">
                <button
                  type="button"
                  onClick={continueSession}
                  className="rounded-md bg-sky-600 px-3 py-1 text-xs font-semibold text-white hover:bg-sky-700"
                >
                  Continue Session
                </button>
                <button
                  type="button"
                  onClick={logout}
                  className="rounded-md border border-slate-300 bg-white px-3 py-1 text-xs font-semibold text-slate-700 hover:bg-slate-50"
                >
                  Sign Out
                </button>
              </div>
            </div>
          )}
          <main className="flex-1 p-4 sm:p-6 max-w-7xl w-full mx-auto">
            <Outlet />
          </main>
        </div>
      </div>
    </NotificationsProvider>
  )
}
