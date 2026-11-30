import { Navigate, useLocation } from 'react-router-dom'
import { useAuth } from '../hooks/useAuth'
import { AccessDeniedPage } from '../pages/AccessDeniedPage'

export function ProtectedRoute({ allowedRoles = null, children }) {
  const { isAuthenticated, hasRole } = useAuth()
  const location = useLocation()

  if (!isAuthenticated) {
    return <Navigate to="/login" state={{ from: location.pathname }} replace />
  }

  if (allowedRoles && !hasRole(allowedRoles)) {
    return <AccessDeniedPage />
  }

  return children
}
