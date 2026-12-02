import { cleanup, fireEvent, screen, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import * as api from '../services/api'
import { ADMIN_USER, OPERATOR_USER, renderWithApp } from './testUtils'

vi.mock('../services/api', async (importOriginal) => {
  const actual = await importOriginal()
  return {
    ...actual,
    login: vi.fn(),
    getMe: vi.fn(),
    getCameras: vi.fn(),
    getFacilities: vi.fn(),
    getSystemHealth: vi.fn(),
    warmupEngine: vi.fn(),
    getPersons: vi.fn(),
    getMatchingSettings: vi.fn(),
    getDetectionReviewStats: vi.fn(),
  }
})

describe('Authentication, Login Validation, and Role Route Access (Phase 4)', () => {
  beforeEach(() => {
    api.resetDemoData()
    window.sessionStorage.clear()
    vi.clearAllMocks()
    api.getCameras.mockResolvedValue([])
    api.getFacilities.mockResolvedValue([])
    api.getPersons.mockResolvedValue({ items: [], total: 0, page: 1, page_size: 1 })
    api.getMatchingSettings.mockResolvedValue({
      settings: {
        match_threshold: 0.55,
        ambiguity_margin: 0.05,
        uncertain_margin: 0.05,
        probe_min_det_score: 0.6,
        probe_min_face_px: 50,
        dedup_window_seconds: 30,
        settings_version: 1,
        updated_by: 'admin',
        updated_at: null,
      },
      calibration: {
        calibrated: false,
        recorded_at: null,
        genuine_comparisons: 0,
        impostor_comparisons: 0,
        zero_fa_threshold: null,
        eer_threshold: null,
        far_95_upper_bound: null,
        note: 'NOT CALIBRATED',
      },
    })
    api.getDetectionReviewStats.mockResolvedValue({
      bands: [],
      total_reviewed: 0,
      since: null,
      note: 'Small numbers are not statistically meaningful.',
    })
    const readyEngine = {
      state: 'ready',
      model_name: 'buffalo_l/w600k_r50',
      model_version: 'buffalo_l-4c06341c33c2',
      dimension: 512,
      detector: 'buffalo_l/det_10g',
      device: 'cuda',
      providers_in_use: ['CUDAExecutionProvider', 'CPUExecutionProvider'],
      preload: false,
      last_error: null,
    }
    api.getSystemHealth.mockReset()
    api.warmupEngine.mockReset()
    api.getSystemHealth
      .mockResolvedValueOnce({
        status: 'ok',
        phase: '4',
        face_engine: {
          state: 'not_loaded',
          model_name: 'buffalo_l',
          model_version: null,
          dimension: null,
          detector: null,
          device: 'cpu',
          providers_in_use: ['CPUExecutionProvider'],
          preload: false,
          last_error: null,
        },
      })
      .mockResolvedValue({
        status: 'ok',
        phase: '4',
        face_engine: readyEngine,
      })
    api.warmupEngine.mockResolvedValue(readyEngine)
  })

  it('shows Phase 4 DemoBanner on login without demo credentials hint and authenticates via API', async () => {
    api.login.mockRejectedValueOnce(new api.ApiError(401, 'INVALID_CREDENTIALS', 'Invalid username or password.'))
    api.login.mockResolvedValueOnce({ username: 'admin', role: 'admin' })

    renderWithApp('/login')

    expect(
      screen.getByText(
        'Camera registry, mobile streaming, face enrollment, video ingestion, face matching, within-camera tracking, sighting timeline and SQLite/storage retention & erasure are real (Phases 2-8). Alerts and reports are still DEMO data. Matches are candidates that need human review.',
      ),
    ).toBeInTheDocument()
    expect(screen.queryByText(/DEMO Credentials/i)).not.toBeInTheDocument()

    const submitBtn = screen.getByRole('button', { name: /^Sign In$/i })
    expect(submitBtn).toBeDisabled()

    const usernameInput = screen.getByLabelText(/Username/i)
    const passwordInput = screen.getByLabelText(/Password/i)

    fireEvent.blur(usernameInput)
    expect(screen.getByText('Username is required.')).toBeInTheDocument()

    fireEvent.change(usernameInput, { target: { value: 'admin' } })
    fireEvent.change(passwordInput, { target: { value: '12' } })
    expect(screen.getByText('Password must be at least 4 characters.')).toBeInTheDocument()
    expect(submitBtn).toBeDisabled()

    fireEvent.change(passwordInput, { target: { value: 'wrongpass' } })
    expect(submitBtn).toBeEnabled()
    fireEvent.click(submitBtn)

    await waitFor(() => {
      expect(screen.getByText('Invalid username or password.')).toBeInTheDocument()
    })

    fireEvent.change(passwordInput, { target: { value: 'realpass' } })
    fireEvent.click(submitBtn)

    await waitFor(() => {
      expect(api.login).toHaveBeenCalledWith('admin', 'realpass')
      expect(screen.getByTestId('navbar-role-badge')).toHaveTextContent('admin')
    })
  })

  it('blocks operator from /cameras and /settings with Access denied, and hides admin links', async () => {
    renderWithApp('/cameras', OPERATOR_USER)

    expect(screen.getByRole('heading', { name: 'Access denied' })).toBeInTheDocument()
    expect(screen.queryByRole('link', { name: 'Camera Management' })).not.toBeInTheDocument()
    expect(screen.queryByRole('link', { name: 'Settings' })).not.toBeInTheDocument()

    renderWithApp('/settings', OPERATOR_USER)
    expect(screen.getAllByRole('heading', { name: 'Access denied' }).length).toBeGreaterThan(0)
  })

  it('allows admin to access /cameras and /settings and logs out cleanly', async () => {
    renderWithApp('/cameras', ADMIN_USER)

    await waitFor(() => {
      expect(screen.getByText('Camera Registry & Source Configuration')).toBeInTheDocument()
    })
    expect(screen.getByRole('link', { name: 'Camera Management' })).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Settings' })).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: /Logout/i }))
    await waitFor(() => {
      expect(screen.getByRole('button', { name: /^Sign In$/i })).toBeInTheDocument()
    })
  })

  it('renders Not found page on unknown routes and Settings displays real Face Engine Model Status card', async () => {
    renderWithApp('/non-existent-route', ADMIN_USER)
    expect(screen.getByRole('heading', { name: 'Page not found' })).toBeInTheDocument()
    cleanup()

    renderWithApp('/settings', ADMIN_USER)
    await waitFor(
      () => {
        expect(screen.getByText('Face Engine Model Status')).toBeInTheDocument()
        expect(screen.getByText('not_loaded')).toBeInTheDocument()
      },
      { timeout: 3000 },
    )
    expect(screen.getByText(/non-commercial research use only/i)).toBeInTheDocument()
    expect(screen.getByText(/CPU \(CPUExecutionProvider\)/i)).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: /Load model now/i }))
    await waitFor(
      () => {
        expect(api.warmupEngine).toHaveBeenCalledTimes(1)
        expect(screen.getByText('ready')).toBeInTheDocument()
      },
      { timeout: 3000 },
    )
    expect(screen.getByText('512-D')).toBeInTheDocument()
    expect(screen.getByText(/CUDA GPU \(CUDAExecutionProvider, CPUExecutionProvider\)/i)).toBeInTheDocument()
  })
})
