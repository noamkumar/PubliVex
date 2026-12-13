import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { useFramePreview } from '../hooks/useFramePreview'
import * as api from '../services/api'
import { ADMIN_USER, OPERATOR_USER, renderWithApp } from './testUtils'

vi.mock('../services/api', async (importOriginal) => {
  const actual = await importOriginal()
  return {
    ...actual,
    getStoredToken: vi.fn(() => 'tok-u6'),
    createWsTicket: vi.fn(),
    getAlertsSummary: vi.fn(),
    getSystemHealth: vi.fn(),
    analyzePhoto: vi.fn(),
    registerPerson: vi.fn(),
    getPersons: vi.fn(),
    getPerson: vi.fn(),
    fetchPersonImageBlob: vi.fn(),
    getMatchingSettings: vi.fn(),
    updateMatchingSettings: vi.fn(),
    getLiveOverlaySettings: vi.fn(),
    getDetectionReviewStats: vi.fn(),
    getCameras: vi.fn(),
    getRealDetections: vi.fn(),
    getDetectionDetail: vi.fn(),
    fetchDetectionEvidenceBlob: vi.fn(),
    reviewRealDetection: vi.fn(),
  }
})

const DEMO_ADMIN = {
  ...ADMIN_USER,
  deployment_mode: 'demo',
  review_policy: 'off',
  permissions: ['biometric_view', 'enroll', 'review', 'processing_control'],
}

const DEMO_OP_ENROLL = {
  ...OPERATOR_USER,
  deployment_mode: 'demo',
  review_policy: 'off',
  permissions: ['biometric_view', 'enroll', 'processing_control'],
}

const MEDIUM_SIDE_ANALYSIS = {
  engine: {
    state: 'ready',
    model_name: 'buffalo_l/w600k_r50',
    model_version: 'buffalo_l-4c06341c33c2',
    dimension: 512,
    detector_name: 'buffalo_l/det_10g',
    detector_version: 'buffalo_l-5838f7fe0536',
    device: 'cpu',
    providers_in_use: ['CPUExecutionProvider'],
  },
  image: { width: 640, height: 480 },
  faces_found: 1,
  primary_face: {
    det_score: 0.702,
    bbox_norm: { x: 0.25, y: 0.2, w: 0.089, h: 0.119 },
    landmarks_norm: [
      { x: 0.27, y: 0.24 },
      { x: 0.30, y: 0.24 },
      { x: 0.28, y: 0.27 },
      { x: 0.27, y: 0.30 },
      { x: 0.30, y: 0.30 },
    ],
    face_px: 56.9,
  },
  quality_summary: {
    quality_tier: 'medium',
    recommended_role: 'supplementary',
    pose: { yaw_ratio: 0.36, pitch_ratio: 0.04, pose_category: 'three_quarter', pose_label: 'Three-quarter (side angle)' },
    face_px: 56.9,
    sharpness_laplacian: 98.1,
    det_score: 0.702,
    explanation: 'Medium quality side-angle sample accepted as a provisional single reference or supplementary view.',
  },
  checks: [
    {
      id: 'face_size',
      code: 'PROVISIONAL_FACE_SIZE',
      status: 'warn',
      message: 'Face width 56.9 px is below 80 px (medium/provisional tier).',
      measured: 56.9,
      threshold: 80,
    },
  ],
  warnings: [
    {
      id: 'face_size',
      code: 'PROVISIONAL_FACE_SIZE',
      status: 'warn',
      message: 'Face width 56.9 px is below 80 px (medium/provisional tier).',
      measured: 56.9,
      threshold: 80,
    },
  ],
  hard_failures: [],
  can_enroll: true,
  aligned_preview: 'data:image/jpeg;base64,/9j/4AAQ',
  embedding: { extracted: true, dimension: 512, l2_norm: 1.0, normalized: true },
  timings_ms: { decode: 3, detect: 16, embed: 21 },
}

