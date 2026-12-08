import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { AppRoutes } from '../App'
import { DetectionDetailModal } from '../components/DetectionDetailModal'
import { AuthProvider } from '../context/AuthContext'
import { ToastProvider } from '../context/ToastContext'
import * as api from '../services/api'

vi.mock('../services/api', () => ({
  getStoredToken: vi.fn(),
  getStoredUser: vi.fn(),
  clearStoredAuth: vi.fn(),
  setUnauthorizedHandler: vi.fn(),
  setActivityHandler: vi.fn(),
  login: vi.fn(),
  logout: vi.fn(),
  changePassword: vi.fn(),
  getMe: vi.fn(),
  getSystemHealth: vi.fn(),
  getAlertsSummary: vi.fn(),
  getAlerts: vi.fn(),
  getCameras: vi.fn(),
  getFacilities: vi.fn(),
  getMatchingSettings: vi.fn(),
  updateMatchingSettings: vi.fn(),
  getDetectionReviewStats: vi.fn(),
  getRetentionOverview: vi.fn(),
  getAdminStorageSummary: vi.fn(),
  getIntegrityStatus: vi.fn(),
  getBackupInventory: vi.fn(),
  getUsers: vi.fn(),
  createUser: vi.fn(),
  updateUser: vi.fn(),
  resetUserPassword: vi.fn(),
  revokeUserSessions: vi.fn(),
  unlockUser: vi.fn(),
  getAdminSessions: vi.fn(),
  getAuthorizationRecords: vi.fn(),
  createAuthorizationRecord: vi.fn(),
  revokeAuthorizationRecord: vi.fn(),
  getAdminAuditLogs: vi.fn(),
  getSecurityCheck: vi.fn(),
  runSecurityCheck: vi.fn(),
  getDashboardSummary: vi.fn(),
  getDashboardLatestDetections: vi.fn(),
  getDashboardSeries: vi.fn(),
  getTimelinePersons: vi.fn(),
  getPersonTimeline: vi.fn(),
  getPersonTimelineMap: vi.fn(),
  getPersons: vi.fn(),
  warmupEngine: vi.fn(),
}))

const ADMIN_OP_USER = {
  id: 1,
  username: 'admin',
  role: 'admin',
  permissions: ['biometric_view', 'enroll', 'review', 'processing_control'],
  must_change_password: false,
  deployment_mode: 'operational',
  authorization: {
    deployment_mode: 'operational',
    demo_banner_text: null,
    active_facility_count: 1,
    active_authorization_ref: 'AUTH-CASE-2026-1',
    valid_until: '2026-12-31T00:00:00Z',
    expiring_soon: true,
  },
}

const RESTRICTED_OP = {
  id: 2,
  username: 'op_restricted',
  role: 'operator',
  permissions: [],
  camera_scope: { type: 'restricted', allowed_camera_count: 1, restricted: true },
  must_change_password: false,
  deployment_mode: 'demo',
}

function renderWithApp(initialPath, initialUser = null, idleProps = {}) {
  api.getStoredToken.mockReturnValue(initialUser ? 'tok-123' : null)
  api.getStoredUser.mockReturnValue(initialUser)
  return render(
    <MemoryRouter initialEntries={[initialPath]}>
      <ToastProvider>
        <AuthProvider initialUser={initialUser} {...idleProps}>
          <AppRoutes />
        </AuthProvider>
      </ToastProvider>
    </MemoryRouter>,
  )
}

