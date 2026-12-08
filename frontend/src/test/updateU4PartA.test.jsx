import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { FaceOverlay } from '../components/FaceOverlay'
import { LivePanel } from '../components/LivePanel'
import { AuthProvider } from '../context/AuthContext'
import { ToastProvider } from '../context/ToastContext'
import { MemoryRouter } from 'react-router-dom'
import * as api from '../services/api'
import { avoidLabelOverlaps, formatMachineMatchTag } from '../utils/faceOverlayGeometry'
import { createSyncPlaybackController } from '../utils/syncPlayback'
import { renderWithApp } from './testUtils'

vi.mock('../services/api', async (importOriginal) => {
  const actual = await importOriginal()
  return {
    ...actual,
    getUsers: vi.fn(),
    getSystemHealth: vi.fn(),
    getMatchingSettings: vi.fn(),
    updateMatchingSettings: vi.fn(),
    getLiveOverlaySettings: vi.fn(),
    updateLiveOverlaySettings: vi.fn(),
    getDetectionReviewStats: vi.fn(),
    getRetentionOverview: vi.fn(),
    getAdminStorageSummary: vi.fn(),
    getIntegrityStatus: vi.fn(),
    getBackupInventory: vi.fn(),
    getCameras: vi.fn(),
    getDashboardSummary: vi.fn(),
    getDashboardLatestDetections: vi.fn(),
    getDashboardSeries: vi.fn(),
    getDemoStatus: vi.fn(),
    getAlertsSummary: vi.fn(),
    createWsTicket: vi.fn(),
    getRealDetections: vi.fn(),
  }
})

const DEMO_ADMIN_U4 = {
  id: 1,
  username: 'admin',
  display_name: 'Demo Admin',
  role: 'admin',
  permissions: ['biometric_view', 'enroll', 'processing_control'],
  must_change_password: false,
  deployment_mode: 'demo',
  review_policy: 'off',
  live_overlay: {
    show_names: true,
    uncertain_shows_name: true,
    show_score: false,
    show_no_match_label: false,
    show_landmarks: false,
    overlay_style: 'reference',
    name_bar_size: 'standard',
    show_unregistered_boxes: false,
    show_case_type_tag: false,
    snapshot_draw_box: false,
  },
}

