import { fireEvent, screen, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import * as api from '../services/api'
import { ADMIN_USER, renderWithApp } from './testUtils'

vi.mock('../services/api', async (importOriginal) => {
  const actual = await importOriginal()
  return {
    ...actual,
    getStoredToken: vi.fn(() => 'tok'),
    getDashboardBootstrap: vi.fn(),
    getDashboardSummary: vi.fn(),
    getDashboardSeries: vi.fn(),
    getDashboardLatestDetections: vi.fn(),
    getDemoStatus: vi.fn(),
    getCameras: vi.fn(),
    getSystemHealth: vi.fn(),
    getRealDetections: vi.fn(),
    getPersons: vi.fn(),
    getAlertsSummary: vi.fn(),
    getUsers: vi.fn(),
    getMatchingSettings: vi.fn(),
    getLiveOverlaySettings: vi.fn(),
    getDetectionReviewStats: vi.fn(),
    getRetentionOverview: vi.fn(),
    getAdminStorageSummary: vi.fn(),
    getIntegrityStatus: vi.fn(),
    getBackupInventory: vi.fn(),
    warmupEngine: vi.fn(),
    reextractReferenceEmbeddings: vi.fn(),
    createWsTicket: vi.fn(),
  }
})

const DEMO_ADMIN = {
  ...ADMIN_USER,
  deployment_mode: 'demo',
  review_policy: 'off',
  permissions: ['biometric_view', 'enroll', 'review', 'processing_control'],
}

describe('Update Pass U4 Part F & Part H: Speed Optimizations & Model Status / Re-extraction', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    window.localStorage.clear()
    api.createWsTicket.mockResolvedValue({ ticket: 'ws-part-f' })
    api.getAlertsSummary.mockResolvedValue({
      open_total: 0,
      elevated_open: 0,
      acknowledged_total: 0,
      open_by_type: { potential_match: 0, camera_offline: 0 },
      oldest_open_age_seconds: null,
    })
  })

  it('Dashboard uses single-shot getDashboardBootstrap via React Query cleanly', async () => {
    api.getDashboardBootstrap.mockResolvedValue({
      summary: {
        timezone: 'UTC',
        generated_at_local: '2026-12-06 10:00:00 UTC',
        review_policy: 'off',
        calibration: { calibrated: false },
        kpis: { registered_faces: 1, cameras_enabled: 1, cameras_total: 1, cameras_online: 0 },
        camera_strip: [],
        processing_rows: [],
        live_candidate_feed: [],
        recent_alerts: [],
      },
      series: { buckets: [], total: 0 },
      demo_status: { deployment_mode: 'demo', quick_phone_camera: null },
      latest_detections: { items: [], total: 0 },
      cameras: [{ id: 1, camera_id: 'CAM-1', name: 'Lobby', is_enabled: true, status: 'configured' }],
      health: {
        status: 'ok',
        face_engine: { state: 'ready', model_name: 'buffalo_l', workers: 2 },
      },
    })

    renderWithApp('/', DEMO_ADMIN)
    expect(await screen.findByText('Live Monitoring Panels')).toBeInTheDocument()
    await waitFor(() => {
      expect(api.getDashboardBootstrap).toHaveBeenCalledTimes(1)
    })
    expect(api.getDashboardSummary).not.toHaveBeenCalled()
    expect(api.getDashboardSeries).not.toHaveBeenCalled()
  })

  it('DetectionHistoryPage debounces search typing before calling getRealDetections', async () => {
    api.getCameras.mockResolvedValue([])
    api.getPersons.mockResolvedValue({ items: [], total: 0, page: 1, page_size: 50 })
    api.getRealDetections.mockResolvedValue({ items: [], total: 0, page: 1, page_size: 20 })

    renderWithApp('/history', DEMO_ADMIN)
    await waitFor(() => {
      expect(api.getRealDetections).toHaveBeenCalledTimes(1)
    })

    const searchBox = await screen.findByPlaceholderText(/Search DET-/i)
    fireEvent.change(searchBox, { target: { value: 'D' } })
    fireEvent.change(searchBox, { target: { value: 'DE' } })
    fireEvent.change(searchBox, { target: { value: 'DET-42' } })

    // Immediately after rapid keystrokes, still only initial fetch
    expect(api.getRealDetections).toHaveBeenCalledTimes(1)

    // After 280ms debounce expires, a single coalesced search fires
    await waitFor(
      () => {
        expect(api.getRealDetections).toHaveBeenCalledTimes(2)
        expect(api.getRealDetections).toHaveBeenLastCalledWith(
          expect.objectContaining({ q: 'DET-42', page: 1 }),
        )
      },
      { timeout: 1500 },
    )
  })

  it('Settings Model status renders ONNX checksums, DirectML/pipeline flags, and Re-extract features button', async () => {
    api.getUsers.mockResolvedValue([])
    api.getMatchingSettings.mockResolvedValue({
      settings: {
        match_threshold: 0.65,
        ambiguity_margin: 0.08,
        uncertain_margin: 0.05,
        probe_min_det_score: 0.55,
        probe_min_face_px: 45,
        dedup_window_seconds: 15,
      },
      calibration: { calibrated: false },
      validation: {},
    })
    api.getLiveOverlaySettings.mockResolvedValue({
      box_color_mode: 'red',
      show_names: true,
      show_case_type_tag: false,
      uncertain_shows_name: true,
      show_score: false,
      show_unregistered: false,
      show_low_quality: false,
      show_landmarks: false,
      box_style: 'solid',
      box_thickness: 2,
      snapshot_draw_box: false,
    })
    api.getDetectionReviewStats.mockResolvedValue({ pending: 0, verified: 0, rejected: 0 })
    api.getRetentionOverview.mockResolvedValue({ policies: {} })
    api.getAdminStorageSummary.mockResolvedValue({ database: {}, storage: {} })
    api.getIntegrityStatus.mockResolvedValue({})
    api.getBackupInventory.mockResolvedValue({ items: [] })
    api.getSystemHealth.mockResolvedValue({
      status: 'ok',
      ocr_available: true,
      face_engine: {
        state: 'ready',
        model_name: 'buffalo_l/w600k_r50',
        model_version: 'buffalo_l-4c06341c33c2',
        dimension: 512,
        detector: 'buffalo_l/det_10g',
        providers_in_use: ['DmlExecutionProvider', 'CPUExecutionProvider'],
        detector_profile: 'balanced',
        analysis_det_size: 480,
        workers: 2,
        frame_gate_enabled: true,
        reid_cache_enabled: true,
        ocr_available: true,
        onnx_files: [
          { name: 'det_10g.onnx', size_bytes: 16920000, sha256: '5838f7fe053675b1c7a08b633df49e7af5495704' },
          { name: 'w600k_r50.onnx', size_bytes: 174380000, sha256: '4c06341c33c2ca1f86781dab0e829f88ad5b64be' },
        ],
      },
    })
    api.reextractReferenceEmbeddings.mockResolvedValue({
      dry_run: false,
      total: 4,
      updated: 3,
      skipped: 0,
      failed: 1,
      model_name: 'buffalo_l/w600k_r50',
      model_version: 'buffalo_l-4c06341c33c2',
    })

    renderWithApp('/settings', DEMO_ADMIN)
    expect(await screen.findByText('Face Engine Model Status')).toBeInTheDocument()
    expect(screen.getByText(/DirectML GPU/)).toBeInTheDocument()
    expect(screen.getByText(/balanced • det_size 480 • 2w/)).toBeInTheDocument()
    expect(screen.getByText(/det_10g\.onnx/)).toBeInTheDocument()
    expect(screen.getByText(/5838f7fe0536/)).toBeInTheDocument()
    expect(screen.getByText(/w600k_r50\.onnx/)).toBeInTheDocument()

    const reBtn = screen.getByTestId('reextract-embeddings-btn')
    fireEvent.click(reBtn)
    await waitFor(() => {
      expect(api.reextractReferenceEmbeddings).toHaveBeenCalledTimes(1)
    })
    expect(await screen.findByTestId('reextract-embeddings-summary')).toHaveTextContent(
      'Re-extracted 3 of 4 active photos (1 failed — prior vectors kept).',
    )
  })
})
