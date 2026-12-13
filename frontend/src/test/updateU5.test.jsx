import { render, renderHook, screen, act, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { MemoryRouter } from 'react-router-dom'
import * as api from '../services/api'
import * as wsSvc from '../services/ws'
import {
  DEFAULT_VIDEO_CONSTRAINTS,
  acquireMobileVideoStream,
  MobilePublisherController,
} from '../services/mobileStream'
import { useFramePreview } from '../hooks/useFramePreview'
import { interpolateFaceLists } from '../utils/syncPlayback'
import { FaceOverlayFrame } from '../components/FaceOverlayFrame'

vi.mock('../services/api', async (importOriginal) => {
  const actual = await importOriginal()
  return {
    ...actual,
    getStoredToken: vi.fn(() => 'test-jwt-token'),
    createWsTicket: vi.fn().mockResolvedValue({ ticket: 'ws-u5-ticket' }),
    sendMobileOffer: vi.fn(),
    stopMobileStream: vi.fn().mockResolvedValue({ ok: true }),
    getPersonThumbnailObjectUrl: vi.fn().mockResolvedValue('blob:mock-thumb'),
  }
})

describe('Update Pass U5 — Mobile 720p@30, WS Control Stats, No-JPEG Preview & Multi-Face Overlap', () => {
  let originalWS
  let originalCreateUrl
  let originalRevokeUrl

  beforeEach(() => {
    vi.clearAllMocks()
    originalWS = window.WebSocket
    originalCreateUrl = URL.createObjectURL
    originalRevokeUrl = URL.revokeObjectURL
  })

  afterEach(() => {
    window.WebSocket = originalWS
    URL.createObjectURL = originalCreateUrl
    URL.revokeObjectURL = originalRevokeUrl
  })

  it('merges WS ticket query strings cleanly when path already has ?frames=0', () => {
    const urlWithQuery = wsSvc.buildWsUrl('/ws/frames/7?frames=0', 'tok-1')
    expect(urlWithQuery).toContain('/ws/frames/7?frames=0&ticket=tok-1')

    const urlPlain = wsSvc.buildWsUrl('/ws/status', 'tok-2')
    expect(urlPlain).toContain('/ws/status?ticket=tok-2')
  })

  it('uses 1280x720@30 defaults and falls back gracefully on OverconstrainedError', async () => {
    expect(DEFAULT_VIDEO_CONSTRAINTS.width.ideal).toBe(1280)
    expect(DEFAULT_VIDEO_CONSTRAINTS.height.ideal).toBe(720)
    expect(DEFAULT_VIDEO_CONSTRAINTS.frameRate.ideal).toBe(30)

    const fakeStream = { getTracks: () => [{ stop: vi.fn() }] }
    const gumMock = vi
      .fn()
      .mockRejectedValueOnce(Object.assign(new Error('Too strict'), { name: 'OverconstrainedError' }))
      .mockResolvedValueOnce(fakeStream)

    const acquired = await acquireMobileVideoStream({
      facingMode: 'environment',
      mediaDevices: { getUserMedia: gumMock },
    })

    expect(acquired).toBe(fakeStream)
    expect(gumMock).toHaveBeenCalledTimes(2)
    expect(gumMock.mock.calls[0][0].video.width).toEqual({ ideal: 1280, max: 1280 })
    expect(gumMock.mock.calls[0][0].video.height).toEqual({ ideal: 720, max: 720 })
    expect(gumMock.mock.calls[0][0].video.frameRate).toEqual({ ideal: 30, max: 30 })
    // Fallback omits rigid max bounds
    expect(gumMock.mock.calls[1][0].video.width).toEqual({ ideal: 1280 })
    expect(gumMock.mock.calls[1][0].video.height).toEqual({ ideal: 720 })
  })

  it('applies U5 WebRTC sender constraints, handles stream_stats, and swaps camera track cleanly', async () => {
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

    const replaceTrackMock = vi.fn(async () => {})
    const oldTrack = { id: 't1', kind: 'video', stop: vi.fn(), contentHint: '', addEventListener: vi.fn(), removeEventListener: vi.fn() }
    const newTrack = { id: 't2', kind: 'video', stop: vi.fn(), contentHint: '', addEventListener: vi.fn(), removeEventListener: vi.fn() }
    let lastAppliedParams = null

    class MockPc {
      constructor() {
        this.iceGatheringState = 'complete'
        this.connectionState = 'connected'
        this.iceConnectionState = 'connected'
        this.localDescription = { sdp: 'v=0\r\n', type: 'offer' }
        this._sender = {
          track: oldTrack,
          getParameters: () => ({ encodings: [{}] }),
          setParameters: vi.fn(async (next) => {
            lastAppliedParams = next
          }),
          replaceTrack: vi.fn(async (nextTrack) => {
            this._sender.track = nextTrack
            await replaceTrackMock(nextTrack)
          }),
        }
      }
      addEventListener() {}
      removeEventListener() {}
      addTrack() {
        return this._sender
      }
      getSenders() {
        return [this._sender]
      }
      async createOffer() {
        return this.localDescription
      }
      async setLocalDescription(d) {
        this.localDescription = d
      }
      async setRemoteDescription() {}
      async getStats() {
        return new Map([
          [
            'outbound',
            {
              type: 'outbound-rtp',
              kind: 'video',
              framesEncoded: 90,
              frameWidth: 1280,
              frameHeight: 720,
              framesPerSecond: 30,
              bytesSent: 500000,
            },
          ],
        ])
      }
      close() {}
    }

    api.sendMobileOffer.mockResolvedValue({
      camera_id: 5,
      session_id: 'mob-u5-s1',
      sdp: 'v=0\r\na=sendrecv\r\n',
      type: 'answer',
      ice_servers: [],
    })

    const stateUpdates = []
    const ctrl = new MobilePublisherController({
      cameraId: 5,
      facingMode: 'environment',
      maxWidth: 1280,
      maxHeight: 720,
      maxFramerate: 30,
      maxBitrate: 2_000_000,
      PeerConnection: MockPc,
      onStateChange: (ev) => stateUpdates.push(ev),
    })

    try {
      await ctrl.start({ getVideoTracks: () => [oldTrack], getTracks: () => [oldTrack] })

      expect(oldTrack.contentHint).toBe('motion')
      expect(lastAppliedParams.degradationPreference).toBe('maintain-resolution')
      expect(lastAppliedParams.encodings[0].maxBitrate).toBe(2_000_000)
      expect(lastAppliedParams.encodings[0].maxFramerate).toBe(30)

      await waitFor(() => expect(sockets.length).toBeGreaterThanOrEqual(1))
      sockets[0].onmessage({
        data: JSON.stringify({
          type: 'stream_stats',
          session_id: 'mob-u5-s1',
          stream: {
            fps: 30.0,
            frames_received: 150,
            width: 1280,
            height: 720,
            viewer_count: 1,
          },
        }),
      })

      expect(
        stateUpdates.some(
          (ev) => ev.summary?.fps === 30.0 && ev.summary?.width === 1280 && ev.summary?.height === 720 && ev.summary?.viewer_count === 1,
        ),
      ).toBe(true)

      const swapped = await ctrl.replaceVideoTrack({ getVideoTracks: () => [newTrack], getTracks: () => [newTrack] })
      expect(swapped).toBe(true)
      expect(replaceTrackMock).toHaveBeenCalledWith(newTrack)
      expect(newTrack.contentHint).toBe('motion')
    } finally {
      await ctrl.stop()
    }
  })

  it('clears interpolated faces immediately when next sampled frame has zero detections', () => {
    const prev = [{ track_id: 1, bbox_norm: { x: 0.2, y: 0.2, w: 0.2, h: 0.3 }, kind: 'candidate', label: 'Alice' }]
    expect(interpolateFaceLists(prev, [], 0.5)).toEqual([])
    expect(interpolateFaceLists(prev, null, 0.5)).toEqual([])
  })

  it('subscribes with ?frames=0 when includeFrames=false and prevents revoked blob retention', async () => {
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
    URL.createObjectURL = vi.fn(() => `blob:u5-${++urlIdx}`)
    URL.revokeObjectURL = vi.fn((u) => revoked.push(u))

    // 1) WebRTC mode: includeFrames=false connects with ?frames=0 and updates latestAnalysis cleanly
    const { result, unmount } = renderHook(() =>
      useFramePreview(12, true, { analysisEnabled: true, includeFrames: false }),
    )
    await waitFor(() => expect(sockets.length).toBe(1))
    expect(sockets[0].url).toContain('/ws/frames/12?frames=0')

    act(() => {
      sockets[0].onmessage({
        data: JSON.stringify({
          type: 'analysis_result',
          camera_id: 12,
          session_id: 's-1',
          seq: 5,
          faces: [{ bbox_norm: { x: 0.3, y: 0.2, w: 0.2, h: 0.3 }, kind: 'candidate', label: 'Person A' }],
        }),
      })
    })
    expect(result.current.latestAnalysis?.seq).toBe(5)
    unmount()

    // 2) Legacy JPEG FIFO mode: evicting frames beyond 8 revokes old blobs and clears stale matchedFrame
    const { result: resJpeg, unmount: unmountJpeg } = renderHook(() =>
      useFramePreview(13, true, { analysisEnabled: true, includeFrames: true }),
    )
    await waitFor(() => expect(sockets.length).toBe(2))
    expect(sockets[1].url).not.toContain('frames=0')

    act(() => {
      // Frame 1 gets analysis match
      sockets[1].onmessage({ data: JSON.stringify({ type: 'frame_meta', seq: 1, camera_id: 13 }) })
      sockets[1].onmessage({ data: new Uint8Array([1, 2, 3]).buffer })
      sockets[1].onmessage({
        data: JSON.stringify({ type: 'analysis_result', camera_id: 13, session_id: 's-a', seq: 1, faces: [] }),
      })
      // Push 9 more frames without matching analysis -> seq 1 gets evicted from 8-frame FIFO
      for (let s = 2; s <= 10; s += 1) {
        sockets[1].onmessage({ data: JSON.stringify({ type: 'frame_meta', seq: s, camera_id: 13 }) })
        sockets[1].onmessage({ data: new Uint8Array([s]).buffer })
      }
    })
    expect(revoked).toContain('blob:u5-1')
    expect(resJpeg.current.matchedFrame).toBeNull()
    unmountJpeg()
  })

  it('prevents overlapping multi-face label boxes in FaceOverlayFrame across 0..100% coordinates', () => {
    render(
      <MemoryRouter>
        <FaceOverlayFrame
          frame={{ seq: 1, dataUrl: 'data:image/jpeg;base64,/9j/4AAQ' }}
          analysis={{
            seq: 1,
            faces: [
              {
                kind: 'candidate',
                person_id: 1,
                label: 'Alice',
                score: 0.91,
                bbox_norm: { x: 0.25, y: 0.15, w: 0.18, h: 0.32 },
              },
              {
                kind: 'candidate',
                person_id: 2,
                label: 'Bob',
                score: 0.89,
                bbox_norm: { x: 0.27, y: 0.15, w: 0.18, h: 0.32 },
              },
            ],
          }}
        />
      </MemoryRouter>,
    )

    const aliceLabel = screen.getByText('Alice').closest('div[style]')
    const bobLabel = screen.getByText('Bob').closest('div[style]')
    expect(aliceLabel).not.toBeNull()
    expect(bobLabel).not.toBeNull()
    expect(aliceLabel.style.top).not.toBe(bobLabel.style.top)
  })
})
