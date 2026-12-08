import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { MemoryRouter } from 'react-router-dom'
import { AuthProvider } from '../context/AuthContext'
import { ToastProvider } from '../context/ToastContext'
import { DetectionDetailModal, EvidenceThumbnail } from '../components/DetectionDetailModal'
import { FaceOverlay } from '../components/FaceOverlay'
import { LivePanel } from '../components/LivePanel'
import * as api from '../services/api'
import { ADMIN_USER, renderWithApp } from './testUtils'

vi.mock('../services/api', async (importOriginal) => {
  const actual = await importOriginal()
  return {
    ...actual,
    getSystemHealth: vi.fn(),
    getDashboardSummary: vi.fn(),
    getDashboardSeries: vi.fn(),
    getDashboardLatestDetections: vi.fn(),
    getDemoStatus: vi.fn(),
    getCameras: vi.fn(),
    getProcessingSessions: vi.fn(),
    getRealDetections: vi.fn(),
    getDetectionDetail: vi.fn(),
    fetchDetectionEvidenceBlob: vi.fn(),
    fetchPersonImageBlob: vi.fn(),
    getPersons: vi.fn(),
    getPerson: vi.fn(),
    analyzePhoto: vi.fn(),
    addPersonReferencePhoto: vi.fn(),
    removePersonReferencePhoto: vi.fn(),
    getAlerts: vi.fn(),
    getAlertsSummary: vi.fn(),
    getVideos: vi.fn(),
    uploadLibraryVideo: vi.fn(),
    detectVideoTimeOverlay: vi.fn(),
    processLibraryVideo: vi.fn(),
    stopProcessingSession: vi.fn(),
    createVideoPlaybackTicket: vi.fn(),
    getVideoOverlay: vi.fn(),
    getMatchingSettings: vi.fn(),
    updateMatchingSettings: vi.fn(),
    getLiveOverlaySettings: vi.fn(),
    updateLiveOverlaySettings: vi.fn(),
    getDetectionReviewStats: vi.fn(),
    createWsTicket: vi.fn(),
    getMyMobileCameras: vi.fn(),
  }
})

class FakeOfflineWs {
  constructor(url) {
    this.url = url
    this.readyState = 1
    this.binaryType = 'arraybuffer'
    this.closed = false
    FakeOfflineWs.instances.push(this)
    setTimeout(() => {
      if (this.onopen) this.onopen({})
      if (url.includes('/ws/frames/') && this.onmessage) {
        this.onmessage({
          data: JSON.stringify({
            type: 'analysis_result',
            camera_id: 99,
            session_id: 'sess-off-live-1',
            seq: 1,
            video_time_ms: 0,
            frame_width: 640,
            frame_height: 360,
            lag_ms: 40,
            faces: [
              { kind: 'candidate', label: 'Aarav Patel', score: 0.78, bbox_norm: [0.2, 0.2, 0.4, 0.5] },
              { kind: 'uncertain', label: 'Priya Nair', score: 0.53, bbox_norm: [0.55, 0.2, 0.75, 0.5] },
            ],
            coverage: { ratio: 1.0, rolling_60s_ratio: 1.0, rolling_60s_sampled: 1, low_coverage_warning: false },
          }),
        })
      }
    }, 0)
  }
  send() {}
  close() {
    this.closed = true
  }
}
FakeOfflineWs.instances = []

const DEMO_ADMIN_OFF = {
  ...ADMIN_USER,
  deployment_mode: 'demo',
  review_policy: 'off',
  permissions: ['biometric_view', 'enroll', 'review', 'processing_control'],
}

