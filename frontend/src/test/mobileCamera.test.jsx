import { fireEvent, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import * as api from '../services/api'
import { OPERATOR_USER, renderWithApp } from './testUtils'

vi.mock('../services/api', async (importOriginal) => {
  const actual = await importOriginal()
  return {
    ...actual,
    getMobileConfig: vi.fn(),
    getSystemHealth: vi.fn(),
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

describe('Phase 3 Mobile Camera Page & U1 Readiness Flow', () => {
  let originalMediaDevices
  let originalRTCPC
  let stopTrackMock

  beforeEach(() => {
    vi.clearAllMocks()
    originalMediaDevices = navigator.mediaDevices
    originalRTCPC = window.RTCPeerConnection
    stopTrackMock = vi.fn()

    api.getMobileConfig.mockResolvedValue({
      webrtc_available: true,
      webrtc_error: null,
      ice_servers: [],
      max_width: 640,
      max_height: 480,
      max_fps: 15,
      video_only: true,
    })
    api.getSystemHealth.mockResolvedValue({
      status: 'ok',
      mobile_gateway: { aiortc_importable: true },
    })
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
    expect(screen.getByTestId('mobile-readiness-checklist')).toBeInTheDocument()
    expect(screen.getByTestId('readiness-item-camera_api')).toHaveAttribute('data-status', 'fail')
    expect(screen.getByTestId('mobile-enable-camera-btn')).toBeDisabled()
    expect(screen.getByRole('button', { name: /Start Streaming/i })).toBeDisabled()
  })

  it('requires Enable Camera preview first, requests audio:false video-only capture, and releases track on Stop', async () => {
    const getUserMediaMock = vi.fn().mockResolvedValue({
      getVideoTracks: () => [
        {
          kind: 'video',
          readyState: 'live',
          label: 'Back Camera',
          getSettings: () => ({ width: 640, height: 480 }),
          stop: stopTrackMock,
        },
      ],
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

    // Before clicking Enable Camera, Start Streaming stays disabled while Enable Camera is ready
    expect(screen.getByTestId('readiness-item-video_track')).toHaveAttribute('data-status', 'pending')
    expect(screen.getByRole('button', { name: /Start Streaming/i })).toBeDisabled()

    const enableBtn = screen.getByTestId('mobile-enable-camera-btn')
    expect(enableBtn).not.toBeDisabled()
    fireEvent.click(enableBtn)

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
      expect(screen.getByTestId('readiness-item-video_track')).toHaveAttribute('data-status', 'pass')
    })

    const startBtn = screen.getByRole('button', { name: /Start Streaming/i })
    expect(startBtn).not.toBeDisabled()
    fireEvent.click(startBtn)

    await waitFor(() => {
      expect(api.sendMobileOffer).toHaveBeenCalledWith(
        11,
        expect.objectContaining({ type: 'offer', facing_mode: 'environment' }),
      )
    })

    // Preview stream was reused (getUserMedia called only once)
    expect(getUserMediaMock).toHaveBeenCalledTimes(1)

    const stopBtn = await screen.findByRole('button', { name: /Stop Streaming/i })
    fireEvent.click(stopBtn)

    await waitFor(() => {
      expect(stopTrackMock).toHaveBeenCalled()
      expect(api.stopMobileStream).toHaveBeenCalledWith(11, 'sess-mobile-1', { keepalive: false })
    })
  })

  it('explains mismatch cleanly when ?camera=<code> does not match an assigned camera', async () => {
    window.RTCPeerConnection = FakeRtcPeerConnection
    renderWithApp('/mobile-camera?camera=MISSING-CAM', OPERATOR_USER)

    await waitFor(() => {
      expect(screen.getByTestId('mobile-camera-mismatch-banner')).toHaveTextContent(/MISSING-CAM/i)
    })
    expect(screen.getByTestId('readiness-item-assigned_camera')).toHaveAttribute('data-status', 'warn')
  })
})
