import { cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import * as api from '../services/api'
import { ADMIN_USER, OPERATOR_USER, renderWithApp } from './testUtils'

vi.mock('../services/api', async (importOriginal) => {
  const actual = await importOriginal()
  return {
    ...actual,
    getDashboardSummary: vi.fn(),
    getDashboardSeries: vi.fn(),
    getAlertsSummary: vi.fn(),
    getAlerts: vi.fn(),
    acknowledgeAlert: vi.fn(),
    resolveOfflineAlert: vi.fn(),
    getFloorPlans: vi.fn(),
    uploadFloorPlan: vi.fn(),
    updateFloorPlan: vi.fn(),
    replaceFloorPlanImage: vi.fn(),
    fetchFloorPlanImageBlob: vi.fn(),
    saveCameraPlacement: vi.fn(),
    removeCameraPlacement: vi.fn(),
    getCameras: vi.fn(),
    getFacilities: vi.fn(),
    getUsers: vi.fn(),
    getTimelinePersons: vi.fn(),
    getPersonTimeline: vi.fn(),
    getPersonTimelineMap: vi.fn(),
    getPersonReport: vi.fn(),
    getCameraReport: vi.fn(),
    getDateReport: vi.fn(),
    getFirstLastReport: vi.fn(),
    exportReport: vi.fn(),
    getReportExports: vi.fn(),
    getDetectionDetail: vi.fn(),
    reviewRealDetection: vi.fn(),
    fetchDetectionEvidenceBlob: vi.fn(),
    fetchPersonImageBlob: vi.fn(),
  }
})

const APPROVED_LEGEND = 'Numbers show the order of sightings, not a route. Gaps are unknown.'
const FORBIDDEN_PHASE9_WORD_RE =
  /(\b(accuracy|detection rate|success rate|identified|match found|match confidence|certified|route|travelled|moved to|heading|current location|currently at|next camera|predicted|tracked person)\b|%)/i

function assertCleanLanguage(container) {
  const raw = container?.textContent || ''
  const cleaned = raw.replaceAll(APPROVED_LEGEND, '')
  expect(cleaned).not.toMatch(FORBIDDEN_PHASE9_WORD_RE)
}

function seedDefaultMocks() {
  api.fetchFloorPlanImageBlob.mockResolvedValue(new Blob([new Uint8Array([0x89, 0x50, 0x4e, 0x47])], { type: 'image/png' }))
  api.fetchDetectionEvidenceBlob.mockResolvedValue(new Blob([new Uint8Array([0xff, 0xd8])], { type: 'image/jpeg' }))
  api.fetchPersonImageBlob.mockResolvedValue(new Blob([new Uint8Array([0xff, 0xd8])], { type: 'image/jpeg' }))

  api.getUsers.mockResolvedValue([])
  api.getFacilities.mockResolvedValue([
    {
      id: 1,
      name: 'Station Alpha',
      facility_type: 'railway_station',
      locations: [{ id: 10, name: 'Concourse', path: 'Station Alpha / Concourse', type: 'zone' }],
    },
  ])
  api.getCameras.mockResolvedValue([
    {
      id: 1,
      camera_id: 'CAM-01',
      name: 'Gate North',
      source_type: 'CCTV',
      source_mode: 'RECORDED',
      is_enabled: true,
      status: 'online',
      facility: { id: 1, name: 'Station Alpha', facility_type: 'railway_station' },
      location: { id: 10, name: 'Concourse', type: 'zone', path: 'Station Alpha / Concourse' },
      source: { protocol: 'UPLOAD', sample_fps: 2.0, max_frame_side: 960 },
      placement: { status: 'placed', floor_plan_id: 5, floor_plan_name: 'Concourse Map', x_norm: 0.25, y_norm: 0.4 },
    },
    {
      id: 2,
      camera_id: 'CAM-02',
      name: 'Gate South',
      source_type: 'CCTV',
      source_mode: 'RECORDED',
      is_enabled: true,
      status: 'offline',
      facility: { id: 1, name: 'Station Alpha', facility_type: 'railway_station' },
      location: { id: 10, name: 'Concourse', type: 'zone', path: 'Station Alpha / Concourse' },
      source: { protocol: 'UPLOAD', sample_fps: 2.0, max_frame_side: 960 },
      placement: { status: 'unplaced' },
    },
    {
      id: 3,
      camera_id: 'CAM-03',
      name: 'Escalator',
      source_type: 'CCTV',
      source_mode: 'RECORDED',
      is_enabled: true,
      status: 'configured',
      facility: { id: 1, name: 'Station Alpha', facility_type: 'railway_station' },
      location: { id: 10, name: 'Concourse', type: 'zone', path: 'Station Alpha / Concourse' },
      source: { protocol: 'UPLOAD', sample_fps: 2.0, max_frame_side: 960 },
      placement: { status: 'stale', floor_plan_id: 9, floor_plan_name: 'Old Plan', reason: 'location changed' },
    },
  ])

  api.getAlertsSummary.mockResolvedValue({
    open_total: 2,
    elevated_open: 1,
    acknowledged_total: 1,
    unacked_warn_count: 1,
  })
  api.getAlerts.mockResolvedValue({
    items: [
      {
        id: 21,
        alert_type: 'potential_match',
        priority: 'elevated',
        severity: 'high',
        status: 'open',
        resolution: null,
        detection_id: 501,
        detection_ref: 'DET-000501',
        camera_id: 1,
        camera_code: 'CAM-01',
        camera_name: 'Gate North',
        location_path: 'Station Alpha / Concourse',
        occurrence_count: 3,
        age_seconds: 480,
        is_unacked_warn: true,
        created_at: '2026-12-01T10:00:00Z',
        created_at_display: '2026-12-01 15:30:00 IST',
        last_occurrence_local: '2026-12-01 15:36:00 IST',
        payload_json: {},
      },
      {
        id: 22,
        alert_type: 'camera_offline',
        priority: 'normal',
        severity: 'medium',
        status: 'acknowledged',
        resolution: null,
        detection_id: null,
        camera_id: 2,
        camera_code: 'CAM-02',
        camera_name: 'Gate South',
        location_path: 'Station Alpha / Concourse',
        occurrence_count: 1,
        age_seconds: 120,
        is_unacked_warn: false,
        created_at: '2026-12-01T10:05:00Z',
        created_at_display: '2026-12-01 15:35:00 IST',
        payload_json: { recovered_at: '2026-12-01T10:08:00Z' },
      },
    ],
    total: 2,
    page: 1,
    page_size: 25,
  })

  api.getDashboardSummary.mockResolvedValue({
    timezone: 'UTC',
    today_local: '2026-12-01',
    generated_at_local: '2026-12-01 10:15:00 UTC',
    calibration: {
      calibrated: false,
      label: 'NOT CALIBRATED',
      genuine_comparisons: 0,
      impostor_comparisons: 0,
    },
    kpis: {
      registered_faces: 14,
      total_active_persons: 16,
      cameras_online: 1,
      cameras_enabled: 3,
      cameras_total: 3,
      max_active_sources: 4,
      active_processing_sources: 1,
      max_concurrent_processing: 4,
      candidate_events_today: 5,
      verified_today: 2,
      pending_today: 2,
      rejected_today: 1,
      reviewed_today: 3,
      pending_reviews: 2,
      total_detections: 22,
      open_alerts: 2,
      elevated_open_alerts: 1,
    },
    live_candidate_feed: [
      {
        id: 501,
        detection_ref: 'DET-000501',
        case_ref: 'CASE-009',
        camera_code: 'CAM-01',
        location_path: 'Station Alpha / Concourse',
        similarity_score: 0.78,
        score_display: '0.78 (not a probability)',
        review_status: 'pending',
        event_time_display: '2026-12-01 10:00:00 UTC',
        has_evidence: true,
        sighting_count: 1,
      },
    ],
    recent_alerts: [],
    camera_strip: [
      { id: 1, camera_code: 'CAM-01', name: 'Gate North', location_path: 'Station Alpha / Concourse', is_enabled: true, status: 'online' },
    ],
    processing_rows: [
      {
        camera_id: 1,
        camera_code: 'CAM-01',
        location_path: 'Station Alpha / Concourse',
        session_state: 'running',
        analysis_state: 'on',
        coverage_ratio: 0.42,
        low_coverage_warning: true,
        last_frame_age_seconds: 1.5,
      },
    ],
    compact_floor_plans: [
      {
        id: 5,
        name: 'Concourse Map',
        width_px: 1200,
        height_px: 800,
        image_url: '/api/floor-plans/5/image',
        markers: [{ camera_id: 1, camera_code: 'CAM-01', status: 'online', x_norm: 0.25, y_norm: 0.4 }],
      },
    ],
  })
  api.getDashboardSeries.mockResolvedValue({
    timezone: 'UTC',
    bucket: 'hour',
    group: 'review_status',
    buckets: [{ bucket: '2026-12-01 10:00', total: 5, verified: 2, pending: 2, rejected: 1 }],
    by_camera: [{ camera_id: 1, camera_code: 'CAM-01', total: 5, verified: 2, pending: 2, rejected: 1 }],
    totals: { placed_total: 5, time_unknown_count: 1, verified: 2, pending: 2, rejected: 1 },
  })

  api.getFloorPlans.mockResolvedValue({
    plans: [
      {
        id: 5,
        facility_id: 1,
        facility_name: 'Station Alpha',
        location_id: 10,
        location_name: 'Concourse',
        location_path: 'Station Alpha / Concourse',
        name: 'Concourse Map',
        width_px: 1200,
        height_px: 800,
        sort_order: 0,
        is_active: true,
        image_url: '/api/floor-plans/5/image',
        marker_count: 1,
        markers: [
          {
            camera_id: 1,
            camera_code: 'CAM-01',
            name: 'Gate North',
            status: 'online',
            x_norm: 0.25,
            y_norm: 0.4,
            note: 'Pillar A',
          },
        ],
      },
    ],
    unplaced_cameras: [
      {
        camera_id: 2,
        camera_code: 'CAM-02',
        name: 'Gate South',
        location_path: 'Station Alpha / Concourse',
        placement_status: 'unplaced',
        eligible_floor_plan_ids: [5],
      },
    ],
    stale_placements: [
      {
        camera_id: 3,
        camera_code: 'CAM-03',
        name: 'Escalator',
        floor_plan_name: 'Old Plan',
        reason: 'location changed',
      },
    ],
  })

  api.getTimelinePersons.mockResolvedValue({
    items: [{ person_id: 7, case_ref: 'CASE-P9', display_name: 'Priya Nair', case_type: 'missing_adult', status: 'active', total_events: 2 }],
    total: 1,
  })
  api.getPersonTimeline.mockResolvedValue({
    person: {
      person_id: 7,
      case_ref: 'CASE-P9',
      display_name: 'Priya Nair',
      case_type: 'missing_adult',
      status: 'active',
      has_reference_image: true,
    },
    disclaimer: 'Chronological candidate/confirmed sightings across registered cameras only.',
    total_matching_events: 2,
    confirmed_count: 1,
    pending_count: 1,
    rejected_count: 0,
    unplaced_count: 0,
    track_conflict_count: 0,
    has_order_uncertainty: false,
    has_same_person_overlap: false,
    visits: [],
    gaps: [],
    unplaced_events: [],
    camera_records: [],
  })
  api.getPersonTimelineMap.mockResolvedValue({
    person: { person_id: 7, case_ref: 'CASE-P9' },
    timezone: 'UTC',
    policy: 'confirmed_and_pending',
    legend: APPROVED_LEGEND,
    disclaimer: 'Map disclaimer.',
    plans: [
      {
        plan: { id: 5, name: 'Concourse Map', width_px: 1200, height_px: 800, image_url: '/api/floor-plans/5/image', visit_count: 2 },
        markers: [
          {
            camera: { camera_id: 1, camera_code: 'CAM-01', camera_name: 'Gate North', location_path: 'Station Alpha / Concourse' },
            x_norm: 0.25,
            y_norm: 0.4,
            has_first_sighting: true,
            has_last_confirmed_sighting: true,
            visits: [
              {
                visit_id: 'v1',
                order: 1,
                first_time_local: '2026-12-01 10:00 UTC',
                last_time_local: '2026-12-01 10:01 UTC',
                best_similarity_score: 0.81,
                status_counts: { verified: 1, pending: 0, rejected: 0 },
                thumbnail_detection_id: 501,
                sighting_count: 1,
                is_first_sighting: true,
                is_last_confirmed_sighting: false,
              },
              {
                visit_id: 'v2',
                order: 3,
                first_time_local: '2026-12-01 10:12 UTC',
                last_time_local: '2026-12-01 10:12 UTC',
                best_similarity_score: 0.79,
                status_counts: { verified: 1, pending: 0, rejected: 0 },
                thumbnail_detection_id: 501,
                sighting_count: 1,
                is_first_sighting: false,
                is_last_confirmed_sighting: true,
              },
            ],
          },
        ],
      },
      {
        plan: { id: 6, name: 'Platform 1 Map', width_px: 1000, height_px: 600, image_url: '/api/floor-plans/6/image', visit_count: 0 },
        markers: [],
      },
    ],
    unplaced_cameras: [
      { camera: { camera_id: 2, camera_code: 'CAM-02', location_path: 'Station Alpha / Concourse' }, reason: 'unplaced', visits: [{ order: 2 }] },
    ],
    stale_placements: [
      { camera: { camera_id: 3, camera_code: 'CAM-03', location_path: 'Station Alpha / Concourse' }, reason: 'location changed', visits: [] },
    ],
    unplaced_events: [{ id: 502, camera_code_snapshot: 'CAM-02', timestamp_source: 'unknown' }],
  })

  api.getPersonReport.mockResolvedValue({
    header: {
      report_type: 'person',
      policy: 'confirmed_and_pending',
      timezone: 'UTC',
      generated_by: 'admin',
      generated_at_local: '2026-12-01 10:20:00 UTC',
      calibration: { calibrated: false, label: 'NOT CALIBRATED' },
      disclaimer: 'Scores are similarity values, not identity probabilities.',
    },
    sections: [],
    totals: { persons: 1, total_events: 2, verified: 1, pending: 1, rejected: 0, unplaced_events: 0 },
  })
  api.getCameraReport.mockResolvedValue({
    header: {
      report_type: 'camera',
      policy: 'confirmed_and_pending',
      timezone: 'UTC',
      generated_by: 'admin',
      generated_at_local: '2026-12-01 10:20:00 UTC',
      calibration: { calibrated: false, label: 'NOT CALIBRATED' },
      disclaimer: 'Coverage incomplete caveat.',
    },
    rows: [
      {
        camera_id: 1,
        camera_code: 'CAM-01',
        camera_name: 'Gate North',
        location_path: 'Station Alpha / Concourse',
        total: 5,
        verified: 2,
        pending: 2,
        rejected: 1,
        distinct_persons: 2,
        flags: [],
        coverage: {
          processed_seconds: 120,
          frames_analyzed: 42,
          frames_sampled: 100,
          ratio: 0.42,
          low_coverage_sessions: 1,
          offline_alerts_count: 1,
          caveat: 'Absence of a sighting does not mean absence of the person; footage coverage is incomplete.',
        },
      },
    ],
    totals: { cameras: 1, total: 5, verified: 2, distinct_persons: 2 },
  })
  api.getDateReport.mockResolvedValue({
    header: {
      report_type: 'date',
      policy: 'confirmed_and_pending',
      timezone: 'UTC',
      generated_by: 'admin',
      generated_at_local: '2026-12-01 10:20:00 UTC',
      calibration: { calibrated: false, label: 'NOT CALIBRATED' },
      disclaimer: 'Time unknown events listed separately.',
    },
    rows: [{ date: '2026-12-01', total: 5, verified: 2, pending: 2, rejected: 1, distinct_persons: 2, active_cameras: 1 }],
    time_unknown_row: { label: 'time unknown: 2 events', count: 2 },
    totals: { placed_total: 5, time_unknown_count: 2, verified: 2, pending: 2 },
  })
  api.getFirstLastReport.mockResolvedValue({
    header: {
      report_type: 'first_last',
      policy: 'confirmed_and_pending',
      timezone: 'UTC',
      generated_by: 'admin',
      generated_at_local: '2026-12-01 10:20:00 UTC',
      calibration: { calibrated: false, label: 'NOT CALIBRATED' },
      disclaimer: 'Scores are similarity values, not identity probabilities.',
    },
    rows: [
      {
        person_id: 7,
        case_ref: 'CASE-P9',
        case_type: 'missing_adult',
        first_sighting: { camera_code: 'CAM-01', event_time_local: '2026-12-01 10:00 UTC', location_path: 'Station Alpha / Concourse' },
        last_confirmed_sighting: null,
        total: 1,
        verified: 0,
        pending: 1,
        rejected: 0,
        newer_unreviewed_candidate: null,
      },
    ],
    totals: { persons: 1, with_confirmed: 0, total_events: 1, pending: 1 },
  })
  api.getReportExports.mockResolvedValue({
    items: [
      {
        id: 1,
        username: 'admin',
        report_type: 'person',
        format: 'csv',
        row_count: 3,
        reason_category: 'audit',
        include_names: false,
        include_photos: false,
        file_sha256: 'abc123def456',
        created_at: '2026-12-01T10:15:00Z',
      },
    ],
  })
}

describe('Phase 9 UI: Live Dashboard, Alerts & WS Bell, Floor Plans, Tracking Sighting Map & Reports', () => {
  let origCreateUrl
  let origRevokeUrl
  let origNotification

  beforeEach(() => {
    vi.clearAllMocks()
    window.localStorage.clear()
    window.sessionStorage.setItem('publivex_access_token', 'tok-p9')
    origCreateUrl = URL.createObjectURL
    origRevokeUrl = URL.revokeObjectURL
    origNotification = window.Notification
    URL.createObjectURL = vi.fn(() => 'blob:p9-mock')
    URL.revokeObjectURL = vi.fn()
    seedDefaultMocks()
  })

  afterEach(() => {
    cleanup()
    URL.createObjectURL = origCreateUrl
    URL.revokeObjectURL = origRevokeUrl
    if (origNotification === undefined) {
      delete window.Notification
    } else {
      window.Notification = origNotification
    }
  })

  it('renders Live Dashboard with KPIs, timezone switcher, series toggle, compact floor plan, and clean language', async () => {
    renderWithApp('/', OPERATOR_USER)

    await waitFor(() => {
      expect(screen.getByTestId('dashboard-calibration-chip')).toBeInTheDocument()
      expect(screen.getByTestId('dashboard-compact-floorplan')).toBeInTheDocument()
    })

    expect(within(screen.getByRole('banner')).queryByText('DEMO DATA')).not.toBeInTheDocument()
    const cardsSection = screen.getByLabelText('Dashboard summary cards')
    expect(within(cardsSection).getByText('Registered Faces')).toBeInTheDocument()
    expect(within(cardsSection).getByText('Open Alerts')).toBeInTheDocument()
    expect(screen.getByText(/0\.42/)).toBeInTheDocument()
    expect(screen.getByText(/Low coverage/i)).toBeInTheDocument()

    // No accuracy cards & forbidden words absent
    assertCleanLanguage(screen.getByRole('main'))

    // Timezone switch triggers API reload with chosen timezone
    fireEvent.change(screen.getByLabelText(/Timezone:/i), { target: { value: 'Asia/Kolkata' } })
    await waitFor(() => {
      expect(api.getDashboardSummary).toHaveBeenCalledWith('Asia/Kolkata')
    })

    // Series window toggle triggers day bucket query
    fireEvent.click(screen.getByRole('button', { name: '7d' }))
    await waitFor(() => {
      expect(api.getDashboardSeries).toHaveBeenCalledWith(expect.objectContaining({ bucket: 'day' }))
    })
  })

  it('shows Navbar notification bell, denied browser notification warning, and handles Alerts triage + CAS conflict', async () => {
    window.Notification = { permission: 'denied', requestPermission: vi.fn().mockResolvedValue('denied') }

    renderWithApp('/alerts', OPERATOR_USER)

    await waitFor(() => {
      expect(screen.getByTestId('alert-card-21')).toBeInTheDocument()
    })

    // Bell count + elevated indicator + denied desktop permission warning in dropdown
    expect(screen.getByTestId('notifications-open-count')).toHaveTextContent('2')
    expect(screen.getByTestId('notifications-elevated-indicator')).toBeInTheDocument()
    fireEvent.click(screen.getByTestId('notifications-bell-button'))
    expect(screen.getByTestId('desktop-notify-blocked-warning')).toBeInTheDocument()

    // Unacked age & repeat count badges
    expect(screen.getByTestId('alert-unacked-age-21')).toHaveTextContent('Unacknowledged for 8 min')
    expect(screen.getByText('2 more sightings since')).toBeInTheDocument()

    // Acknowledge potential_match alert
    api.acknowledgeAlert.mockResolvedValue({ id: 21, status: 'acknowledged' })
    fireEvent.click(within(screen.getByTestId('alert-card-21')).getByRole('button', { name: /Acknowledge/i }))
    await waitFor(() => {
      expect(api.acknowledgeAlert).toHaveBeenCalledWith(21, null, expect.any(String))
    })

    // Potential Match review conflict reloads latest detail cleanly
    api.getDetectionDetail
      .mockResolvedValueOnce({
        id: 501,
        person_id: 7,
        case_ref_snapshot: 'CASE-009',
        similarity_score: 0.78,
        threshold_used: 0.55,
        review_status: 'pending',
        sighting_count: 1,
        has_evidence: true,
        has_reference_image: true,
        model_name: 'buffalo_l',
        model_version: 'v1',
        det_score: 0.9,
        face_px: 100,
      })
      .mockResolvedValueOnce({
        id: 501,
        person_id: 7,
        case_ref_snapshot: 'CASE-009',
        similarity_score: 0.78,
        threshold_used: 0.55,
        review_status: 'verified',
        review_reason: 'Updated elsewhere',
        sighting_count: 1,
        has_evidence: true,
        has_reference_image: true,
        model_name: 'buffalo_l',
        model_version: 'v1',
        det_score: 0.9,
        face_px: 100,
      })
    api.reviewRealDetection.mockRejectedValueOnce(new api.ApiError(409, 'REVIEW_CONFLICT', 'Already reviewed'))

    fireEvent.click(within(screen.getByTestId('alert-card-21')).getByRole('button', { name: /Inspect & Review/i }))
    await waitFor(() => {
      expect(screen.getByLabelText(/Human Review Reason/i)).toBeInTheDocument()
    })
    fireEvent.change(screen.getByLabelText(/Human Review Reason/i), { target: { value: 'Looks verified' } })
    fireEvent.click(screen.getByRole('button', { name: /Verify Candidate/i }))
    await waitFor(() => {
      expect(screen.getByText(/Review conflict: another reviewer updated this event/i)).toBeInTheDocument()
    })
    fireEvent.click(screen.getByRole('button', { name: /Close detection detail/i }))

    // Manual resolve camera_offline alert requires note >= 3 chars
    api.resolveOfflineAlert.mockResolvedValue({ id: 22, status: 'resolved', resolution: 'manual_resolved' })
    fireEvent.click(within(screen.getByTestId('alert-card-22')).getByRole('button', { name: /Resolve with Note/i }))
    fireEvent.change(screen.getByLabelText(/Resolution Note/i), { target: { value: 'Replaced PoE switch port' } })
    fireEvent.click(screen.getByRole('button', { name: /Confirm Resolve/i }))
    await waitFor(() => {
      expect(api.resolveOfflineAlert).toHaveBeenCalledWith(22, 'Replaced PoE switch port', expect.any(String))
    })

    assertCleanLanguage(screen.getByRole('main'))
  })

  it('restricts Floor Plans to admin, validates upload, supports keyboard arrow placement, and shows placement status on /cameras', async () => {
    renderWithApp('/floor-plans', OPERATOR_USER)
    expect(screen.getByRole('heading', { name: 'Access denied' })).toBeInTheDocument()
    expect(screen.queryByRole('link', { name: 'Floor Plans' })).not.toBeInTheDocument()
    cleanup()

    renderWithApp('/floor-plans', ADMIN_USER)
    await waitFor(() => {
      expect(screen.getByTestId('floorplan-placement-canvas')).toBeInTheDocument()
    })

    // Aspect ratio lock & keyboard arrow nudge placement
    const canvas = screen.getByTestId('floorplan-placement-canvas')
    expect(canvas.style.aspectRatio).toBe('1200 / 800')

    // Pick unplaced CAM-02 and nudge via keyboard arrows from default center
    fireEvent.change(screen.getByLabelText(/Camera to Place/i), { target: { value: '2' } })
    canvas.focus()
    fireEvent.keyDown(canvas, { key: 'ArrowRight' })
    expect(screen.getByTestId('draft-coords-readout')).toHaveTextContent('x=0.5200, y=0.5000')
    fireEvent.keyDown(canvas, { key: 'ArrowDown', shiftKey: true })
    expect(screen.getByTestId('draft-coords-readout')).toHaveTextContent('x=0.5200, y=0.5020')

    api.saveCameraPlacement.mockResolvedValue({ camera_id: 2, floor_plan_id: 5, x_norm: 0.52, y_norm: 0.502 })
    fireEvent.click(screen.getByTestId('save-placement-button'))
    await waitFor(() => {
      expect(api.saveCameraPlacement).toHaveBeenCalledWith(2, {
        floor_plan_id: 5,
        x_norm: 0.52,
        y_norm: 0.502,
        note: null,
      })
    })

    // Validate client-side rejection of invalid floor plan file extension
    const fileInput = screen.getByLabelText(/Floor Plan Image/i)
    const badFile = new File(['hello'], 'notes.txt', { type: 'text/plain' })
    fireEvent.change(fileInput, { target: { files: [badFile] } })
    expect(screen.getByText(/Unsupported file type\. Upload a PNG or JPEG floor-plan image only\./i)).toBeInTheDocument()

    assertCleanLanguage(screen.getByRole('main'))
    cleanup()

    // Verify Placement column on Camera Management page
    renderWithApp('/cameras', ADMIN_USER)
    await waitFor(() => {
      expect(screen.getByText('Placed on Concourse Map')).toBeInTheDocument()
      expect(screen.getByText('Unplaced')).toBeInTheDocument()
      expect(screen.getByText('Needs re-placement')).toBeInTheDocument()
    })
  })

  it('renders Tracking Sighting Map with numbered order markers, exact non-route legend, and ZERO route SVGs', async () => {
    renderWithApp('/tracking', OPERATOR_USER)

    await waitFor(() => {
      expect(screen.getByTestId('tracking-map-summary-card')).toBeInTheDocument()
    })
    expect(screen.queryByTestId('phase9-map-placeholder')).not.toBeInTheDocument()

    fireEvent.click(screen.getByRole('tab', { name: /Sighting Map/i }))
    await waitFor(() => {
      expect(screen.getByTestId('sighting-map-canvas')).toBeInTheDocument()
    })

    expect(screen.getByTestId('sighting-map-legend')).toHaveTextContent(APPROVED_LEGEND)

    const mapCanvas = screen.getByTestId('sighting-map-canvas')
    expect(mapCanvas.style.aspectRatio).toBe('1200 / 800')
    expect(mapCanvas.querySelector('svg line')).toBeNull()
    expect(mapCanvas.querySelector('svg path')).toBeNull()
    expect(mapCanvas.querySelector('svg polyline')).toBeNull()

    // Click marker CAM-01 showing #1, 3 -> opens marker visits drawer
    const markerBtn = screen.getByTestId('map-marker-CAM-01')
    expect(markerBtn).toHaveTextContent('#1, 3')
    fireEvent.click(markerBtn)
    await waitFor(() => {
      expect(screen.getByTestId('selected-marker-panel')).toBeInTheDocument()
    })
    expect(screen.getByText(/Sighting #1/i)).toBeInTheDocument()
    expect(screen.getByText(/Sighting #3/i)).toBeInTheDocument()

    assertCleanLanguage(screen.getByRole('main'))
  })

  it('renders Reports tabs, blocks operator export, and validates/submits admin CSV/PDF export with audit log', async () => {
    renderWithApp('/reports', OPERATOR_USER)
    await waitFor(() => {
      expect(screen.getByTestId('report-person-view')).toBeInTheDocument()
    })

    // Operator export button disabled
    expect(screen.getByTestId('reports-export-button')).toBeDisabled()
    expect(screen.getByTestId('export-admin-only-note')).toHaveTextContent('Export requires an administrator')

    // Switch through Camera-wise, Date-wise, First & Last
    fireEvent.click(screen.getByRole('tab', { name: 'Camera-wise' }))
    await waitFor(() => {
      expect(screen.getByTestId('report-camera-view')).toBeInTheDocument()
    })
    expect(screen.getByText(/Absence of a sighting does not mean absence of the person/i)).toBeInTheDocument()

    fireEvent.click(screen.getByRole('tab', { name: 'Date-wise' }))
    await waitFor(() => {
      expect(screen.getByTestId('report-date-view')).toBeInTheDocument()
    })
    expect(screen.getByTestId('date-report-time-unknown-banner')).toHaveTextContent('time unknown: 2 events')

    fireEvent.click(screen.getByRole('tab', { name: 'First & Last Detection' }))
    await waitFor(() => {
      expect(screen.getByTestId('report-first-last-view')).toBeInTheDocument()
    })
    expect(screen.getByText('None confirmed yet')).toBeInTheDocument()
    assertCleanLanguage(screen.getByRole('main'))
    cleanup()

    // Admin export workflow & history
    renderWithApp('/reports', ADMIN_USER)
    await waitFor(() => {
      expect(screen.getByTestId('report-export-history')).toBeInTheDocument()
    })
    fireEvent.click(screen.getByTestId('reports-export-button'))
    await waitFor(() => {
      expect(screen.getByTestId('report-export-modal')).toBeInTheDocument()
    })
    expect(screen.getByText(/Do not enter names or case details in the export note\./i)).toBeInTheDocument()

    // Submit missing reason_category -> validation message
    fireEvent.click(screen.getByRole('button', { name: /Download CSV/i }))
    expect(screen.getByText(/Please select a reason category before exporting\./i)).toBeInTheDocument()

    api.exportReport.mockResolvedValue({
      blob: new Blob(['col\nval'], { type: 'text/csv' }),
      filename: 'publivex_person_report.csv',
    })
    fireEvent.change(screen.getByLabelText(/Reason Category/i), { target: { value: 'audit' } })
    fireEvent.click(screen.getByRole('button', { name: /Download CSV/i }))

    await waitFor(() => {
      expect(api.exportReport).toHaveBeenCalledWith(
        expect.objectContaining({
          report_type: 'person',
          format: 'csv',
          reason_category: 'audit',
        }),
      )
    })

    assertCleanLanguage(screen.getByRole('main'))
  })

  it('verifies Dashboard calibration link, authorized thumbnail, PrototypeNotice, and zero DemoBadge across pages', async () => {
    renderWithApp('/', ADMIN_USER)
    await waitFor(() => {
      expect(screen.getByTestId('dashboard-calibration-chip')).toHaveAttribute('href', '/settings')
    })
    expect(screen.getByTestId('dashboard-series-chart')).toBeInTheDocument()
    expect(screen.getByTestId('prototype-notice-banner')).toHaveTextContent(
      'Prototype - matching has not been validated on a real evaluation set. Every candidate needs human review.',
    )
    expect(api.fetchDetectionEvidenceBlob).toHaveBeenCalledWith(501)
    expect(screen.queryByText('DEMO DATA')).not.toBeInTheDocument()
    expect(screen.getByTestId('dashboard-calibration-chip')).toHaveTextContent('Calibration: NOT CALIBRATED')
    cleanup()

    for (const route of ['/alerts', '/floor-plans', '/tracking', '/reports']) {
      renderWithApp(route, ADMIN_USER)
      await waitFor(() => {
        expect(screen.getByRole('main')).toBeInTheDocument()
      })
      expect(screen.queryByText(/DEMO DATA/i)).not.toBeInTheDocument()
      assertCleanLanguage(screen.getByRole('main'))
      cleanup()
    }
  })

  it('exercises Alerts tabs/filters, sound & desktop notification toggles, and generic WS alert text', async () => {
    window.Notification = vi.fn()
    window.Notification.permission = 'granted'
    window.Notification.requestPermission = vi.fn().mockResolvedValue('granted')

    renderWithApp('/alerts', ADMIN_USER)
    await waitFor(() => {
      expect(screen.getByTestId('alert-card-21')).toBeInTheDocument()
    })

    // Switch alert type tab & status filter
    fireEvent.click(screen.getByRole('tab', { name: /Camera Offline/i }))
    await waitFor(() => {
      expect(api.getAlerts).toHaveBeenCalledWith(expect.objectContaining({ alert_type: 'camera_offline' }))
    })
    fireEvent.change(screen.getByLabelText(/^Status$/i), { target: { value: 'open' } })
    await waitFor(() => {
      expect(api.getAlerts).toHaveBeenCalledWith(expect.objectContaining({ status: 'open' }))
    })

    // Open bell dropdown -> toggle sound & desktop notifications
    fireEvent.click(screen.getByTestId('notifications-bell-button'))
    const soundChk = screen.getByLabelText(/Subtle alert sound/i)
    fireEvent.click(soundChk)
    expect(window.localStorage.getItem('publivex_notify_sound')).toBe('true')

    const desktopChk = screen.getByLabelText(/Browser desktop alerts/i)
    fireEvent.click(desktopChk)
    await waitFor(() => {
      expect(window.localStorage.getItem('publivex_notify_desktop')).toBe('true')
    })
  })

  it('handles Floor Plans click/drag normalized coordinates and renders stale & unplaced panels', async () => {
    renderWithApp('/floor-plans', ADMIN_USER)
    await waitFor(() => {
      expect(screen.getByTestId('floorplan-placement-canvas')).toBeInTheDocument()
    })

    expect(screen.getAllByText(/CAM-02/).length).toBeGreaterThan(0)
    expect(screen.getAllByText(/CAM-03/).length).toBeGreaterThan(0)

    fireEvent.change(screen.getByLabelText(/Camera to Place/i), { target: { value: '2' } })
    const canvas = screen.getByTestId('floorplan-placement-canvas')
    canvas.getBoundingClientRect = () => ({ left: 100, top: 50, width: 1000, height: 500, right: 1100, bottom: 550 })

    fireEvent.pointerDown(canvas, { clientX: 300, clientY: 150 })
    fireEvent.pointerMove(canvas, { clientX: 600, clientY: 300 })
    fireEvent.pointerUp(canvas)

    expect(screen.getByTestId('draft-coords-readout')).toHaveTextContent('x=0.5000, y=0.5000')
    fireEvent.click(screen.getByTestId('save-placement-button'))
    await waitFor(() => {
      expect(api.saveCameraPlacement).toHaveBeenCalledWith(
        2,
        expect.objectContaining({ floor_plan_id: 5, x_norm: 0.5, y_norm: 0.5 }),
      )
    })
    assertCleanLanguage(screen.getByRole('main'))
  })

  it('verifies Tracking Sighting Map percentage coordinates, container aspect ratio, plan switcher counts, and unplaced/stale panels', async () => {
    renderWithApp('/tracking', OPERATOR_USER)
    await waitFor(() => {
      expect(screen.getByRole('tab', { name: /Sighting Map/i })).toBeInTheDocument()
    })
    fireEvent.click(screen.getByRole('tab', { name: /Sighting Map/i }))
    await waitFor(() => {
      expect(screen.getByTestId('sighting-map-canvas')).toBeInTheDocument()
    })

    const mapCanvas = screen.getByTestId('sighting-map-canvas')
    expect(mapCanvas.style.aspectRatio).toBe('1200 / 800')
    const markerBtn = screen.getByTestId('map-marker-CAM-01')
    expect(markerBtn.style.left).toBe('25%')
    expect(markerBtn.style.top).toBe('40%')
    expect(mapCanvas.querySelectorAll('svg line, svg path, svg polyline').length).toBe(0)

    expect(screen.getAllByText(/Platform 1 Map/).length).toBeGreaterThan(0)
    expect(screen.getAllByText(/CAM-02/).length).toBeGreaterThan(0)
    expect(screen.getAllByText(/CAM-03/).length).toBeGreaterThan(0)
    fireEvent.click(screen.getByRole('button', { name: /Platform 1 Map/i }))
    await waitFor(() => {
      expect(screen.getByTestId('sighting-map-canvas').style.aspectRatio).toBe('1000 / 600')
    })
    assertCleanLanguage(screen.getByRole('main'))
  })

  it('exercises Reports filters/timezone and Admin PDF export with Include Names & Photos warnings', async () => {
    renderWithApp('/reports', ADMIN_USER)
    await waitFor(() => {
      expect(screen.getByTestId('report-person-view')).toBeInTheDocument()
    })

    fireEvent.change(screen.getByLabelText(/Timezone/i), { target: { value: 'Asia/Kolkata' } })
    await waitFor(() => {
      expect(api.getPersonReport).toHaveBeenCalledWith(expect.objectContaining({ tz: 'Asia/Kolkata' }))
    })

    fireEvent.click(screen.getByTestId('reports-export-button'))
    await waitFor(() => {
      expect(screen.getByTestId('report-export-modal')).toBeInTheDocument()
    })

    const exportModal = screen.getByTestId('report-export-modal')
    fireEvent.click(within(exportModal).getByLabelText(/PDF \(Confidential\)/i))
    fireEvent.click(within(exportModal).getByLabelText(/Include Person Names/i))
    fireEvent.click(within(exportModal).getByLabelText(/Include Evidence Photos/i))
    fireEvent.change(within(exportModal).getByLabelText(/Reason Category/i), { target: { value: 'case_investigation' } })
    fireEvent.click(within(exportModal).getByRole('button', { name: /Download PDF/i }))

    await waitFor(() => {
      expect(api.exportReport).toHaveBeenCalledWith(
        expect.objectContaining({
          report_type: 'person',
          format: 'pdf',
          include_names: true,
          include_photos: true,
          reason_category: 'case_investigation',
        }),
      )
    })
    assertCleanLanguage(screen.getByRole('main'))
  })
})
