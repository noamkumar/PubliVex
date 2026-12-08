import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import * as api from '../services/api'
import { AuthProvider } from '../context/AuthContext'
import { ToastProvider } from '../context/ToastContext'
import { FaceOverlay } from '../components/FaceOverlay'
import { FaceOverlayFrame } from '../components/FaceOverlayFrame'
import { LivePanel } from '../components/LivePanel'
import { DashboardPage } from '../pages/DashboardPage'
import { mapNormalizedBoxToContainer, normalizeBboxNorm } from '../utils/faceOverlayGeometry'
import { clearAllPersonRefPhotos, evictPersonRefPhoto } from '../utils/personRefPhotoCache'

const mockStreamStatus = { streamStates: {}, connected: true }
const mockNotifications = {
  wsConnected: true,
  latestAlerts: [],
  liveDetections: [],
  lastCameraStatusEvent: null,
  lastPersonEvent: null,
  detectionEventSeq: 0,
  lastDetectionEvent: null,
  soundEnabled: false,
  desktopEnabled: false,
  desktopPermission: 'default',
  summary: { open_total: 0, elevated_open: 0, acknowledged_total: 0, open_by_type: {} },
  refreshSummary: vi.fn(),
  markAllSeen: vi.fn(),
  setSoundEnabled: vi.fn(),
  toggleDesktopNotifications: vi.fn(),
}

const mockPreviewState = {
  connected: true,
  latestFrame: null,
  matchedFrame: null,
  latestAnalysis: null,
  latestAnalysisAtMs: 0,
  recentCandidates: [],
  processing: null,
  analysis: null,
  error: '',
}

vi.mock('../hooks/useStreamStatus', () => ({
  useStreamStatus: () => mockStreamStatus,
}))

vi.mock('../hooks/useFramePreview', () => ({
  useFramePreview: () => mockPreviewState,
}))

vi.mock('../hooks/useNotifications', () => ({
  NotificationsProvider: ({ children }) => children,
  useNotifications: () => mockNotifications,
}))

vi.mock('../services/api', async () => {
  const actual = await vi.importActual('../services/api')
  return {
    ...actual,
    getStoredToken: vi.fn(() => 'tok-u4-fix'),
    getDashboardSummary: vi.fn(),
    getDashboardSeries: vi.fn(),
    getDashboardLatestDetections: vi.fn(),
    getCameras: vi.fn(),
    getSystemHealth: vi.fn(),
    getLiveOverlaySettings: vi.fn(),
    getDemoStatus: vi.fn(),
    getRealDetections: vi.fn(),
    startCameraProcessing: vi.fn(),
    stopCameraProcessing: vi.fn(),
    fetchPersonImageBlob: vi.fn(),
    fetchDetectionEvidenceBlob: vi.fn(),
    getAlerts: vi.fn(),
  }
})

const ADMIN_USER = {
  id: 1,
  username: 'admin',
  role: 'admin',
  camera_scope: 'all',
  permissions: ['enroll', 'review', 'biometric_view', 'processing_control', 'report_export'],
}

const NO_BIO_OPERATOR = {
  id: 2,
  username: 'operator_nobio',
  role: 'operator',
  camera_scope: 'all',
  permissions: ['processing_control'],
}

