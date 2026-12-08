import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { AppRoutes } from '../App'
import { FaceOverlay, LIVE_NAMES_DISCLAIMER } from '../components/FaceOverlay'
import { AuthProvider } from '../context/AuthContext'
import { ToastProvider } from '../context/ToastContext'
import * as api from '../services/api'

vi.mock('qrcode', () => ({
  default: {
    toDataURL: vi.fn().mockResolvedValue('data:image/png;base64,MOCKQR'),
  },
}))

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
  getDashboardSummary: vi.fn(),
  getDashboardLatestDetections: vi.fn(),
  getDashboardSeries: vi.fn(),
  getDemoStatus: vi.fn(),
  startDemoQuickVideo: vi.fn(),
  clearDemoQuickVideo: vi.fn(),
  startDemoQuickPhone: vi.fn(),
  getAlerts: vi.fn(),
  getAlertsSummary: vi.fn(),
  acknowledgeAlert: vi.fn(),
  acknowledgeAllAlerts: vi.fn(),
  resolveOfflineAlert: vi.fn(),
  getCameras: vi.fn(),
  getMobileConfig: vi.fn(),
  getMyMobileCameras: vi.fn(),
  getRealDetections: vi.fn(),
  getDetectionDetail: vi.fn(),
  reviewRealDetection: vi.fn(),
  getTimelinePersons: vi.fn(),
  getPersonTimeline: vi.fn(),
  getPersonTimelineMap: vi.fn(),
  getPersonReport: vi.fn(),
  getCameraReport: vi.fn(),
  getDateReport: vi.fn(),
  getFirstLastReport: vi.fn(),
  getReportExports: vi.fn(),
  getPersons: vi.fn(),
  getUsers: vi.fn(),
  getMatchingSettings: vi.fn(),
  updateMatchingSettings: vi.fn(),
  getLiveOverlaySettings: vi.fn(),
  updateLiveOverlaySettings: vi.fn(),
  getDetectionReviewStats: vi.fn(),
  getRetentionOverview: vi.fn(),
  getAdminStorageSummary: vi.fn(),
  getIntegrityStatus: vi.fn(),
  getBackupInventory: vi.fn(),
  getAuthorizationRecords: vi.fn(),
  getAdminAuditLogs: vi.fn(),
  getSecurityCheck: vi.fn(),
  getFacilities: vi.fn(),
  createWsTicket: vi.fn(),
  warmupEngine: vi.fn(),
  fetchEvidenceBlobUrl: vi.fn(),
  fetchDetectionEvidenceBlob: vi.fn(),
  fetchPersonReferenceBlob: vi.fn(),
  fetchFloorPlanImageBlob: vi.fn(),
  fetchRecordedCameraVideoBlobUrl: vi.fn(),
  getRecordedCameraOverlays: vi.fn(),
}))

const DEMO_ADMIN = {
  id: 1,
  username: 'admin',
  role: 'admin',
  permissions: ['biometric_view', 'enroll', 'review', 'processing_control'],
  must_change_password: false,
  deployment_mode: 'demo',
  review_policy: 'optional',
  live_overlay: {
    show_names: true,
    show_score: true,
    show_no_match_label: true,
    show_landmarks: false,
  },
}

const OP_NO_BIO = {
  id: 2,
  username: 'viewer_op',
  role: 'operator',
  permissions: ['review', 'processing_control'],
  must_change_password: false,
  deployment_mode: 'demo',
  review_policy: 'optional',
  live_overlay: {
    show_names: true,
    show_score: true,
    show_no_match_label: true,
    show_landmarks: false,
  },
}

const FORBIDDEN_RE = /\b(identified|match found|match confidence|accuracy|certified)\b/i

function renderApp(initialEntry, user = DEMO_ADMIN) {
  api.getStoredToken.mockReturnValue(user ? 'tok-10b' : null)
  api.getStoredUser.mockReturnValue(user)
  if (user) api.getMe.mockResolvedValue(user)
  return render(
    <AuthProvider initialUser={user}>
      <ToastProvider>
        <MemoryRouter initialEntries={[initialEntry]}>
          <AppRoutes />
        </MemoryRouter>
      </ToastProvider>
    </AuthProvider>,
  )
}

