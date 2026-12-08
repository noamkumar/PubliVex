import { fireEvent, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import * as api from '../services/api'
import { ADMIN_USER, OPERATOR_USER, renderWithApp } from './testUtils'

vi.mock('../services/api', async (importOriginal) => {
  const actual = await importOriginal()
  return {
    ...actual,
    getFacilities: vi.fn(),
    getCameras: vi.fn(),
    getUsers: vi.fn(),
    getCameraOperators: vi.fn(),
    updateCameraOperators: vi.fn(),
    releaseCameraStream: vi.fn(),
    sendViewerOffer: vi.fn(),
    stopViewerStream: vi.fn(),
    createWsTicket: vi.fn(),
    getDashboardSummary: vi.fn(),
    getDashboardSeries: vi.fn(),
    getDashboardLatestDetections: vi.fn(),
    getSystemHealth: vi.fn(),
  }
})

const MOBILE_CAMERA_IDLE = {
  id: 21,
  camera_id: 'CAM-MOB-LIVE',
  name: 'Field Bodycam',
  source_type: 'MOBILE',
  source_mode: 'LIVE',
  is_enabled: true,
  status: 'offline',
  last_tested_at: null,
  last_test_message: 'Idle',
  facility: { id: 1, name: 'Station A', facility_type: 'railway_station' },
  location: { id: 10, name: 'Gate', type: 'zone', path: 'Station A / Gate' },
  source: { protocol: 'WEBRTC', masked_url: null, has_credentials: false, media: null },
  assigned_operators: [{ user_id: 2, username: 'operator', role: 'operator', is_active: true }],
  stream: {
    state: 'idle',
    session_id: null,
    operator_id: null,
    operator_username: null,
    fps: 0,
    frames_received: 0,
    viewer_count: 0,
  },
}

const MOBILE_CAMERA_CONNECTED = {
  ...MOBILE_CAMERA_IDLE,
  status: 'online',
  stream: {
    state: 'connected',
    session_id: 'sess-live-21',
    operator_id: 2,
    operator_username: 'operator',
    fps: 15.0,
    frames_received: 45,
    width: 640,
    height: 480,
    viewer_count: 1,
  },
}

class FakeViewerRtcPC {
  constructor() {
    this.iceGatheringState = 'complete'
    this.localDescription = { sdp: 'v=0\r\nm=video 9\r\na=recvonly\r\n', type: 'offer' }
    this._listeners = {}
  }
  addEventListener(evt, fn) {
    this._listeners[evt] = this._listeners[evt] || []
    this._listeners[evt].push(fn)
  }
  addTransceiver() {}
  async createOffer() {
    return this.localDescription
  }
  async setLocalDescription(d) {
    this.localDescription = d
  }
  async setRemoteDescription() {}
  async getStats() {
    return new Map()
  }
  close() {}
}

describe('Phase 3 Monitoring WebRTC & Admin Operators/Release', () => {
  let originalRTCPC

  beforeEach(() => {
    vi.clearAllMocks()
    localStorage.clear()
    originalRTCPC = window.RTCPeerConnection
    window.RTCPeerConnection = FakeViewerRtcPC
    api.getFacilities.mockResolvedValue([])
    api.createWsTicket.mockRejectedValue(new Error('No WS in jsdom'))
    api.getDashboardSummary.mockResolvedValue({
      timezone: 'UTC',
      generated_at_local: '2026-11-29 05:10',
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
    api.sendViewerOffer.mockResolvedValue({
      viewer_id: 'vw-1',
      camera_id: 21,
      session_id: 'sess-live-21',
      sdp: 'v=0\r\nm=video 9\r\na=sendonly\r\n',
      type: 'answer',
      ice_servers: [],
    })
    api.stopViewerStream.mockResolvedValue({ camera_id: 21, viewer_id: 'vw-1', stopped: true })
  })

  afterEach(() => {
    window.RTCPeerConnection = originalRTCPC
  })

  it('shows MOBILE+LIVE Waiting for frames and never shows LIVE badge until frames advance', async () => {
    api.getCameras.mockResolvedValue([MOBILE_CAMERA_CONNECTED])

    renderWithApp('/', OPERATOR_USER)

    await waitFor(() => {
      expect(screen.getByText(/CAM-MOB-LIVE • Field Bodycam/)).toBeInTheDocument()
    })

    expect(screen.queryByText('SAMPLE VIDEO - NOT A LIVE CCTV FEED')).not.toBeInTheDocument()
    expect(screen.getAllByText('NO CAMERA SELECTED')).toHaveLength(3)
    expect(screen.queryByTestId('panel-live-badge-1')).not.toBeInTheDocument()
    expect(screen.getByText('Waiting for frames...')).toBeInTheDocument()

    await waitFor(() => {
      expect(api.sendViewerOffer).toHaveBeenCalledWith(21, expect.objectContaining({ type: 'offer' }))
    })
  })

  it('lets admin assign operators and forcefully release an active mobile stream', async () => {
    api.getCameras.mockResolvedValue([MOBILE_CAMERA_CONNECTED])
    api.getUsers.mockResolvedValue([
      { id: 1, username: 'admin', role: 'admin', is_active: true, created_at: '2026-11-29T05:00:00Z' },
      { id: 2, username: 'operator', role: 'operator', is_active: true, created_at: '2026-11-29T05:00:00Z' },
    ])
    api.getCameraOperators.mockResolvedValue({
      camera_id: 21,
      camera_code: 'CAM-MOB-LIVE',
      operators: [{ user_id: 2, username: 'operator', role: 'operator', is_active: true }],
    })
    api.updateCameraOperators.mockResolvedValue({
      camera_id: 21,
      camera_code: 'CAM-MOB-LIVE',
      operators: [
        { user_id: 1, username: 'admin', role: 'admin', is_active: true },
        { user_id: 2, username: 'operator', role: 'operator', is_active: true },
      ],
    })
    api.releaseCameraStream.mockResolvedValue({
      camera_id: 21,
      released: true,
      ended_session_id: 'sess-live-21',
      status: 'offline',
      message: 'Active mobile stream released.',
    })

    renderWithApp('/cameras', ADMIN_USER)

    await waitFor(() => {
      expect(screen.getByText('CAM-MOB-LIVE')).toBeInTheDocument()
    })

    // Operators dialog
    fireEvent.click(screen.getByRole('button', { name: 'Operators CAM-MOB-LIVE' }))
    await waitFor(() => {
      expect(screen.getByText('Assign Operators — CAM-MOB-LIVE')).toBeInTheDocument()
    })

    const adminCheckbox = screen.getByLabelText('admin')
    fireEvent.click(adminCheckbox)
    fireEvent.click(screen.getByRole('button', { name: 'Save Assignments' }))

    await waitFor(() => {
      expect(api.updateCameraOperators).toHaveBeenCalledWith(21, expect.arrayContaining([1, 2]))
    })

    // Release active stream
    fireEvent.click(screen.getByRole('button', { name: 'Release CAM-MOB-LIVE' }))
    await waitFor(() => {
      expect(api.releaseCameraStream).toHaveBeenCalledWith(21)
    })
  })
})
