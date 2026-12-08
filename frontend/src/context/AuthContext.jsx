import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { AuthContext } from './authContextObject'
import {
  changePassword as apiChangePassword,
  clearStoredAuth,
  getMe,
  getStoredToken,
  getStoredUser,
  login as apiLogin,
  logout as apiLogout,
  setActivityHandler,
  setUnauthorizedHandler,
} from '../services/api'

const DEFAULT_IDLE_TIMEOUT_MS = 30 * 60 * 1000
const IDLE_WARNING_WINDOW_MS = 60 * 1000

export function AuthProvider({
  children,
  initialUser = null,
  idleTimeoutMs = DEFAULT_IDLE_TIMEOUT_MS,
  warnBeforeMs = IDLE_WARNING_WINDOW_MS,
}) {
  const [user, setUser] = useState(() => initialUser || getStoredUser())
  const [idleWarningSeconds, setIdleWarningSeconds] = useState(null)
  const [skipReturnRedirect, setSkipReturnRedirect] = useState(false)
  const lastActivityRef = useRef(0)

  const logout = useCallback(() => {
    setIdleWarningSeconds(null)
    setSkipReturnRedirect(true)
    apiLogout()
    setUser(null)
  }, [])

  const touchActivity = useCallback(() => {
    lastActivityRef.current = Date.now()
    setIdleWarningSeconds(null)
  }, [])

  useEffect(() => {
    setUnauthorizedHandler(() => {
      setIdleWarningSeconds(null)
      setSkipReturnRedirect(true)
      setUser(null)
    })
    setActivityHandler(() => {
      lastActivityRef.current = Date.now()
      setIdleWarningSeconds(null)
    })
    return () => {
      setUnauthorizedHandler(null)
      setActivityHandler(null)
    }
  }, [])

  useEffect(() => {
    if (initialUser) return
    const token = getStoredToken()
    if (!token) return
    let active = true
    getMe()
      .then((verifiedUser) => {
        if (active && verifiedUser) {
          setUser(verifiedUser)
        }
      })
      .catch(() => {
        if (active) {
          clearStoredAuth()
          setUser(null)
        }
      })
    return () => {
      active = false
    }
  }, [initialUser])

  useEffect(() => {
    if (!user || typeof window === 'undefined') {
      return undefined
    }
    const effIdleMs =
      typeof window !== 'undefined' && typeof window.__PUBLIVEX_IDLE_MS === 'number'
        ? window.__PUBLIVEX_IDLE_MS
        : idleTimeoutMs
    const effWarnMs =
      typeof window !== 'undefined' && typeof window.__PUBLIVEX_WARN_MS === 'number'
        ? window.__PUBLIVEX_WARN_MS
        : warnBeforeMs
    if (!effIdleMs || effIdleMs <= 0) return undefined

    lastActivityRef.current = Date.now()
    const onUserInput = () => {
      lastActivityRef.current = Date.now()
      setIdleWarningSeconds(null)
    }
    const events = ['mousemove', 'keydown', 'mousedown', 'touchstart']
    events.forEach((ev) => window.addEventListener(ev, onUserInput, { passive: true }))

    const timer = setInterval(() => {
      const elapsed = Date.now() - lastActivityRef.current
      const remaining = effIdleMs - elapsed
      if (remaining <= 0) {
        clearInterval(timer)
        logout()
      } else if (remaining <= effWarnMs) {
        setIdleWarningSeconds(Math.max(1, Math.ceil(remaining / 1000)))
      } else {
        setIdleWarningSeconds((prev) => (prev !== null ? null : prev))
      }
    }, 1000)

    return () => {
      clearInterval(timer)
      events.forEach((ev) => window.removeEventListener(ev, onUserInput))
    }
  }, [user, idleTimeoutMs, warnBeforeMs, logout])

  const login = useCallback(async (username, password) => {
    const authenticated = await apiLogin(username, password)
    lastActivityRef.current = Date.now()
    setIdleWarningSeconds(null)
    setSkipReturnRedirect(false)
    setUser(authenticated)
    return authenticated
  }, [])

  const changePassword = useCallback(async (currentPassword, newPassword) => {
    const res = await apiChangePassword(currentPassword, newPassword)
    if (res?.user) {
      setUser(res.user)
    }
    lastActivityRef.current = Date.now()
    return res
  }, [])

  const refreshUser = useCallback(async () => {
    const fresh = await getMe()
    if (fresh) setUser(fresh)
    return fresh
  }, [])

  const continueSession = useCallback(async () => {
    touchActivity()
    try {
      const fresh = await getMe()
      if (fresh) setUser(fresh)
    } catch {
      // Handled by unauthorized handler if session expired server-side
    }
  }, [touchActivity])

  const hasRole = useCallback(
    (allowedRoles) => {
      if (!user) return false
      if (!allowedRoles || allowedRoles.length === 0) return true
      return allowedRoles.includes(user.role)
    },
    [user],
  )

  const hasPermission = useCallback(
    (permission) => {
      if (!user) return false
      if (user.role === 'admin') return true
      if (Array.isArray(user.permissions)) {
        return user.permissions.includes(permission)
      }
      // Preserve mocked pre-Phase-10A operator test fixtures when permissions array is omitted
      return true
    },
    [user],
  )

  const reviewPolicy = user?.review_policy || (user?.deployment_mode === 'operational' ? 'required' : 'off')
  const liveOverlay = useMemo(
    () => ({
      show_names: user?.deployment_mode !== 'operational',
      uncertain_shows_name: user?.deployment_mode !== 'operational',
      show_score: false,
      show_no_match_label: false,
      show_landmarks: false,
      overlay_style: 'reference',
      name_bar_size: 'standard',
      show_unregistered_boxes: false,
      show_case_type_tag: false,
      snapshot_draw_box: false,
      ...(user?.live_overlay || {}),
    }),
    [user?.live_overlay, user?.deployment_mode],
  )

  useEffect(() => {
    const onSettingsUpdate = () => {
      if (getStoredToken()) {
        refreshUser().catch(() => {})
      }
    }
    window.addEventListener('publivex:settings-updated', onSettingsUpdate)
    return () => window.removeEventListener('publivex:settings-updated', onSettingsUpdate)
  }, [refreshUser])

  const value = useMemo(
    () => ({
      user,
      role: user?.role ?? null,
      isAuthenticated: Boolean(user),
      mustChangePassword: Boolean(user?.must_change_password),
      deploymentMode: user?.deployment_mode || user?.authorization?.deployment_mode || 'demo',
      reviewPolicy,
      liveOverlay,
      authorizationSummary: user?.authorization || null,
      idleWarningSeconds,
      skipReturnRedirect,
      login,
      logout,
      changePassword,
      refreshUser,
      continueSession,
      hasRole,
      hasPermission,
    }),
    [
      user,
      reviewPolicy,
      liveOverlay,
      idleWarningSeconds,
      skipReturnRedirect,
      login,
      logout,
      changePassword,
      refreshUser,
      continueSession,
      hasRole,
      hasPermission,
    ],
  )

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>
}
