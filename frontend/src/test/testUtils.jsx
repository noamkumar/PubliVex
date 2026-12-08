import { render } from '@testing-library/react'
import { QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { AuthProvider } from '../context/AuthContext'
import { ToastProvider } from '../context/ToastContext'
import { AppRoutes } from '../App'
import { createAppQueryClient } from '../utils/queryClient'

export function renderWithApp(route = '/', initialUser = null) {
  const testQueryClient = createAppQueryClient({ retry: false })
  return render(
    <QueryClientProvider client={testQueryClient}>
      <MemoryRouter initialEntries={[route]}>
        <ToastProvider>
          <AuthProvider initialUser={initialUser}>
            <AppRoutes />
          </AuthProvider>
        </ToastProvider>
      </MemoryRouter>
    </QueryClientProvider>,
  )
}

export const ADMIN_USER = {
  id: 'user-admin',
  username: 'admin',
  displayName: 'Demo Administrator',
  role: 'admin',
  review_policy: 'required',
}

export const OPERATOR_USER = {
  id: 'user-operator',
  username: 'operator',
  displayName: 'Control Room Operator',
  role: 'operator',
  review_policy: 'required',
}
