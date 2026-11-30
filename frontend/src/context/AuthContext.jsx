import { useCallback, useEffect, useMemo, useState } from 'react'
import { AuthContext } from './authContextObject'
import {
  clearStoredAuth,
  getMe,
  getStoredToken,
  getStoredUser,
  login as apiLogin,
  logout as apiLogout,
  setUnauthorizedHandler,
} from '../services/api'

export function AuthProvider({ children, initialUser = null }) {
  const [user, setUser] = useState(() => initialUser || getStoredUser())

  const logout = useCallback(() => {
    apiLogout()
    setUser(null)
  }, [])

  useEffect(() => {
    setUnauthorizedHandler(() => {
      setUser(null)
    })
    return () => setUnauthorizedHandler(null)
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

  const login = useCallback(async (username, password) => {
    const authenticated = await apiLogin(username, password)
    setUser(authenticated)
    return authenticated
  }, [])

  const hasRole = useCallback(
    (allowedRoles) => {
      if (!user) return false
      if (!allowedRoles || allowedRoles.length === 0) return true
      return allowedRoles.includes(user.role)
    },
    [user],
  )

  const value = useMemo(
    () => ({
      user,
      role: user?.role ?? null,
      isAuthenticated: Boolean(user),
      login,
      logout,
      hasRole,
    }),
    [user, login, logout, hasRole],
  )

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>
}
