import { NavLink } from 'react-router-dom'
import {
  Activity,
  Bell,
  Camera,
  FileBarChart2,
  History,
  LayoutDashboard,
  MonitorPlay,
  Route as RouteIcon,
  Settings,
  ShieldCheck,
  Smartphone,
  UserPlus,
  Users,
  X,
} from 'lucide-react'
import { useAuth } from '../hooks/useAuth'

const NAV_ITEMS = [
  { to: '/', label: 'Dashboard', icon: LayoutDashboard, roles: ['admin', 'operator'] },
  { to: '/monitoring', label: 'Live Monitoring', icon: MonitorPlay, roles: ['admin', 'operator'] },
  { to: '/processing', label: 'Video Processing', icon: Activity, roles: ['admin', 'operator'] },
  { to: '/mobile-camera', label: 'Mobile Camera', icon: Smartphone, roles: ['admin', 'operator'] },
  { to: '/register', label: 'Face Registration', icon: UserPlus, roles: ['admin', 'operator'] },
  { to: '/faces', label: 'Registered Faces', icon: Users, roles: ['admin', 'operator'] },
  { to: '/cameras', label: 'Camera Management', icon: Camera, roles: ['admin'] },
  { to: '/history', label: 'Detection History', icon: History, roles: ['admin', 'operator'] },
  { to: '/tracking', label: 'Tracking', icon: RouteIcon, roles: ['admin', 'operator'] },
  { to: '/alerts', label: 'Alerts', icon: Bell, roles: ['admin', 'operator'] },
  { to: '/reports', label: 'Reports', icon: FileBarChart2, roles: ['admin', 'operator'] },
  { to: '/settings', label: 'Settings', icon: Settings, roles: ['admin'] },
]

export function Sidebar({ mobileOpen = false, onClose }) {
  const { role } = useAuth()
  const allowedItems = NAV_ITEMS.filter((item) => item.roles.includes(role))

  const navContent = (
    <div className="flex h-full flex-col bg-slate-900 text-slate-100 w-64 shrink-0">
      <div className="flex items-center justify-between border-b border-slate-800 px-4 py-4">
        <div className="flex items-center gap-2.5">
          <div className="flex h-9 w-9 items-center justify-center rounded-lg bg-sky-600 text-white">
            <ShieldCheck className="h-5 w-5" />
          </div>
          <div>
            <p className="text-base font-bold tracking-tight text-white">PubliVex</p>
            <p className="text-[11px] font-medium text-amber-400 uppercase tracking-wider">Phase 8 Active</p>
          </div>
        </div>
        {onClose && (
          <button
            type="button"
            onClick={onClose}
            aria-label="Close navigation menu"
            className="rounded-lg p-1 text-slate-400 hover:bg-slate-800 hover:text-white lg:hidden"
          >
            <X className="h-5 w-5" />
          </button>
        )}
      </div>

      <nav aria-label="Main navigation" className="flex-1 overflow-y-auto px-3 py-4 space-y-1">
        {allowedItems.map((item) => {
          const Icon = item.icon
          return (
            <NavLink
              key={item.to}
              to={item.to}
              end={item.to === '/'}
              onClick={onClose}
              className={({ isActive }) =>
                `flex items-center gap-3 rounded-lg px-3 py-2 text-sm font-medium transition-colors ${
                  isActive
                    ? 'bg-sky-600 text-white shadow-sm'
                    : 'text-slate-300 hover:bg-slate-800 hover:text-white'
                }`
              }
            >
              <Icon className="h-4 w-4 shrink-0" />
              <span>{item.label}</span>
            </NavLink>
          )
        })}
      </nav>

      <div className="border-t border-slate-800 px-4 py-3 text-xs text-slate-400">
        <p className="font-semibold text-slate-300">Phase 8 Scope</p>
        <p className="mt-0.5 leading-relaxed">
          Camera registry, mobile streaming, face enrollment, video ingestion, face matching, within-camera tracking,
          sighting timeline and persistent SQLite storage/retention are active. Alerts and reports are still DEMO.
        </p>
      </div>
    </div>
  )

  return (
    <>
      {/* Desktop sidebar */}
      <aside className="hidden lg:flex lg:shrink-0">{navContent}</aside>

      {/* Mobile overlay drawer */}
      {mobileOpen && (
        <div className="fixed inset-0 z-40 flex lg:hidden">
          <div className="fixed inset-0 bg-slate-950/60" onClick={onClose} aria-hidden="true" />
          <div className="relative z-50 flex h-full">{navContent}</div>
        </div>
      )}
    </>
  )
}
