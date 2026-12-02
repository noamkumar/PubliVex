import { useState } from 'react'
import { Outlet, useLocation } from 'react-router-dom'
import { DemoBanner } from '../components/DemoBanner'
import { Navbar } from '../components/Navbar'
import { Sidebar } from '../components/Sidebar'

const ROUTE_TITLES = {
  '/': 'Dashboard',
  '/monitoring': 'Live Monitoring',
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

const REAL_ONLY_ROUTES = new Set([
  '/cameras',
  '/mobile-camera',
  '/register',
  '/faces',
  '/processing',
  '/history',
  '/tracking',
])

export function MainLayout({ titleOverride = '' }) {
  const [mobileOpen, setMobileOpen] = useState(false)
  const { pathname } = useLocation()
  const pageTitle = titleOverride || ROUTE_TITLES[pathname] || 'PubliVex'
  const showDemoBadge = !REAL_ONLY_ROUTES.has(pathname)

  return (
    <div className="min-h-screen flex bg-slate-50 text-slate-900">
      <Sidebar mobileOpen={mobileOpen} onClose={() => setMobileOpen(false)} />

      <div className="flex flex-1 flex-col min-w-0">
        <DemoBanner />
        <Navbar pageTitle={pageTitle} showDemoBadge={showDemoBadge} onOpenMobileMenu={() => setMobileOpen(true)} />
        <main className="flex-1 p-4 sm:p-6 max-w-7xl w-full mx-auto">
          <Outlet />
        </main>
      </div>
    </div>
  )
}
