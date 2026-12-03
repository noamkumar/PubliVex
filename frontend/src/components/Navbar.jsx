import { useEffect, useRef, useState } from 'react'
import {
  Bell,
  BellOff,
  LogOut,
  Menu,
  UserCircle2,
  Volume2,
  VolumeX,
  Wifi,
  WifiOff,
} from 'lucide-react'
import { Link, useNavigate } from 'react-router-dom'
import { useAuth } from '../hooks/useAuth'
import { useNotifications } from '../hooks/useNotifications'
import { formatDateTime } from '../utils/formatters'

export function Navbar({ pageTitle, onOpenMobileMenu }) {
  const { user, role, deploymentMode, authorizationSummary, logout } = useAuth()
  const navigate = useNavigate()
  const {
    summary,
    latestAlerts,
    wsConnected,
    soundEnabled,
    setSoundEnabled,
    desktopEnabled,
    desktopPermission,
    toggleDesktopNotifications,
  } = useNotifications()

  const [bellOpen, setBellOpen] = useState(false)
  const dropdownRef = useRef(null)

  useEffect(() => {
    if (!bellOpen) return undefined
    const handleOutside = (ev) => {
      if (dropdownRef.current && !dropdownRef.current.contains(ev.target)) {
        setBellOpen(false)
      }
    }
    document.addEventListener('mousedown', handleOutside)
    return () => document.removeEventListener('mousedown', handleOutside)
  }, [bellOpen])

  const handleLogout = () => {
    navigate('/login', { replace: true, state: null })
    logout()
  }

  const openCount = Number(summary?.open_total || 0)
  const elevatedCount = Number(summary?.elevated_open || 0)
  const hasElevated = elevatedCount > 0

  return (
    <header className="sticky top-0 z-30 border-b border-slate-200 bg-white px-4 py-3 sm:px-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-3">
          <button
            type="button"
            onClick={onOpenMobileMenu}
            aria-label="Open navigation menu"
            className="rounded-lg border border-slate-300 p-2 text-slate-600 hover:bg-slate-100 lg:hidden"
          >
            <Menu className="h-5 w-5" />
          </button>
          <div className="flex flex-wrap items-center gap-2.5">
            <h1 className="text-lg sm:text-xl font-bold text-slate-900">{pageTitle}</h1>
            {deploymentMode === 'operational' && (
              <span
                data-testid="operational-mode-chip"
                className={`inline-flex items-center gap-1 rounded-full border px-2.5 py-0.5 text-[11px] font-bold uppercase ${
                  authorizationSummary?.expiring_soon
                    ? 'border-amber-300 bg-amber-50 text-amber-900'
                    : authorizationSummary?.active_facility_count > 0
                      ? 'border-emerald-200 bg-emerald-50 text-emerald-800'
                      : 'border-red-200 bg-red-50 text-red-800'
                }`}
                title={
                  authorizationSummary?.active_authorization_ref
                    ? `Active legal authorization: ${authorizationSummary.active_authorization_ref}`
                    : 'No active facility authorization record'
                }
              >
                Operational
                {authorizationSummary?.active_facility_count > 0
                  ? ` (${authorizationSummary.active_facility_count} auth)`
                  : ' (No auth)'}
              </span>
            )}
          </div>
        </div>

        <div className="flex items-center gap-3">
          {/* Notification Bell & Controls */}
          <div className="relative" ref={dropdownRef}>
            <button
              type="button"
              data-testid="notifications-bell-button"
              onClick={() => setBellOpen((prev) => !prev)}
              aria-label={`Notifications (${openCount} open)`}
              aria-expanded={bellOpen}
              className={`relative inline-flex items-center gap-1.5 rounded-lg border px-2.5 py-1.5 text-xs font-semibold transition-colors ${
                hasElevated
                  ? 'border-red-300 bg-red-50 text-red-900 hover:bg-red-100'
                  : openCount > 0
                    ? 'border-amber-300 bg-amber-50 text-amber-900 hover:bg-amber-100'
                    : 'border-slate-300 bg-white text-slate-700 hover:bg-slate-100'
              }`}
            >
              <Bell className={`h-4 w-4 ${hasElevated ? 'text-red-700' : ''}`} />
              <span data-testid="notifications-open-count" className="font-mono">
                {openCount}
              </span>
              {hasElevated && (
                <span
                  data-testid="notifications-elevated-indicator"
                  className="inline-flex h-2 w-2 rounded-full bg-red-600"
                  title={`${elevatedCount} elevated priority open`}
                />
              )}
            </button>

            {bellOpen && (
              <div
                data-testid="notifications-dropdown"
                className="absolute right-0 mt-2 w-80 sm:w-96 rounded-xl border border-slate-200 bg-white shadow-xl z-50 overflow-hidden"
              >
                <div className="flex items-center justify-between border-b border-slate-100 bg-slate-50 px-3.5 py-2.5">
                  <div>
                    <p className="text-xs font-bold text-slate-900">Live Alerts</p>
                    <p className="text-[11px] text-slate-500">
                      {openCount} open ({elevatedCount} elevated) • {Number(summary?.acknowledged_total || 0)} acknowledged
                    </p>
                  </div>
                  <span
                    className={`inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-[10px] font-semibold ${
                      wsConnected
                        ? 'border-emerald-200 bg-emerald-50 text-emerald-800'
                        : 'border-slate-200 bg-slate-100 text-slate-600'
                    }`}
                  >
                    {wsConnected ? <Wifi className="h-3 w-3" /> : <WifiOff className="h-3 w-3" />}
                    {wsConnected ? 'WS Live' : 'WS Offline'}
                  </span>
                </div>

                {/* Opt-in Sound & Desktop notification toggles */}
                <div className="border-b border-slate-100 px-3.5 py-2 space-y-1.5 bg-white text-xs">
                  <div className="flex items-center justify-between">
                    <label htmlFor="notify-sound-toggle" className="flex items-center gap-1.5 text-slate-700 cursor-pointer">
                      {soundEnabled ? <Volume2 className="h-3.5 w-3.5 text-sky-600" /> : <VolumeX className="h-3.5 w-3.5 text-slate-400" />}
                      <span>Subtle alert sound</span>
                    </label>
                    <input
                      id="notify-sound-toggle"
                      type="checkbox"
                      checked={soundEnabled}
                      onChange={(e) => setSoundEnabled(e.target.checked)}
                      className="h-4 w-4 rounded border-slate-300 text-sky-600"
                    />
                  </div>

                  <div className="flex items-center justify-between">
                    <label htmlFor="notify-desktop-toggle" className="flex items-center gap-1.5 text-slate-700 cursor-pointer">
                      {desktopEnabled ? <Bell className="h-3.5 w-3.5 text-sky-600" /> : <BellOff className="h-3.5 w-3.5 text-slate-400" />}
                      <span>Browser desktop alerts (generic)</span>
                    </label>
                    <input
                      id="notify-desktop-toggle"
                      type="checkbox"
                      checked={desktopEnabled}
                      disabled={desktopPermission === 'denied' || desktopPermission === 'unsupported'}
                      onChange={(e) => toggleDesktopNotifications(e.target.checked)}
                      className="h-4 w-4 rounded border-slate-300 text-sky-600 disabled:opacity-40"
                    />
                  </div>

                  {desktopPermission === 'denied' && (
                    <p data-testid="desktop-notify-blocked-warning" className="text-[11px] text-red-700 bg-red-50 rounded px-2 py-1">
                      Browser notification permission is blocked. Enable notifications in browser site settings to use desktop alerts.
                    </p>
                  )}
                </div>

                <div className="max-h-64 overflow-y-auto divide-y divide-slate-100">
                  {latestAlerts.length === 0 ? (
                    <p className="px-3.5 py-5 text-center text-xs text-slate-500">
                      No new live alert messages in this session yet.
                    </p>
                  ) : (
                    latestAlerts.slice(0, 10).map((item, idx) => (
                      <div key={item.id || `${item.alert_type}-${idx}`} className="px-3.5 py-2.5 text-xs space-y-0.5 hover:bg-slate-50">
                        <div className="flex items-center justify-between gap-2">
                          <span className="font-semibold text-slate-900">
                            {item.alert_type === 'camera_offline' ? 'Camera Offline Alert' : 'Potential Match Alert'}
                          </span>
                          <span
                            className={`rounded-full px-1.5 py-0.5 text-[10px] font-bold uppercase ${
                              item.priority === 'elevated'
                                ? 'bg-red-100 text-red-800'
                                : 'bg-slate-100 text-slate-700'
                            }`}
                          >
                            {item.priority || 'normal'}
                          </span>
                        </div>
                        <p className="text-[11px] text-slate-600 truncate">
                          {item.camera_code || 'Camera'}{item.location_path ? ` • ${item.location_path}` : ''}
                        </p>
                        <p className="text-[10px] text-slate-400">
                          {item.created_at_local || (item.created_at ? formatDateTime(item.created_at) : '')}
                        </p>
                      </div>
                    ))
                  )}
                </div>

                <div className="border-t border-slate-100 bg-slate-50 px-3.5 py-2 flex justify-end">
                  <Link
                    to="/alerts"
                    onClick={() => setBellOpen(false)}
                    className="text-xs font-semibold text-sky-700 hover:underline"
                  >
                    Open Alerts Queue
                  </Link>
                </div>
              </div>
            )}
          </div>

          <div className="hidden sm:flex items-center gap-2 text-xs text-slate-600">
            <UserCircle2 className="h-4 w-4 text-slate-400" />
            <span className="font-medium text-slate-800">{user?.displayName || user?.username}</span>
          </div>

          <span
            data-testid="navbar-role-badge"
            className={`inline-flex items-center rounded-full border px-2.5 py-0.5 text-xs font-bold uppercase tracking-wide ${
              role === 'admin'
                ? 'border-purple-200 bg-purple-50 text-purple-800'
                : 'border-sky-200 bg-sky-50 text-sky-800'
            }`}
          >
            {role}
          </span>

          <button
            type="button"
            onClick={handleLogout}
            className="inline-flex items-center gap-1.5 rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-xs sm:text-sm font-medium text-slate-700 hover:bg-slate-100 transition-colors"
          >
            <LogOut className="h-4 w-4" />
            <span>Logout</span>
          </button>
        </div>
      </div>
    </header>
  )
}
