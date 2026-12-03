import { Navigate, useLocation } from 'react-router-dom'
import { useAuth } from '../hooks/useAuth'
import { AccessDeniedPage } from '../pages/AccessDeniedPage'

export function ProtectedRoute({ allowedRoles = null, allowDuringPasswordChange = false, children }) {
  const { isAuthenticated, hasRole, mustChangePassword, skipReturnRedirect } = useAuth()
  const location = useLocation()

  if (!isAuthenticated) {
    return <Navigate to="/login" state={skipReturnRedirect ? null : { from: location.pathname }} replace />
  }

  if (mustChangePassword && !allowDuringPasswordChange) {
    return <Navigate to="/change-password" replace />
  }

  if (allowedRoles && !hasRole(allowedRoles)) {
    return <AccessDeniedPage />
  }

  return children
}
