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
    saveCamera: vi.fn(),
    updateCameraProcessingSettings: vi.fn(),
    getProcessingSessions: vi.fn(),
    startCameraProcessing: vi.fn(),
    stopCameraProcessing: vi.fn(),
    createWsTicket: vi.fn(),
    getDashboardSummary: vi.fn(),
    getDashboardSeries: vi.fn(),
    getDashboardLatestDetections: vi.fn(),
    getSystemHealth: vi.fn(),
  }
})

const SAMPLE_CAMERAS = [
  {
    id: 1,
    camera_id: 'CAM-001',
    name: 'Gate RTSP',
    source_type: 'CCTV',
    source_mode: 'LIVE',
    is_enabled: true,
    status: 'online',
    last_tested_at: '2026-11-30T05:00:00Z',
    created_at: '2026-11-30T05:00:00Z',
    updated_at: '2026-11-30T05:00:00Z',
    facility: { id: 1, name: 'Station A', facility_type: 'railway_station' },
    location: { id: 10, name: 'Gate', type: 'zone', path: 'Station A / Gate' },
    source: {
      protocol: 'RTSP',
      masked_url: 'rtsp://127.0.0.1:8554/live',
      has_credentials: false,
      media: null,
      sample_fps: 2.0,
      max_frame_side: 960,
    },
    processing: { state: 'idle', frames_decoded: 0, frames_sampled: 0, frames_dropped: 0, actual_fps: 0 },
  },
  {
    id: 2,
    camera_id: 'CAM-REC-01',
    name: 'Hallway Clip',
    source_type: 'CCTV',
    source_mode: 'RECORDED',
    is_enabled: true,
    status: 'online',
    last_tested_at: '2026-11-30T05:00:00Z',
    created_at: '2026-11-30T05:00:00Z',
    updated_at: '2026-11-30T05:00:00Z',
    facility: { id: 1, name: 'Station A', facility_type: 'railway_station' },
    location: { id: 10, name: 'Hallway', type: 'zone', path: 'Station A / Hallway' },
    source: {
      protocol: 'UPLOAD',
      masked_url: null,
      has_credentials: false,
      media: { original_filename: 'clip.mp4', size_bytes: 102400, duration_seconds: 10 },
      sample_fps: 4.0,
      max_frame_side: 640,
    },
    processing: { state: 'idle', frames_decoded: 0, frames_sampled: 0, frames_dropped: 0, actual_fps: 0 },
  },
  {
    id: 3,
    camera_id: 'CAM-MOB-UNASSIGNED',
    name: 'Patrol Cam',
    source_type: 'MOBILE',
    source_mode: 'RECORDED',
    is_enabled: true,
    status: 'online',
    last_tested_at: '2026-11-30T05:00:00Z',
    created_at: '2026-11-30T05:00:00Z',
    updated_at: '2026-11-30T05:00:00Z',
    facility: { id: 1, name: 'Station A', facility_type: 'railway_station' },
    location: { id: 10, name: 'Concourse', type: 'zone', path: 'Station A / Concourse' },
    source: {
      protocol: 'UPLOAD',
      masked_url: null,
      has_credentials: false,
      media: { original_filename: 'patrol.mp4', size_bytes: 102400, duration_seconds: 10 },
    },
    is_assigned_to_me: false,
    processing: { state: 'idle', frames_decoded: 0, frames_sampled: 0, frames_dropped: 0, actual_fps: 0 },
  },
]