describe('Update Pass U4 Part A: Live Highlight Style, Interpolation & Display Settings', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    api.createWsTicket.mockRejectedValue(new Error('No WS in jsdom'))
    api.getUsers.mockResolvedValue([])
    api.getSystemHealth.mockResolvedValue({
      status: 'ok',
      deployment_mode: 'demo',
      review_policy: 'off',
      live_overlay: DEMO_ADMIN_U4.live_overlay,
      face_engine: { state: 'ready', model_name: 'buffalo_l', providers_in_use: ['CPUExecutionProvider'] },
      ocr_available: false,
    })
    api.getMatchingSettings.mockResolvedValue({
      settings: {
        match_threshold: 0.45,
        ambiguity_margin: 0.05,
        uncertain_margin: 0.05,
        probe_min_det_score: 0.55,
        probe_min_face_px: 36,
        dedup_window_seconds: 15,
        review_policy: 'off',
      },
      calibration: { calibrated: false },
    })
    api.getLiveOverlaySettings.mockResolvedValue(DEMO_ADMIN_U4.live_overlay)
    api.updateLiveOverlaySettings.mockResolvedValue({
      ...DEMO_ADMIN_U4.live_overlay,
      overlay_style: 'green',
      name_bar_size: 'large',
      show_unregistered_boxes: true,
      show_case_type_tag: true,
    })
    api.getDetectionReviewStats.mockResolvedValue({ bands: [], total_reviewed: 0 })
    api.getRetentionOverview.mockResolvedValue({ rules: [], counts: {} })
    api.getAdminStorageSummary.mockResolvedValue({ sqlite: {}, media: [] })
    api.getIntegrityStatus.mockResolvedValue({ healthy: true, checks: [] })
    api.getBackupInventory.mockResolvedValue({ backups: [] })
    api.getCameras.mockResolvedValue([
      {
        id: 1,
        camera_id: 'CAM-1',
        name: 'Gate Cam',
        source_type: 'CCTV',
        source_mode: 'LIVE',
        is_enabled: true,
        status: 'online',
        location: { path: 'Demo / Lobby' },
        processing: { state: 'idle' },
      },
    ])
    api.getDashboardSummary.mockResolvedValue({
      timezone: 'UTC',
      generated_at_local: '2026-12-06 10:00:00 UTC',
      deployment_mode: 'demo',
      review_policy: 'off',
      calibration: { calibrated: false },
      kpis: { registered_faces: 1, total_active_persons: 1, cameras_online: 1, cameras_enabled: 1, open_alerts: 0 },
      alerts_summary: { open_total: 0, elevated_open: 0 },
      live_candidate_feed: [],
      recent_alerts: [],
      processing_rows: [],
      camera_strip: [],
    })
    api.getDashboardSeries.mockResolvedValue({ timezone: 'UTC', buckets: [], by_camera: [], totals: {} })
    api.getDashboardLatestDetections.mockResolvedValue({ items: [], total: 0 })
    api.getDemoStatus.mockResolvedValue(null)
    api.getAlertsSummary.mockResolvedValue({ open_total: 0, elevated_open: 0 })
    api.getRealDetections.mockResolvedValue({ items: [], total: 0 })
  })

  afterEach(() => {
    cleanup()
  })

  it('renders reference red boxes by default, amber Name?, Telugu/Hindi names, neutral case tag, and hides unregistered faces until enabled', () => {
    const { rerender } = render(
      <FaceOverlay
        containerSizeOverride={{ width: 640, height: 360 }}
        mediaWidth={640}
        mediaHeight={360}
        showNames
        uncertainShowsName
        faces={[
          {
            kind: 'candidate',
            label: 'రాహుల్ కుమార్ प्रिया शर्मा With A Very Long Display Name',
            case_type: 'missing_child',
            score: 0.81,
            bbox_norm: [0.05, 0.12, 0.25, 0.45],
          },
          {
            kind: 'uncertain',
            label: 'Priya Nair',
            uncertain: true,
            score: 0.54,
            bbox_norm: [0.35, 0.12, 0.55, 0.45],
          },
          { kind: 'no_match', bbox_norm: [0.65, 0.12, 0.8, 0.45] },
          { kind: 'low_quality', bbox_norm: [0.82, 0.12, 0.95, 0.45] },
        ]}
      />,
    )

    const candBox = screen.getByTestId('face-box-candidate')
    expect(candBox.className).toContain('border-[3px]')
    expect(candBox.className).toContain('border-[#ef4444]')
    const candLabel = screen.getByTestId('face-label-candidate')
    expect(candLabel.className).toContain('bg-[#ef4444]')
    expect(candLabel.className).toContain('text-white')
    expect(candLabel.style.minWidth).toBe('80px')
    expect(candLabel).toHaveAttribute('title', 'రాహుల్ కుమార్ प्रिया शर्मा With A Very Long Display Name')
    expect(candLabel).toHaveTextContent('రాహుల్ కుమార్ प्रिया शर्मा')

    const uncBox = screen.getByTestId('face-box-uncertain')
    expect(uncBox.className).toContain('border-[#f59e0b]')
    expect(screen.getByTestId('face-label-uncertain')).toHaveTextContent('Priya Nair?')
    expect(screen.getByTestId('face-label-uncertain').className).toContain('bg-[#f59e0b]')

    // Unregistered faces hidden by default!
    expect(screen.queryByTestId('face-box-no_match')).not.toBeInTheDocument()
    expect(screen.queryByTestId('face-box-low_quality')).not.toBeInTheDocument()

    // Opt-in green style + showUnregisteredBoxes + showCaseTypeTag
    rerender(
      <FaceOverlay
        containerSizeOverride={{ width: 640, height: 360 }}
        mediaWidth={640}
        mediaHeight={360}
        overlayStyle="green"
        nameBarSize="large"
        showUnregisteredBoxes
        showCaseTypeTag
        showNames
        uncertainShowsName
        faces={[
          { kind: 'candidate', label: 'Aarav', case_type: 'missing_child', score: 0.81, bbox_norm: [0.05, 0.12, 0.25, 0.45] },
          { kind: 'candidate', label: 'Case Neutral Name', case_type: 'suspect', score: 0.79, bbox_norm: [0.08, 0.15, 0.28, 0.48] },
          { kind: 'no_match', bbox_norm: [0.65, 0.12, 0.8, 0.45] },
        ]}
      />,
    )
    const boxes = screen.getAllByTestId('face-box-candidate')
    expect(boxes[0].className).toContain('border-[#22c55e]')
    const labels = screen.getAllByTestId('face-label-candidate')
    expect(labels[0]).toHaveTextContent('Aarav [missing child]')
    expect(labels[1].textContent).not.toMatch(/suspect/i)
    // Overlap avoidance nudged second overlapping label downward so labels do not share the exact top px
    expect(labels[0].style.top).not.toBe(labels[1].style.top)
    // Unregistered box shown in grey WITHOUT name label!
    expect(screen.getByTestId('face-box-no_match')).toBeInTheDocument()
    expect(screen.queryByTestId('face-label-no_match')).not.toBeInTheDocument()

    // Unit helpers double-check
    const rects = [{ left: 50, top: 100, width: 120, height: 24 }]
    const placed = avoidLabelOverlaps(rects, { left: 60, top: 105, width: 120, height: 24 }, 400, 300)
    expect(placed.top).toBeGreaterThanOrEqual(126)
    expect(formatMachineMatchTag({ kind: 'candidate', label: 'Bob', showCaseTypeTag: true, caseType: 'suspect' }).text).toBe('Bob')
  })

  it('smoothly interpolates boxes between keyframes, extrapolates <=0.4s, and holds <=1.2s', () => {
    const ctrl = createSyncPlaybackController()
    ctrl.pushAnalysisFrame({
      video_time_ms: 0,
      faces: [{ kind: 'candidate', local_track_id: 7, label: 'Alice', bbox_norm: [0.1, 0.2, 0.3, 0.4] }],
    })
    ctrl.pushAnalysisFrame({
      video_time_ms: 1000,
      faces: [{ kind: 'candidate', local_track_id: 7, label: 'Alice', bbox_norm: [0.5, 0.2, 0.7, 0.4] }],
    })
    const mid = ctrl.getOverlayForVideoTime(500)
    expect(mid?.faces?.[0]?.bbox_norm?.[0]).toBeCloseTo(0.3, 2)
    expect(mid?.faces?.[0]?.bbox_norm?.[2]).toBeCloseTo(0.5, 2)

    // After last keyframe at 1000ms: 300ms ahead extrapolates forward <= 0.4s
    const extrap = ctrl.getOverlayForVideoTime(1300)
    expect(extrap?.faces?.[0]?.bbox_norm?.[0]).toBeGreaterThan(0.5)
    // Past HOLD_SECONDS (1.2s after 1000ms = 2250ms): clears box completely
    expect(ctrl.getOverlayForVideoTime(2250)).toBeNull()
  })

  it('provides Settings > Live display controls with live illustrative preview and omits stacked banners in demo Dashboard', async () => {
    renderWithApp('/settings', DEMO_ADMIN_U4)

    fireEvent.click(await screen.findByRole('tab', { name: 'Live display' }))
    const tabPanel = await screen.findByTestId('settings-live-display-tab-panel')
    expect(tabPanel).toBeInTheDocument()

    const preview = screen.getByTestId('live-display-preview')
    expect(within(preview).getByTestId('face-box-candidate').className).toContain('border-[#ef4444]')
    expect(within(preview).queryByTestId('face-box-no_match')).not.toBeInTheDocument()

    fireEvent.click(within(tabPanel).getByLabelText(/Green highlight bar/i))
    fireEvent.click(within(tabPanel).getByLabelText(/Show boxes for unregistered faces/i))
    fireEvent.click(within(tabPanel).getByLabelText(/Show neutral category tag/i))
    fireEvent.change(within(tabPanel).getByLabelText(/Name bar size/i), { target: { value: 'large' } })

    expect(within(preview).getByTestId('face-box-candidate').className).toContain('border-[#22c55e]')
    expect(within(preview).getByTestId('face-box-no_match')).toBeInTheDocument()
    expect(within(preview).getByTestId('face-label-candidate')).toHaveTextContent('Aarav Patel [missing child]')

    fireEvent.submit(within(tabPanel).getByTestId('live-overlay-settings-form'))
    await waitFor(() => {
      expect(api.updateLiveOverlaySettings).toHaveBeenCalledWith(
        expect.objectContaining({
          overlay_style: 'green',
          name_bar_size: 'large',
          show_unregistered_boxes: true,
          show_case_type_tag: true,
        }),
      )
    })
    cleanup()

    // Demo mode keeps one unobtrusive Demo mode badge instead of stacked full-width banners on every player
    renderWithApp('/', DEMO_ADMIN_U4)
    expect(await screen.findByTestId('demo-mode-badge')).toHaveTextContent('Demo mode')
    expect(screen.queryByTestId('demo-mode-banner')).not.toBeInTheDocument()
    expect(screen.queryByTestId('player-names-disclaimer-1')).not.toBeInTheDocument()
    expect(screen.queryByTestId('player-names-disclaimer-2')).not.toBeInTheDocument()
    cleanup()

    // LivePanel itself in demo mode does not render per-panel disclaimer banner even when a face name is present
    render(
      <MemoryRouter>
        <AuthProvider initialUser={DEMO_ADMIN_U4}>
          <ToastProvider>
            <LivePanel panelNumber={1} enabledCameras={[]} selectedCameraId="" onSelectCamera={() => {}} />
          </ToastProvider>
        </AuthProvider>
      </MemoryRouter>,
    )
    expect(screen.queryByTestId('player-names-disclaimer-1')).not.toBeInTheDocument()
  })
})