const LOW_FAIL_ANALYSIS = {
  ...MEDIUM_SIDE_ANALYSIS,
  primary_face: { ...MEDIUM_SIDE_ANALYSIS.primary_face, face_px: 44.0 },
  quality_summary: {
    quality_tier: 'low',
    recommended_role: 'rejected',
    pose: { yaw_ratio: 0.72, pitch_ratio: 0.1, pose_category: 'extreme_profile', pose_label: 'Extreme profile' },
    face_px: 44.0,
    sharpness_laplacian: 18.0,
    det_score: 0.38,
    explanation: 'Low quality crop rejected: insufficient facial detail (44.0 px < 52 px minimum).',
  },
  hard_failures: [
    {
      id: 'face_size',
      code: 'FACE_TOO_SMALL',
      status: 'fail',
      message: 'Detected face is too small (44.0 px < 52 px minimum).',
      measured: 44.0,
      threshold: 52,
    },
  ],
  can_enroll: false,
}

class FakeSeqWs {
  static instances = []
  constructor(url) {
    this.url = url
    this.readyState = 1
    this.binaryType = 'arraybuffer'
    FakeSeqWs.instances.push(this)
    setTimeout(() => {
      this.onopen?.({})
    }, 0)
  }
  send() {}
  close() {
    this.readyState = 3
  }
}

function SeqHarness({ cameraId }) {
  const st = useFramePreview(cameraId, true, { includeFrames: false })
  return (
    <div>
      <span data-testid="harness-seq">{st.latestAnalysis?.seq ?? 'none'}</span>
      <span data-testid="harness-name">{st.latestAnalysis?.faces?.[0]?.label ?? 'none'}</span>
    </div>
  )
}