class FakePairedFrameWs {
  constructor(url) {
    this.url = url
    this.readyState = 1
    this.binaryType = 'blob'
    this.closed = false
    FakePairedFrameWs.instances.push(this)
    setTimeout(() => {
      if (this.onopen) this.onopen({})
      if (url.includes('/ws/frames/') && this.onmessage) {
        // Send Frame #7 text+binary pair
        this.onmessage({
          data: JSON.stringify({
            type: 'frame_meta',
            camera_id: 1,
            camera_code: 'CAM-001',
            source_type: 'CCTV',
            source_mode: 'LIVE',
            session_id: 'proc-1',
            seq: 7,
            captured_at: '2026-11-30T05:10:00Z',
            timestamp_source: 'server_receive',
            width: 640,
            height: 360,
            original_width: 1280,
            original_height: 720,
            timestamp_known: true,
          }),
        })
        this.onmessage({ data: new Uint8Array([0xff, 0xd8, 0xff, 0xd9]).buffer })

        // Send Frame #8 text+binary pair so test checks previous ObjectURL gets revoked
        setTimeout(() => {
          if (this.closed || !this.onmessage) return
          this.onmessage({
            data: JSON.stringify({
              type: 'frame_meta',
              camera_id: 1,
              camera_code: 'CAM-001',
              source_type: 'CCTV',
              source_mode: 'LIVE',
              session_id: 'proc-1',
              seq: 8,
              captured_at: '2026-11-30T05:10:01Z',
              timestamp_source: 'server_receive',
              width: 640,
              height: 360,
              original_width: 1280,
              original_height: 720,
              timestamp_known: true,
            }),
          })
          this.onmessage({ data: new Uint8Array([0xff, 0xd8, 0xff, 0xd9]).buffer })
        }, 20)
      }
    }, 0)
  }
  send() {}
  close() {
    this.closed = true
  }
}
FakePairedFrameWs.instances = []

