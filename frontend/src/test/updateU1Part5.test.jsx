import { fireEvent, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import * as api from '../services/api'
import { ADMIN_USER, renderWithApp } from './testUtils'

vi.mock('../services/api', async (importOriginal) => {
  const actual = await importOriginal()
  return {
    ...actual,
    getVideos: vi.fn(),
    getCameras: vi.fn(),
    getProcessingSessions: vi.fn(),
    uploadLibraryVideo: vi.fn(),
    updateLibraryVideo: vi.fn(),
    deleteLibraryVideo: vi.fn(),
    selectVideoActiveForCamera: vi.fn(),
    processLibraryVideo: vi.fn(),
    createVideoPlaybackTicket: vi.fn(),
    getVideoOverlay: vi.fn(),
    createWsTicket: vi.fn(),
  }
})

describe('Update Pass U1 Part 5 Video Processing Page (/video-processing & /processing redirect)', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    api.createWsTicket.mockRejectedValue(new Error('No WS in jsdom'))
    api.getCameras.mockResolvedValue([
      {
        id: 1,
        camera_id: 'CAM-REC-01',
        name: 'Gate Recorded',
        source_type: 'CCTV',
        source_mode: 'RECORDED',
        is_enabled: true,
        status: 'online',
        location: { path: 'Station A / Gate' },
        source: { sample_fps: 3, max_frame_side: 960, media: { original_filename: 'clip.mp4' } },
        processing: { state: 'idle' },
      },
    ])
    api.getProcessingSessions.mockResolvedValue([])
    api.getVideos.mockResolvedValue([
      {
        id: 41,
        title: 'Gate Morning Clip',
        original_filename: 'morning.mp4',
        mime_type: 'video/mp4',
        size_bytes: 2048,
        checksum: 'abc',
        duration_seconds: 12.0,
        is_active: true,
        recording_started_at: null,
        recording_time_unknown: true,
        suggested_recording_started_at: '2026-11-30T08:30:00Z',
        metadata_json: { width: 640, height: 360, codec: 'h264', fps: 10 },
        created_at: '2026-12-01T08:00:00Z',
        attached_camera_ids: [1],
        attached_camera_codes: ['CAM-REC-01'],
        active_processing: false,
        session_count: 1,
        latest_session: {
          id: 'sess-vp-1',
          camera_id: 1,
          camera_code: 'CAM-REC-01',
          camera_name: 'Gate Recorded',
          source_type: 'CCTV',
          source_mode: 'RECORDED',
          status: 'completed',
          sample_fps: 3,
          recording_started_at: null,
          recording_time_unknown: true,
          frames_decoded: 120,
          frames_sampled: 36,
          frames_analyzed: 36,
          candidates_created: 1,
          sample_count: 2,
          started_at: '2026-12-01T08:05:00Z',
          ended_at: '2026-12-01T08:05:10Z',
          analysis_state: 'completed',
        },
        sessions: [
          {
            id: 'sess-vp-1',
            camera_id: 1,
            camera_code: 'CAM-REC-01',
            camera_name: 'Gate Recorded',
            source_type: 'CCTV',
            source_mode: 'RECORDED',
            status: 'completed',
            sample_fps: 3,
            recording_started_at: null,
            recording_time_unknown: true,
            frames_decoded: 120,
            frames_sampled: 36,
            frames_analyzed: 36,
            candidates_created: 1,
            sample_count: 2,
            started_at: '2026-12-01T08:05:00Z',
            ended_at: '2026-12-01T08:05:10Z',
            analysis_state: 'completed',
          },
        ],
      },
    ])
    api.createVideoPlaybackTicket.mockResolvedValue({
      media_id: 41,
      ticket: 'signed-vp-ticket',
      expires_in_seconds: 900,
      stream_path: '/api/videos/41/stream',
    })
    api.getVideoOverlay.mockResolvedValue({
      media_id: 41,
      source: 'database',
      overlay_settings: {
        show_names: true,
        show_score: true,
        show_no_match_label: true,
        show_landmarks: false,
      },
      frames: [
        {
          type: 'analysis_result',
          video_time_ms: 0,
          frame_index: 1,
          frame_width: 640,
          frame_height: 360,
          faces: [
            { kind: 'candidate', label: 'Priya Nair', score: 0.85, bbox_norm: { x1: 0.1, y1: 0.1, x2: 0.3, y2: 0.4 } },
            { kind: 'uncertain', label: null, score: 0.57, bbox_norm: { x1: 0.5, y1: 0.1, x2: 0.7, y2: 0.4 } },
          ],
        },
      ],
    })
    api.updateLibraryVideo.mockResolvedValue({ id: 41 })
    api.processLibraryVideo.mockRejectedValue(
      new api.ApiError(409, 'REPROCESS_CONFIRMATION_REQUIRED', 'Confirm reprocessing required.'),
    )
    api.deleteLibraryVideo.mockResolvedValue({ deleted: true })
  })

  afterEach(() => {
    vi.clearAllMocks()
  })

  it('loads ticketed stream, renders candidate & uncertain overlays without name on uncertain, applies suggested timestamp, and handles reprocess confirmation', async () => {
    renderWithApp('/video-processing', ADMIN_USER)

    expect(await screen.findByTestId('video-library-card-41')).toHaveTextContent('Gate Morning Clip')
    const videoEl = await screen.findByTestId('vp-synced-player-element')
    expect(videoEl.getAttribute('src')).toContain('/api/videos/41/stream?ticket=signed-vp-ticket')

    // Uncertain box renders amber "Uncertain? (0.57)" badge per U2 Override #1 when score enabled
    expect(await screen.findByTestId('face-label-candidate')).toHaveTextContent('Priya Nair')
    expect(screen.getByTestId('face-label-uncertain')).toHaveTextContent('Uncertain? (0.57)')
    expect(document.body.textContent).not.toMatch(/identified|match found|accuracy|%/i)

    // Explicit click on "Use suggested" calls PATCH with suggested_recording_started_at
    fireEvent.click(screen.getByRole('button', { name: /Use suggested/i }))
    await waitFor(() => {
      expect(api.updateLibraryVideo).toHaveBeenCalledWith(41, {
        recording_time_unknown: false,
        recording_started_at: '2026-11-30T08:30:00Z',
      })
    })

    // First click on Reprocess triggers confirmation modal, second sends confirm_reprocess: true
    fireEvent.click(screen.getByTestId('process-video-btn-41'))
    expect(await screen.findByText(/Confirm Video Reprocessing/i)).toBeInTheDocument()
    api.processLibraryVideo.mockResolvedValueOnce({ id: 'sess-vp-2', status: 'starting' })
    fireEvent.click(screen.getByRole('button', { name: /Confirm Reprocess/i }))
    await waitFor(() => {
      expect(api.processLibraryVideo).toHaveBeenLastCalledWith(
        41,
        expect.objectContaining({ confirm_reprocess: true }),
      )
    })
  })
})
