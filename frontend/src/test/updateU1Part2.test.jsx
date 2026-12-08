import { fireEvent, screen, waitFor, within } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import * as api from '../services/api'
import { ADMIN_USER, renderWithApp } from './testUtils'

vi.mock('../services/api', async (importOriginal) => {
  const actual = await importOriginal()
  return {
    ...actual,
    getDashboardSummary: vi.fn(),
    getDashboardSeries: vi.fn(),
    getDashboardLatestDetections: vi.fn(),
    getDemoStatus: vi.fn(),
    getCameras: vi.fn(),
    getSystemHealth: vi.fn(),
    startCameraProcessing: vi.fn(),
    stopCameraProcessing: vi.fn(),
    createWsTicket: vi.fn(),
  }
})

describe('Update Pass U1 Part 2 Merge Monitoring into Dashboard (LivePanel)', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    localStorage.clear()
    api.createWsTicket.mockRejectedValue(new Error('No WS in jsdom'))
    api.getSystemHealth.mockResolvedValue({ status: 'ok', webrtc_available: true })
    api.getDashboardSeries.mockResolvedValue({ timezone: 'UTC', buckets: [], by_camera: [], totals: {} })
    api.getDashboardLatestDetections.mockResolvedValue({ items: [], total: 0 })
    api.getDemoStatus.mockResolvedValue({ deployment_mode: 'demo', quick_video_camera: null, quick_phone_camera: null })
    api.getDashboardSummary.mockResolvedValue({
      timezone: 'UTC',
      generated_at_local: '2026-12-03 10:00',
      calibration: { calibrated: false },
      kpis: { registered_faces: 1, cameras_enabled: 3, cameras_total: 3 },
      live_candidate_feed: [],
      recent_alerts: [],
      processing_rows: [],
      camera_strip: [],
      compact_floor_plans: [],
    })
  })

  it('redirects /monitoring to /, omits Live Monitoring sidebar item & sample-file UI, and starts/stops processing with analysis ON', async () => {
    const camLive = {
      id: 11,
      camera_id: 'CAM-L-01',
      name: 'Main Gate',
      source_type: 'CCTV',
      source_mode: 'LIVE',
      is_enabled: true,
      status: 'online',
      location: { path: 'Hub / Gate' },
      source: { protocol: 'RTSP', media: null },
      processing: { state: 'idle' },
    }
    const camRecorded = {
      id: 12,
      camera_id: 'CAM-R-02',
      name: 'Recorded Entrance',
      source_type: 'CCTV',
      source_mode: 'RECORDED',
      is_enabled: true,
      status: 'online',
      location: { path: 'Hub / Entrance' },
      source: { protocol: 'UPLOAD', media: { id: 88, original_filename: 'clip.mp4', size_bytes: 5120 } },
      processing: { state: 'idle' },
    }
    api.getCameras.mockResolvedValue([camLive, camRecorded])
    api.startCameraProcessing.mockResolvedValue({ session_id: 's-new', status: 'starting' })
    api.stopCameraProcessing.mockResolvedValue({ stopped: true })

    renderWithApp('/monitoring', ADMIN_USER)

    const grid = await screen.findByTestId('dashboard-live-panels-grid')
    expect(grid).toBeInTheDocument()
    // Sidebar no longer has Live Monitoring, Dashboard has no Full Monitoring Grid link, no sample mode
    expect(screen.queryByRole('link', { name: /Live Monitoring/i })).not.toBeInTheDocument()
    expect(screen.queryByRole('link', { name: /Full Monitoring Grid/i })).not.toBeInTheDocument()
    expect(screen.queryByText(/SAMPLE VIDEO/i)).not.toBeInTheDocument()
    expect(screen.queryByText(/Use local video file/i)).not.toBeInTheDocument()

    // Panel 1 starts LIVE CCTV with analysis ON
    const panel1 = screen.getByTestId('live-panel-1')
    expect(within(panel1).getByText(/Hub \/ Gate • Live CCTV/)).toBeInTheDocument()
    fireEvent.click(within(panel1).getByTestId('panel-start-processing-1'))
    await waitFor(() =>
      expect(api.startCameraProcessing).toHaveBeenCalledWith(11, { analysis_enabled: true }),
    )

    // Panel 2 asks recording timestamp (defaulting Unknown) when starting RECORDED
    const panel2 = screen.getByTestId('live-panel-2')
    expect(within(panel2).getByText(/Hub \/ Entrance • Offline video \(uploaded file\)/)).toBeInTheDocument()
    fireEvent.click(within(panel2).getByTestId('panel-start-processing-2'))
    const tsPrompt = within(panel2).getByTestId('panel-recorded-ts-prompt-2')
    expect(tsPrompt).toHaveTextContent('Recording start time unknown (default)')
    fireEvent.click(within(tsPrompt).getByRole('button', { name: /Confirm & Start Processing/i }))
    await waitFor(() =>
      expect(api.startCameraProcessing).toHaveBeenCalledWith(12, {
        analysis_enabled: true,
        recording_time_unknown: true,
      }),
    )
  })

  it('requires confirmation before switching away from an actively processing LivePanel and supports Stop & Switch', async () => {
    const camRunning = {
      id: 11,
      camera_id: 'CAM-RUN-1',
      name: 'Active Feed',
      source_type: 'CCTV',
      source_mode: 'LIVE',
      is_enabled: true,
      status: 'online',
      location: { path: 'Hub / Active' },
      source: { protocol: 'RTSP' },
      processing: { state: 'running', session_id: 'sess-run', analysis: { enabled: true, state: 'running' } },
    }
    const camOther = {
      id: 12,
      camera_id: 'CAM-OTHER-2',
      name: 'Second Feed',
      source_type: 'CCTV',
      source_mode: 'LIVE',
      is_enabled: true,
      status: 'online',
      location: { path: 'Hub / Back' },
      source: { protocol: 'RTSP' },
      processing: { state: 'idle' },
    }
    api.getCameras.mockResolvedValue([camRunning, camOther])
    api.stopCameraProcessing.mockResolvedValue({ stopped: true })

    renderWithApp('/', ADMIN_USER)

    const panel1 = await screen.findByTestId('live-panel-1')
    const select1 = within(panel1).getByLabelText('Registered Camera:')
    expect(select1.value).toBe('CAM-RUN-1')

    // Attempt switch to CAM-OTHER-2 -> intercepted with switch confirmation banner
    fireEvent.change(select1, { target: { value: 'CAM-OTHER-2' } })
    const confirmBar = within(panel1).getByTestId('panel-switch-confirm-1')
    expect(confirmBar).toHaveTextContent('Processing is active on CAM-RUN-1')
    expect(select1.value).toBe('CAM-RUN-1')

    // Choose Stop & Switch -> calls stopCameraProcessing(11) then switches panel to CAM-OTHER-2
    fireEvent.click(within(confirmBar).getByRole('button', { name: /Stop & Switch/i }))
    await waitFor(() => expect(api.stopCameraProcessing).toHaveBeenCalledWith(11))
    await waitFor(() => expect(select1.value).toBe('CAM-OTHER-2'))
  })
})
