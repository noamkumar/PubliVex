import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ProtectedRoute } from '../components/ProtectedRoute'
import { AuthProvider } from '../context/AuthContext'
import { ToastProvider } from '../context/ToastContext'
import { ChangePasswordPage } from '../pages/ChangePasswordPage'
import { LoginPage } from '../pages/LoginPage'
import * as api from '../services/api'
import { buildPhoneLinkInfo } from '../utils/mobileUrl'
import { resolveSafeRedirectTarget } from '../utils/validators'

vi.mock('../services/api', async (importOriginal) => {
  const actual = await importOriginal()
  return {
    ...actual,
    login: vi.fn(),
    changePassword: vi.fn(),
    getSystemHealth: vi.fn(),
  }
})

function EchoLocation() {
  const loc = useLocation()
  return <div data-testid="landed-route">{`${loc.pathname}${loc.search}`}</div>
}

describe('Update Pass U1 Part 1 Frontend URL Builder & Redirect Preservation', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    localStorage.clear()
    sessionStorage.clear()
    api.getSystemHealth.mockResolvedValue({ deployment_mode: 'demo', review_policy: 'optional' })
  })

  afterEach(() => {
    localStorage.clear()
    sessionStorage.clear()
  })

  it('buildPhoneLinkInfo uses PUBLIC_FRONTEND_URL first, then non-localhost origin, then LAN IPs + current protocol/port', () => {
    const pub = buildPhoneLinkInfo({
      publicFrontendUrl: 'https://demo.publivex.local:5443/',
      lanIps: ['10.250.27.51'],
      cameraCode: 'DEMO-PHONE',
      currentOrigin: 'https://localhost:5173',
      currentProtocol: 'https:',
      currentPort: '5173',
      fallbackUrls: [{ label: 'Bad backend', url: 'http://10.250.27.51:8000/mobile-camera?camera=DEMO-PHONE' }],
    })
    expect(pub.primaryUrl).toBe('https://demo.publivex.local:5443/mobile-camera?camera=DEMO-PHONE')
    expect(pub.urls.every((u) => !u.url.includes('token='))).toBe(true)

    const lanOrigin = buildPhoneLinkInfo({
      publicFrontendUrl: '',
      lanIps: ['10.250.27.51'],
      cameraCode: 'DEMO-PHONE',
      currentOrigin: 'https://10.250.27.51:5173',
      currentProtocol: 'https:',
      currentPort: '5173',
      fallbackUrls: [{ label: 'Proxy bug', url: 'http://10.250.27.51:8000/mobile-camera?camera=DEMO-PHONE' }],
    })
    expect(lanOrigin.primaryUrl).toBe('https://10.250.27.51:5173/mobile-camera?camera=DEMO-PHONE')
    expect(lanOrigin.isHttpNonLocal).toBe(false)

    const fromLocalhost = buildPhoneLinkInfo({
      publicFrontendUrl: '',
      lanIps: ['10.250.27.51', '192.168.1.25'],
      cameraCode: 'DEMO-PHONE',
      currentOrigin: 'https://localhost:5173',
      currentProtocol: 'https:',
      currentPort: '5173',
    })
    expect(fromLocalhost.primaryUrl).toBe('https://10.250.27.51:5173/mobile-camera?camera=DEMO-PHONE')
    expect(fromLocalhost.urls.map((u) => u.url)).toEqual([
      'https://10.250.27.51:5173/mobile-camera?camera=DEMO-PHONE',
      'https://192.168.1.25:5173/mobile-camera?camera=DEMO-PHONE',
    ])
  })

  it('rejects unsafe external redirect targets', () => {
    expect(resolveSafeRedirectTarget('https://evil.example/steal')).toBe('/')
    expect(resolveSafeRedirectTarget('//evil.example/steal')).toBe('/')
    expect(resolveSafeRedirectTarget('/mobile-camera?camera=DEMO-PHONE')).toBe('/mobile-camera?camera=DEMO-PHONE')
  })

  it('preserves /mobile-camera?camera=DEMO-PHONE across /login and forced /change-password', async () => {
    api.login.mockResolvedValue({
      id: 2,
      username: 'operator',
      role: 'operator',
      display_name: 'Operator',
      must_change_password: true,
      permissions: {},
      camera_scope: 'all',
      camera_ids: [],
    })
    api.changePassword.mockResolvedValue({
      user: {
        id: 2,
        username: 'operator',
        role: 'operator',
        display_name: 'Operator',
        must_change_password: false,
        permissions: {},
        camera_scope: 'all',
        camera_ids: [],
      },
    })

    render(
      <MemoryRouter initialEntries={['/mobile-camera?camera=DEMO-PHONE']}>
        <ToastProvider>
          <AuthProvider initialUser={null}>
            <Routes>
              <Route path="/login" element={<LoginPage />} />
              <Route
                path="/change-password"
                element={
                  <ProtectedRoute allowDuringPasswordChange>
                    <ChangePasswordPage />
                  </ProtectedRoute>
                }
              />
              <Route
                path="/mobile-camera"
                element={
                  <ProtectedRoute>
                    <EchoLocation />
                  </ProtectedRoute>
                }
              />
            </Routes>
          </AuthProvider>
        </ToastProvider>
      </MemoryRouter>,
    )

    fireEvent.change(screen.getByLabelText(/Username/i), { target: { value: 'operator' } })
    fireEvent.change(screen.getByLabelText(/Password/i), { target: { value: 'TempPass12345' } })
    fireEvent.click(screen.getByRole('button', { name: /Sign In/i }))

    expect(await screen.findByRole('heading', { name: /Change Required Password/i })).toBeInTheDocument()

    fireEvent.change(screen.getByLabelText(/Current Password/i), {
      target: { value: 'TempPass12345' },
    })
    fireEvent.change(screen.getByLabelText(/^New Password/i), {
      target: { value: 'StrongNewPass123' },
    })
    fireEvent.change(screen.getByLabelText(/Confirm New Password/i), {
      target: { value: 'StrongNewPass123' },
    })
    fireEvent.click(screen.getByRole('button', { name: /Save New Password/i }))

    await waitFor(() => {
      expect(screen.getByTestId('landed-route')).toHaveTextContent('/mobile-camera?camera=DEMO-PHONE')
    })
  })
})
