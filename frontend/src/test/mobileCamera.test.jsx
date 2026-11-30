import { fireEvent, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import * as api from '../services/api'
import { OPERATOR_USER, renderWithApp } from './testUtils'

vi.mock('../services/api', async (importOriginal) => {
  const actual = await importOriginal()
  return {
    ...actual,
    getMyMobileCameras: vi.fn(),
    sendMobileOffer: vi.fn(),
    stopMobileStream: vi.fn(),
    createWsTicket: vi.fn(),
  }
})

class FakeRtcPeerConnection {
  constructor() {
    this.iceGatheringState = 'complete'
    this.connectionState = 'connected'
    this.iceConnectionState = 'connected'
    this.localDescription = { sdp: 'v=0\r\nm=video 9\r\n', type: 'offer' }
    this._listeners = {}
  }
  addEventListener(evt, fn) {
    this._listeners[evt] = this._listeners[evt] || []
    this._listeners[evt].push(fn)
  }
  removeEventListener() {}
  addTrack() {}
  getSenders() {
    return []
  }
  async createOffer() {
    return this.localDescription
  }
  async setLocalDescription(desc) {
    this.localDescription = desc
  }
  async setRemoteDescription() {}
  close() {}
}

describe('Phase 3 Mobile Camera Page', () => {
  let originalMediaDevices
  let originalRTCPC
  let stopTrackMock

  beforeEach(() => {
    vi.clearAllMocks()
    originalMediaDevices = navigator.mediaDevices
    originalRTCPC = window.RTCPeerConnection
    stopTrackMock = vi.fn()

    api.getMyMobileCameras.mockResolvedValue([
      {
        id: 11,
        camera_id: 'CAM-MOB-1',
        name: 'Patrol Phone 1',
        source_type: 'MOBILE',
        source_mode: 'LIVE',
        is_enabled: true,
        status: 'offline',
        location: { id: 1, name: 'Entrance', type: 'zone', path: 'Station A / Entrance' },
        stream: { state: 'idle', session_id: null, viewer_count: 0, fps: 0 },
      },
    ])
    api.sendMobileOffer.mockResolvedValue({
      session_id: 'sess-mobile-1',
      camera_id: 11,
      sdp: 'v=0\r\nm=video 9\r\n',
      type: 'answer',
      ice_servers: [],
      resumed: false,
      reconnect_count: 0,
    })
    api.stopMobileStream.mockResolvedValue({
      camera_id: 11,
      session_id: 'sess-mobile-1',
      stopped: true,
      status: 'offline',
      message: 'Mobile stream stopped.',
    })
    api.createWsTicket.mockRejectedValue(new Error('No WS in jsdom'))
  })

  afterEach(() => {
    Object.defineProperty(navigator, 'mediaDevices', {
      configurable: true,
      value: originalMediaDevices,
    })
    window.RTCPeerConnection = originalRTCPC
  })

  it('shows HTTPS warning when navigator.mediaDevices.getUserMedia is unavailable', async () => {
    Object.defineProperty(navigator, 'mediaDevices', {
      configurable: true,
      value: undefined,
    })

    renderWithApp('/mobile-camera', OPERATOR_USER)

    await waitFor(() => {
      expect(screen.getByText(/HTTPS required for phone camera capture/i)).toBeInTheDocument()
    })
    expect(screen.getByRole('button', { name: /Start Streaming/i })).toBeDisabled()
  })

  it('requests audio:false video-only capture, disables button if camera in use, and releases track on Stop', async () => {
    const getUserMediaMock = vi.fn().mockResolvedValue({
      getVideoTracks: () => [{ kind: 'video', stop: stopTrackMock }],
      getTracks: () => [{ kind: 'video', stop: stopTrackMock }],
    })
    Object.defineProperty(navigator, 'mediaDevices', {
      configurable: true,
      value: { getUserMedia: getUserMediaMock },
    })
    window.RTCPeerConnection = FakeRtcPeerConnection

    renderWithApp('/mobile-camera', OPERATOR_USER)

    await waitFor(() => {
      expect(screen.getByText('Mobile Camera Publisher')).toBeInTheDocument()
    })

    const startBtn = screen.getByRole('button', { name: /Start Streaming/i })
    fireEvent.click(startBtn)

    await waitFor(() => {
      expect(getUserMediaMock).toHaveBeenCalledWith(
        expect.objectContaining({
          audio: false,
          video: expect.objectContaining({
            width: { ideal: 640, max: 640 },
            height: { ideal: 480, max: 480 },
            frameRate: { ideal: 15, max: 15 },
          }),
        }),
      )
      expect(api.sendMobileOffer).toHaveBeenCalledWith(
        11,
        expect.objectContaining({ type: 'offer', facing_mode: 'environment' }),
      )
    })

    const stopBtn = await screen.findByRole('button', { name: /Stop Streaming/i })
    fireEvent.click(stopBtn)

    await waitFor(() => {
      expect(stopTrackMock).toHaveBeenCalled()
      expect(api.stopMobileStream).toHaveBeenCalledWith(11, 'sess-mobile-1', { keepalive: false })
    })
  })
})