describe('Update Pass U2 Frontend Suite (Parts A-F)', () => {
  let origWs
  let origCreateUrl
  let origRevokeUrl

  beforeEach(() => {
    vi.clearAllMocks()
    FakeOfflineWs.instances = []
    window.localStorage.clear()
    window.sessionStorage.setItem('publivex_access_token', 'tok-u2')
    origWs = window.WebSocket
    origCreateUrl = URL.createObjectURL
    origRevokeUrl = URL.revokeObjectURL
    URL.createObjectURL = vi.fn(() => 'blob:u2-mock')
    URL.revokeObjectURL = vi.fn()

    api.createWsTicket.mockResolvedValue({ ticket: 'tk-u2', purpose: 'frames', expires_in_seconds: 30 })
    api.getSystemHealth.mockResolvedValue({
      status: 'ok',
      deployment_mode: 'demo',
      review_policy: 'off',
      ocr_available: true,
      ocr_engine: 'rapidocr-onnxruntime 1.4.4',
      webrtc_available: true,
      face_engine: { state: 'ready', model_name: 'buffalo_l', providers_in_use: ['CPUExecutionProvider'] },
    })
    api.getDemoStatus.mockResolvedValue({
      deployment_mode: 'demo',
      review_policy: 'off',
      enrolled_count: 1,
      quick_phone_camera: null,
    })
    api.getCameras.mockResolvedValue([])
    api.getProcessingSessions.mockResolvedValue([])
    api.getAlertsSummary.mockResolvedValue({
      open_total: 1,
      elevated_open: 0,
      acknowledged_total: 0,
      unacked_warn_count: 0,
    })
    api.getAlerts.mockResolvedValue({
      items: [
        {
          id: 91,
          alert_type: 'camera_offline',
          priority: 'normal',
          severity: 'medium',
          status: 'open',
          resolution: null,
          camera_id: 2,
          camera_code: 'CAM-02',
          camera_name: 'Gate',
          location_path: 'Hub / Gate',
          occurrence_count: 1,
          age_seconds: 120,
          is_unacked_warn: false,
          created_at: '2026-12-05T08:00:00Z',
          created_at_display: '2026-12-05 08:00:00 UTC',
        },
      ],
      total: 1,
      page: 1,
      page_size: 25,
    })
    api.fetchDetectionEvidenceBlob.mockResolvedValue(new Blob([new Uint8Array([0xff, 0xd8])], { type: 'image/jpeg' }))
    api.fetchPersonImageBlob.mockResolvedValue(new Blob([new Uint8Array([0xff, 0xd8])], { type: 'image/jpeg' }))
    api.getPersons.mockResolvedValue({
      items: [
        {
          id: 7,
          case_ref: 'CASE-P7',
          display_name: 'Priya Nair',
          case_type: 'other',
          status: 'active',
          enrollment_status: 'enrolled',
          has_reference_image: true,
          active_photo_count: 2,
          max_reference_photos: 5,
          model: { name: 'buffalo_l', dimension: 512 },
          created_at: '2026-12-05T08:00:00Z',
        },
      ],
      total: 1,
      page: 1,
      page_size: 20,
    })
    api.getPerson.mockResolvedValue({
      id: 7,
      case_ref: 'CASE-P7',
      display_name: 'Priya Nair',
      case_type: 'other',
      status: 'active',
      enrollment_status: 'enrolled',
      has_reference_image: true,
      active_photo_count: 2,
      max_reference_photos: 5,
      created_by: 'admin',
      created_at: '2026-12-05T08:00:00Z',
      model: { name: 'buffalo_l', version: 'v1', dimension: 512 },
      detector: { name: 'scrfd', version: 'v1' },
      embeddings: [
        { id: 101, is_active: true, has_image: true, det_score: 0.92, face_px: 128 },
        { id: 102, is_active: true, has_image: true, det_score: 0.88, face_px: 112 },
      ],
    })
    api.getDashboardSummary.mockResolvedValue({
      timezone: 'UTC',
      generated_at_local: '2026-12-05 08:00:00 UTC',
      review_policy: 'off',
      calibration: { calibrated: false },
      kpis: {
        registered_faces: 1,
        total_active_persons: 1,
        cameras_online: 0,
        cameras_enabled: 0,
        cameras_total: 0,
        max_active_sources: null,
        max_live_panel_sessions: 4,
        max_batch_video_sessions: 4,
        active_processing_sources: 0,
        max_concurrent_processing: 8,
        candidate_events_today: 2,
        total_detections: 2,
        open_alerts: 1,
        elevated_open_alerts: 0,
      },
      live_candidate_feed: [
        {
          id: 501,
          detection_ref: 'DET-000501',
          case_ref: 'CASE-P7',
          person_display_name: 'Priya Nair',
          camera_code: 'OFFLINE-VIDEO-1',
          location_path: 'Offline videos',
          similarity_score: 0.78,
          review_status: 'pending',
          event_time: '2026-12-05T07:59:50Z',
          event_time_display: '2026-12-05 07:59:50 UTC',
          source_label: 'Offline video (uploaded file)',
          has_evidence: true,
          sighting_count: 1,
          bbox_json: { crop_bbox_norm: [0.25, 0.25, 0.75, 0.75] },
        },
      ],
      recent_alerts: [],
      camera_strip: [],
      processing_rows: [],
      compact_floor_plans: [],
    })
    api.getDashboardLatestDetections.mockResolvedValue({
      items: [
        {
          id: 501,
          detection_ref: 'DET-000501',
          case_ref: 'CASE-P7',
          person_display_name: 'Priya Nair',
          camera_code: 'OFFLINE-VIDEO-1',
          location_path: 'Offline videos',
          similarity_score: 0.78,
          review_status: 'pending',
          event_time: '2026-12-05T07:59:50Z',
          event_time_display: '2026-12-05 07:59:50 UTC',
          source_label: 'Offline video (uploaded file)',
          has_evidence: true,
          sighting_count: 1,
          bbox_json: { crop_bbox_norm: [0.25, 0.25, 0.75, 0.75] },
        },
      ],
      total: 1,
    })
    api.getDashboardSeries.mockResolvedValue({ timezone: 'UTC', buckets: [], by_camera: [] })
  })

  afterEach(() => {
    window.WebSocket = origWs
    URL.createObjectURL = origCreateUrl
    URL.revokeObjectURL = origRevokeUrl
    cleanup()
  })

  it('Part A: FaceOverlay renders green confident Name below, amber Name? for uncertain, dashed grey low_quality, and EvidenceThumbnail context box', async () => {
    render(
      <div className="relative h-64 w-96">
        <FaceOverlay
          containerSizeOverride={{ width: 640, height: 360 }}
          mediaWidth={640}
          mediaHeight={360}
          showNames
          uncertainShowsName
          showScore={false}
          showNoMatchLabel={false}
          overlayStyle="green"
          showUnregisteredBoxes
          faces={[
            { kind: 'candidate', label: 'Aarav Patel', score: 0.81, bbox_norm: [0.05, 0.1, 0.3, 0.5] },
            { kind: 'uncertain', label: 'Priya Nair', score: 0.54, uncertain: true, bbox_norm: [0.35, 0.1, 0.6, 0.5] },
            { kind: 'low_quality', bbox_norm: [0.65, 0.1, 0.85, 0.5] },
            { kind: 'no_match', bbox_norm: [0.86, 0.1, 0.96, 0.5] },
          ]}
        />
      </div>,
    )

    const candBox = screen.getByTestId('face-box-candidate')
    expect(candBox.className).toContain('border-[3px]')
    expect(candBox.className).toContain('border-[#22c55e]')
    expect(screen.getByTestId('face-label-candidate')).toHaveTextContent('Aarav Patel')
    expect(screen.getByTestId('face-label-candidate')).not.toHaveTextContent('0.81')

    const uncBox = screen.getByTestId('face-box-uncertain')
    expect(uncBox.className).toContain('border-[#f59e0b]')
    expect(screen.getByTestId('face-label-uncertain')).toHaveTextContent('Priya Nair?')

    const lowBox = screen.getByTestId('face-box-low_quality')
    expect(lowBox.className).toContain('border-dashed')

    expect(screen.queryByTestId('face-label-no_match')).not.toBeInTheDocument()
    expect(screen.getByTestId('live-names-disclaimer')).toHaveTextContent(
      'Names are machine matches from enrolled faces, not human-verified.',
    )

    // EvidenceThumbnail renders context-crop box overlay
    render(
      <MemoryRouter>
        <AuthProvider initialUser={DEMO_ADMIN_OFF}>
          <EvidenceThumbnail
            row={{
              id: 501,
              case_ref_snapshot: 'CASE-P7',
              person_display_name: 'Priya Nair',
              uncertain: true,
              has_evidence: true,
              bbox_json: { crop_bbox_norm: { x1: 0.25, y1: 0.25, x2: 0.75, y2: 0.75 } },
            }}
          />
        </AuthProvider>
      </MemoryRouter>,
    )
    const plainSnap = await screen.findByTestId('snapshot-plain')
    expect(plainSnap).toBeInTheDocument()
    expect(screen.queryByTestId('snapshot-box-tag')).not.toBeInTheDocument()

    // Opt-in snapshot_draw_box renders overlay box & uncertain '?' name tag cleanly
    render(
      <MemoryRouter>
        <AuthProvider
          initialUser={{
            ...DEMO_ADMIN_OFF,
            live_overlay: { ...DEMO_ADMIN_OFF.live_overlay, snapshot_draw_box: true },
          }}
        >
          <EvidenceThumbnail
            row={{
              id: 502,
              case_ref_snapshot: 'CASE-P7',
              person_display_name: 'Priya Nair',
              uncertain: true,
              has_evidence: true,
              bbox_json: { crop_bbox_norm: { x1: 0.25, y1: 0.25, x2: 0.75, y2: 0.75 } },
            }}
          />
        </AuthProvider>
      </MemoryRouter>,
    )
    const snapBox = await screen.findByTestId('snapshot-with-context-box')
    expect(snapBox).toHaveTextContent('Priya Nair?')
  })

  it('Part E: review_policy=off hides review columns/modals, Potential Match alerts tab, and Pending Reviews KPI', async () => {
    api.getRealDetections.mockResolvedValue({
      items: [
        {
          id: 88,
          detection_ref: 'DET-000088',
          person_id: 7,
          case_ref_snapshot: 'CASE-P7',
          person_display_name: 'Priya Nair',
          camera_id: 1,
          camera_code_snapshot: 'OFFLINE-VIDEO-1',
          location_path_snapshot: 'Offline videos',
          source_label: 'Offline video (uploaded file)',
          event_time: '2026-12-05T08:00:00Z',
          timestamp_source: 'video_overlay_ocr',
          similarity_score: 0.76,
          review_status: 'pending',
          has_evidence: true,
          bbox_json: { crop_bbox_norm: [0.2, 0.2, 0.8, 0.8] },
        },
      ],
      total: 1,
      page: 1,
      page_size: 20,
    })

    renderWithApp('/history', DEMO_ADMIN_OFF)
    expect(await screen.findByText('Time from on-screen clock (OCR)')).toBeInTheDocument()
    expect(screen.getByText('Machine match')).toBeInTheDocument()
    expect(screen.queryByLabelText('Review Status')).not.toBeInTheDocument()
    expect(screen.queryByText(/^Review Status$/i)).not.toBeInTheDocument()
    expect(screen.getByRole('option', { name: 'Oldest' })).toBeInTheDocument()
    expect(screen.getByRole('option', { name: 'Offline video (uploaded file)' })).toBeInTheDocument()
    cleanup()

    // DetectionDetailModal hides review action controls when reviewPolicy='off'
    render(
      <ToastProvider>
        <AuthProvider initialUser={DEMO_ADMIN_OFF}>
          <DetectionDetailModal
            detail={{
              id: 88,
              detection_ref: 'DET-000088',
              case_ref_snapshot: 'CASE-P7',
              person_id: 7,
              person_display_name: 'Priya Nair',
              has_evidence: true,
              has_reference_image: true,
              similarity_score: 0.76,
              threshold_used: 0.55,
              review_status: 'pending',
              model_name: 'buffalo_l',
              model_version: 'v1',
              det_score: 0.9,
              face_px: 100,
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
    expect(screen.queryByRole('button', { name: /Verify Candidate/i })).not.toBeInTheDocument()
    expect(screen.queryByLabelText(/Human Review Reason/i)).not.toBeInTheDocument()
    cleanup()

    // AlertsPage hides Potential Match tab in 'off' mode
    renderWithApp('/alerts', DEMO_ADMIN_OFF)
    expect(await screen.findByTestId('alerts-review-off-notice')).toBeInTheDocument()
    expect(screen.queryByRole('tab', { name: /Potential Match/i })).not.toBeInTheDocument()
    expect(screen.getByRole('tab', { name: /Camera Offline/i })).toBeInTheDocument()
    cleanup()

    // Dashboard hides Pending Reviews card and Quick Start video tab
    renderWithApp('/', DEMO_ADMIN_OFF)
    expect(await screen.findByText('Latest Detections (Top 10)')).toBeInTheDocument()
    expect(screen.queryByText('Pending Reviews')).not.toBeInTheDocument()
    expect(screen.queryByRole('tab', { name: /Local Video/i })).not.toBeInTheDocument()
  })

  it('Part D: LivePanel Offline video uploads clip, detects OCR, starts live_paced, receives WS boxes, and falls back on video error', async () => {
    window.WebSocket = FakeOfflineWs
    api.getVideos.mockResolvedValue([])
    api.uploadLibraryVideo.mockResolvedValue({
      id: 77,
      title: 'gate_clip.mp4',
      original_filename: 'gate_clip.mp4',
      duration_seconds: 10,
      recording_time_unknown: true,
    })
    api.detectVideoTimeOverlay.mockResolvedValue({
      ocr_available: true,
      verdict: 'verified',
      detected_roi_norm: { x: 0.0, y: 0.0, w: 0.5, h: 0.2 },
      detected_format: 'MDY',
      inferred_timezone: 'UTC',
      base_utc: '2021-02-21T00:19:24Z',
      slope: 1.0,
    })
    api.processLibraryVideo.mockResolvedValue({
      id: 'sess-off-live-1',
      camera_id: 99,
      camera_code: 'OFFLINE-VIDEO-1',
      session_mode: 'live_paced',
      status: 'running',
    })
    api.createVideoPlaybackTicket.mockResolvedValue({ ticket: 'tk-off-77', stream_path: '/api/videos/77/stream?ticket=tk-off-77' })
    api.getVideoOverlay.mockResolvedValue({ frames: [], source: 'none' })
    api.stopProcessingSession.mockResolvedValue({ stopped: true })

    render(
      <MemoryRouter>
        <ToastProvider>
          <AuthProvider initialUser={DEMO_ADMIN_OFF}>
            <LivePanel
              panelNumber={1}
              enabledCameras={[]}
              selectedCameraId="__OFFLINE_VIDEO__"
              onSelectCamera={() => {}}
            />
          </AuthProvider>
        </ToastProvider>
      </MemoryRouter>,
    )

    const fileInput = screen.getByTestId('panel-offline-upload-1')
    const vidFile = new File(['mp4'], 'gate_clip.mp4', { type: 'video/mp4' })
    fireEvent.change(fileInput, { target: { files: [vidFile] } })

    await waitFor(() => expect(api.detectVideoTimeOverlay).toHaveBeenCalledWith(77))
    await waitFor(() =>
      expect(api.processLibraryVideo).toHaveBeenCalledWith(
        77,
        expect.objectContaining({
          camera_id: null,
          session_mode: 'live_paced',
          ocr_enabled: true,
        }),
      ),
    )

    const videoEl = await screen.findByTestId('panel-offline-video-1')
    expect(videoEl.getAttribute('src')).toContain('/api/videos/77/stream?ticket=tk-off-77')

    await waitFor(() => {
      expect(screen.getByTestId('face-label-candidate')).toHaveTextContent('Aarav Patel')
      expect(screen.getByTestId('face-label-uncertain')).toHaveTextContent('Priya Nair?')
    })

    // Trigger codec fallback -> switches to sampled frames
    fireEvent.error(videoEl)
    expect(await screen.findByText(/Video codec not supported by browser/i)).toBeInTheDocument()

    // Stop button calls isolated stopProcessingSession(sess.id)
    fireEvent.click(screen.getByTestId('panel-stop-processing-1'))
    await waitFor(() => expect(api.stopProcessingSession).toHaveBeenCalledWith('sess-off-live-1'))
  })

  it('Part C: /video-processing 4-slot OCR disambiguation, custom ROI canvas, sensitivity profile, and batch processing', async () => {
    api.getVideos.mockResolvedValue([
      {
        id: 11,
        title: 'cam_01.mp4',
        original_filename: 'cam_01.mp4',
        duration_seconds: 20,
        recording_time_unknown: true,
        metadata_json: { width: 1280, height: 720, fps: 25 },
        sessions: [],
        session_count: 0,
      },
    ])
    api.createVideoPlaybackTicket.mockResolvedValue({ ticket: 'tk-vp-11', stream_path: '/api/videos/11/stream?ticket=tk-vp-11' })
    api.getVideoOverlay.mockResolvedValue({ frames: [], overlay_settings: {} })
    api.detectVideoTimeOverlay
      .mockResolvedValueOnce({
        ocr_available: true,
        verdict: 'ambiguous_date_format',
        detected_roi_norm: { x: 0.0, y: 0.0, w: 0.4, h: 0.2 },
        roi_preview_data_url: 'data:image/jpeg;base64,ROIPREV',
        suggested_options: [
          { format: 'MDY', label: 'MM/DD/YYYY', example: '2026-04-06T08:00:00' },
          { format: 'DMY', label: 'DD/MM/YYYY', example: '2026-06-04T08:00:00' },
        ],
        elapsed_ms: 140,
        reason: 'Ambiguous date order',
      })
      .mockResolvedValue({
        ocr_available: true,
        verdict: 'verified',
        detected_roi_norm: { x: 0.5, y: 0.0, w: 0.5, h: 0.25 },
        detected_format: 'MDY',
        inferred_timezone: 'UTC',
        base_utc: '2026-04-06T08:00:00Z',
        slope: 1.0,
        roi_preview_data_url: 'data:image/jpeg;base64,ROIPREV2',
        elapsed_ms: 120,
        reason: 'Verified against video timing',
      })
    api.processLibraryVideo.mockResolvedValue({
      id: 'sess-batch-1',
      camera_id: 50,
      camera_code: 'OFFLINE-VIDEO-1',
      session_mode: 'batch',
      status: 'running',
      frames_sampled: 0,
      frames_analyzed: 0,
      candidates_created: 0,
    })

    renderWithApp('/video-processing', DEMO_ADMIN_OFF)
    expect(await screen.findByTestId('vp-slot-1')).toBeInTheDocument()
    expect(screen.getByTestId('vp-slot-4')).toBeInTheDocument()

    // Select clip in Slot 1 & choose cctv_relaxed profile -> shows provisional warning
    fireEvent.change(screen.getByLabelText('Slot 1 video clip'), { target: { value: '11' } })
    fireEvent.change(screen.getByTestId('vp-slot-profile-1'), { target: { value: 'cctv_relaxed' } })
    expect(screen.getByText(/provisional estimates/i)).toBeInTheDocument()

    // Detect OCR -> ambiguous -> click disambiguation option MDY
    fireEvent.click(screen.getByTestId('vp-slot-detect-ocr-1'))
    expect(await screen.findByTestId('vp-slot-ocr-verdict-1')).toHaveTextContent('Ambiguous Date Format')
    expect(screen.getByTestId('vp-slot-ocr-preview-1')).toHaveAttribute('src', 'data:image/jpeg;base64,ROIPREV')
    fireEvent.click(screen.getByTestId('vp-slot-ocr-disambig-1-MDY'))
    await waitFor(() =>
      expect(api.detectVideoTimeOverlay).toHaveBeenLastCalledWith(
        11,
        expect.objectContaining({ date_format: 'MDY' }),
      ),
    )

    // Open Custom ROI box selector and pick Top-Right preset
    fireEvent.click(screen.getByTestId('vp-slot-custom-roi-toggle-1'))
    fireEvent.click(screen.getByRole('button', { name: 'Top-Right' }))
    fireEvent.click(screen.getByRole('button', { name: /Apply Box & Re-check/i }))
    await waitFor(() =>
      expect(api.detectVideoTimeOverlay).toHaveBeenLastCalledWith(
        11,
        expect.objectContaining({ roi_norm: { x: 0.5, y: 0.0, w: 0.5, h: 0.25 } }),
      ),
    )

    // Process All Ready starts batch job and shows View results link
    fireEvent.click(screen.getByTestId('vp-process-all-btn'))
    await waitFor(() =>
      expect(api.processLibraryVideo).toHaveBeenCalledWith(
        11,
        expect.objectContaining({
          session_mode: 'batch',
          match_profile: 'cctv_relaxed',
          ocr_enabled: true,
        }),
      ),
    )
    expect(await screen.findByTestId('vp-slot-results-1')).toHaveAttribute('href', '/history?session_id=sess-batch-1')
  })

  it('Part F: RegisteredFacesPage renders multi-photo thumbnails, Add Photo without replace reason, and Remove Photo', async () => {
    api.analyzePhoto.mockResolvedValue({ can_enroll: true, faces_found: 1, checks: [], warnings: [] })
    api.addPersonReferencePhoto.mockResolvedValue({
      person: { id: 7, case_ref: 'CASE-P7', active_photo_count: 3, max_reference_photos: 5 },
      analysis: { can_enroll: true },
    })
    api.removePersonReferencePhoto.mockResolvedValue({
      id: 7,
      case_ref: 'CASE-P7',
      display_name: 'Priya Nair',
      case_type: 'other',
      status: 'active',
      enrollment_status: 'enrolled',
      has_reference_image: true,
      active_photo_count: 1,
      max_reference_photos: 5,
      created_by: 'admin',
      created_at: '2026-12-05T08:00:00Z',
      embeddings: [{ id: 101, is_active: true, has_image: true, det_score: 0.92, face_px: 128 }],
    })

    renderWithApp('/faces', DEMO_ADMIN_OFF)
    expect(await screen.findByTestId('person-photo-count-7')).toHaveTextContent('2 / 5 photos')

    // View detail shows both active photos with Remove button
    fireEvent.click(screen.getByRole('button', { name: 'View' }))
    expect(await screen.findByTestId('person-reference-photos-section')).toBeInTheDocument()
    expect(screen.getByTestId('detail-ref-photo-card-101')).toBeInTheDocument()
    expect(screen.getByTestId('detail-ref-photo-card-102')).toBeInTheDocument()

    // Remove second photo
    fireEvent.click(screen.getByTestId('remove-ref-photo-102'))
    await waitFor(() =>
      expect(api.removePersonReferencePhoto).toHaveBeenCalledWith(7, 102, expect.any(String)),
    )

    // Open Add another photo modal -> add_photo mode does not require Replacement Reason
    fireEvent.click(screen.getByTestId('detail-add-photo-btn'))
    const fileInput = screen.getByLabelText(/Reference Photo \(JPG\/PNG/i)
    const addFile = new File(['jpg'], 'angle2.jpg', { type: 'image/jpeg' })
    Object.defineProperty(addFile, 'size', { value: 32 * 1024 })
    fireEvent.change(fileInput, { target: { files: [addFile] } })
    fireEvent.click(screen.getByLabelText(/I confirm this photograph is authorized/i))
    fireEvent.click(screen.getByRole('button', { name: /Add Reference Photo/i }))

    await waitFor(() =>
      expect(api.addPersonReferencePhoto).toHaveBeenCalledWith(
        7,
        expect.objectContaining({ authorization_confirmed: true }),
      ),
    )
  })
})
