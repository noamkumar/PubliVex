import { Navigate, useLocation } from 'react-router-dom'
import { useAuth } from '../hooks/useAuth'
import { AccessDeniedPage } from '../pages/AccessDeniedPage'
import { resolveSafeRedirectTarget } from '../utils/validators'

export function ProtectedRoute({ allowedRoles = null, allowDuringPasswordChange = false, children }) {
  const { isAuthenticated, hasRole, mustChangePassword, skipReturnRedirect } = useAuth()
  const location = useLocation()
  const safeFrom = resolveSafeRedirectTarget(`${location.pathname}${location.search || ''}${location.hash || ''}`, '/')

  if (!isAuthenticated) {
    return <Navigate to="/login" state={skipReturnRedirect ? null : { from: safeFrom }} replace />
  }

  if (mustChangePassword && !allowDuringPasswordChange) {
    return <Navigate to="/change-password" state={location.state || { from: safeFrom }} replace />
  }

  if (allowedRoles && !hasRole(allowedRoles)) {
    return <AccessDeniedPage />
  }

  return children
}
