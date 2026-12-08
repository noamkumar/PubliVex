import { cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import * as api from '../services/api'
import { ADMIN_USER, OPERATOR_USER, renderWithApp } from './testUtils'

vi.mock('../services/api', async (importOriginal) => {
  const actual = await importOriginal()
  return {
    ...actual,
    getFacilities: vi.fn(),
    getCameras: vi.fn(),
    getPersons: vi.fn(),
    getProcessingSessions: vi.fn(),
    startCameraProcessing: vi.fn(),
    stopCameraProcessing: vi.fn(),
    createWsTicket: vi.fn(),
    getRealDetections: vi.fn(),
    getDetectionDetail: vi.fn(),
    reviewRealDetection: vi.fn(),
    fetchDetectionEvidenceBlob: vi.fn(),
    fetchPersonImageBlob: vi.fn(),
    getDetectionsSummary: vi.fn(),
    getMatchingSettings: vi.fn(),
    updateMatchingSettings: vi.fn(),
    getDetectionReviewStats: vi.fn(),
    getMyMobileCameras: vi.fn(),
    getSystemHealth: vi.fn(),
    getDashboardSummary: vi.fn(),
    getDashboardLatestDetections: vi.fn(),
    getDashboardSeries: vi.fn(),
    getUsers: vi.fn(),
  }
})

class FakeAnalysisFrameWs {
  constructor(url) {
    this.url = url
    this.readyState = 1
    this.binaryType = 'arraybuffer'
    this.closed = false
    FakeAnalysisFrameWs.instances.push(this)
    setTimeout(() => {
      if (this.onopen) this.onopen({})
      if (url.includes('/ws/frames/') && this.onmessage) {
        // Send frame seq 9 + matching analysis_result seq 9
        this.onmessage({
          data: JSON.stringify({
            type: 'frame_meta',
            camera_id: 1,
            camera_code: 'CAM-001',
            source_type: 'CCTV',
            source_mode: 'LIVE',
            session_id: 'proc-a1',
            seq: 9,
            captured_at: '2026-11-30T10:00:00Z',
            timestamp_source: 'server_receive',
            width: 640,
            height: 360,
            timestamp_known: true,
          }),
        })
        this.onmessage({ data: new Uint8Array([0xff, 0xd8, 0xff, 0xd9]).buffer })
        this.onmessage({
          data: JSON.stringify({
            type: 'analysis_result',
            camera_id: 1,
            session_id: 'proc-a1',
            seq: 9,
            frame_index: 1,
            analyzed_at: '2026-11-30T10:00:00.042Z',
            lag_ms: 42,
            faces: [
              {
                bbox_norm: [0.1, 0.1, 0.3, 0.4],
                landmarks_norm: [[0.15, 0.2], [0.25, 0.2], [0.2, 0.25], [0.16, 0.32], [0.24, 0.32]],
                kind: 'candidate',
                case_ref: 'CASE-1',
                score: 0.62,
              },
              {
                bbox_norm: [0.4, 0.2, 0.5, 0.35],
                landmarks_norm: [[0.42, 0.24], [0.48, 0.24], [0.45, 0.27], [0.43, 0.3], [0.47, 0.3]],
                kind: 'face',
              },
              {
                bbox_norm: [0.7, 0.2, 0.78, 0.32],
                landmarks_norm: [[0.72, 0.24], [0.76, 0.24], [0.74, 0.26], [0.72, 0.29], [0.76, 0.29]],
                kind: 'low_quality',
              },
            ],
          }),
        })

        // Later send frame seq 10 WITHOUT analysis_result(10) yet -> view MUST remain on seq 9!
        setTimeout(() => {
          if (this.closed || !this.onmessage) return
          this.onmessage({
            data: JSON.stringify({
              type: 'frame_meta',
              camera_id: 1,
              camera_code: 'CAM-001',
              source_type: 'CCTV',
              source_mode: 'LIVE',
              session_id: 'proc-a1',
              seq: 10,
              captured_at: '2026-11-30T10:00:01Z',
              timestamp_source: 'server_receive',
              width: 640,
              height: 360,
              timestamp_known: true,
            }),
          })
          this.onmessage({ data: new Uint8Array([0xff, 0xd8, 0xff, 0xd9]).buffer })
        }, 25)
      }
    }, 0)
  }
  send() {}
  close() {
    this.closed = true
  }
}
FakeAnalysisFrameWs.instances = []

const SAMPLE_DET_ROW = {
  id: 55,
  person_id: 10,
  case_ref_snapshot: 'CASE-1',
  person_display_name: 'John Doe',
  camera_id: 1,
  location_id: 10,
  camera_code_snapshot: 'CAM-001',
  camera_name_snapshot: 'Gate RTSP',
  facility_snapshot: 'Station A',
  location_path_snapshot: 'Station A / Gate',
  processing_session_id: 'proc-a1',
  event_time: null,
  first_seen_at: null,
  last_seen_at: null,
  video_pts_ms_first: 65000,
  video_pts_ms_last: 66000,
  timestamp_source: 'recording_clock_unknown',
  ingested_at: '2026-11-30T10:00:00Z',
  similarity_score: 0.62,
  threshold_used: 0.55,
  second_best_score: 0.59,
  ambiguous: true,
  uncertain: true,
  model_name: 'buffalo_l/w600k_r50',
  model_version: 'buffalo_l-4c06341c33c2',
  detector_version: 'buffalo_l-5838f7fe0536',
  alignment_spec: 'arcface_112_5pt_similarity',
  face_px: 88,
  det_score: 0.89,
  bbox_json: { bbox_px: [64, 36, 192, 144] },
  sighting_count: 3,
  evidence_replacements: 1,
  review_status: 'pending',
  reviewed_by: null,
  reviewed_by_username: null,
  reviewed_at: null,
  review_reason: null,
  has_evidence: true,
  has_reference_image: true,
  created_at: '2026-11-30T10:00:00Z',
  updated_at: '2026-11-30T10:00:01Z',
}

describe('Phase 6 UI: Analysis Processing, Synced Overlays, Real History/Review, Matching Settings & Dashboard', () => {
  let origWs
  let origCreateUrl
  let origRevokeUrl
  let urlCounter

  beforeEach(() => {
    vi.clearAllMocks()
    FakeAnalysisFrameWs.instances = []
    origWs = window.WebSocket
    origCreateUrl = URL.createObjectURL
    origRevokeUrl = URL.revokeObjectURL
    urlCounter = 0
    URL.createObjectURL = vi.fn(() => `blob:p6-${++urlCounter}`)
    URL.revokeObjectURL = vi.fn()
    window.sessionStorage.setItem('publivex_access_token', 'tok-p6')

    api.getFacilities.mockResolvedValue([])
    api.getPersons.mockResolvedValue({
      items: [{ id: 10, case_ref: 'CASE-1', display_name: 'John Doe' }],
      total: 4,
      page: 1,
      page_size: 200,
    })
    api.getProcessingSessions.mockResolvedValue([])
    api.createWsTicket.mockResolvedValue({ ticket: 'tk-p6', purpose: 'frames', expires_in_seconds: 30 })
    api.fetchDetectionEvidenceBlob.mockResolvedValue(new Blob([new Uint8Array([0xff, 0xd8])], { type: 'image/jpeg' }))
    api.fetchPersonImageBlob.mockResolvedValue(new Blob([new Uint8Array([0xff, 0xd8])], { type: 'image/jpeg' }))
    api.getRealDetections.mockResolvedValue({ items: [SAMPLE_DET_ROW], total: 1, page: 1, page_size: 20 })
    api.getDetectionDetail.mockResolvedValue({
      ...SAMPLE_DET_ROW,
      reviews: [],
      score_context: { calibrated: false, note: 'not calibrated' },
    })
    api.getDetectionsSummary.mockResolvedValue({ total_detections: 9, pending_reviews: 4, detections_last_15m: 3 })
    api.getDashboardLatestDetections.mockResolvedValue({ items: [], total: 0 })
    api.getUsers.mockResolvedValue([])
    api.getDashboardSummary.mockResolvedValue({
      timezone: 'UTC',
      generated_at_local: '2026-11-30 10:00:00 UTC',
      review_policy: 'required',
      calibration: { calibrated: true, label: 'Calibrated on 12 genuine / 60 impostor comparisons on 2026-11-30 - provisional' },
      kpis: {
        registered_faces: 1,
        total_active_persons: 1,
        cameras_online: 0,
        cameras_enabled: 0,
        cameras_total: 0,
        max_active_sources: 4,
        active_processing_sources: 0,
        max_concurrent_processing: 4,
        candidate_events_today: 3,
        verified_today: 2,
        pending_today: 1,
        rejected_today: 0,
        reviewed_today: 2,
        pending_reviews: 4,
        total_detections: 9,
        open_alerts: 0,
        elevated_open_alerts: 0,
      },
      live_candidate_feed: [],
      recent_alerts: [],
      camera_strip: [],
      processing_rows: [],
      compact_floor_plans: [],
    })
    api.getDashboardSeries.mockResolvedValue({
      timezone: 'UTC',
      buckets: [],
      by_camera: [],
      totals: { placed_total: 0, time_unknown_count: 0 },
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
        settings_version: 2,
        updated_by: 'admin',
        updated_at: '2026-11-30T09:00:00Z',
      },
      calibration: {
        calibrated: true,
        recorded_at: '2026-11-30T08:00:00Z',
        genuine_comparisons: 12,
        impostor_comparisons: 60,
        zero_fa_threshold: 0.72,
        eer_threshold: 0.61,
        far_95_upper_bound: 0.049,
        note: 'provisional',
      },
    })
    api.getDetectionReviewStats.mockResolvedValue({
      bands: [
        { band_start: 0.5, band_end: 0.6, label: '0.50-0.60', pending: 2, verified: 0, rejected: 1 },
        { band_start: 0.6, band_end: 0.7, label: '0.60-0.70', pending: 1, verified: 2, rejected: 0 },
      ],
      total_reviewed: 3,
      since: null,
      note: 'Small numbers are not statistically meaningful.',
    })
    api.getMyMobileCameras.mockResolvedValue([])
    api.getSystemHealth.mockResolvedValue({
      status: 'ok',
      phase: '6',
      mobile_gateway: { aiortc_importable: true, error: null },
      face_engine: {
        state: 'ready',
        model_name: 'buffalo_l/w600k_r50',
        model_version: 'buffalo_l-4c06341c33c2',
        dimension: 512,
        detector: 'buffalo_l/det_10g',
        providers_in_use: ['CPUExecutionProvider'],
      },
    })
  })

  afterEach(() => {
    window.WebSocket = origWs
    URL.createObjectURL = origCreateUrl
    URL.revokeObjectURL = origRevokeUrl
  })

  it('ProcessingPage defaults Analyse faces checked, sends toggle, shows analysis metrics, idle_no_enrolled_faces, error & notice', async () => {
    const camRunningAnalysis = {
      id: 1,
      camera_id: 'CAM-001',
      name: 'Gate RTSP',
      source_type: 'CCTV',
      source_mode: 'LIVE',
      is_enabled: true,
      status: 'online',
      location: { path: 'Station A / Gate' },
      source: { sample_fps: 2, max_frame_side: 960 },
      processing: {
        state: 'running',
        session_id: 'proc-a1',
        frames_decoded: 20,
        frames_sampled: 5,
        frames_dropped: 0,
        actual_fps: 2.0,
        analysis: {
          enabled: true,
          state: 'idle_no_enrolled_faces',
          counters: {
            frames_sampled: 5,
            frames_analyzed: 4,
            frames_skipped_busy: 1,
            faces_detected: 7,
            faces_evaluated: 6,
            faces_low_quality: 1,
            no_match: 5,
            candidates_created: 1,
            engine_errors: 0,
          },
          coverage: { analyzed: 4, sampled: 5, ratio: 0.8 },
          latencies: { engine_p50_ms: 85.2, engine_p95_ms: 112.4, end_to_end_p50_ms: 91.0, end_to_end_p95_ms: 120.0 },
          analysis_fps: 1.85,
          gallery_size: 3,
          gallery_excluded_incompatible: 1,
          gallery_excluded_inactive: 2,
          last_error: 'Temporary worker hiccup',
        },
      },
    }
    const camIdle = {
      id: 2,
      camera_id: 'CAM-IDLE',
      name: 'Idle Live',
      source_type: 'CCTV',
      source_mode: 'LIVE',
      is_enabled: true,
      status: 'online',
      location: { path: 'Station A / North' },
      source: { sample_fps: 2, max_frame_side: 640 },
      processing: { state: 'idle' },
    }
    api.getCameras.mockResolvedValue([camRunningAnalysis, camIdle])
    api.startCameraProcessing.mockResolvedValue({ id: 'proc-idle', status: 'starting' })

    renderWithApp('/processing', OPERATOR_USER)
    await waitFor(() => {
      expect(screen.getByTestId('processing-card-CAM-001')).toBeInTheDocument()
    })

    expect(
      screen.getByText(/Candidates are not identity decisions\. Every candidate needs human review\. Unmatched faces are not stored\./i),
    ).toBeInTheDocument()

    const anBox = screen.getByTestId('processing-analysis-CAM-001')
    expect(anBox).toHaveTextContent('idle_no_enrolled_faces')
    expect(anBox).toHaveTextContent('analysed 4 of 5 sampled frames')
    expect(anBox).toHaveTextContent('Gallery: 3 active (1 incompatible, 2 inactive excluded)')
    expect(screen.getByText(/Analysis: Temporary worker hiccup/i)).toBeInTheDocument()

    const cardIdle = screen.getByTestId('processing-card-CAM-IDLE')
    const toggle = within(cardIdle).getByLabelText(/Analyse faces/i)
    expect(toggle).toBeChecked()
    fireEvent.click(toggle)
    expect(toggle).not.toBeChecked()
    fireEvent.click(within(cardIdle).getByRole('button', { name: 'Start processing CAM-IDLE' }))

    await waitFor(() => {
      expect(api.startCameraProcessing).toHaveBeenCalledWith(
        2,
        expect.objectContaining({ analysis_enabled: false }),
      )
    })
  })

  it('Monitoring renders seq-matched SVG overlay with 5 landmarks, candidate strip link, and zero %/HIGH MATCH/names', async () => {
    window.WebSocket = FakeAnalysisFrameWs
    const camWithAnalysis = {
      id: 1,
      camera_id: 'CAM-001',
      name: 'Gate RTSP',
      source_type: 'CCTV',
      source_mode: 'LIVE',
      is_enabled: true,
      status: 'online',
      location: { path: 'Station A / Gate' },
      source: { sample_fps: 2, max_frame_side: 640 },
      processing: {
        state: 'running',
        session_id: 'proc-a1',
        frames_decoded: 20,
        frames_sampled: 10,
        frames_dropped: 0,
        actual_fps: 2.0,
        analysis: { enabled: true, state: 'running', counters: { frames_analyzed: 1, candidates_created: 1 } },
      },
    }
    api.getCameras.mockResolvedValue([camWithAnalysis])

    renderWithApp('/', {
      ...OPERATOR_USER,
      live_overlay: {
        show_names: true,
        show_score: true,
        show_no_match_label: true,
        show_landmarks: true,
        show_unregistered_boxes: true,
      },
    })
    await waitFor(() => {
      expect(screen.getByTestId('face-overlay-svg')).toBeInTheDocument()
    })

    // Frame seq 10 arrived without analysis_result(10), so display remains strictly synced on seq 9!
    expect(screen.getByTestId('face-overlay-svg')).toHaveAttribute('data-seq', '9')
    expect(screen.getByAltText(/Ingested frame 9 from CAM-001/i)).toBeInTheDocument()
    expect(screen.getByText(/lag 42ms/i)).toBeInTheDocument()
    expect(screen.getByTestId('panel-ingest-badge-1')).toHaveTextContent('LIVE INGEST • FACE ANALYSIS')
    expect(screen.getByTestId('candidate-overlay-label')).toHaveTextContent('Match (0.62)')

    // Wait past 25ms when frame seq 10 binary arrives -> still stays seq 9 until analysis_result(10) arrives
    await new Promise((r) => setTimeout(r, 60))
    expect(screen.getByTestId('face-overlay-svg')).toHaveAttribute('data-seq', '9')

    // 3 boxes * 5 landmarks = 15 circle points
    expect(screen.getByTestId('face-overlay-svg').querySelectorAll('rect')).toHaveLength(3)
    expect(screen.getByTestId('face-overlay-svg').querySelectorAll('circle')).toHaveLength(15)

    // Recent candidates strip links to /history?detection=55
    await waitFor(() => {
      const strip = screen.getByTestId('panel-recent-candidates-1')
      const link = within(strip).getByRole('link')
      expect(link).toHaveAttribute('href', '/history?detection=55')
    })

    // Forbidden wording & % checks across LivePanel
    const panelText = screen.getByTestId('live-panel-1').textContent
    expect(panelText).not.toContain('%')
    expect(panelText).not.toMatch(/high match/i)
    expect(panelText).not.toContain('John Doe')
  })

  it('DetectionHistory supports filters, time unknown, reason >=3, review submit, and 409 REVIEW_CONFLICT recovery', async () => {
    api.reviewRealDetection
      .mockRejectedValueOnce(
        new api.ApiError(409, 'REVIEW_CONFLICT', 'Another reviewer already updated this event.'),
      )
      .mockResolvedValueOnce({
        ...SAMPLE_DET_ROW,
        review_status: 'verified',
        reviewed_by_username: 'operator',
        review_reason: 'Matches eyebrow scar',
        reviews: [
          {
            id: 1,
            reviewer_id: 2,
            reviewer_username: 'operator',
            decision: 'verified',
            reason: 'Matches eyebrow scar',
            previous_status: 'pending',
            created_at: '2026-11-30T10:05:00Z',
          },
        ],
        score_context: { calibrated: false, note: 'not calibrated' },
      })

    api.getDetectionDetail
      .mockResolvedValueOnce({
        ...SAMPLE_DET_ROW,
        reviews: [],
        score_context: { calibrated: false, note: 'not calibrated' },
      })
      .mockResolvedValueOnce({
        ...SAMPLE_DET_ROW,
        review_status: 'rejected',
        reviewed_by_username: 'admin',
        review_reason: 'Admin rejected first',
        reviews: [],
        score_context: { calibrated: false, note: 'not calibrated' },
      })

    api.getCameras.mockResolvedValue([{ id: 1, camera_id: 'CAM-001', name: 'Gate RTSP' }])

    renderWithApp('/history', { ...OPERATOR_USER, deployment_mode: 'operational', review_policy: 'required' })
    await waitFor(() => {
      expect(screen.getByText('time unknown (video 01:05)')).toBeInTheDocument()
    })
    expect(screen.getAllByText('similarity score (not a probability)').length).toBeGreaterThan(0)
    expect(screen.getByText('Ambiguous')).toBeInTheDocument()
    expect(screen.getByText('Uncertain')).toBeInTheDocument()

    // Filter controls test
    fireEvent.change(screen.getByLabelText('Sort By'), { target: { value: 'uncertain_first' } })
    await waitFor(() => {
      expect(api.getRealDetections).toHaveBeenLastCalledWith(
        expect.objectContaining({ sort: 'uncertain_first' }),
      )
    })

    // Click row to open modal
    fireEvent.click(screen.getByText('time unknown (video 01:05)'))
    await waitFor(() => {
      expect(screen.getByRole('dialog')).toBeInTheDocument()
    })
    expect(screen.getByTestId('score-context-box')).toHaveTextContent('not calibrated')

    // Too-short reason rejected client-side
    const reasonInput = screen.getByLabelText(/Human Review Reason/i)
    fireEvent.change(reasonInput, { target: { value: 'ok' } })
    fireEvent.click(screen.getByRole('button', { name: /Verify Candidate/i }))
    expect(screen.getByText(/at least 3 characters/i)).toBeInTheDocument()
    expect(api.reviewRealDetection).not.toHaveBeenCalled()

    // 409 REVIEW_CONFLICT reloads latest state cleanly
    fireEvent.change(reasonInput, { target: { value: 'Matches eyebrow scar' } })
    fireEvent.click(screen.getByRole('button', { name: /Verify Candidate/i }))
    await waitFor(() => {
      expect(screen.getByText(/Review conflict: another reviewer updated this event/i)).toBeInTheDocument()
    })
    expect(api.reviewRealDetection).toHaveBeenCalledWith(
      55,
      expect.objectContaining({ expected_review_status: 'pending' }),
    )

    // Now modal holds reloaded status 'rejected'; verify sends expected_review_status='rejected' cleanly
    fireEvent.change(reasonInput, { target: { value: 'Overturning after closeup' } })
    fireEvent.click(screen.getByRole('button', { name: /Verify Candidate/i }))
    await waitFor(() => {
      expect(api.reviewRealDetection).toHaveBeenLastCalledWith(
        55,
        expect.objectContaining({ expected_review_status: 'rejected', decision: 'verified' }),
      )
    })
  })

  it('Settings validates ranges, shows calibration + score band stats, and Dashboard shows real detection summary', async () => {
    api.updateMatchingSettings.mockResolvedValue({
      settings: { match_threshold: 0.65, settings_version: 3 },
      calibration: {},
    })

    renderWithApp('/settings', { ...ADMIN_USER, deployment_mode: 'operational', review_policy: 'required' })
    await waitFor(() => {
      expect(screen.getByTestId('real-matching-settings-form')).toBeInTheDocument()
    })
    const form = screen.getByTestId('real-matching-settings-form')
    expect(within(form).queryByText('DEMO DATA')).not.toBeInTheDocument()
    expect(screen.getByText(/Calibrated on 12 genuine \/ 60 impostor comparisons/i)).toBeInTheDocument()
    expect(screen.getByTestId('review-stats-section')).toHaveTextContent('Small numbers are not statistically meaningful')
    expect(screen.getByTestId('review-stats-section')).toHaveTextContent('0.50-0.60')

    // Invalid threshold (<0.20) blocked cleanly
    const thrNum = screen.getByLabelText(/Candidate Match Threshold/i)
    fireEvent.change(thrNum, { target: { value: '0.10' } })
    expect(screen.getByText('Match threshold must be between 0.20 and 0.95.')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Save Matching Settings/i })).toBeDisabled()

    fireEvent.change(thrNum, { target: { value: '0.65' } })
    fireEvent.click(screen.getByRole('button', { name: /Save Matching Settings/i }))
    await waitFor(() => {
      expect(api.updateMatchingSettings).toHaveBeenCalledWith(
        expect.objectContaining({ match_threshold: 0.65 }),
      )
    })

    // Dashboard real detection KPI cards (Phase 9 summary & series)
    cleanup()
    api.getCameras.mockResolvedValue([])
    renderWithApp('/', { ...OPERATOR_USER, deployment_mode: 'operational', review_policy: 'required' })
    await waitFor(() => {
      expect(screen.getByText('Candidate Events Today')).toBeInTheDocument()
      expect(screen.getByText('Pending Reviews')).toBeInTheDocument()
    })
    const cardsSection = screen.getByLabelText('Dashboard summary cards')
    expect(within(cardsSection).queryByText('DEMO DATA')).not.toBeInTheDocument()
    expect(cardsSection).toHaveTextContent('9 total')
    expect(cardsSection).toHaveTextContent('4')
    expect(cardsSection).toHaveTextContent('3')
  })

  it('MobileCamera and Monitoring mobile-live panel show server WebRTC unavailable banner when aiortc_importable is false', async () => {
    const mobileCam = {
      id: 21,
      camera_id: 'CAM-MOB-DOWN',
      name: 'Patrol Phone',
      source_type: 'MOBILE',
      source_mode: 'LIVE',
      is_enabled: true,
      status: 'offline',
      location: { path: 'Hub / Patrol' },
      stream: { state: 'idle', fps: 0, frames_received: 0, viewer_count: 0 },
    }
    api.getMyMobileCameras.mockResolvedValue([mobileCam])
    api.getCameras.mockResolvedValue([mobileCam])
    api.getSystemHealth.mockResolvedValue({
      status: 'ok',
      phase: '6',
      mobile_gateway: {
        aiortc_importable: false,
        error: 'ImportError: DLL blocked while importing av',
      },
      face_engine: { state: 'ready', model_name: 'buffalo_l/w600k_r50', model_version: 'v1', dimension: 512 },
    })

    renderWithApp('/mobile-camera', OPERATOR_USER)
    await waitFor(() => {
      expect(screen.getByTestId('mobile-webrtc-unavailable-banner')).toHaveTextContent(
        'Mobile streaming is unavailable on this server',
      )
    })
    expect(screen.getByRole('button', { name: /Start Streaming/i })).toBeDisabled()

    cleanup()
    renderWithApp('/', { ...OPERATOR_USER, deployment_mode: 'operational', review_policy: 'required' })
    await waitFor(() => {
      expect(screen.getByText('Mobile streaming is unavailable on this server')).toBeInTheDocument()
    })
  })

  it('shows C3 low-coverage warning on Processing and Monitoring panels when rolling coverage < COVERAGE_WARN', async () => {
    window.WebSocket = FakeAnalysisFrameWs
    const camLowCov = {
      id: 1,
      camera_id: 'CAM-LOWCOV',
      name: 'Overloaded RTSP',
      source_type: 'CCTV',
      source_mode: 'LIVE',
      is_enabled: true,
      status: 'online',
      location: { path: 'Station A / Gate' },
      source: { sample_fps: 4, max_frame_side: 640 },
      processing: {
        state: 'running',
        session_id: 'proc-lc1',
        frames_decoded: 100,
        frames_sampled: 20,
        frames_dropped: 12,
        actual_fps: 4.0,
        analysis: {
          enabled: true,
          state: 'running',
          counters: {
            frames_sampled: 20,
            frames_analyzed: 6,
            frames_dropped_before_analysis: 10,
            frames_skipped_busy: 4,
            faces_detected: 2,
            faces_evaluated: 2,
            faces_low_quality: 0,
            no_match: 2,
            candidates_created: 0,
            engine_errors: 0,
          },
          coverage: {
            analyzed: 6,
            sampled: 20,
            ratio: 0.3,
            rolling_60s_analyzed: 6,
            rolling_60s_sampled: 20,
            rolling_60s_ratio: 0.3,
            warn_threshold: 0.5,
            low_coverage_warning: true,
          },
        },
      },
    }
    api.getCameras.mockResolvedValue([camLowCov])

    renderWithApp('/processing', OPERATOR_USER)
    await waitFor(() => {
      expect(screen.getByTestId('low-coverage-warning-CAM-LOWCOV')).toHaveTextContent(
        'Analysis is skipping frames (coverage 30%). Faces may be missed.',
      )
    })

    cleanup()
    renderWithApp('/', { ...OPERATOR_USER, deployment_mode: 'operational', review_policy: 'required' })
    await waitFor(() => {
      expect(screen.getByTestId('panel-low-coverage-warning-1')).toHaveTextContent(
        'Analysis is skipping frames (coverage 30%). Faces may be missed.',
      )
    })
  })

  it('C2: enforces operator RBAC away from /settings and exercises DetectionHistory uncertain/ambiguous filters', async () => {
    renderWithApp('/settings', OPERATOR_USER)
    await waitFor(() => {
      expect(screen.queryByTestId('real-matching-settings-form')).not.toBeInTheDocument()
    })

    cleanup()
    api.getCameras.mockResolvedValue([{ id: 1, camera_id: 'CAM-001', name: 'Gate RTSP' }])
    renderWithApp('/history', { ...OPERATOR_USER, deployment_mode: 'operational', review_policy: 'required' })
    await waitFor(() => {
      expect(screen.getByText('time unknown (video 01:05)')).toBeInTheDocument()
    })

    fireEvent.change(screen.getByLabelText('Ambiguity'), { target: { value: 'only' } })
    fireEvent.change(screen.getByLabelText('Uncertainty'), { target: { value: 'only' } })
    await waitFor(() => {
      expect(api.getRealDetections).toHaveBeenLastCalledWith(
        expect.objectContaining({ ambiguous: true, uncertain: true }),
      )
    })
  })
})