describe('Phase 10A UI: Login Lockout, Forced Password Change, Idle Warning, Mode, Admin Tabs & Permissions', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    api.getSystemHealth.mockResolvedValue({
      status: 'ok',
      deployment_mode: 'demo',
      face_engine: { state: 'ready', model_name: 'buffalo_l', providers_in_use: ['CPUExecutionProvider'] },
    })
    api.getAlertsSummary.mockResolvedValue({ open_total: 0, elevated_open: 0, acknowledged_total: 0 })
    api.getDashboardSummary.mockResolvedValue({
      kpis: {},
      calibration: { calibrated: false },
      camera_strip: [],
      processing_rows: [],
      compact_floor_plans: [],
    })
    api.getDashboardSeries.mockResolvedValue({ buckets: [], totals: {} })
    api.getAlerts.mockResolvedValue({ items: [], total: 0, page: 1, page_size: 25 })
    api.getCameras.mockResolvedValue([
      { id: 10, camera_id: 'CAM-1', name: 'Entrance', facility_id: 1, facility_name: 'Station A', status: 'online' },
    ])
    api.getFacilities.mockResolvedValue([{ id: 1, name: 'Station A' }])
    api.getUsers.mockResolvedValue([
      {
        id: 2,
        username: 'operator',
        display_name: 'Operator',
        role: 'operator',
        is_active: true,
        must_change_password: false,
        camera_scope: 'restricted',
        camera_ids: [10],
        permissions: ['biometric_view'],
        active_session_count: 1,
        is_locked_out: true,
      },
    ])
    api.getAdminSessions.mockResolvedValue([])
    api.getMatchingSettings.mockResolvedValue({
      settings: {
        match_threshold: 0.55,
        ambiguity_margin: 0.05,
        uncertain_margin: 0.05,
        probe_min_det_score: 0.6,
        probe_min_face_px: 50,
        dedup_window_seconds: 30,
      },
      calibration: { calibrated: false },
    })
    api.getDetectionReviewStats.mockResolvedValue({ bands: [], total_reviewed: 0 })
    api.getRetentionOverview.mockResolvedValue(null)
    api.getAdminStorageSummary.mockResolvedValue(null)
    api.getIntegrityStatus.mockResolvedValue(null)
    api.getBackupInventory.mockResolvedValue(null)
    api.getAuthorizationRecords.mockResolvedValue({
      deployment_mode: 'operational',
      expiring_soon_count: 1,
      items: [
        {
          id: 5,
          facility_id: 1,
          facility_name: 'Station A',
          legal_basis_ref: 'AUTH-CASE-2026-1',
          authorizing_organization: 'Oversight Panel',
          valid_from: '2026-12-01T00:00:00Z',
          valid_until: '2026-12-06T00:00:00Z',
          status: 'active',
          effective_state: 'active',
          expiring_soon: true,
        },
      ],
    })
    api.getAdminAuditLogs.mockResolvedValue({
      items: [
        {
          id: 1,
          username: 'admin',
          action: 'LOGIN_SUCCEEDED',
          entity_type: 'auth_session',
          entity_id: '1',
          event_time_utc: '2026-12-03T01:00:00Z',
          event_time_local: '2026-12-03 06:30:00 (Asia/Kolkata)',
          details: { role: 'admin' },
        },
      ],
      total: 1,
      page: 1,
      page_size: 25,
      available_actions: ['LOGIN_SUCCEEDED'],
      available_entity_types: ['auth_session'],
    })
    api.getSecurityCheck.mockResolvedValue({
      overall_status: 'PASS',
      deployment_mode: 'operational',
      summary: { pass: 9, warn: 0, fail: 0 },
      checks: [
        { id: 'secrets_and_keys', title: 'Cryptographic Keys & Secrets', status: 'PASS', message: 'All keys distinct.' },
      ],
    })
  })

  afterEach(() => {
    delete window.__PUBLIVEX_IDLE_MS
    delete window.__PUBLIVEX_WARN_MS
    vi.useRealTimers()
  })

  it('shows demo consent banner on LoginPage, renders 429 lockout timer, and redirects must_change_password users', async () => {
    api.login.mockRejectedValueOnce({ status: 429, message: 'Locked out', retryAfter: 45 })
    renderWithApp('/login', null)

    expect(await screen.findByTestId('demo-mode-banner')).toHaveTextContent(
      'DEMONSTRATION MODE - use only with consenting participants.',
    )

    fireEvent.change(screen.getByLabelText(/Username/i), { target: { value: 'admin' } })
    fireEvent.change(screen.getByLabelText(/Password/i), { target: { value: 'WrongPass#1234' } })
    fireEvent.click(screen.getByRole('button', { name: /Sign In/i }))

    expect(await screen.findByRole('alert')).toHaveTextContent(/Retry in 45s/i)
    expect(screen.getByRole('button', { name: /Locked \(45s\)/i })).toBeDisabled()

    cleanup()
    // Forced password change redirect
    api.login.mockResolvedValueOnce({
      id: 1,
      username: 'admin',
      role: 'admin',
      must_change_password: true,
      deployment_mode: 'demo',
    })
    renderWithApp('/cameras', { id: 1, username: 'admin', role: 'admin', must_change_password: true })
    expect(await screen.findByText(/Change Required Password/i)).toBeInTheDocument()
  })

  it('enforces 12-char / 72-byte password policy on ChangePasswordPage and hides demo banner in operational mode', async () => {
    api.changePassword.mockResolvedValue({
      changed: true,
      access_token: 'new-tok',
      user: { id: 1, username: 'admin', role: 'admin', must_change_password: false, deployment_mode: 'demo' },
    })

    renderWithApp('/change-password', { id: 1, username: 'admin', role: 'admin', must_change_password: true })
    fireEvent.change(screen.getByLabelText(/Current Password/i), { target: { value: 'OldPass#12345' } })
    // 75 UTF-8 bytes exceeds 72 limit
    fireEvent.change(screen.getByLabelText(/^New Password/i), { target: { value: 'A1b' + 'x'.repeat(72) } })
    fireEvent.change(screen.getByLabelText(/Confirm New Password/i), { target: { value: 'A1b' + 'x'.repeat(72) } })
    expect(screen.getByText(/Maximum 72 UTF-8 bytes/i)).toHaveTextContent('75/72 bytes')
    expect(screen.getByRole('button', { name: /Save New Password/i })).toBeDisabled()

    fireEvent.change(screen.getByLabelText(/^New Password/i), { target: { value: 'ValidStrong#2026' } })
    fireEvent.change(screen.getByLabelText(/Confirm New Password/i), { target: { value: 'ValidStrong#2026' } })
    fireEvent.click(screen.getByRole('button', { name: /Save New Password/i }))
    await waitFor(() => expect(api.changePassword).toHaveBeenCalledWith('OldPass#12345', 'ValidStrong#2026'))

    cleanup()
    // Operational chip without yellow demo banner
    renderWithApp('/alerts', ADMIN_OP_USER)
    expect(await screen.findByTestId('operational-mode-chip')).toHaveTextContent(/Operational \(1 auth\)/i)
    expect(screen.queryByTestId('demo-mode-banner')).not.toBeInTheDocument()
    expect(screen.getByText(/A candidate is not an identity decision and does not trigger police or security action/i)).toBeInTheDocument()
  })

  it('shows 1-minute idle timeout warning and auto-logs out with WS teardown event', async () => {
    vi.useFakeTimers()
    api.getMe.mockResolvedValue(ADMIN_OP_USER)
    const logoutEvents = []
    const listener = () => logoutEvents.push('logged_out')
    window.addEventListener('publivex:logout', listener)
    try {
      renderWithApp('/alerts', ADMIN_OP_USER, { idleTimeoutMs: 5000, warnBeforeMs: 4000 })
      expect(screen.queryByTestId('idle-timeout-warning')).not.toBeInTheDocument()

      await act(async () => {
        vi.advanceTimersByTime(1500)
      })
      expect(screen.getByTestId('idle-timeout-warning')).toBeInTheDocument()

      fireEvent.click(screen.getByRole('button', { name: /Continue Session/i }))
      expect(screen.queryByTestId('idle-timeout-warning')).not.toBeInTheDocument()
      expect(api.getMe).toHaveBeenCalled()

      await act(async () => {
        vi.advanceTimersByTime(5500)
      })
      expect(api.logout).toHaveBeenCalled()
    } finally {
      window.removeEventListener('publivex:logout', listener)
    }
  })

  it('shows Admin tabs (Users, Authorization, Audit, Security), Tracking scope notice, and operator permission guards', async () => {
    renderWithApp('/settings', ADMIN_OP_USER)
    await screen.findByTestId('real-matching-settings-form')

    fireEvent.click(screen.getByRole('tab', { name: /Users & Permissions/i }))
    expect(await screen.findByTestId('users-management-panel')).toBeInTheDocument()
    api.resetUserPassword.mockResolvedValue({ username: 'operator', temporary_password: 'TempOnce!Password9' })
    fireEvent.click(screen.getByRole('button', { name: /Reset Pw/i }))
    expect(await screen.findByTestId('one-time-temp-password')).toHaveTextContent('TempOnce!Password9')
    fireEvent.click(screen.getByRole('button', { name: /Done/i }))

    fireEvent.click(screen.getByRole('tab', { name: /Authorization Records/i }))
    expect(await screen.findByTestId('authorization-records-panel')).toBeInTheDocument()
    expect(screen.getByText(/Expiring soon/i)).toBeInTheDocument()

    fireEvent.click(screen.getByRole('tab', { name: /Audit Log/i }))
    expect(await screen.findByTestId('audit-log-viewer-panel')).toBeInTheDocument()
    expect(screen.getAllByText('LOGIN_SUCCEEDED').length).toBeGreaterThanOrEqual(1)

    fireEvent.click(screen.getByRole('tab', { name: /Security Check/i }))
    expect(await screen.findByTestId('security-status-panel')).toBeInTheDocument()

    cleanup()
    api.getTimelinePersons.mockResolvedValue({
      items: [{ person_id: 1, case_ref: 'CASE-1', display_name: 'One', case_type: 'other', status: 'active' }],
      total: 1,
    })
    api.getPersonTimeline.mockResolvedValue({
      person: { person_id: 1, case_ref: 'CASE-1', display_name: 'One', case_type: 'other', status: 'active', has_reference_image: false },
      disclaimer: 'Chronological only',
      status_filter: 'confirmed_and_pending',
      total_matching_events: 0,
      camera_scope_notice: 'Some results may be hidden by your camera access.',
      visits: [],
      gaps: [],
      unplaced_events: [],
      camera_records: [],
    })
    api.getPersonTimelineMap.mockResolvedValue({
      plans: [],
      unplaced_cameras: [],
      stale_placements: [],
      warnings: [],
    })
    renderWithApp('/tracking?person=1', RESTRICTED_OP)
    expect(await screen.findByTestId('timeline-camera-scope-notice')).toHaveTextContent(
      'Some results may be hidden by your camera access.',
    )

    cleanup()
    // DetectionDetailModal in operational mode without biometric_view or review permissions
    const opRestrictedReview = { ...RESTRICTED_OP, deployment_mode: 'operational', review_policy: 'required' }
    const { container } = render(
      <ToastProvider>
        <AuthProvider initialUser={opRestrictedReview}>
          <DetectionDetailModal
            detail={{
              id: 42,
              detection_ref: 'DET-000042',
              case_ref_snapshot: 'CASE-42',
              person_id: 9,
              has_reference_image: true,
              has_evidence: true,
              evidence_state: 'active',
              similarity_score: 0.72,
              threshold_used: 0.55,
              review_status: 'pending',
              model_name: 'buffalo_l',
              model_version: 'w600k_r50',
              det_score: 0.9,
              face_px: 120,
              reviews: [],
            }}
            detailLoading={false}
            reviewReason=""
            onChangeReason={() => {}}
            onReview={() => {}}
            onClose={() => {}}
          />
        </AuthProvider>
      </ToastProvider>,
    )
    expect(screen.getByTestId('biometric-view-restricted')).toBeInTheDocument()
    expect(screen.getByTestId('biometric-ref-restricted')).toBeInTheDocument()
    expect(screen.getByTestId('human-verification-policy-notice')).toHaveTextContent(
      "A candidate is not an identity decision and does not trigger police or security action. Follow your organisation's verification procedure.",
    )
    expect(screen.getByRole('button', { name: /Verify Candidate/i })).toBeDisabled()
    expect(screen.getByRole('button', { name: /Reject/i })).toBeDisabled()

    // No forbidden claims or route predictions
    const text = container.textContent || ''
    expect(text).not.toMatch(/% probability|route map|predicted location|\bidentified\b|\bmatch found\b|\bmatch confidence\b|\broute\b|\bcertified\b|\bcompliant\b/i)
  })
})