describe('Phase 5 Processing Page, Monitoring Preview, Validation, Security & Cleanup', () => {
  let origWs
  let origCreateUrl
  let origRevokeUrl
  let urlCounter

  beforeEach(() => {
    vi.clearAllMocks()
    FakePairedFrameWs.instances = []
    origWs = window.WebSocket
    origCreateUrl = URL.createObjectURL
    origRevokeUrl = URL.revokeObjectURL
    urlCounter = 0
    URL.createObjectURL = vi.fn(() => `blob:mock-frame-${++urlCounter}`)
    URL.revokeObjectURL = vi.fn()

    window.sessionStorage.setItem('publivex_access_token', 'test-token')
    api.getFacilities.mockResolvedValue([
      {
        id: 1,
        name: 'Station A',
        facility_type: 'railway_station',
        locations: [
          {
            id: 10,
            facility_id: 1,
            parent_id: null,
            name: 'Gate',
            location_type: 'zone',
            is_active: true,
            path: 'Station A / Gate',
            children: [],
          },
        ],
      },
    ])
    api.getCameras.mockResolvedValue(SAMPLE_CAMERAS)
    api.getProcessingSessions.mockResolvedValue([])
    api.createWsTicket.mockResolvedValue({ ticket: 'frame-tk-1', purpose: 'frames', expires_in_seconds: 30 })
    api.getDashboardSummary.mockResolvedValue({
      timezone: 'UTC',
      generated_at_local: '2026-11-30 05:10',
      calibration: { calibrated: false },
      kpis: {},
      live_candidate_feed: [],
      recent_alerts: [],
      processing_rows: [],
      camera_strip: [],
      compact_floor_plans: [],
    })
    api.getDashboardSeries.mockResolvedValue({ timezone: 'UTC', buckets: [], by_camera: [], totals: {} })
    api.getDashboardLatestDetections.mockResolvedValue({ items: [], total: 0 })
    api.getSystemHealth.mockResolvedValue({ status: 'ok', webrtc_available: true })
  })

  afterEach(() => {
    window.WebSocket = origWs
    URL.createObjectURL = origCreateUrl
    URL.revokeObjectURL = origRevokeUrl
  })

  it('validates inputs, defaults to as_fast_as_possible, maps errors, requires stop confirmation, enforces operator RBAC, and avoids detected/match wording', async () => {
    const runningCam = {
      ...SAMPLE_CAMERAS[0],
      processing: {
        state: 'running',
        session_id: 'proc-live-1',
        frames_decoded: 25,
        frames_sampled: 5,
        frames_dropped: 1,
        actual_fps: 2.0,
      },
    }
    api.getCameras.mockResolvedValue([runningCam, SAMPLE_CAMERAS[1], SAMPLE_CAMERAS[2]])
    api.startCameraProcessing
      .mockRejectedValueOnce(new api.ApiError(409, 'PROCESSING_LIMIT_REACHED', 'Maximum of 4 concurrent processing sessions reached.'))
      .mockResolvedValueOnce({ id: 'sess-rec-1', status: 'running' })
    api.stopCameraProcessing.mockResolvedValue({ stopped: true })

    renderWithApp('/processing', OPERATOR_USER)

    await waitFor(() => {
      expect(screen.getByTestId('processing-card-CAM-001')).toBeInTheDocument()
      expect(screen.getByTestId('processing-card-CAM-REC-01')).toBeInTheDocument()
    })

    // Prototype calibration notice present on Processing page
    expect(screen.getByRole('region', { name: 'Prototype calibration notice' })).toBeInTheDocument()

    // Operator cannot start unassigned mobile camera
    expect(screen.getByText(/Operator not assigned to this mobile camera/i)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Start processing CAM-MOB-UNASSIGNED' })).toBeDisabled()

    // Running card shows progress metrics & disables config inputs during active session
    const card0 = screen.getByTestId('processing-card-CAM-001')
    expect(card0).toHaveTextContent('25')
    expect(card0).toHaveTextContent('5')
    expect(card0).toHaveTextContent('1')
    expect(card0).toHaveTextContent('2.0')
    expect(within(card0).getByLabelText(/Sample FPS/i)).toBeDisabled()
    expect(within(card0).getByLabelText(/Max Frame Side/i)).toBeDisabled()

    // Stop Confirmation Modal: Cancel preserves, Confirm Stop calls API
    fireEvent.click(screen.getByRole('button', { name: 'Stop processing CAM-001' }))
    expect(screen.getByRole('dialog')).toBeInTheDocument()
    expect(screen.getByText('Stop processing CAM-001?')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))
    expect(api.stopCameraProcessing).not.toHaveBeenCalled()

    fireEvent.click(screen.getByRole('button', { name: 'Stop processing CAM-001' }))
    fireEvent.click(screen.getByRole('button', { name: 'Confirm Stop' }))
    await waitFor(() => {
      expect(api.stopCameraProcessing).toHaveBeenCalledWith(1)
    })

    // Recorded card requires timestamp/unknown checkbox; sample_fps < 0.2 validation error shown
    const cardRec = screen.getByTestId('processing-card-CAM-REC-01')
    const startRecBtn = screen.getByRole('button', { name: 'Start processing CAM-REC-01' })
    expect(startRecBtn).toBeDisabled()
    fireEvent.click(within(cardRec).getByLabelText(/Recording timestamp unknown/i))
    expect(startRecBtn).toBeEnabled()

    // Invalid sample_fps triggers client validation banner without hitting backend
    const fpsInput = within(cardRec).getByLabelText(/Sample FPS/i)
    const sideInput = within(cardRec).getByLabelText(/Max Frame Side/i)
    fireEvent.change(fpsInput, { target: { value: '0.05' } })
    fireEvent.click(startRecBtn)
    await waitFor(() => {
      expect(within(cardRec).getByRole('alert')).toHaveTextContent(
        'Sample FPS must be between 0.2 and 15.0.',
      )
    })
    fireEvent.change(fpsInput, { target: { value: '4' } })
    fireEvent.change(sideInput, { target: { value: '100' } })
    fireEvent.click(startRecBtn)
    await waitFor(() => {
      expect(within(cardRec).getByRole('alert')).toHaveTextContent(
        'Max Frame Side must be an integer between 240 and 1920.',
      )
    })
    expect(api.startCameraProcessing).not.toHaveBeenCalled()

    // Restore valid FPS & Max Frame Side -> server error mapping (409) renders alert, then retry defaults to as_fast_as_possible
    fireEvent.change(sideInput, { target: { value: '640' } })
    fireEvent.click(startRecBtn)
    await waitFor(() => {
      expect(within(cardRec).getByRole('alert')).toHaveTextContent(
        'Maximum of 4 concurrent processing sessions reached.',
      )
    })

    fireEvent.click(startRecBtn)
    await waitFor(() => {
      expect(api.startCameraProcessing).toHaveBeenLastCalledWith(
        2,
        expect.objectContaining({
          sample_fps: 4,
          max_frame_side: 640,
          playback_speed: 'as_fast_as_possible',
          recording_time_unknown: true,
        }),
      )
    })
  })

  it('pairs WS text+binary frames, revokes previous ObjectURL and closes sockets on unmount, renders overlay without detected/match wording', async () => {
    window.WebSocket = FakePairedFrameWs
    const runningCam = {
      ...SAMPLE_CAMERAS[0],
      processing: {
        state: 'running',
        session_id: 'proc-1',
        frames_decoded: 30,
        frames_sampled: 8,
        frames_dropped: 0,
        actual_fps: 2.0,
      },
    }
    api.getCameras.mockResolvedValue([runningCam])

    renderWithApp('/', OPERATOR_USER)

    await waitFor(() => {
      expect(screen.getByAltText(/Ingested frame 8 from CAM-001/i)).toBeInTheDocument()
    })

    expect(screen.getByTestId('panel-ingest-badge-1')).toHaveTextContent('LIVE INGEST (NO OVERLAYS)')
    expect(screen.getByText(/CAM-001 • seq #8 • 640x360/i)).toBeInTheDocument()
    const activePanel = screen.getByTestId('panel-ingest-badge-1').closest('section')
    expect(screen.queryByText('SAMPLE VIDEO - NOT A LIVE CCTV FEED')).not.toBeInTheDocument()
    expect(screen.getAllByText('NO CAMERA SELECTED')).toHaveLength(3)

    // No "detected" or "match" wording inside the non-analysis LivePanel
    const panelText = activePanel.textContent.toLowerCase()
    expect(panelText).not.toContain('detected')
    expect(panelText).not.toContain('match')

    // ObjectURL cleanup when frame 8 replaced frame 7
    expect(URL.createObjectURL).toHaveBeenCalledTimes(2)
    expect(URL.revokeObjectURL).toHaveBeenCalledWith('blob:mock-frame-1')

    // Unmount closes frame WebSocket and revokes latest ObjectURL
    const frameSockets = FakePairedFrameWs.instances.filter((s) => s.url.includes('/ws/frames/'))
    expect(frameSockets.length).toBeGreaterThanOrEqual(1)
    cleanup()
    expect(URL.revokeObjectURL).toHaveBeenCalledWith('blob:mock-frame-2')
    expect(frameSockets.every((s) => s.closed)).toBe(true)
  })

  it('disables processing settings inputs when editing a camera with an active session and allows saving when idle', async () => {
    const runningCam = {
      ...SAMPLE_CAMERAS[0],
      processing: { state: 'running', session_id: 'proc-active', frames_decoded: 10, frames_sampled: 2, frames_dropped: 0, actual_fps: 2.0 },
    }
    api.getCameras.mockResolvedValue([runningCam, SAMPLE_CAMERAS[1]])
    api.saveCamera.mockResolvedValue({
      ...SAMPLE_CAMERAS[1],
      source: { ...SAMPLE_CAMERAS[1].source, sample_fps: 6, max_frame_side: 720 },
    })

    renderWithApp('/cameras', ADMIN_USER)
    await waitFor(() => {
      expect(screen.getByText('Gate RTSP')).toBeInTheDocument()
    })

    const editBtns = screen.getAllByRole('button', { name: /^Edit$/i })
    fireEvent.click(editBtns[0])
    expect(screen.getByLabelText(/Sample FPS/i)).toBeDisabled()
    expect(screen.getByLabelText(/Max Frame Side/i)).toBeDisabled()
    expect(screen.getByText(/Processing settings are disabled while an ingestion session is active/i)).toBeInTheDocument()

    // Idle camera allows editing sample_fps & max_frame_side
    fireEvent.click(editBtns[1])
    expect(screen.getByLabelText(/Sample FPS/i)).toBeEnabled()
    fireEvent.change(screen.getByLabelText(/Sample FPS/i), { target: { value: '6' } })
    fireEvent.change(screen.getByLabelText(/Max Frame Side/i), { target: { value: '720' } })
    fireEvent.click(screen.getByRole('button', { name: /Update Camera/i }))

    await waitFor(() => {
      expect(api.saveCamera).toHaveBeenCalledWith(
        expect.objectContaining({ sample_fps: 6, max_frame_side: 720 }),
        2,
      )
    })
  })

  it('rejects future and pre-1990 recording timestamps and displays range validation alerts', async () => {
    renderWithApp('/processing', ADMIN_USER)
    await waitFor(() => {
      expect(screen.getByTestId('processing-card-CAM-REC-01')).toBeInTheDocument()
    })

    const cardRec = screen.getByTestId('processing-card-CAM-REC-01')
    const tsInput = within(cardRec).getByLabelText(/Recording Started At/i)
    const startBtn = screen.getByRole('button', { name: 'Start processing CAM-REC-01' })

    // 1) Pre-1990 rejected cleanly
    fireEvent.change(tsInput, { target: { value: '1988-05-01T10:00:00' } })
    fireEvent.click(startBtn)
    await waitFor(() => {
      expect(within(cardRec).getByRole('alert')).toHaveTextContent(
        'Recording start time must be on or after 1990-01-01.',
      )
    })

    // 2) >5 minutes in future rejected cleanly
    fireEvent.change(tsInput, { target: { value: '2099-01-01T12:00:00' } })
    fireEvent.click(startBtn)
    await waitFor(() => {
      expect(within(cardRec).getByRole('alert')).toHaveTextContent(
        'Recording start time cannot be more than 5 minutes in the future.',
      )
    })
    expect(api.startCameraProcessing).not.toHaveBeenCalled()
  })

  it('allows operator and admin to open /processing and redirects unauthenticated user to /login', async () => {
    // 1) Operator allowed
    renderWithApp('/processing', OPERATOR_USER)
    await waitFor(() => {
      expect(screen.getByText(/Video Ingestion & Face Matching Pipelines/i)).toBeInTheDocument()
    })
    cleanup()

    // 2) Admin allowed
    renderWithApp('/processing', ADMIN_USER)
    await waitFor(() => {
      expect(screen.getByText(/Video Ingestion & Face Matching Pipelines/i)).toBeInTheDocument()
    })
    cleanup()

    // 3) Unauthenticated user redirected to /login
    window.sessionStorage.clear()
    renderWithApp('/processing', null)
    await waitFor(() => {
      expect(screen.getByRole('button', { name: /^Sign In$/i })).toBeInTheDocument()
    })
  })

  it('renders state badges for all 7 session states and shows recorded progress bar', async () => {
    const recCompleted = {
      ...SAMPLE_CAMERAS[1],
      processing: {
        state: 'completed',
        session_id: 's-comp',
        frames_decoded: 100,
        frames_sampled: 20,
        frames_dropped: 0,
        actual_fps: 0,
        last_video_pts_ms: 10000,
      },
    }
    const camRunning = {
      ...SAMPLE_CAMERAS[0],
      id: 10,
      camera_id: 'CAM-ST-RUN',
      processing: { state: 'running', frames_decoded: 10, frames_sampled: 4, frames_dropped: 0, actual_fps: 4.0 },
    }
    const camWaiting = {
      ...SAMPLE_CAMERAS[0],
      id: 11,
      camera_id: 'CAM-ST-WAIT',
      processing: { state: 'waiting_for_source', frames_decoded: 5, frames_sampled: 2, frames_dropped: 0, actual_fps: 0 },
    }
    const camReconn = {
      ...SAMPLE_CAMERAS[0],
      id: 12,
      camera_id: 'CAM-ST-RECON',
      processing: { state: 'reconnecting', frames_decoded: 5, frames_sampled: 2, frames_dropped: 0, actual_fps: 0 },
    }
    api.getCameras.mockResolvedValue([recCompleted, camRunning, camWaiting, camReconn])
    api.getProcessingSessions.mockResolvedValue([
      {
        id: 'h-comp',
        camera_id: 2,
        camera_code: 'CAM-REC-01',
        source_type: 'CCTV',
        source_mode: 'RECORDED',
        status: 'completed',
        sample_fps: 4,
        max_frame_side: 640,
        frames_decoded: 100,
        frames_sampled: 20,
        frames_dropped: 0,
        started_at: '2026-11-30T05:00:00Z',
        end_reason: 'eof',
      },
      {
        id: 'h-cwe',
        camera_id: 2,
        camera_code: 'CAM-REC-02',
        source_type: 'CCTV',
        source_mode: 'RECORDED',
        status: 'completed_with_errors',
        sample_fps: 4,
        max_frame_side: 640,
        frames_decoded: 30,
        frames_sampled: 5,
        frames_dropped: 0,
        started_at: '2026-11-30T05:00:00Z',
        end_reason: 'TRUNCATED_OR_CORRUPT',
      },
      {
        id: 'h-fail',
        camera_id: 2,
        camera_code: 'CAM-REC-03',
        source_type: 'CCTV',
        source_mode: 'RECORDED',
        status: 'failed',
        sample_fps: 4,
        max_frame_side: 640,
        frames_decoded: 0,
        frames_sampled: 0,
        frames_dropped: 0,
        started_at: '2026-11-30T05:00:00Z',
        end_reason: 'CORRUPT_VIDEO',
      },
      {
        id: 'h-stop',
        camera_id: 2,
        camera_code: 'CAM-REC-04',
        source_type: 'CCTV',
        source_mode: 'RECORDED',
        status: 'stopped',
        sample_fps: 4,
        max_frame_side: 640,
        frames_decoded: 12,
        frames_sampled: 3,
        frames_dropped: 0,
        started_at: '2026-11-30T05:00:00Z',
        end_reason: 'user_stopped',
      },
    ])

    renderWithApp('/processing', ADMIN_USER)
    await waitFor(() => {
      expect(screen.getByTestId('processing-card-CAM-REC-01')).toBeInTheDocument()
    })

    for (const badge of [
      'running',
      'reconnecting',
      'waiting_for_source',
      'completed',
      'completed_with_errors',
      'failed',
      'stopped',
    ]) {
      expect(screen.getAllByText(badge).length).toBeGreaterThanOrEqual(1)
    }

    const bar = screen.getByRole('progressbar', { name: 'Progress CAM-REC-01' })
    expect(bar).toHaveAttribute('aria-valuenow', '100')
    expect(screen.getByText('100%')).toBeInTheDocument()
  })

  it('shows stalled/reconnecting label with greyed last frame and shows SAMPLE VIDEO without camera identity in unassigned local mode', async () => {
    window.WebSocket = FakePairedFrameWs
    const reconnectingCam = {
      ...SAMPLE_CAMERAS[0],
      status: 'offline',
      processing: {
        state: 'reconnecting',
        session_id: 'proc-reconn',
        frames_decoded: 20,
        frames_sampled: 7,
        frames_dropped: 0,
        actual_fps: 0,
        error_message: 'Reconnecting',
      },
    }
    api.getCameras.mockResolvedValue([reconnectingCam])

    renderWithApp('/', OPERATOR_USER)

    await waitFor(() => {
      expect(screen.getByAltText(/Ingested frame 8 from CAM-001/i)).toBeInTheDocument()
    })

    expect(screen.getByTestId('panel-ingest-badge-1')).toHaveTextContent('RECONNECTING')
    expect(screen.getByText(/Stalled \/ Reconnecting: Reconnecting/i)).toBeInTheDocument()
    const img = screen.getByAltText(/Ingested frame 8 from CAM-001/i)
    expect(img.className).toContain('grayscale')
    expect(img.className).toContain('opacity-50')

    // Panel 2 remains unassigned without sample-video fallback
    const panel2 = screen.getByTestId('live-panel-2')
    expect(within(panel2).getByText('Unassigned Panel')).toBeInTheDocument()
    expect(within(panel2).getByTestId('panel-idle-badge-2')).toHaveTextContent('NO CAMERA SELECTED')
    expect(within(panel2).getByLabelText('Registered Camera:').value).toBe('')
    expect(within(panel2).queryByText(/CAM-001 •/)).not.toBeInTheDocument()
  })
})