describe('Phase 10B Frontend UI & Demo Experience', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    api.fetchDetectionEvidenceBlob.mockResolvedValue(new Blob(['img'], { type: 'image/jpeg' }))
    api.fetchPersonReferenceBlob.mockResolvedValue(new Blob(['img'], { type: 'image/jpeg' }))
    api.fetchFloorPlanImageBlob.mockResolvedValue(new Blob(['img'], { type: 'image/png' }))
    api.createWsTicket.mockResolvedValue({ ticket: 'ws-tk' })
    api.getSystemHealth.mockResolvedValue({
      status: 'ok',
      phase: '10B',
      deployment_mode: 'demo',
      review_policy: 'optional',
      face_engine: { state: 'ready', model_name: 'buffalo_l', providers_in_use: ['CPUExecutionProvider'] },
    })
    api.getAlertsSummary.mockResolvedValue({ open_total: 2, elevated_open: 0, acknowledged_total: 0, unacked_warn_count: 1 })
    api.getAlerts.mockResolvedValue({
      items: [
        {
          id: 11,
          alert_type: 'potential_match',
          status: 'open',
          priority: 'normal',
          camera_id: 1,
          camera_code: 'DEMO-VIDEO',
          camera_name: 'Demo Video',
          location_path: 'Demo / Demo Room',
          age_seconds: 420,
          created_at: '2026-12-03T06:00:00Z',
          occurrence_count: 1,
        },
      ],
      total: 1,
      page_size: 25,
    })
    api.getCameras.mockResolvedValue([])
    api.getFacilities.mockResolvedValue([])
    api.getPersons.mockResolvedValue({ items: [], total: 0 })
    api.getTimelinePersons.mockResolvedValue({ items: [], total: 0 })
    api.getUsers.mockResolvedValue([])
    api.getDetectionReviewStats.mockResolvedValue({ pending: 0, verified: 0, rejected: 0 })
    api.getRetentionOverview.mockResolvedValue({ rules: [], counts: {} })
    api.getAdminStorageSummary.mockResolvedValue({ sqlite: {}, media: [] })
    api.getIntegrityStatus.mockResolvedValue({ healthy: true, checks: [] })
    api.getBackupInventory.mockResolvedValue({ backups: [] })
    api.getAuthorizationRecords.mockResolvedValue([])
    api.getAdminAuditLogs.mockResolvedValue({ items: [], total: 0 })
    api.getSecurityCheck.mockResolvedValue({ overall_status: 'PASS', summary: { pass: 1, warn: 0, fail: 0 }, checks: [] })
    api.getMatchingSettings.mockResolvedValue({
      settings: {
        match_threshold: 0.55,
        ambiguity_margin: 0.05,
        uncertain_margin: 0.05,
        probe_min_det_score: 0.6,
        probe_min_face_px: 50,
        dedup_window_seconds: 30,
        review_policy: 'optional',
      },
      calibration: { calibrated: false },
    })
    api.getLiveOverlaySettings.mockResolvedValue({
      show_names: true,
      show_score: true,
      show_no_match_label: true,
      show_landmarks: false,
      deployment_mode: 'demo',
    })
    api.getDashboardSeries.mockResolvedValue({ buckets: [], totals: { time_unknown_count: 0 } })
    api.getMobileConfig.mockResolvedValue({
      webrtc_available: true,
      webrtc_error: null,
      ice_servers: [],
      max_width: 640,
      max_height: 480,
      max_fps: 15,
      video_only: true,
    })
    api.getDemoStatus.mockResolvedValue({
      deployment_mode: 'demo',
      demo_available: true,
      review_policy: 'optional',
      live_overlay: DEMO_ADMIN.live_overlay,
      enrolled_person_count: 0,
      active_camera_count: 0,
      max_active_sources: 4,
      quick_video_camera: null,
      quick_phone_camera: null,
      phone_urls: [{ label: 'Wi-Fi (192.168.1.55)', url: 'http://192.168.1.55:8000/mobile-camera?camera=DEMO-PHONE' }],
      phone_qr_url: 'http://192.168.1.55:8000/mobile-camera?camera=DEMO-PHONE',
      https_note: 'Mobile browsers require HTTPS for camera access.',
    })
  })

  afterEach(() => {
    cleanup()
    vi.useRealTimers()
  })

  it('renders FaceOverlay boxes with candidate, no_match, low_quality, exact tags, and disclaimer', () => {
    render(
      <FaceOverlay
        containerSizeOverride={{ width: 640, height: 360 }}
        mediaWidth={640}
        mediaHeight={360}
        showNames
        showScore
        showNoMatchLabel
        showUnregisteredBoxes
        faces={[
          { kind: 'candidate', label: 'Alice', score: 0.62, bbox_norm: [0.1, 0.2, 0.3, 0.5] },
          { kind: 'no_match', bbox_norm: [0.4, 0.2, 0.6, 0.5] },
          { kind: 'low_quality', bbox_norm: [0.7, 0.2, 0.9, 0.5] },
        ]}
      />,
    )
    expect(screen.getByTestId('face-label-candidate')).toHaveTextContent('Alice (0.62)')
    expect(screen.getByTestId('face-label-candidate').textContent).not.toContain('%')
    expect(screen.getByTestId('face-label-no_match')).toHaveTextContent('No match')
    expect(screen.getByTestId('face-label-low_quality')).toHaveTextContent('low quality')
    expect(screen.getByTestId('live-names-disclaimer')).toHaveTextContent(LIVE_NAMES_DISCLAIMER)
    expect(document.body.textContent).not.toMatch(FORBIDDEN_RE)
  })

  it('shows demo banner, Getting started when 0 faces, Quick Start Phone QR, and 3s In view now chips', async () => {
    api.getDashboardSummary.mockResolvedValue({
      timezone: 'UTC',
      generated_at_local: '2026-12-03 06:00',
      review_policy: 'off',
      calibration: { calibrated: false },
      kpis: { registered_faces: 0, total_active_persons: 0, cameras_online: 0, cameras_enabled: 0, pending_reviews: 0, open_alerts: 0 },
      alerts_summary: { open_total: 0, elevated_open: 0 },
      live_candidate_feed: [],
      recent_alerts: [],
      processing_rows: [],
      camera_strip: [],
      compact_floor_plans: [],
    })
    api.startDemoQuickPhone.mockResolvedValue({
      camera_id: 9,
      camera_code: 'DEMO-PHONE',
      session_id: 's-ph',
      status: 'waiting_for_source',
      urls: [{ label: 'Wi-Fi (192.168.1.55)', url: 'https://192.168.1.55:8000/mobile-camera?camera=DEMO-PHONE' }],
      qr_url: 'https://192.168.1.55:8000/mobile-camera?camera=DEMO-PHONE',
    })

    renderApp('/')
    expect(await screen.findByTestId('demo-mode-badge')).toHaveTextContent('Demo mode')
    expect(await screen.findByTestId('getting-started-card')).toBeInTheDocument()
    expect(screen.getByTestId('quick-start-no-enrolled-warning')).toBeInTheDocument()

    // Quick Start Phone QR generates mobile link directly
    fireEvent.click(screen.getByTestId('quick-phone-btn'))
    await waitFor(() => expect(api.startDemoQuickPhone).toHaveBeenCalled())
    expect(await screen.findByTestId('quick-phone-qr')).toHaveAttribute('src', 'data:image/png;base64,MOCKQR')

    // Simulate "In view now" live chip appearance
    act(() => {
      window.dispatchEvent(
        new CustomEvent('publivex:live-candidates-seen', {
          detail: { camera_code: 'DEMO-PHONE', faces: [{ kind: 'candidate', label: 'Alice Demo', score: 0.72 }] },
        }),
      )
    })
    expect(await screen.findByTestId('in-view-now-strip')).toHaveTextContent('Alice Demo (DEMO-PHONE)')
    expect(screen.getByRole('main').textContent).not.toMatch(FORBIDDEN_RE)
  })

  it('supports Mark all as seen on AlertsPage and honest Machine match / Optional review labels in History & Tracking/Reports', async () => {
    api.acknowledgeAllAlerts.mockResolvedValue({ acknowledged_count: 1, summary: { open_total: 0 } })
    renderApp('/alerts', { ...DEMO_ADMIN, review_policy: 'optional' })
    const ackAllBtn = await screen.findByTestId('alerts-ack-all-btn')
    fireEvent.click(ackAllBtn)
    await waitFor(() => expect(api.acknowledgeAllAlerts).toHaveBeenCalled())
    expect(screen.getByTestId('alert-unacked-age-11')).toHaveTextContent('optional in demo')
    cleanup()

    // DetectionHistory shows Machine match + Optional review
    api.getRealDetections.mockResolvedValue({
      items: [
        {
          id: 51,
          camera_id: 1,
          camera_code_snapshot: 'DEMO-VIDEO',
          camera_name_snapshot: 'Demo Video',
          person_id: 1,
          case_ref_snapshot: 'CASE-10B',
          person_display_name: 'Alice Demo',
          review_status: 'pending',
          similarity_score: 0.68,
          threshold_used: 0.55,
          det_score: 0.91,
          face_px: 120,
          evidence_state: 'active',
          has_evidence: true,
          ingested_at: '2026-12-03T06:00:00Z',
        },
      ],
      total: 1,
      page: 1,
      page_size: 25,
    })
    renderApp('/history', { ...DEMO_ADMIN, review_policy: 'optional' })
    expect(await screen.findByText(/Machine match • Optional review/i)).toBeInTheDocument()
    cleanup()

    // TrackingPage shows No human-verified sighting (review is optional in demo mode)
    api.getTimelinePersons.mockResolvedValue({
      items: [{ person_id: 1, case_ref: 'CASE-10B', display_name: 'Alice Demo', case_type: 'other', status: 'active' }],
      total: 1,
    })
    api.getPersonTimeline.mockResolvedValue({
      person: { person_id: 1, case_ref: 'CASE-10B', display_name: 'Alice Demo', case_type: 'other', status: 'active' },
      review_policy: 'optional',
      disclaimer: 'Machine match timeline',
      total_matching_events: 1,
      confirmed_count: 0,
      pending_count: 1,
      rejected_count: 0,
      last_confirmed_sighting: null,
      last_machine_matched_event: {
        id: 51,
        camera_code_snapshot: 'DEMO-VIDEO',
        event_time: '2026-12-03T06:00:00Z',
      },
      last_confirmed_caption: 'No human-verified sighting (review is optional in demo mode)',
      visits: [],
      gaps: [],
      unplaced_events: [],
      camera_records: [],
    })
    api.getPersonTimelineMap.mockResolvedValue({ plans: [], unplaced_cameras: [], stale_placements: [], unplaced_events: [] })
    renderApp('/tracking?person_id=1')
    expect(await screen.findByText('No human-verified sighting (review is optional in demo mode)')).toBeInTheDocument()
    expect(screen.getByText(/Last machine-matched:/i)).toBeInTheDocument()
    cleanup()

    // SettingsPage allows review_policy & live overlay update in demo, shows PII warning in operational
    api.updateMatchingSettings.mockResolvedValue({ settings: { review_policy: 'required' }, calibration: { calibrated: false } })
    api.updateLiveOverlaySettings.mockResolvedValue({ show_names: false, show_score: true, show_no_match_label: false, show_landmarks: false })
    renderApp('/settings')
    const revSelect = await screen.findByTestId('settings-review-policy')
    expect(revSelect).not.toBeDisabled()
    fireEvent.change(revSelect, { target: { value: 'required' } })
    fireEvent.submit(screen.getByTestId('real-matching-settings-form'))
    await waitFor(() => expect(api.updateMatchingSettings).toHaveBeenCalledWith(expect.objectContaining({ review_policy: 'required' })))

    fireEvent.submit(screen.getByTestId('live-overlay-settings-form'))
    await waitFor(() => expect(api.updateLiveOverlaySettings).toHaveBeenCalled())
    cleanup()

    // Operational SettingsPage locks review_policy and shows PII warning if show_names is checked
    api.getSystemHealth.mockResolvedValue({
      status: 'ok',
      phase: '10B',
      deployment_mode: 'operational',
      review_policy: 'required',
      face_engine: { state: 'ready', model_name: 'buffalo_l', providers_in_use: ['CPUExecutionProvider'] },
    })
    api.getMatchingSettings.mockResolvedValue({
      settings: {
        match_threshold: 0.55,
        ambiguity_margin: 0.05,
        uncertain_margin: 0.05,
        probe_min_det_score: 0.6,
        probe_min_face_px: 50,
        dedup_window_seconds: 30,
        review_policy: 'required',
      },
      calibration: { calibrated: true },
    })
    api.getLiveOverlaySettings.mockResolvedValue({
      show_names: true,
      show_score: true,
      show_no_match_label: false,
      show_landmarks: false,
      deployment_mode: 'operational',
    })
    renderApp('/settings', { ...DEMO_ADMIN, deployment_mode: 'operational', review_policy: 'required' })
    expect(await screen.findByTestId('settings-review-policy')).toBeDisabled()
    expect(screen.getByTestId('overlay-operational-pii-warning')).toBeInTheDocument()
    cleanup()

    // MobileCamera preselects ?camera=DEMO-PHONE cleanly
    api.getMyMobileCameras.mockResolvedValue([
      { id: 1, camera_id: 'MOB-OTHER', name: 'Other', source_type: 'MOBILE', source_mode: 'LIVE', is_enabled: true, location: { path: 'A' } },
      { id: 9, camera_id: 'DEMO-PHONE', name: 'Demo Phone', source_type: 'MOBILE', source_mode: 'LIVE', is_enabled: true, location: { path: 'Demo / Demo Room' } },
    ])
    renderApp('/mobile-camera?camera=DEMO-PHONE', OP_NO_BIO)
    expect(await screen.findByRole('combobox')).toHaveValue('9')
  })
})
