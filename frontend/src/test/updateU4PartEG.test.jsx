import { act, fireEvent, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import * as api from '../services/api'
import * as wsSvc from '../services/ws'
import { OPERATOR_USER, renderWithApp } from './testUtils'

vi.mock('../services/ws', async (importOriginal) => {
  const actual = await importOriginal()
  return {
    ...actual,
    connectAuthenticatedWs: vi.fn(),
  }
})

vi.mock('../services/api', async (importOriginal) => {
  const actual = await importOriginal()
  return {
    ...actual,
    getStoredToken: vi.fn(() => 'tok'),
    getDashboardBootstrap: vi.fn(),
    getDashboardSummary: vi.fn(),
    getDashboardSeries: vi.fn(),
    getDashboardLatestDetections: vi.fn(),
    getSystemHealth: vi.fn(),
    getDemoStatus: vi.fn(),
    listLibraryVideos: vi.fn(),
    uploadLibraryVideo: vi.fn(),
    processLibraryVideo: vi.fn(),
    createVideoPlaybackTicket: vi.fn(),
    getRealDetections: vi.fn(),
    getDetectionDetail: vi.fn(),
    getPersons: vi.fn(),
    getCameras: vi.fn(),
    getTimelinePersons: vi.fn(),
    getPersonTimeline: vi.fn(),
    getPersonReport: vi.fn(),
    getCameraReport: vi.fn(),
    getDateReport: vi.fn(),
    getFirstLastReport: vi.fn(),
    getReportExports: vi.fn(),
    getAlertsSummary: vi.fn(),
    createWsTicket: vi.fn(),
    fetchDetectionEvidenceBlob: vi.fn(),
    fetchPersonImageBlob: vi.fn(),
  }
})

const DEMO_OP_OFF = {
  ...OPERATOR_USER,
  deployment_mode: 'demo',
  review_policy: 'off',
}

describe('Update Pass U4 Part E: Live WS Detection Updates Across History, Tracking & Reports', () => {
  let wsHandlers = []

  const pushWsNotification = (payload) => {
    for (const h of wsHandlers) {
      h(payload)
    }
  }

  beforeEach(() => {
    vi.clearAllMocks()
    window.localStorage.clear()
    wsHandlers = []
    wsSvc.connectAuthenticatedWs.mockImplementation(async ({ onOpen, onMessage }) => {
      if (onMessage) {
        wsHandlers.push(onMessage)
        onMessage({
          type: 'snapshot',
          summary: { open_total: 0, elevated_open: 0, acknowledged_total: 0, open_by_type: {} },
          latest_alerts: [],
        })
      }
      if (onOpen) onOpen()
      return { readyState: 1, send: vi.fn(), close: vi.fn() }
    })
    globalThis.URL.createObjectURL = vi.fn(() => 'blob:mock-live-ev')
    globalThis.URL.revokeObjectURL = vi.fn()

    api.createWsTicket.mockResolvedValue({ ticket: 'ws-ticket-part-e' })
    api.getAlertsSummary.mockResolvedValue({
      open_total: 0,
      elevated_open: 0,
      acknowledged_total: 0,
      open_by_type: { potential_match: 0, camera_offline: 0 },
      oldest_open_age_seconds: null,
    })
    api.fetchDetectionEvidenceBlob.mockResolvedValue(new Blob(['img'], { type: 'image/jpeg' }))
    api.fetchPersonImageBlob.mockResolvedValue(new Blob(['ref'], { type: 'image/jpeg' }))
    api.getPersons.mockResolvedValue({ items: [], total: 0, page: 1, page_size: 50 })
    api.getCameras.mockResolvedValue([{ id: 1, camera_id: 'CAM-1', name: 'Lobby Cam', is_enabled: true }])
  })

  afterEach(() => {
    wsHandlers = []
  })

  it('DetectionHistoryPage inserts & highlights new detection when detection_created arrives over /ws/notifications', async () => {
    api.getRealDetections
      .mockResolvedValueOnce({ items: [], total: 0, page: 1, page_size: 20 })
      .mockResolvedValueOnce({
        items: [
          {
            id: 501,
            detection_ref: 'DET-000501',
            case_ref_snapshot: 'CASE-LIVE-501',
            person_display_name: 'Live Arrived Face',
            camera_code_snapshot: 'CAM-1',
            camera_name_snapshot: 'Lobby Cam',
            location_path_snapshot: 'Main Hall',
            source_label: 'Offline video (uploaded file)',
            timestamp_source: 'video_overlay_ocr',
            event_time: '2026-12-06T09:05:00Z',
            similarity_score: 0.84,
            has_evidence: true,
          },
        ],
        total: 1,
        page: 1,
        page_size: 20,
      })

    renderWithApp('/history', DEMO_OP_OFF)
    await waitFor(() => {
      expect(api.getRealDetections).toHaveBeenCalledTimes(1)
    })

    await waitFor(() => {
      expect(wsHandlers.length).toBeGreaterThanOrEqual(1)
    })

    act(() => {
      pushWsNotification({
        type: 'detection_created',
        detection_id: 501,
        camera_id: 1,
        source_label: 'Offline video (uploaded file)',
      })
    })

    expect(await screen.findByText('CASE-LIVE-501')).toBeInTheDocument()
    expect(screen.getByTestId('det-live-new-501')).toHaveTextContent('New')
  })

  it('TrackingPage renders Live badge and refreshes timeline on detection_created WS event', async () => {
    api.getTimelinePersons.mockResolvedValue({
      items: [{ person_id: 9, case_ref: 'CASE-TR-9', display_name: 'Tracked Subject', total_events: 1 }],
      total: 1,
    })
    api.getPersonTimeline
      .mockResolvedValueOnce({
        person: {
          person_id: 9,
          case_ref: 'CASE-TR-9',
          display_name: 'Tracked Subject',
          case_type: 'missing_child',
          status: 'active',
          has_reference_image: true,
          total_events: 1,
        },
        review_policy: 'off',
        total_events: 1,
        events: [],
        by_camera_records: [],
      })
      .mockResolvedValueOnce({
        person: {
          person_id: 9,
          case_ref: 'CASE-TR-9',
          display_name: 'Tracked Subject',
          case_type: 'missing_child',
          status: 'active',
          has_reference_image: true,
          total_events: 2,
        },
        review_policy: 'off',
        total_events: 2,
        events: [],
        by_camera_records: [],
      })

    renderWithApp('/tracking', DEMO_OP_OFF)
    expect(await screen.findByTestId('tracking-live-badge')).toHaveTextContent('Live')

    await waitFor(() => {
      expect(api.getPersonTimeline).toHaveBeenCalledTimes(1)
    })

    act(() => {
      pushWsNotification({
        type: 'detection_created',
        detection_id: 777,
        camera_id: 1,
      })
    })

    await waitFor(() => {
      expect(api.getPersonTimeline).toHaveBeenCalledTimes(2)
    })
  })

  it('ReportsPage supports manual Refresh and Auto-refresh toggle on live WS detection events', async () => {
    const emptyHeader = {
      report_type: 'person',
      review_policy: 'off',
      review_policy_note: 'Review is off',
      timezone: 'UTC',
      generated_by: 'op',
      generated_at_utc: '2026-12-06T09:00:00Z',
      generated_at_local: '2026-12-06 09:00:00 UTC',
      calibration: { calibrated: false, label: 'NOT CALIBRATED' },
      disclaimer: 'Similarity scores are not identity probabilities.',
      deployment_mode: 'demo',
    }
    api.getTimelinePersons.mockResolvedValue({ items: [], total: 0 })
    api.getPersonReport.mockResolvedValue({ header: emptyHeader, kpis: { total_events: 0 }, items: [] })
    api.getReportExports.mockResolvedValue({ items: [], total: 0 })

    renderWithApp('/reports', DEMO_OP_OFF)
    const refreshBtn = await screen.findByTestId('reports-refresh-btn')
    const toggle = screen.getByTestId('reports-auto-refresh-toggle')
    expect(toggle).not.toBeChecked()

    fireEvent.click(refreshBtn)
    await waitFor(() => {
      expect(api.getPersonReport).toHaveBeenCalledTimes(2)
    })

    fireEvent.click(toggle)
    expect(toggle).toBeChecked()

    await waitFor(() => {
      expect(wsHandlers.length).toBeGreaterThanOrEqual(1)
    })

    act(() => {
      pushWsNotification({
        type: 'detection_created',
        detection_id: 888,
        camera_id: 1,
      })
    })

    await waitFor(() => {
      expect(api.getPersonReport).toHaveBeenCalledTimes(3)
    })
  })
})

describe('Update Pass U4 Part G: Interactive UX, Dark Default Theme, Layout Switcher, Drag-Drop & Tour', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    window.localStorage.clear()
    document.documentElement.dataset.theme = ''
    wsSvc.connectAuthenticatedWs.mockResolvedValue({ readyState: 1, send: vi.fn(), close: vi.fn() })
    globalThis.URL.createObjectURL = vi.fn(() => 'blob:mock-u4g')
    globalThis.URL.revokeObjectURL = vi.fn()

    api.createWsTicket.mockResolvedValue({ ticket: 'ws-ticket-part-g' })
    api.getAlertsSummary.mockResolvedValue({
      open_total: 0,
      elevated_open: 0,
      acknowledged_total: 0,
      open_by_type: {},
      oldest_open_age_seconds: null,
    })
    api.listLibraryVideos.mockResolvedValue({ items: [], total: 0 })
    api.getRealDetections.mockResolvedValue({ items: [], total: 0 })
    api.fetchDetectionEvidenceBlob.mockResolvedValue(new Blob(['img'], { type: 'image/jpeg' }))
    api.fetchPersonImageBlob.mockResolvedValue(new Blob(['ref'], { type: 'image/jpeg' }))

    const demoBoot = {
      me: { username: 'operator', role: 'operator', display_name: 'Operator' },
      health: { webrtc_available: true, face_engine: { detector_profile: 'fast' } },
      summary: {
        timezone: 'UTC',
        generated_at_local: '2026-12-06 10:00:00 UTC',
        review_policy: 'off',
        calibration: { calibrated: false },
        kpis: { registered_faces: 1, total_active_persons: 1, cameras_enabled: 1, cameras_online: 0, cameras_total: 1 },
        live_candidate_feed: [],
        recent_alerts: [],
        processing_rows: [],
        camera_strip: [{ id: 1, camera_code: 'CAM-1', name: 'Lobby Cam', is_enabled: true, status: 'configured', location_path: 'Hub' }],
      },
      series: { timezone: 'UTC', by_camera: [], buckets: [], totals: {} },
      latest_detections: {
        items: [
          {
            id: 501,
            detection_ref: 'DET-000501',
            case_ref_snapshot: 'CASE-01',
            person_display_name: 'Sample Person',
            camera_code_snapshot: 'CAM-1',
            location_path_snapshot: 'Hub / Entry',
            similarity_score: 0.91,
            review_status: 'pending',
            has_evidence: true,
            evidence_state: 'active',
            event_time: '2026-12-06T10:00:00Z',
          },
          {
            id: 502,
            detection_ref: 'DET-000502',
            case_ref_snapshot: 'CASE-02',
            person_display_name: 'Second Person',
            camera_code_snapshot: 'CAM-1',
            location_path_snapshot: 'Hub / Exit',
            similarity_score: 0.87,
            review_status: 'pending',
            has_evidence: true,
            evidence_state: 'active',
            event_time: '2026-12-06T09:58:00Z',
          },
        ],
        total: 2,
      },
      cameras: [{ id: 1, camera_id: 'CAM-1', camera_code: 'CAM-1', name: 'Lobby Cam', source_type: 'CCTV', is_enabled: true, status: 'configured', location: { path: 'Hub' } }],
      demo_status: { enrolled_person_count: 1, phone_urls: [] },
    }
    api.getDashboardBootstrap.mockResolvedValue(demoBoot)
    api.getDashboardSummary.mockResolvedValue(demoBoot.summary)
    api.getDashboardSeries.mockResolvedValue(demoBoot.series)
    api.getDashboardLatestDetections.mockResolvedValue(demoBoot.latest_detections)
    api.getCameras.mockResolvedValue(demoBoot.cameras)
    api.getSystemHealth.mockResolvedValue(demoBoot.health)
    api.getDemoStatus.mockResolvedValue(demoBoot.demo_status)
    api.getDetectionDetail.mockImplementation(async (id) => ({
      id,
      detection_ref: `DET-000${id}`,
      case_ref_snapshot: id === 501 ? 'CASE-01' : 'CASE-02',
      person_display_name: id === 501 ? 'Sample Person' : 'Second Person',
      camera_code_snapshot: 'CAM-1',
      location_path_snapshot: 'Hub / Entry',
      similarity_score: 0.91,
      threshold_used: 0.55,
      review_status: 'pending',
      has_evidence: true,
      evidence_state: 'active',
      event_time: '2026-12-06T10:00:00Z',
      bbox_json: { crop_bbox_norm: { x1: 0.2, y1: 0.2, x2: 0.7, y2: 0.7 } },
    }))
  })

  it('defaults to dark theme, persists light toggle, enforces zero banned review wording, and supports 2x2 / 1+3 / double-click / shortcuts / Try-it tour', async () => {
    const { container } = renderWithApp('/', DEMO_OP_OFF)

    await screen.findByTestId('dashboard-live-panels-grid')
    expect(document.documentElement.dataset.theme).toBe('dark')

    // Toggle to light theme & persist
    const themeBtn = screen.getByTestId('theme-toggle-btn')
    fireEvent.click(themeBtn)
    expect(document.documentElement.dataset.theme).toBe('light')
    expect(window.localStorage.getItem('publivex_theme')).toBe('light')

    // Grid layout 2x2 -> 1+3
    const gridContainer = screen.getByTestId('panels-grid-container')
    expect(gridContainer.getAttribute('data-layout-mode')).toBe('2x2')
    fireEvent.click(screen.getByTestId('layout-1plus3-btn'))
    expect(gridContainer.getAttribute('data-layout-mode')).toBe('1+3')
    expect(window.localStorage.getItem('publivex_dashboard_grid_layout')).toBe('1+3')

    // Return to 2x2, then double-click Panel 2 -> enlarges Panel 2! Esc restores!
    fireEvent.click(screen.getByTestId('layout-2x2-btn'))
    expect(gridContainer.getAttribute('data-layout-mode')).toBe('2x2')
    fireEvent.doubleClick(screen.getByTestId('live-panel-2'))
    expect(gridContainer.getAttribute('data-layout-mode')).toBe('1+3')
    fireEvent.keyDown(window, { key: 'Escape' })
    expect(gridContainer.getAttribute('data-layout-mode')).toBe('2x2')

    // Shortcut '?' opens Guided Tour & Shortcuts modal cleanly without forbidden Demo review words
    fireEvent.keyDown(window, { key: '?' })
    const modal = await screen.findByTestId('shortcuts-tour-modal')
    const fullText = `${container.textContent || ''} ${modal.textContent || ''}`.toLowerCase()
    expect(fullText).not.toMatch(/\b(review|verify|verified|rejected|pending|confirm sighting)\b/)

    fireEvent.keyDown(window, { key: 'Escape' })
    await waitFor(() => {
      expect(screen.queryByTestId('shortcuts-tour-modal')).toBeNull()
    })
  })

  it('supports drag-and-drop video upload onto LivePanel and snapshot lightbox + prev/next keyboard navigation', async () => {
    api.uploadLibraryVideo.mockResolvedValue({
      id: 91,
      media_ref: 'VID-0091',
      title: 'dropped.mp4',
      original_filename: 'dropped.mp4',
    })
    api.processLibraryVideo.mockResolvedValue({
      id: 'sess-drop-1',
      camera_id: 2,
      status: 'running',
    })
    api.createVideoPlaybackTicket.mockResolvedValue({ ticket: 'tk-drop-91' })

    renderWithApp('/', DEMO_OP_OFF)
    const panel1 = await screen.findByTestId('live-panel-1')

    const vidFile = new File(['mp4bytes'], 'dropped.mp4', { type: 'video/mp4' })
    fireEvent.drop(panel1, {
      dataTransfer: {
        types: ['Files'],
        files: [vidFile],
      },
    })

    await waitFor(() => {
      expect(api.uploadLibraryVideo).toHaveBeenCalledWith(expect.objectContaining({ title: 'dropped.mp4' }))
      expect(api.processLibraryVideo).toHaveBeenCalledWith(91, expect.any(Object))
    })

    // Click first Inspect button -> open modal -> Next arrow -> open Lightbox overlay!
    const inspectBtns = await screen.findAllByRole('button', { name: /Inspect/i })
    fireEvent.click(inspectBtns[0])
    expect(await screen.findByText(/DET-000501/)).toBeInTheDocument()

    fireEvent.keyDown(window, { key: 'ArrowRight' })
    expect(await screen.findByText(/DET-000502/)).toBeInTheDocument()

    fireEvent.click(screen.getByTestId('evidence-lightbox-btn'))
    expect(await screen.findByTestId('snapshot-lightbox-overlay')).toBeInTheDocument()
  })

  it('ErrorState expands technical details on demand cleanly', async () => {
    const err503 = Object.assign(new Error('HTTP 503 Gateway Timeout'), { status: 400, code: 'UPSTREAM_TIMEOUT' })
    api.getDashboardBootstrap.mockRejectedValue(err503)
    api.getDashboardSummary.mockRejectedValue(err503)
    api.getCameras.mockRejectedValue(err503)
    renderWithApp('/', DEMO_OP_OFF)

    await screen.findByText(/HTTP 503 Gateway Timeout/i)
    const toggleBtn = screen.getByTestId('error-details-toggle')
    fireEvent.click(toggleBtn)
    expect(await screen.findByTestId('error-details-body')).toHaveTextContent('UPSTREAM_TIMEOUT')
  })
})
