import { act, render, renderHook, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { FaceOverlayFrame } from '../components/FaceOverlayFrame'
import { useFramePreview } from '../hooks/useFramePreview'
import * as api from '../services/api'
import { MobilePublisherController } from '../services/mobileStream'
import { OPERATOR_USER, renderWithApp } from './testUtils'

vi.mock('../services/api', async (importOriginal) => {
  const actual = await importOriginal()
  return {
    ...actual,
    getStoredToken: vi.fn(() => 'tok-test-opt'),
    getMobileConfig: vi.fn(),
    getSystemHealth: vi.fn(),
    getMyMobileCameras: vi.fn(),
    sendMobileOffer: vi.fn(),
    stopMobileStream: vi.fn(),
    createWsTicket: vi.fn(),
  }
})

describe('Video Quality, Smooth Decoupled Preview & Adaptive WebRTC Optimizations', () => {
  let originalWS
  let originalCreateUrl
  let originalRevokeUrl
  let originalMediaDevices
  let originalRTCPC

  beforeEach(() => {
    vi.clearAllMocks()
    api.createWsTicket.mockResolvedValue({ ticket: 'ws-opt-ticket', purpose: 'frames', expires_in_seconds: 30 })
    window.localStorage.setItem('publivex_token', 'tok-test-opt')
    originalWS = window.WebSocket
    originalCreateUrl = URL.createObjectURL
    originalRevokeUrl = URL.revokeObjectURL
    originalMediaDevices = navigator.mediaDevices
    originalRTCPC = window.RTCPeerConnection
  })

  afterEach(() => {
    window.localStorage.clear()
    window.WebSocket = originalWS
    URL.createObjectURL = originalCreateUrl
    URL.revokeObjectURL = originalRevokeUrl
    navigator.mediaDevices = originalMediaDevices
    window.RTCPeerConnection = originalRTCPC
  })

  it('useFramePreview streams preview_only frames at smooth FPS without evicting paired analysis FIFO', async () => {
    const sockets = []
    class MockWs {
      constructor(url) {
        this.url = url
        this.readyState = 1
        sockets.push(this)
        setTimeout(() => this.onopen?.(), 0)
      }
      send() {}
      close() {
        this.readyState = 3
      }
    }
    window.WebSocket = MockWs

    const revoked = []
    let urlIdx = 0
    URL.createObjectURL = vi.fn(() => `blob:prev-${++urlIdx}`)
    URL.revokeObjectURL = vi.fn((u) => revoked.push(u))

    const { result, unmount } = renderHook(() =>
      useFramePreview(21, true, { analysisEnabled: true, includeFrames: true }),
    )
    await waitFor(() => expect(sockets.length).toBe(1))

    act(() => {
      // Paired sampled frame seq 1 + analysis_result seq 1
      sockets[0].onmessage({ data: JSON.stringify({ type: 'frame_meta', seq: 1, preview_only: false, camera_id: 21 }) })
      sockets[0].onmessage({ data: new Uint8Array([1, 2]).buffer })
      sockets[0].onmessage({ data: JSON.stringify({ type: 'analysis_result', session_id: 's-1', seq: 1, faces: [{ kind: 'candidate', person_id: 5, label: 'Asha', bbox_norm: { x: 0.2, y: 0.2, w: 0.2, h: 0.3 } }] }) })

      // Rapid preview_only frames do not flush paired FIFO yet update smooth latestFrame cleanly
      for (let i = 1; i <= 5; i += 1) {
        sockets[0].onmessage({ data: JSON.stringify({ type: 'frame_meta', seq: 1, preview_seq: i, preview_only: true, camera_id: 21 }) })
        sockets[0].onmessage({ data: new Uint8Array([i + 10]).buffer })
      }
    })

    expect(result.current.smoothPreviewActive).toBe(true)
    expect(result.current.matchedFrame?.frame?.seq).toBe(1)
    expect(result.current.latestFrame?.preview_seq).toBe(5)
    // Prior preview blobs revoked immediately (blob:prev-2..5 revoked), paired blob:prev-1 preserved
    expect(revoked).toContain('blob:prev-2')
    expect(revoked).not.toContain('blob:prev-1')
    unmount()
  })

  it('FaceOverlayFrame renders smooth tracked boxes across preview_only frames while preserving strict seq mode', () => {
    const smoothFaces = [{ kind: 'candidate', person_id: 9, label: 'Kiran', bbox_norm: { x: 0.25, y: 0.2, w: 0.2, h: 0.3 } }]
    render(
      <MemoryRouter>
        <FaceOverlayFrame
          frame={{ seq: 2, preview_seq: 18, camera_code: 'CAM-1', width: 1920, height: 1080, captured_at: new Date().toISOString(), timestamp_known: true, dataUrl: 'data:image/jpeg;base64,/9j/4AAQ' }}
          analysis={{ seq: 1, lag_ms: 28, faces: smoothFaces }}
          smoothFaces={smoothFaces}
          smoothOpacity={1}
          previewFps={28.4}
        />
      </MemoryRouter>,
    )

    expect(screen.getByTestId('face-overlay-svg')).toBeInTheDocument()
    expect(screen.getByTestId('candidate-overlay-label')).toHaveTextContent('Kiran')
    expect(screen.getByText(/28\.4 fps/i)).toBeInTheDocument()
  })

  it('MobilePublisherController adapts bitrate down on sustained packet loss and keeps MobileCamera single combobox', async () => {
    vi.useFakeTimers()
    const applied = []
    let fractionLost = 0.08
    let qlim = 'bandwidth'

    const track = { id: 't1', kind: 'video', stop: vi.fn(), contentHint: '' }
    const sender = {
      track,
      getParameters: () => ({ encodings: [{ maxBitrate: 4_000_000, maxFramerate: 30 }] }),
      setParameters: vi.fn(async (p) => applied.push(p)),
    }
    class MockPc {
      constructor() {
        this.iceGatheringState = 'complete'
        this.connectionState = 'connected'
        this.iceConnectionState = 'connected'
        this.localDescription = { sdp: 'v=0\r\n', type: 'offer' }
      }
      addEventListener() {}
      removeEventListener() {}
      addTrack() {
        return sender
      }
      getSenders() {
        return [sender]
      }
      async createOffer() {
        return this.localDescription
      }
      async setLocalDescription() {}
      async setRemoteDescription() {}
      async getStats() {
        return new Map([
          ['out', { type: 'outbound-rtp', kind: 'video', framesEncoded: 60, bytesSent: 200000, frameWidth: 1920, frameHeight: 1080, qualityLimitationReason: qlim }],
          ['rem', { type: 'remote-inbound-rtp', kind: 'video', fractionLost, packetsLost: 12, roundTripTime: 0.32 }],
        ])
      }
      close() {}
    }

    api.sendMobileOffer.mockResolvedValue({ session_id: 'm1', camera_id: 4, sdp: 'v=0\r\n', type: 'answer', ice_servers: [] })
    const ctrl = new MobilePublisherController({
      cameraId: 4,
      maxBitrate: 4_000_000,
      maxFramerate: 30,
      PeerConnection: MockPc,
      wsConnector: async () => ({ readyState: 1, send: vi.fn(), close: vi.fn() }),
    })

    await ctrl.start({ getVideoTracks: () => [track], getTracks: () => [track] })
    await act(async () => {
      await vi.advanceTimersByTimeAsync(2200)
    })
    // Initial apply + at least 1 step-down below 4_000_000
    expect(applied.some((p) => p.encodings?.[0]?.maxBitrate < 4_000_000)).toBe(true)
    vi.useRealTimers()
    await ctrl.stop({ notifyServer: false })

    // MobileCamera segmented preset keeps a single <select> combobox cleanly
    api.getMobileConfig.mockResolvedValue({ webrtc_available: true, ice_servers: [], max_width: 1280, max_height: 720, hd_max_width: 1920, hd_max_height: 1080, max_fps: 30, max_bitrate_bps: 2_000_000, hd_max_bitrate_bps: 4_000_000, video_only: true })
    api.getSystemHealth.mockResolvedValue({ status: 'ok', mobile_gateway: { aiortc_importable: true } })
    api.getMyMobileCameras.mockResolvedValue([{ id: 9, camera_id: 'MOB-HD', name: 'Phone HD', source_type: 'MOBILE', source_mode: 'LIVE', is_enabled: true, status: 'offline', location: { id: 1, name: 'Gate', path: 'Gate' }, stream: { state: 'idle' } }])
    api.createWsTicket.mockRejectedValue(new Error('no ws'))
    renderWithApp('/mobile-camera', OPERATOR_USER)
    expect(await screen.findByRole('combobox')).toHaveValue('9')
    expect(screen.getByRole('button', { name: /1080p Auto/i })).toBeInTheDocument()
  })

  it('MobilePublisherController reacts to high jitter by scaling down and restores 1.0 when network clears', async () => {
    vi.useFakeTimers()
    const applied = []
    let jitter = 0.085
    let rtt = 0.05
    let qlim = 'bandwidth'

    const track = { id: 'tj', kind: 'video', stop: vi.fn(), contentHint: '' }
    const sender = {
      track,
      getParameters: () => ({ encodings: [{ maxBitrate: 900_000, maxFramerate: 30 }] }),
      setParameters: vi.fn(async (p) => applied.push(p)),
    }
    class MockJitterPc {
      constructor() {
        this.iceGatheringState = 'complete'
        this.connectionState = 'connected'
        this.iceConnectionState = 'connected'
        this.localDescription = { sdp: 'v=0\r\n', type: 'offer' }
      }
      addEventListener() {}
      removeEventListener() {}
      addTrack() {
        return sender
      }
      getSenders() {
        return [sender]
      }
      async createOffer() {
        return this.localDescription
      }
      async setLocalDescription() {}
      async setRemoteDescription() {}
      async getStats() {
        return new Map([
          ['out', { type: 'outbound-rtp', kind: 'video', framesEncoded: 60, bytesSent: 150000, frameWidth: 1280, height: 720, qualityLimitationReason: qlim }],
          ['rem', { type: 'remote-inbound-rtp', kind: 'video', fractionLost: 0.0, packetsLost: 0, roundTripTime: rtt, jitter }],
        ])
      }
      close() {}
    }

    api.sendMobileOffer.mockResolvedValue({ session_id: 'mj', camera_id: 5, sdp: 'v=0\r\n', type: 'answer', ice_servers: [] })
    const ctrl = new MobilePublisherController({
      cameraId: 5,
      maxBitrate: 900_000,
      maxFramerate: 30,
      PeerConnection: MockJitterPc,
      wsConnector: async () => ({ readyState: 1, send: vi.fn(), close: vi.fn() }),
    })

    await ctrl.start({ getVideoTracks: () => [track], getTracks: () => [track] })
    await act(async () => {
      await vi.advanceTimersByTimeAsync(2200)
    })
    expect(applied.some((p) => p.encodings?.[0]?.scaleResolutionDownBy === 1.5)).toBe(true)

    jitter = 0.01
    qlim = 'none'
    await act(async () => {
      await vi.advanceTimersByTimeAsync(6500)
    })
    expect(applied[applied.length - 1].encodings?.[0]?.scaleResolutionDownBy).toBe(1.0)
    vi.useRealTimers()
    await ctrl.stop({ notifyServer: false })
  })
})