describe('U4 Root-Cause Fixes Frontend Verification', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    clearAllPersonRefPhotos()
    window.localStorage.clear()
    mockStreamStatus.streamStates = {}
    mockPreviewState.latestFrame = null
    mockPreviewState.matchedFrame = null
    mockPreviewState.latestAnalysis = null
    mockPreviewState.latestAnalysisAtMs = 0
    mockPreviewState.processing = null
    mockPreviewState.analysis = null

    if (typeof URL.createObjectURL !== 'function') {
      URL.createObjectURL = vi.fn(() => 'blob:mock-ref-url')
    } else {
      vi.spyOn(URL, 'createObjectURL').mockImplementation(() => `blob:mock-ref-${Math.random()}`)
    }
    if (typeof URL.revokeObjectURL !== 'function') {
      URL.revokeObjectURL = vi.fn()
    } else {
      vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {})
    }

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
    })
    api.getDemoStatus.mockResolvedValue({ deployment_mode: 'demo', quick_phone_camera: null })
    api.getSystemHealth.mockResolvedValue({ webrtc_available: true, mobile_gateway: { aiortc_importable: true } })
    api.getRealDetections.mockResolvedValue({ items: [] })
    api.getAlerts.mockResolvedValue({ items: [] })
    api.fetchPersonImageBlob.mockResolvedValue(new Blob(['jpeg'], { type: 'image/jpeg' }))
  })

  afterEach(() => {
    cleanup()
    clearAllPersonRefPhotos()
  })

  it('Part 3: faceOverlayGeometry rejects zero-area (0,0,0,0) and invalid boxes instead of drawing 2x2 dots', () => {
    expect(normalizeBboxNorm({ x1: 0, y1: 0, x2: 0, y2: 0 })).toBeNull()
    expect(normalizeBboxNorm({ x: 0.2, y: 0.3, w: 0, h: 0.2 })).toBeNull()
    expect(normalizeBboxNorm([0, 0, 0, 0])).toBeNull()
    expect(normalizeBboxNorm({ x1: 'bad', y1: 0, x2: 0.5, y2: 0.5 })).toBeNull()
    expect(
      mapNormalizedBoxToContainer({
        bboxNorm: { x1: 0, y1: 0, x2: 0, y2: 0 },
        containerWidth: 640,
        containerHeight: 360,
        mediaWidth: 640,
        mediaHeight: 360,
      }),
    ).toBeNull()

    expect(normalizeBboxNorm({ x: 0.25, y: 0.3, w: 0.2, h: 0.4 })).toEqual([0.25, 0.3, 0.45, 0.7])
  })

  it('Part 1 + Part 5: DashboardPage preserves analysis metadata + useStreamStatus and renders CCTV SVG boxes and enrolled reference photo', async () => {
    const wallCam = {
      id: 1,
      camera_code: 'CAM-CCTV-1',
      name: 'Main Gate',
      source_type: 'CCTV',
      source_mode: 'LIVE',
      is_enabled: true,
      status: 'online',
      location_path: 'Gate A',
      processing: {
        state: 'running',
        session_id: 'sess-cctv-1',
        frames_sampled: 12,
        actual_fps: 3.0,
        analysis: { enabled: true, state: 'running', counters: { frames_analyzed: 12, candidates_created: 1 } },
      },
    }
    window.localStorage.setItem('publivex_dashboard_wall_v1', JSON.stringify(['CAM-CCTV-1', '', '', '']))

    api.getDashboardSummary.mockResolvedValue({
      deployment_mode: 'demo',
      review_policy: 'off',
      kpis: { detections_24h: 1, pending_review: 0, verified_24h: 0, rejected_24h: 0 },
      camera_strip: [wallCam],
      enrolled_count: 1,
    })
    api.getDashboardSeries.mockResolvedValue({ points: [] })
    api.getDashboardLatestDetections.mockResolvedValue({ items: [] })
    // Simulate stripped ProcessingSummaryOut.analysis missing on /api/cameras list item while present in camera_strip & streamStates
    api.getCameras.mockResolvedValue([
      {
        id: 1,
        camera_id: 'CAM-CCTV-1',
        name: 'Main Gate',
        source_type: 'CCTV',
        source_mode: 'LIVE',
        is_enabled: true,
        status: 'online',
        processing: { state: 'running', session_id: 'sess-cctv-1', frames_sampled: 12, actual_fps: 3.0 },
      },
    ])
    mockStreamStatus.streamStates = {
      1: {
        status: 'online',
        processing: {
          state: 'running',
          session_id: 'sess-cctv-1',
          frames_sampled: 14,
          actual_fps: 3.0,
          analysis: { enabled: true, state: 'running', counters: { frames_analyzed: 14, candidates_created: 1 } },
        },
      },
    }
    mockPreviewState.matchedFrame = {
      frame: { seq: 5, camera_code: 'CAM-CCTV-1', width: 640, height: 480, captured_at: new Date().toISOString(), timestamp_known: true, dataUrl: 'data:image/jpeg;base64,/9j/4AAQ' },
      analysis: {
        seq: 5,
        lag_ms: 42,
        faces: [
          {
            kind: 'candidate',
            person_id: 7,
            label: 'Asha Rao',
            score: 0.88,
            bbox_norm: { x: 0.2, y: 0.2, w: 0.25, h: 0.35 },
          },
        ],
      },
    }

    render(
      <MemoryRouter>
        <ToastProvider>
          <AuthProvider initialUser={ADMIN_USER}>
            <DashboardPage />
          </AuthProvider>
        </ToastProvider>
      </MemoryRouter>,
    )

    expect(await screen.findByTestId('face-overlay-svg')).toBeInTheDocument()
    expect(screen.getByTestId('candidate-overlay-label')).toHaveTextContent('Asha Rao')
    await waitFor(() => expect(api.fetchPersonImageBlob).toHaveBeenCalledWith(7, 'thumbnail', null, expect.anything()))
    expect(await screen.findByTestId('face-ref-photo')).toHaveAttribute('data-person-id', '7')
  })

  it('Part 2: LivePanel renders Start/Stop Processing and counters for Mobile Live cameras', async () => {
    const mobileCam = {
      id: 2,
      camera_id: 'CAM-MOB-1',
      name: 'Phone Patrol',
      source_type: 'MOBILE',
      source_mode: 'LIVE',
      is_enabled: true,
      status: 'online',
      location: { path: 'Lobby' },
      stream: { state: 'connected', session_id: 'mob-1', viewer_count: 1 },
      processing: { state: 'idle' },
    }
    api.startCameraProcessing.mockResolvedValue({
      id: 'sess-mob-proc',
      camera_id: 2,
      status: 'running',
      analysis: { enabled: true, state: 'running', counters: { frames_analyzed: 0, candidates_created: 0 } },
    })

    const { rerender } = render(
      <MemoryRouter>
        <ToastProvider>
          <AuthProvider initialUser={ADMIN_USER}>
            <LivePanel
              panelNumber={1}
              enabledCameras={[mobileCam]}
              selectedCameraId="CAM-MOB-1"
              onSelectCamera={() => {}}
              onRefreshCameras={() => {}}
            />
          </AuthProvider>
        </ToastProvider>
      </MemoryRouter>,
    )

    const startBtn = screen.getByTestId('panel-start-processing-1')
    expect(startBtn).not.toBeDisabled()
    fireEvent.click(startBtn)
    await waitFor(() => expect(api.startCameraProcessing).toHaveBeenCalledWith(2, { analysis_enabled: true }))

    const activeMobileCam = {
      ...mobileCam,
      processing: {
        state: 'running',
        session_id: 'sess-mob-proc',
        frames_sampled: 9,
        actual_fps: 3.0,
        analysis: { enabled: true, state: 'running', counters: { frames_analyzed: 8, candidates_created: 2 } },
      },
    }
    rerender(
      <MemoryRouter>
        <ToastProvider>
          <AuthProvider initialUser={ADMIN_USER}>
            <LivePanel
              panelNumber={1}
              enabledCameras={[activeMobileCam]}
              selectedCameraId="CAM-MOB-1"
              onSelectCamera={() => {}}
              onRefreshCameras={() => {}}
            />
          </AuthProvider>
        </ToastProvider>
      </MemoryRouter>,
    )

    expect(screen.getByTestId('panel-stop-processing-1')).toBeInTheDocument()
    expect(screen.getByText(/Sampled: 9/)).toBeInTheDocument()
    expect(screen.getByText(/Analysed: 8/)).toBeInTheDocument()
    expect(screen.getByText(/Candidates: 2/)).toBeInTheDocument()

    // While connected & running, dropdown switch prompts confirmation rather than switching immediately
    const onSelectMock = vi.fn()
    rerender(
      <MemoryRouter>
        <ToastProvider>
          <AuthProvider initialUser={ADMIN_USER}>
            <LivePanel
              panelNumber={1}
              enabledCameras={[activeMobileCam]}
              selectedCameraId="CAM-MOB-1"
              onSelectCamera={onSelectMock}
              onRefreshCameras={() => {}}
            />
          </AuthProvider>
        </ToastProvider>
      </MemoryRouter>,
    )
    fireEvent.change(screen.getByLabelText(/Registered Camera:/i), { target: { value: '__OFFLINE_VIDEO__' } })
    expect(onSelectMock).not.toHaveBeenCalled()

    // While merely prepared (waiting_for_source & offline), switching to Offline video succeeds immediately
    const waitingMobileCam = {
      ...mobileCam,
      status: 'offline',
      stream: { state: 'offline' },
      processing: { state: 'waiting_for_source', session_id: 'sess-wait-1' },
    }
    rerender(
      <MemoryRouter>
        <ToastProvider>
          <AuthProvider initialUser={ADMIN_USER}>
            <LivePanel
              panelNumber={1}
              enabledCameras={[waitingMobileCam]}
              selectedCameraId="CAM-MOB-1"
              onSelectCamera={onSelectMock}
              onRefreshCameras={() => {}}
            />
          </AuthProvider>
        </ToastProvider>
      </MemoryRouter>,
    )
    fireEvent.change(screen.getByLabelText(/Registered Camera:/i), { target: { value: '__OFFLINE_VIDEO__' } })
    expect(onSelectMock).toHaveBeenCalledWith('__OFFLINE_VIDEO__')
  })

  it('Part 5 + Part 6: FaceOverlay shows ref photo only for confirmed matches with biometric_view and evicts on delete/deactivate', async () => {
    const mixedFaces = [
      { kind: 'candidate', person_id: 11, label: 'Confirmed User', score: 0.91, bbox_norm: { x1: 0.1, y1: 0.1, x2: 0.3, y2: 0.35 } },
      { kind: 'uncertain', person_id: 12, label: 'Uncertain User', uncertain: true, score: 0.56, bbox_norm: { x1: 0.4, y1: 0.1, x2: 0.6, y2: 0.35 } },
      { kind: 'no_match', score: 0.21, bbox_norm: { x1: 0.7, y1: 0.1, x2: 0.9, y2: 0.35 } },
      { kind: 'no_match', score: 0.1, bbox_norm: { x1: 0, y1: 0, x2: 0, y2: 0 } },
    ]

    render(
      <AuthProvider initialUser={ADMIN_USER}>
        <FaceOverlay
          faces={mixedFaces}
          mediaWidth={640}
          mediaHeight={360}
          containerSizeOverride={{ width: 640, height: 360 }}
          showNames
          uncertainShowsName
          showUnregisteredBoxes
        />
      </AuthProvider>,
    )

    await waitFor(() => expect(api.fetchPersonImageBlob).toHaveBeenCalledTimes(1))
    expect(api.fetchPersonImageBlob).toHaveBeenCalledWith(11, 'thumbnail', null, expect.anything())
    const photos = await screen.findAllByTestId('face-ref-photo')
    expect(photos).toHaveLength(1)
    expect(photos[0]).toHaveAttribute('data-person-id', '11')

    // Zero-area face excluded -> only 3 valid boxes (candidate, uncertain, no_match)
    expect(screen.getAllByTestId(/^face-box-/)).toHaveLength(3)

    // Evicting person_id=11 removes cached ref photo immediately from active overlay
    act(() => {
      evictPersonRefPhoto(11)
    })
    await waitFor(() => expect(screen.queryByTestId('face-ref-photo')).not.toBeInTheDocument())
    cleanup()

    // User lacking biometric_view permission never fetches or displays reference photos
    vi.clearAllMocks()
    render(
      <AuthProvider initialUser={NO_BIO_OPERATOR}>
        <FaceOverlayFrame
          frame={{ seq: 1, camera_code: 'CAM-1', width: 640, height: 360, captured_at: new Date().toISOString(), timestamp_known: true, dataUrl: 'data:image/jpeg;base64,/9j/' }}
          analysis={{ seq: 1, faces: [{ kind: 'candidate', person_id: 11, label: 'Should Not Fetch', bbox_norm: { x1: 0.1, y1: 0.1, x2: 0.3, y2: 0.4 } }] }}
          liveOverlay={{ show_names: true }}
        />
      </AuthProvider>,
    )
    expect(api.fetchPersonImageBlob).not.toHaveBeenCalled()
    expect(screen.queryByTestId('face-ref-photo')).not.toBeInTheDocument()
  })
})
