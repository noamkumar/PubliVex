import { cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import * as api from '../services/api'
import { buildChronologicalTimeline } from '../utils/timeline'
import { OPERATOR_USER, renderWithApp } from './testUtils'

vi.mock('../services/api', async (importOriginal) => {
  const actual = await importOriginal()
  return {
    ...actual,
    getCameras: vi.fn(),
    getPersons: vi.fn(),
    getRealDetections: vi.fn(),
    getDetectionsSummary: vi.fn(),
    fetchDetectionEvidenceBlob: vi.fn(),
    fetchPersonImageBlob: vi.fn(),
    getTimelinePersons: vi.fn(),
    getPersonTimeline: vi.fn(),
    getPersonTimelineMap: vi.fn(),
    getAlerts: vi.fn(),
    getAlertsSummary: vi.fn(),
    getPersonReport: vi.fn(),
    getDashboardSummary: vi.fn(),
    getDashboardSeries: vi.fn(),
  }
})

describe('Detection History (Real Phase 6), Chronological Timeline Gaps, Alerts, and Reports', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    api.getCameras.mockResolvedValue([{ id: 3, camera_id: 'CAM-03', name: 'North Gate' }])
    api.getAlertsSummary.mockResolvedValue({ open_total: 1, elevated_open: 0, acknowledged_total: 0, unacked_warn_count: 0 })
    api.getAlerts.mockResolvedValue({
      items: [
        {
          id: 11,
          alert_type: 'camera_offline',
          priority: 'normal',
          severity: 'medium',
          status: 'open',
          resolution: null,
          camera_id: 3,
          camera_code: 'CAM-03',
          camera_name: 'North Gate',
          location_path: 'Station / North',
          occurrence_count: 1,
          age_seconds: 120,
          is_unacked_warn: false,
          created_at: '2026-11-30T10:00:00Z',
          created_at_display: '2026-11-30 10:00:00 UTC',
        },
      ],
      total: 1,
      page: 1,
      page_size: 25,
    })
    api.getPersonTimelineMap.mockResolvedValue({
      person: { person_id: 10, case_ref: 'CASE-003' },
      legend: 'Numbers show the order of sightings, not a route. Gaps are unknown.',
      plans: [],
      unplaced_cameras: [],
      stale_placements: [],
      unplaced_events: [],
    })
    api.getPersonReport.mockResolvedValue({
      header: {
        report_type: 'person',
        policy: 'confirmed_and_pending',
        timezone: 'UTC',
        generated_by: 'operator',
        generated_at_local: '2026-11-30 10:05:00 UTC',
        calibration: { calibrated: false, label: 'NOT CALIBRATED' },
        disclaimer: 'Scores are similarity values, not identity probabilities.',
      },
      sections: [],
      totals: { persons: 0, total_events: 0, verified: 0, pending: 0, rejected: 0, unplaced_events: 0 },
    })
    api.getDashboardSummary.mockResolvedValue({
      timezone: 'UTC',
      generated_at_local: '2026-11-30 10:05:00 UTC',
      calibration: { calibrated: false, label: 'NOT CALIBRATED' },
      kpis: {
        registered_faces: 7,
        total_active_persons: 7,
        cameras_online: 1,
        cameras_enabled: 1,
        cameras_total: 1,
        max_active_sources: 4,
        active_processing_sources: 0,
        max_concurrent_processing: 4,
        candidate_events_today: 2,
        verified_today: 1,
        pending_today: 1,
        rejected_today: 0,
        reviewed_today: 1,
        pending_reviews: 4,
        total_detections: 12,
        open_alerts: 1,
        elevated_open_alerts: 0,
      },
      live_candidate_feed: [],
      recent_alerts: [],
      camera_strip: [{ id: 3, camera_code: 'CAM-03', name: 'North Gate', location_path: 'Station / North', is_enabled: true, status: 'online' }],
      processing_rows: [{ camera_id: 3, camera_code: 'CAM-03', location_path: 'Station / North', session_state: 'idle', analysis_state: 'off', coverage_ratio: 0, low_coverage_warning: false }],
      compact_floor_plans: [],
    })
    api.getDashboardSeries.mockResolvedValue({
      timezone: 'UTC',
      buckets: [],
      by_camera: [],
      totals: { placed_total: 0, time_unknown_count: 0 },
    })
    api.getPersons.mockResolvedValue({
      items: [{ id: 10, case_ref: 'CASE-003', display_name: 'Sample Case' }],
      total: 7,
      page: 1,
      page_size: 1,
    })
    api.getDetectionsSummary.mockResolvedValue({
      total_detections: 12,
      pending_reviews: 4,
      detections_last_15m: 2,
    })
    api.fetchDetectionEvidenceBlob.mockResolvedValue(new Blob([new Uint8Array([0xff, 0xd8])], { type: 'image/jpeg' }))
    api.fetchPersonImageBlob.mockResolvedValue(new Blob([new Uint8Array([0xff, 0xd8])], { type: 'image/jpeg' }))
    api.getTimelinePersons.mockResolvedValue({
      items: [
        {
          person_id: 10,
          case_ref: 'CASE-003',
          display_name: 'Sample Case',
          case_type: 'missing_child',
          status: 'active',
          has_reference_image: true,
          is_read_only: false,
          total_events: 2,
          verified_count: 2,
          pending_count: 0,
          rejected_count: 0,
          unplaced_count: 0,
          track_conflict_count: 0,
        },
      ],
      total: 1,
    })
    api.getPersonTimeline.mockResolvedValue({
      person: {
        person_id: 10,
        case_ref: 'CASE-003',
        display_name: 'Sample Case',
        case_type: 'missing_child',
        status: 'active',
        has_reference_image: true,
        is_read_only: false,
        total_events: 2,
        verified_count: 2,
        pending_count: 0,
        rejected_count: 0,
        unplaced_count: 0,
        track_conflict_count: 0,
      },
      disclaimer:
        'Chronological candidate/confirmed sightings across registered cameras only. Unobserved intervals are shown as Unknown; no next-camera estimation is made.',
      status_filter: 'confirmed_and_pending',
      total_matching_events: 2,
      confirmed_count: 2,
      pending_count: 0,
      rejected_count: 0,
      unplaced_count: 0,
      track_conflict_count: 0,
      has_order_uncertainty: false,
      first_sighting: {
        id: 1,
        case_ref_snapshot: 'CASE-003',
        camera_id: 1,
        camera_code_snapshot: 'CAM-01',
        camera_name_snapshot: 'Station Gate',
        location_path_snapshot: 'Central Railway Station / Gate',
        adjusted_event_time: '2026-11-29T10:00:00Z',
        event_time: '2026-11-29T10:00:00Z',
        similarity_score: 0.89,
        threshold_used: 0.55,
        sighting_count: 1,
        review_status: 'verified',
      },
      last_confirmed_sighting: {
        id: 2,
        case_ref_snapshot: 'CASE-003',
        camera_id: 3,
        camera_code_snapshot: 'CAM-03',
        camera_name_snapshot: 'North Gate',
        location_path_snapshot: 'Metro Grand Mall / North',
        adjusted_event_time: '2026-11-29T10:30:00Z',
        event_time: '2026-11-29T10:30:00Z',
        similarity_score: 0.86,
        threshold_used: 0.55,
        sighting_count: 1,
        review_status: 'verified',
      },
      visits: [
        {
          visit_id: 'visit-1',
          entry_type: 'visit',
          camera_id: 1,
          camera_code: 'CAM-01',
          camera_name: 'Station Gate',
          facility_name: 'Central Railway Station',
          location_path: 'Central Railway Station / Gate',
          first_seen_at: '2026-11-29T10:00:00Z',
          last_seen_at: '2026-11-29T10:00:00Z',
          raw_first_seen_at: '2026-11-29T10:00:00Z',
          raw_last_seen_at: '2026-11-29T10:00:00Z',
          best_similarity_score: 0.89,
          sighting_count_sum: 1,
          verified_count: 1,
          pending_count: 0,
          rejected_count: 0,
          is_first_sighting: true,
          is_last_confirmed_sighting: false,
          detections: [],
        },
        {
          visit_id: 'visit-2',
          entry_type: 'visit',
          camera_id: 3,
          camera_code: 'CAM-03',
          camera_name: 'North Gate',
          facility_name: 'Metro Grand Mall',
          location_path: 'Metro Grand Mall / North',
          first_seen_at: '2026-11-29T10:30:00Z',
          last_seen_at: '2026-11-29T10:30:00Z',
          raw_first_seen_at: '2026-11-29T10:30:00Z',
          raw_last_seen_at: '2026-11-29T10:30:00Z',
          best_similarity_score: 0.86,
          sighting_count_sum: 1,
          verified_count: 1,
          pending_count: 0,
          rejected_count: 0,
          is_first_sighting: false,
          is_last_confirmed_sighting: true,
          detections: [],
        },
      ],
      gaps: [
        {
          gap_id: 'gap-1',
          entry_type: 'gap',
          label: 'Unknown',
          gap_start: '2026-11-29T10:00:00Z',
          gap_end: '2026-11-29T10:30:00Z',
          duration_seconds: 1800,
          from_camera_id: 1,
          from_camera_code: 'CAM-01',
          to_camera_id: 3,
          to_camera_code: 'CAM-03',
          note: 'Unobserved interval of 1800.0s.',
          camera_coverage: [],
          unknown_clock_sessions_count: 0,
          low_coverage_count: 0,
        },
      ],
      unplaced_events: [],
      camera_records: [],
    })
    api.getRealDetections.mockResolvedValue({
      items: [
        {
          id: 91,
          person_id: 10,
          case_ref_snapshot: 'CASE-003',
          person_display_name: 'Sample Case',
          camera_id: 3,
          location_id: 1,
          camera_code_snapshot: 'CAM-03',
          camera_name_snapshot: 'North Gate',
          facility_snapshot: 'Station',
          location_path_snapshot: 'Station / North',
          processing_session_id: 's1',
          event_time: '2026-11-30T09:15:00Z',
          video_pts_ms_first: 0,
          timestamp_source: 'server_receive',
          ingested_at: '2026-11-30T09:15:00Z',
          similarity_score: 0.92,
          threshold_used: 0.55,
          second_best_score: null,
          ambiguous: false,
          uncertain: false,
          model_name: 'buffalo_l/w600k_r50',
          model_version: 'v1',
          detector_version: 'd1',
          alignment_spec: 'arcface_112_5pt_similarity',
          face_px: 110,
          det_score: 0.9,
          bbox_json: {},
          sighting_count: 1,
          evidence_replacements: 0,
          review_status: 'verified',
          reviewed_by_username: 'operator',
          reviewed_at: '2026-11-30T09:16:00Z',
          has_evidence: true,
          has_reference_image: true,
          created_at: '2026-11-30T09:15:00Z',
          updated_at: '2026-11-30T09:16:00Z',
        },
      ],
      total: 1,
      page: 1,
      page_size: 20,
    })
  })

  it('filters real Phase 6 detection history rows by camera, status, and score range without DEMO badge', async () => {
    renderWithApp('/history', { ...OPERATOR_USER, deployment_mode: 'operational', review_policy: 'required' })

    await waitFor(() => {
      expect(screen.getAllByRole('row').length).toBe(2)
    })
    expect(screen.getByText(/A score is not a probability; human review is required/i)).toBeInTheDocument()
    expect(screen.queryByText(/First & Latest Detection per Person/i)).not.toBeInTheDocument()
    expect(within(screen.getByRole('main')).queryByText('DEMO DATA')).not.toBeInTheDocument()

    fireEvent.change(screen.getByLabelText('Camera'), { target: { value: '3' } })
    fireEvent.change(screen.getByLabelText('Review Status'), { target: { value: 'verified' } })
    fireEvent.change(screen.getByLabelText('Min Score'), { target: { value: '0.90' } })

    await waitFor(() => {
      expect(api.getRealDetections).toHaveBeenLastCalledWith(
        expect.objectContaining({
          camera_id: '3',
          review_status: 'verified',
          min_score: '0.90',
        }),
      )
    })
  })

  it('orders timeline chronologically by timestamp and shows "Unknown" for time/location gaps', async () => {
    const sampleEvents = [
      {
        id: 'E-2',
        camera_id: 'DEMO-CAM-03',
        camera_name: 'Mall North',
        facility: 'Metro Grand Mall',
        floor_id: 'mall-l1',
        detected_at: '2026-11-29T10:30:00.000Z',
        demo_score: 0.86,
        review_status: 'verified',
      },
      {
        id: 'E-1',
        camera_id: 'DEMO-CAM-01',
        camera_name: 'Station Gate',
        facility: 'Central Railway Station',
        floor_id: 'rail-l1',
        detected_at: '2026-11-29T10:00:00.000Z',
        demo_score: 0.89,
        review_status: 'verified',
      },
    ]

    const built = buildChronologicalTimeline(sampleEvents)
    expect(built.map((item) => item.type)).toEqual(['event', 'gap', 'event'])
    expect(built[0].id).toBe('E-1')
    expect(built[0].isFirstConfirmed).toBe(true)
    expect(built[1].label).toBe('Unknown')
    expect(built[2].id).toBe('E-2')
    expect(built[2].isLastConfirmed).toBe(true)

    renderWithApp('/tracking', OPERATOR_USER)

    await waitFor(() => {
      expect(screen.getByText(/Cross-Camera Sighting Timeline/i)).toBeInTheDocument()
    })

    await waitFor(() => {
      expect(screen.getAllByTestId('timeline-gap').length).toBeGreaterThan(0)
      expect(screen.getAllByText('Unknown').length).toBeGreaterThan(0)
      expect(screen.getAllByText('First Sighting').length).toBeGreaterThan(0)
      expect(screen.getAllByText('Last Confirmed Sighting').length).toBeGreaterThan(0)
    })
    expect(within(screen.getByRole('banner')).queryByText('DEMO DATA')).not.toBeInTheDocument()
  })

  it('renders real Phase 9 Alerts tabs, operator-disabled Reports Export, and live Dashboard metrics without DEMO badge', async () => {
    renderWithApp('/alerts', OPERATOR_USER)
    await waitFor(() => {
      expect(screen.getByText(/Similarity scores are not probabilities; human verification is required/i)).toBeInTheDocument()
    })
    fireEvent.click(screen.getByRole('tab', { name: 'Camera Offline' }))
    await waitFor(() => {
      expect(within(screen.getByTestId('alerts-list')).getByText(/CAM-03/)).toBeInTheDocument()
    })

    cleanup()
    renderWithApp('/reports', OPERATOR_USER)
    await waitFor(() => {
      expect(screen.getByText('Operational Sighting & Audit Reports')).toBeInTheDocument()
    })
    const exportBtn = screen.getByTestId('reports-export-button')
    expect(exportBtn).toBeDisabled()
    expect(screen.getByTestId('export-admin-only-note')).toHaveTextContent('Export requires an administrator')

    cleanup()
    renderWithApp('/', OPERATOR_USER)
    await waitFor(() => {
      expect(screen.getByText('Candidate Events Series')).toBeInTheDocument()
      expect(screen.getByText('Processing Coverage & Camera Strip')).toBeInTheDocument()
    })
    expect(within(screen.getByRole('main')).queryByText('DEMO DATA')).not.toBeInTheDocument()
    const cardsSection = screen.getByLabelText('Dashboard summary cards')
    const facesCardTitle = within(cardsSection).getByText('Registered Faces')
    const facesCard = facesCardTitle.closest('div').parentElement.parentElement
    expect(facesCard.textContent).toContain('7')
    expect(facesCard.textContent).toContain('7 active profiles')
    expect(facesCard.textContent).not.toContain('DEMO DATA')
  })
})
