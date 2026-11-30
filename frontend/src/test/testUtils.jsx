import { render } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { AuthProvider } from '../context/AuthContext'
import { ToastProvider } from '../context/ToastContext'
import { AppRoutes } from '../App'

export function renderWithApp(route = '/', initialUser = null) {
  return render(
    <MemoryRouter initialEntries={[route]}>
      <ToastProvider>
        <AuthProvider initialUser={initialUser}>
          <AppRoutes />
        </AuthProvider>
      </ToastProvider>
    </MemoryRouter>,
  )
}

export const ADMIN_USER = {
  id: 'user-admin',
  username: 'admin',
  displayName: 'Demo Administrator',
  role: 'admin',
}

export const OPERATOR_USER = {
  id: 'user-operator',
  username: 'operator',
  displayName: 'Control Room Operator',
  role: 'operator',
}
