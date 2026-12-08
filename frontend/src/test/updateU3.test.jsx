import { cleanup, fireEvent, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import * as api from '../services/api'
import { ADMIN_USER, OPERATOR_USER, renderWithApp } from './testUtils'

vi.mock('../services/api', async (importOriginal) => {
  const actual = await importOriginal()
  return {
    ...actual,
    getSystemHealth: vi.fn(),
    getDashboardSummary: vi.fn(),
    getDashboardSeries: vi.fn(),
    getDashboardLatestDetections: vi.fn(),
    getDemoStatus: vi.fn(),
    getCameras: vi.fn(),
    getFacilities: vi.fn(),
    saveCamera: vi.fn(),
    setCameraEnabled: vi.fn(),
    testCamera: vi.fn(),
    getCameraDeletePreview: vi.fn(),
    deleteCamera: vi.fn(),
    eraseCamera: vi.fn(),
    getProcessingSessions: vi.fn(),
    getTimelinePersons: vi.fn(),
    getPersonTimeline: vi.fn(),
    getAlerts: vi.fn(),
    getAlertsSummary: vi.fn(),
    getPersons: vi.fn(),
    getVideos: vi.fn(),
    getMatchingSettings: vi.fn(),
    getLiveOverlaySettings: vi.fn(),
    fetchDetectionEvidenceBlob: vi.fn(),
    fetchPersonImageBlob: vi.fn(),
    createWsTicket: vi.fn(),
  }
})

const U3_FACILITIES = [
  {
    id: 1,
    name: 'Central Station',
    facility_type: 'railway_station',
    address_label: 'Platform Complex',
    locations: [
      {
        id: 10,
        facility_id: 1,
        parent_id: null,
        name: 'Concourse',
        location_type: 'floor',
        is_active: true,
        path: 'Central Station / Concourse',
        children: [
          {
            id: 11,
            facility_id: 1,
            parent_id: 10,
            name: 'Gate North',
            location_type: 'zone',
            is_active: true,
            path: 'Central Station / Concourse / Gate North',
            children: [],
          },
        ],
      },
    ],
  },
]

const U3_CAMERAS = [
  {
    id: 1,
    camera_id: 'CAM-001',
    name: 'Offline Intake Cam',
    source_type: 'CCTV',
    source_mode: 'RECORDED',
    has_live_stream: false,
    stream_status_label: 'No live stream (offline videos only)',
    is_enabled: true,
    is_system: false,
    status: 'configured',
    last_tested_at: null,
    clock_offset_seconds: 0,
    clock_note: null,
    facility: { id: 1, name: 'Central Station', facility_type: 'railway_station' },
    location: { id: 11, name: 'Gate North', type: 'zone', path: 'Central Station / Concourse / Gate North' },
    source: { protocol: 'RTSP', masked_url: null, has_credentials: false, sample_fps: 2.0, max_frame_side: 960 },
    assigned_operators: [],
  },
  {
    id: 2,
    camera_id: 'CAM-002',
    name: 'Concourse Live Cam',
    source_type: 'CCTV',
    source_mode: 'LIVE',
    has_live_stream: true,
    stream_status_label: 'Live stream configured',
    is_enabled: true,
    is_system: false,
    status: 'online',
    last_tested_at: '2026-12-05T10:00:00Z',
    clock_offset_seconds: 0,
    clock_note: null,
    facility: { id: 1, name: 'Central Station', facility_type: 'railway_station' },
    location: { id: 11, name: 'Gate North', type: 'zone', path: 'Central Station / Concourse / Gate North' },
    source: {
      protocol: 'RTSP',
      masked_url: 'rtsp://192.168.1.50:554/stream1',
      has_credentials: true,
      sample_fps: 2.0,
      max_frame_side: 960,
    },
    assigned_operators: [],
  },
]

describe('Update Pass U3 Frontend: Simpler Camera Form, Delete/Erase & Complete Floor-Plan Removal', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    api.fetchDetectionEvidenceBlob.mockResolvedValue(new Blob([new Uint8Array([0xff, 0xd8])], { type: 'image/jpeg' }))
    api.fetchPersonImageBlob.mockResolvedValue(new Blob([new Uint8Array([0xff, 0xd8])], { type: 'image/jpeg' }))
    api.getSystemHealth.mockResolvedValue({ status: 'ok', webrtc_available: true, face_engine: { status: 'ready' } })
    api.getFacilities.mockResolvedValue(U3_FACILITIES)
    api.getCameras.mockResolvedValue(U3_CAMERAS)
    api.getProcessingSessions.mockResolvedValue([])
    api.getPersons.mockResolvedValue({ items: [{ id: 5, case_ref: 'CASE-U3', display_name: 'Person U3' }], total: 1 })
    api.getVideos.mockResolvedValue({ items: [], total: 0 })
    api.getAlerts.mockResolvedValue({ items: [], total: 0 })
    api.getAlertsSummary.mockResolvedValue({ open_total: 0, elevated_open: 0, acknowledged_total: 0 })
    api.getMatchingSettings.mockResolvedValue({ calibration: { calibrated: false, label: 'NOT CALIBRATED' } })
    api.getLiveOverlaySettings.mockResolvedValue({ draw_boxes: true, draw_landmarks: false })
    api.getDemoStatus.mockResolvedValue({
      deployment_mode: 'operational',
      demo_available: false,
      review_policy: 'required',
      enrolled_person_count: 1,
      active_camera_count: 2,
      max_active_sources: null,
    })
    api.getDashboardSummary.mockResolvedValue({
      timezone: 'UTC',
      generated_at_local: '2026-12-05 10:00:00 UTC',
      deployment_mode: 'operational',
      review_policy: 'required',
      calibration: { calibrated: false, label: 'NOT CALIBRATED' },
      kpis: {
        cameras_total: 2,
        cameras_enabled: 2,
        cameras_online: 1,
        enrolled_persons: 1,
        total_detections: 1,
        pending_reviews: 0,
        open_alerts: 0,
        low_coverage_sessions: 0,
      },
      live_candidate_feed: [],
      recent_alerts: [],
      processing_rows: [],
      camera_strip: [],
    })
    api.getDashboardSeries.mockResolvedValue({
      timezone: 'UTC',
      bucket: 'hour',
      group: 'review_status',
      buckets: [],
      by_camera: [],
      totals: { placed_total: 0, time_unknown_count: 0, verified: 0, pending: 0, rejected: 0 },
    })
    api.getDashboardLatestDetections.mockResolvedValue({ items: [], total: 0 })
    api.getTimelinePersons.mockResolvedValue({
      items: [{ person_id: 5, case_ref: 'CASE-U3', display_name: 'Person U3', case_type: 'other', status: 'active', total_events: 1 }],
      total: 1,
    })
    api.getPersonTimeline.mockResolvedValue({
      person: {
        person_id: 5,
        case_ref: 'CASE-U3',
        display_name: 'Person U3',
        case_type: 'other',
        status: 'active',
        has_reference_image: true,
      },
      disclaimer: 'Chronological candidate/confirmed sightings across registered cameras only.',
      total_matching_events: 1,
      confirmed_count: 1,
      pending_count: 0,
      rejected_count: 0,
      unplaced_count: 0,
      track_conflict_count: 0,
      has_order_uncertainty: false,
      has_same_person_overlap: false,
      visits: [
        {
          visit_id: 'v-del-1',
          order: 1,
          camera_id: 99,
          camera_code: 'OLD-GATE-1',
          camera_name: 'North Gate (deleted camera)',
          camera_deleted: true,
          location_path: 'Central Station / North Gate',
          source_type: 'CCTV',
          source_mode: 'LIVE',
          source_label: 'Live CCTV',
          first_time_local: '2026-12-05 09:00:00',
          last_time_local: '2026-12-05 09:01:00',
          sighting_count: 1,
          best_similarity_score: 0.84,
          status_counts: { verified: 1, pending: 0, rejected: 0 },
          is_first_sighting: true,
          is_last_confirmed_sighting: true,
          thumbnail_detection_id: 77,
        },
      ],
      gaps: [],
      unplaced_events: [],
      camera_records: [],
    })
  })

  afterEach(() => {
    cleanup()
  })

  it('simplifies Camera Management UI, derives offline-only CCTV label, clears live stream, and supports archive delete + permanent erase', async () => {
    renderWithApp('/cameras', ADMIN_USER)

    await waitFor(() => {
      expect(screen.getByText('Offline Intake Cam')).toBeInTheDocument()
    })

    // No Floor Plan links or placement columns, no source_mode / recorded / upload controls, no cap wording
    expect(screen.queryByRole('link', { name: /Floor Plans/i })).not.toBeInTheDocument()
    expect(screen.queryByText(/Floor Plan Placement/i)).not.toBeInTheDocument()
    expect(screen.queryByLabelText(/Video source/i)).not.toBeInTheDocument()
    expect(screen.queryByLabelText(/^Mode$/i)).not.toBeInTheDocument()
    expect(screen.queryByLabelText(/Recorded video upload/i)).not.toBeInTheDocument()
    expect(screen.queryByText(/max 4 active sources/i)).not.toBeInTheDocument()

    // Streamless CCTV shows exact U3 label & unique camera ID is suggested
    expect(screen.getAllByText('No live stream (offline videos only)').length).toBeGreaterThanOrEqual(1)
    expect(screen.getByLabelText(/Camera ID/i)).toHaveValue('CAM-003')

    // Add streamless CCTV camera without Stream URL -> payload omits source_mode and stream_url
    api.saveCamera.mockResolvedValueOnce({ ...U3_CAMERAS[0], id: 3, camera_id: 'CAM-003', name: 'Concourse Annex' })
    fireEvent.change(screen.getByLabelText(/Camera name/i), { target: { value: 'Concourse Annex' } })
    const saveBtn = screen.getByRole('button', { name: /Save Camera/i })
    expect(saveBtn).toBeEnabled()
    fireEvent.click(saveBtn)
    await waitFor(() => {
      expect(api.saveCamera).toHaveBeenCalledWith(
        expect.objectContaining({
          name: 'Concourse Annex',
          camera_code: 'CAM-003',
          source_type: 'CCTV',
        }),
        null,
      )
    })
    const createPayload = api.saveCamera.mock.calls[0][0]
    expect(createPayload).not.toHaveProperty('source_mode')
    expect(createPayload).not.toHaveProperty('stream_url')

    // Edit live CCTV CAM-002 -> check "Remove live stream" -> sends clear_stream: true
    const editButtons = screen.getAllByRole('button', { name: /^Edit$/i })
    fireEvent.click(editButtons[1])
    const clearChk = screen.getByLabelText(/Remove live stream/i)
    fireEvent.click(clearChk)
    api.saveCamera.mockResolvedValueOnce({ ...U3_CAMERAS[1], has_live_stream: false })
    fireEvent.click(screen.getByRole('button', { name: /Update Camera/i }))
    await waitFor(() => {
      expect(api.saveCamera).toHaveBeenLastCalledWith(
        expect.objectContaining({ clear_stream: true }),
        2,
      )
    })

    // Archive Delete CAM-001 -> opens preview modal with counts & warning -> calls deleteCamera(1)
    api.getCameraDeletePreview.mockResolvedValueOnce({
      camera_id: 1,
      camera_code: 'CAM-001',
      name: 'Offline Intake Cam',
      is_system: false,
      detections_count: 4,
      sessions_count: 2,
      active_sessions_count: 1,
      videos_count: 1,
      tracks_count: 2,
      alerts_count: 1,
      samples_count: 6,
    })
    api.deleteCamera.mockResolvedValueOnce({ deleted: true, archived: true, camera_id: 1 })
    fireEvent.click(screen.getByRole('button', { name: 'Delete CAM-001' }))
    await waitFor(() => {
      expect(api.getCameraDeletePreview).toHaveBeenCalledWith(1)
      expect(screen.getByText(/Records linked to this camera/i)).toBeInTheDocument()
    })
    expect(screen.getByText(/2 \(1 active\)/)).toBeInTheDocument()
    expect(screen.getByText(/\(deleted camera\)/)).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /^Delete Camera$/i }))
    await waitFor(() => {
      expect(api.deleteCamera).toHaveBeenCalledWith(1)
    })

    // Permanent Erase flow on CAM-002 -> disabled until typed code + >=10 char reason
    api.getCameraDeletePreview.mockResolvedValueOnce({
      camera_id: 2,
      camera_code: 'CAM-002',
      name: 'Concourse Live Cam',
      is_system: false,
      detections_count: 1,
      sessions_count: 0,
      active_sessions_count: 0,
      videos_count: 0,
      tracks_count: 0,
      alerts_count: 0,
      samples_count: 0,
    })
    api.eraseCamera.mockResolvedValueOnce({
      erasure_ref: 'ERASE-CAM-001',
      entity_type: 'camera',
      erased_camera_id: 2,
      detections_deleted: 1,
      samples_deleted: 0,
    })
    fireEvent.click(screen.getByRole('button', { name: 'Delete CAM-002' }))
    await waitFor(() => {
      expect(screen.getByLabelText(/Also permanently delete/i)).toBeInTheDocument()
    })
    fireEvent.click(screen.getByLabelText(/Also permanently delete/i))
    const eraseBtn = screen.getByRole('button', { name: /Permanently Erase Camera/i })
    expect(eraseBtn).toBeDisabled()

    fireEvent.change(screen.getByLabelText(/Confirm Camera ID/i), { target: { value: 'CAM-002' } })
    fireEvent.change(screen.getByLabelText(/Reason \(min 10 characters/i), { target: { value: 'Decommissioned test unit' } })
    expect(eraseBtn).toBeEnabled()
    fireEvent.click(eraseBtn)
    await waitFor(() => {
      expect(api.eraseCamera).toHaveBeenCalledWith(2, {
        confirm_camera_code: 'CAM-002',
        reason_category: 'request',
        reason: 'Decommissioned test unit',
      })
    })
  })

  it('removes /floor-plans route, Dashboard mini-map, and Tracking Sighting Map while showing (deleted camera) history', async () => {
    renderWithApp('/floor-plans', ADMIN_USER)
    expect(screen.getByRole('heading', { name: 'Page not found' })).toBeInTheDocument()
    cleanup()

    renderWithApp('/', OPERATOR_USER)
    await waitFor(() => {
      expect(screen.getByTestId('dashboard-series-chart')).toBeInTheDocument()
    })
    expect(screen.queryByText(/Floor Plan Status/i)).not.toBeInTheDocument()
    expect(screen.queryByTestId('dashboard-compact-floorplan')).not.toBeInTheDocument()
    expect(screen.queryByRole('link', { name: 'Floor Plans' })).not.toBeInTheDocument()
    cleanup()

    renderWithApp('/tracking', OPERATOR_USER)
    await waitFor(() => {
      expect(screen.getByText(/OLD-GATE-1/)).toBeInTheDocument()
    })
    expect(screen.getByText(/North Gate \(deleted camera\)/)).toBeInTheDocument()
    expect(screen.queryByRole('tab', { name: /Sighting Map/i })).not.toBeInTheDocument()
    expect(screen.queryByTestId('tracking-map-summary-card')).not.toBeInTheDocument()
    expect(screen.getByText('Within-Camera Track Policy')).toBeInTheDocument()
  })
})