describe('Update Pass U6 Frontend: Pose Enrollment Tiers, Settings Alignment, Triage & Stale Seq Guard', () => {
  let origWs

  beforeEach(() => {
    vi.clearAllMocks()
    FakeSeqWs.instances = []
    origWs = window.WebSocket
    window.sessionStorage.setItem('publivex_access_token', 'tok-u6')
    globalThis.URL.createObjectURL = vi.fn(() => 'blob:u6-preview')
    globalThis.URL.revokeObjectURL = vi.fn()

    api.createWsTicket.mockResolvedValue({ ticket: 'tk-u6', purpose: 'frames', expires_in_seconds: 30 })
    api.getAlertsSummary.mockResolvedValue({
      open_total: 0,
      elevated_open: 0,
      acknowledged_total: 0,
      open_by_type: { potential_match: 0, camera_offline: 0 },
      oldest_open_age_seconds: null,
    })
    api.getSystemHealth.mockResolvedValue({
      status: 'ok',
      phase: '10B',
      face_engine: {
        state: 'ready',
        model_name: 'buffalo_l/w600k_r50',
        model_version: 'v1',
        dimension: 512,
        detector_name: 'buffalo_l/det_10g',
        providers_in_use: ['CPUExecutionProvider'],
      },
    })
    api.fetchPersonImageBlob.mockResolvedValue(new Blob(['img'], { type: 'image/jpeg' }))
    api.fetchDetectionEvidenceBlob.mockResolvedValue(new Blob(['img'], { type: 'image/jpeg' }))
  })

  afterEach(() => {
    window.WebSocket = origWs
  })

  it('FaceRegistrationPage shows tier/pose/size breakdown and permits single-photo medium side-angle enrollment while blocking low tier', async () => {
    api.analyzePhoto
      .mockResolvedValueOnce(MEDIUM_SIDE_ANALYSIS)
      .mockResolvedValueOnce(LOW_FAIL_ANALYSIS)
    api.registerPerson.mockResolvedValue({
      person: {
        id: 501,
        case_ref: 'CASE-U6-SIDE',
        display_name: 'Single Side Subject',
        enrolled_at: '2026-12-09T06:00:00Z',
        model: { name: 'buffalo_l/w600k_r50', version: 'v1', dimension: 512 },
      },
      warnings: [],
    })

    renderWithApp('/register', DEMO_OP_ENROLL)
    const fileInput = await screen.findByLabelText(/Reference Photo/i)
    const sideFile = new File([new Uint8Array([0xff, 0xd8, 0xff, 0xd9])], 'side_57px.jpg', { type: 'image/jpeg' })
    Object.defineProperty(sideFile, 'size', { value: 64 * 1024 })
    fireEvent.change(fileInput, { target: { files: [sideFile] } })
    fireEvent.click(screen.getByRole('button', { name: /Check photo and extract features/i }))

    const summaryCard = await screen.findByTestId('enrollment-quality-summary')
    expect(summaryCard).toHaveTextContent(/Medium quality \(provisional\)/i)
    expect(summaryCard).toHaveTextContent(/Role:\s*supplementary/i)
    expect(summaryCard).toHaveTextContent(/Three-quarter \(side angle\)/i)
    expect(summaryCard).toHaveTextContent(/56\.9 px/i)
    expect(summaryCard).toHaveTextContent(/98\.1/)
    expect(summaryCard).toHaveTextContent(/0\.702/)

    // Fill details, acknowledge medium warning, and complete 1-photo registration without frontal-only hard block
    fireEvent.change(screen.getByLabelText(/Person Reference ID/i), { target: { value: 'CASE-U6-SIDE' } })
    fireEvent.change(screen.getByLabelText(/Name or Authorized Case Identifier/i), {
      target: { value: 'Single Side Subject' },
    })
    fireEvent.click(screen.getByLabelText(/I am authorized to enrol this person/i))
    const ackBox = screen.getByLabelText(/acknowledge/i)
    fireEvent.click(ackBox)
    fireEvent.click(screen.getByRole('button', { name: /^Save profile$/i }))

    await waitFor(() => {
      expect(api.registerPerson).toHaveBeenCalledTimes(1)
    })

    // Switch to a low-quality file -> Blocked card shown clearly
    const badFile = new File([new Uint8Array([0xff, 0xd8, 0xff, 0xd9])], 'tiny_blur.jpg', { type: 'image/jpeg' })
    Object.defineProperty(badFile, 'size', { value: 32 * 1024 })
    fireEvent.change(fileInput, { target: { files: [badFile] } })
    fireEvent.click(screen.getByRole('button', { name: /Check photo and extract features/i }))
    const lowCard = await screen.findByTestId('enrollment-quality-summary')
    expect(lowCard).toHaveTextContent(/Low quality \(blocked\)/i)
    expect(screen.getByText(/FACE_TOO_SMALL/i)).toBeInTheDocument()
  })

  it('RegisteredFacesPage renders Primary badge, quality tier, and orientation label per reference photo', async () => {
    api.getPersons.mockResolvedValue({
      items: [
        {
          id: 88,
          case_ref: 'CASE-MULTI-88',
          display_name: 'Multi View Enrolled',
          case_type: 'other',
          status: 'active',
          enrollment_status: 'enrolled',
          has_reference_image: true,
          active_photo_count: 2,
          max_reference_photos: 5,
          model: { name: 'buffalo_l/w600k_r50', dimension: 512 },
        },
      ],
      total: 1,
      page: 1,
      page_size: 20,
    })
    api.getPerson.mockResolvedValue({
      id: 88,
      case_ref: 'CASE-MULTI-88',
      display_name: 'Multi View Enrolled',
      case_type: 'other',
      status: 'active',
      enrollment_status: 'enrolled',
      has_reference_image: true,
      active_photo_count: 2,
      max_reference_photos: 5,
      model: { name: 'buffalo_l/w600k_r50', dimension: 512 },
      embeddings: [
        {
          id: 1,
          photo_id: 901,
          has_image: true,
          is_active: true,
          is_primary_reference: true,
          quality_tier: 'high',
          pose_label: 'Frontal',
          det_score: 0.96,
          face_px: 140,
          created_at: '2026-12-08T10:00:00Z',
        },
        {
          id: 2,
          photo_id: 902,
          has_image: true,
          is_active: true,
          is_primary_reference: false,
          quality_tier: 'medium',
          pose_label: 'Left 3/4',
          det_score: 0.74,
          face_px: 64,
          created_at: '2026-12-08T10:05:00Z',
        },
      ],
    })

    renderWithApp('/faces', DEMO_OP_ENROLL)
    expect(await screen.findByText('CASE-MULTI-88')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /^View$/i }))

    await waitFor(() => {
      expect(api.getPerson).toHaveBeenCalledWith(88)
    })
    expect(await screen.findByText(/^Primary$/i)).toBeInTheDocument()
    expect(screen.getByText(/high/i)).toBeInTheDocument()
    expect(screen.getByText(/medium/i)).toBeInTheDocument()
    expect(screen.getByText(/Frontal/)).toBeInTheDocument()
    expect(screen.getByText(/Left 3\/4/)).toBeInTheDocument()
  })

  it('SettingsPage separates detector presets from 0.55 identity threshold and submits det_size, max_frame_side & uncertain_only', async () => {
    api.getMatchingSettings.mockResolvedValue({
      settings: {
        match_profile: 'balanced',
        match_threshold: 0.55,
        ambiguity_margin: 0.05,
        uncertain_margin: 0.05,
        probe_min_det_score: 0.5,
        probe_min_face_px: 40,
        det_size: 800,
        max_frame_side: 1280,
        dedup_window_seconds: 30,
        review_policy: 'off',
        settings_version: 4,
        available_profiles: {
          strict: {
            match_threshold: 0.55,
            ambiguity_margin: 0.05,
            uncertain_margin: 0.05,
            probe_min_det_score: 0.6,
            probe_min_face_px: 50,
            det_size: 640,
            max_frame_side: 1280,
          },
          balanced: {
            match_threshold: 0.55,
            ambiguity_margin: 0.05,
            uncertain_margin: 0.05,
            probe_min_det_score: 0.5,
            probe_min_face_px: 40,
            det_size: 800,
            max_frame_side: 1280,
          },
          cctv_relaxed: {
            match_threshold: 0.55,
            ambiguity_margin: 0.05,
            uncertain_margin: 0.08,
            probe_min_det_score: 0.4,
            probe_min_face_px: 32,
            det_size: 960,
            max_frame_side: 1920,
          },
        },
      },
      calibration: { calibrated: false },
    })
    api.getLiveOverlaySettings.mockResolvedValue({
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
    })
    api.getDetectionReviewStats.mockResolvedValue({ bands: [], total_reviewed: 0 })
    api.updateMatchingSettings.mockResolvedValue({
      settings: {
        match_profile: 'cctv_relaxed',
        match_threshold: 0.55,
        det_size: 960,
        max_frame_side: 1920,
        review_policy: 'uncertain_only',
        settings_version: 5,
      },
      calibration: { calibrated: false },
    })

    renderWithApp('/settings', DEMO_ADMIN)
    const profileSel = await screen.findByTestId('settings-match-profile')
    fireEvent.change(profileSel, { target: { value: 'cctv_relaxed' } })

    expect(screen.getByTestId('settings-det-size')).toHaveValue('960')
    expect(screen.getByTestId('settings-max-frame-side')).toHaveValue('1920')
    expect(screen.getByLabelText(/Candidate Match Threshold/i)).toHaveValue(0.55)

    fireEvent.change(screen.getByTestId('settings-review-policy'), { target: { value: 'uncertain_only' } })
    fireEvent.click(screen.getByRole('button', { name: /Save Matching Settings/i }))

    await waitFor(() => {
      expect(api.updateMatchingSettings).toHaveBeenCalledWith(
        expect.objectContaining({
          match_profile: 'cctv_relaxed',
          match_threshold: 0.55,
          det_size: 960,
          max_frame_side: 1920,
          review_policy: 'uncertain_only',
        }),
      )
    })
  })

  it('DetectionHistory & Modal enforce uncertain_only triage gating and useFramePreview ignores out-of-order older seq results', async () => {
    const clearDet = {
      id: 301,
      camera_id: 1,
      camera_code: 'CAM-1',
      camera_name: 'Gate',
      source_type: 'CCTV',
      source_mode: 'LIVE',
      person_id: 10,
      person_name: 'Registered A',
      case_ref_snapshot: 'CASE-A',
      display_name_snapshot: 'Registered A',
      similarity_score: 0.72,
      threshold_used: 0.55,
      uncertain: false,
      ambiguous: false,
      track_conflict: false,
      review_status: 'pending',
      event_time: '2026-12-09T05:00:00Z',
      timestamp_source: 'server_receive',
      has_evidence: true,
    }
    const uncDet = {
      ...clearDet,
      id: 302,
      similarity_score: 0.56,
      uncertain: true,
    }
    api.getCameras.mockResolvedValue([{ id: 1, camera_code: 'CAM-1', name: 'Gate', source_type: 'CCTV' }])
    api.getPersons.mockResolvedValue({ items: [{ id: 10, case_ref: 'CASE-A', display_name: 'Registered A' }], total: 1 })
    api.getRealDetections.mockResolvedValue({ items: [clearDet, uncDet], total: 2, page: 1, page_size: 20 })
    api.getDetectionDetail.mockResolvedValueOnce({ ...clearDet, reviews: [] }).mockResolvedValueOnce({ ...uncDet, reviews: [] })

    renderWithApp('/history', { ...DEMO_ADMIN, review_policy: 'uncertain_only' })
    expect(await screen.findByText(/Detected \(auto-accepted under uncertain-only policy\)/i)).toBeInTheDocument()

    // Open clear confident match -> Auto-detected match header, zero review buttons
    fireEvent.click(screen.getByText('0.72'))
    expect(await screen.findByText(/Auto-detected match/i)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Verify Candidate/i })).not.toBeInTheDocument()

    // Close modal and open uncertain detection -> review buttons appear for uncertain triage
    const modal = screen.getByRole('dialog')
    fireEvent.click(within(modal).getByRole('button', { name: /Close/i }))
    fireEvent.click(screen.getByText('0.56'))
    expect(await screen.findByRole('button', { name: /Verify Candidate/i })).toBeInTheDocument()

    // Verify useFramePreview ignores stale lower seq packet after newer seq arrived
    window.WebSocket = FakeSeqWs
    render(<SeqHarness cameraId={1} />)
    await waitFor(() => {
      expect(FakeSeqWs.instances.length).toBeGreaterThan(0)
    })
    const ws = FakeSeqWs.instances[FakeSeqWs.instances.length - 1]
    ws.onmessage({
      data: JSON.stringify({
        type: 'analysis_result',
        session_id: 'sess-seq-u6',
        seq: 8,
        faces: [{ kind: 'candidate', label: 'Latest Eight', score: 0.77 }],
      }),
    })
    await waitFor(() => {
      expect(screen.getByTestId('harness-seq')).toHaveTextContent('8')
      expect(screen.getByTestId('harness-name')).toHaveTextContent('Latest Eight')
    })
    // Out-of-order stale frame arrives late -> MUST NOT overwrite newer overlay state
    ws.onmessage({
      data: JSON.stringify({
        type: 'analysis_result',
        session_id: 'sess-seq-u6',
        seq: 4,
        faces: [{ kind: 'candidate', label: 'Stale Four', score: 0.56 }],
      }),
    })
    await waitFor(() => {
      expect(screen.getByTestId('harness-seq')).toHaveTextContent('8')
      expect(screen.getByTestId('harness-name')).toHaveTextContent('Latest Eight')
    })
  })
})
