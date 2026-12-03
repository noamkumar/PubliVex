import { cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import * as api from '../services/api'
import { ADMIN_USER, OPERATOR_USER, renderWithApp } from './testUtils'

vi.mock('../services/api', async (importOriginal) => {
  const actual = await importOriginal()
  return {
    ...actual,
    getCameras: vi.fn(),
    getFacilities: vi.fn(),
    getProcessingSessions: vi.fn(),
    getTimelinePersons: vi.fn(),
    getPersonTimeline: vi.fn(),
    getPersonTimelineMap: vi.fn(),
    getDetectionDetail: vi.fn(),
    reviewRealDetection: vi.fn(),
    updateCameraClock: vi.fn(),
    fetchDetectionEvidenceBlob: vi.fn(),
    fetchPersonImageBlob: vi.fn(),
  }
})

const FORBIDDEN_TIMELINE_WORD_RE =
  /\b(route|travelled|moved to|heading|current location|currently at|next camera|predicted|tracked person)\b/i

function makeTimelinePayload(overrides = {}) {
  return {
    person: {
      person_id: 7,
      case_ref: 'CASE-P7',
      display_name: 'Ananya Rao',
      case_type: 'missing_child',
      status: 'active',
      has_reference_image: true,
      is_read_only: false,
      total_events: 2,
      verified_count: 1,
      pending_count: 1,
      rejected_count: 0,
      unplaced_count: 1,
      track_conflict_count: 1,
    },
    disclaimer:
      'Chronological candidate/confirmed sightings across registered cameras only. Unobserved intervals are shown as Unknown; no next-camera estimation is performed.',
    status_filter: 'confirmed_and_pending',
    total_matching_events: 2,
    confirmed_count: 1,
    pending_count: 1,
    rejected_count: 0,
    unplaced_count: 1,
    track_conflict_count: 1,
    has_order_uncertainty: true,
    first_sighting: {
      id: 101,
      person_id: 7,
      case_ref_snapshot: 'CASE-P7',
      camera_id: 1,
      camera_code_snapshot: 'CAM-01',
      camera_name_snapshot: 'North Concourse',
      facility_snapshot: 'Central Station',
      location_path_snapshot: 'Central Station / Level 1 / North Concourse',
      adjusted_event_time: '2026-12-01T08:02:00Z',
      event_time: '2026-12-01T08:00:00Z',
      clock_offset_seconds: 120,
      clock_adjusted: true,
      similarity_score: 0.81,
      threshold_used: 0.55,
      sighting_count: 3,
      review_status: 'verified',
      has_evidence: true,
    },
    last_confirmed_sighting: {
      id: 101,
      person_id: 7,
      case_ref_snapshot: 'CASE-P7',
      camera_id: 1,
      camera_code_snapshot: 'CAM-01',
      camera_name_snapshot: 'North Concourse',
      facility_snapshot: 'Central Station',
      location_path_snapshot: 'Central Station / Level 1 / North Concourse',
      adjusted_event_time: '2026-12-01T08:02:00Z',
      event_time: '2026-12-01T08:00:00Z',
      similarity_score: 0.81,
      threshold_used: 0.55,
      sighting_count: 3,
      review_status: 'verified',
      has_evidence: true,
    },
    visits: [
      {
        visit_id: 'visit-1',
        entry_type: 'visit',
        camera_id: 1,
        camera_code: 'CAM-01',
        camera_name: 'North Concourse',
        facility_name: 'Central Station',
        location_path: 'Central Station / Level 1 / North Concourse',
        source_type: 'CCTV',
        source_mode: 'RECORDED',
        first_seen_at: '2026-12-01T08:02:00Z',
        last_seen_at: '2026-12-01T08:02:10Z',
        raw_first_seen_at: '2026-12-01T08:00:00Z',
        raw_last_seen_at: '2026-12-01T08:00:10Z',
        duration_seconds: 10,
        clock_offset_seconds: 120,
        clock_adjusted: true,
        uncertainty_seconds: 5,
        uncertainty_start: '2026-12-01T08:01:55Z',
        uncertainty_end: '2026-12-01T08:02:15Z',
        order_uncertain: true,
        sighting_count_sum: 3,
        best_similarity_score: 0.81,
        verified_count: 1,
        pending_count: 0,
        rejected_count: 0,
        track_conflict: false,
        is_first_sighting: true,
        is_last_confirmed_sighting: true,
        detections: [
          {
            id: 101,
            person_id: 7,
            case_ref_snapshot: 'CASE-P7',
            camera_id: 1,
            camera_code_snapshot: 'CAM-01',
            camera_name_snapshot: 'North Concourse',
            facility_snapshot: 'Central Station',
            location_path_snapshot: 'Central Station / Level 1 / North Concourse',
            processing_session_id: 'sess-cam1',
            event_time: '2026-12-01T08:00:00Z',
            adjusted_event_time: '2026-12-01T08:02:00Z',
            clock_offset_seconds: 120,
            clock_adjusted: true,
            timestamp_source: 'recording_start_plus_pts',
            similarity_score: 0.81,
            threshold_used: 0.55,
            local_track_id: 1,
            local_track_scope_note: 'Within-camera session track only; never a person identity.',
            sighting_count: 3,
            review_status: 'verified',
            has_evidence: true,
          },
        ],
      },
      {
        visit_id: 'visit-2',
        entry_type: 'visit',
        camera_id: 2,
        camera_code: 'CAM-02',
        camera_name: 'West Exit',
        facility_name: 'Central Station',
        location_path: 'Central Station / Level 1 / West Exit',
        source_type: 'CCTV',
        source_mode: 'LIVE',
        first_seen_at: '2026-12-01T08:05:00Z',
        last_seen_at: '2026-12-01T08:05:00Z',
        raw_first_seen_at: '2026-12-01T08:05:00Z',
        raw_last_seen_at: '2026-12-01T08:05:00Z',
        duration_seconds: 0,
        clock_offset_seconds: 0,
        clock_adjusted: false,
        uncertainty_seconds: 0,
        uncertainty_start: '2026-12-01T08:05:00Z',
        uncertainty_end: '2026-12-01T08:05:00Z',
        order_uncertain: true,
        sighting_count_sum: 2,
        best_similarity_score: 0.67,
        verified_count: 0,
        pending_count: 1,
        rejected_count: 0,
        track_conflict: true,
        is_first_sighting: false,
        is_last_confirmed_sighting: false,
        detections: [
          {
            id: 102,
            person_id: 7,
            case_ref_snapshot: 'CASE-P7',
            camera_id: 2,
            camera_code_snapshot: 'CAM-02',
            camera_name_snapshot: 'West Exit',
            facility_snapshot: 'Central Station',
            location_path_snapshot: 'Central Station / Level 1 / West Exit',
            processing_session_id: 'sess-cam2',
            event_time: '2026-12-01T08:05:00Z',
            adjusted_event_time: '2026-12-01T08:05:00Z',
            clock_offset_seconds: 0,
            clock_adjusted: false,
            timestamp_source: 'server_receive',
            similarity_score: 0.67,
            threshold_used: 0.55,
            track_conflict: true,
            local_track_id: 4,
            local_track_scope_note: 'Within-camera session track only; never a person identity.',
            sighting_count: 2,
            review_status: 'pending',
            has_evidence: true,
          },
        ],
      },
    ],
    gaps: [
      {
        gap_id: 'gap-1',
        entry_type: 'gap',
        label: 'Unknown',
        gap_start: '2026-12-01T08:02:10Z',
        gap_end: '2026-12-01T08:05:00Z',
        duration_seconds: 170,
        from_camera_id: 1,
        from_camera_code: 'CAM-01',
        to_camera_id: 2,
        to_camera_code: 'CAM-02',
        note: 'Unobserved interval of 170.0s; 1 recorded session(s) have unknown clock times.',
        unknown_clock_sessions_count: 1,
        low_coverage_count: 1,
        camera_coverage: [
          {
            camera_id: 3,
            camera_code: 'CAM-03',
            camera_name: 'Lobby Stairs',
            location_path: 'Central Station / Stairs',
            session_id: 'sess-cov-1',
            source_mode: 'LIVE',
            status: 'running',
            frames_sampled: 100,
            frames_analyzed: 32,
            coverage: 0.32,
            low_coverage: true,
            clock_offset_seconds: 0,
          },
        ],
      },
    ],
    unplaced_events: [
      {
        id: 103,
        person_id: 7,
        case_ref_snapshot: 'CASE-P7',
        camera_id: 4,
        camera_code_snapshot: 'CAM-04',
        camera_name_snapshot: 'Platform Clip',
        facility_snapshot: 'Central Station',
        location_path_snapshot: 'Central Station / Platform 2',
        processing_session_id: 'sess-rec-unk',
        event_time: null,
        video_pts_ms_first: 45000,
        timestamp_source: 'recording_clock_unknown',
        similarity_score: 0.72,
        threshold_used: 0.55,
        local_track_id: 2,
        sighting_count: 1,
        review_status: 'pending',
        has_evidence: true,
      },
    ],
    camera_records: [
      {
        camera_id: 1,
        camera_code: 'CAM-01',
        camera_name: 'North Concourse',
        facility_name: 'Central Station',
        location_path: 'Central Station / Level 1 / North Concourse',
        clock_offset_seconds: 120,
        clock_note: 'DVR fast/slow',
        event_count: 1,
        verified_count: 1,
        pending_count: 0,
        rejected_count: 0,
        unplaced_count: 0,
        first_seen_at: '2026-12-01T08:02:00Z',
        last_seen_at: '2026-12-01T08:02:00Z',
        best_similarity_score: 0.81,
      },
      {
        camera_id: 2,
        camera_code: 'CAM-02',
        camera_name: 'West Exit',
        facility_name: 'Central Station',
        location_path: 'Central Station / Level 1 / West Exit',
        clock_offset_seconds: 0,
        clock_note: null,
        event_count: 1,
        verified_count: 0,
        pending_count: 1,
        rejected_count: 0,
        unplaced_count: 0,
        first_seen_at: '2026-12-01T08:05:00Z',
        last_seen_at: '2026-12-01T08:05:00Z',
        best_similarity_score: 0.67,
      },
    ],
    ...overrides,
  }
}

describe('Phase 7 UI: Cross-Camera Sighting Timeline, Camera Clock Offset & ByteTrack Stats', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    api.fetchPersonImageBlob.mockResolvedValue(new Blob([new Uint8Array([0xff, 0xd8])], { type: 'image/jpeg' }))
    api.fetchDetectionEvidenceBlob.mockResolvedValue(new Blob([new Uint8Array([0xff, 0xd8])], { type: 'image/jpeg' }))
    api.getCameras.mockResolvedValue([
      {
        id: 1,
        camera_id: 'CAM-01',
        name: 'North Concourse',
        source_type: 'CCTV',
        source_mode: 'RECORDED',
        is_enabled: true,
        status: 'online',
        clock_offset_seconds: 120,
        clock_note: 'DVR offset',
        facility: { id: 1, name: 'Central Station', facility_type: 'railway_station' },
        location: { id: 2, name: 'North Concourse', type: 'area', path: 'Central Station / North Concourse' },
        source: { protocol: 'FILE', sample_fps: 2, max_frame_side: 960 },
        processing: {
          state: 'running',
          session_id: 'sess-1',
          analysis: {
            enabled: true,
            state: 'running',
            counters: { frames_sampled: 20, frames_analyzed: 18, candidates_created: 2 },
            coverage: { sampled: 20, analyzed: 18, ratio: 0.9, rolling_60s_ratio: 0.9, rolling_60s_sampled: 20 },
            tracking: { enabled: true, tracks_created: 3, tracks_with_events: 2, tracker_resets: 1 },
          },
        },
      },
    ])
    api.getFacilities.mockResolvedValue([
      {
        id: 1,
        name: 'Central Station',
        facility_type: 'railway_station',
        locations: [
          {
            id: 1,
            name: 'Level 1',
            type: 'floor',
            children: [{ id: 2, name: 'North Concourse', type: 'area', children: [] }],
          },
        ],
      },
    ])
    api.getTimelinePersons.mockResolvedValue({
      items: [makeTimelinePayload().person],
      total: 1,
    })
    api.getProcessingSessions.mockResolvedValue([])
    api.getPersonTimeline.mockResolvedValue(makeTimelinePayload())
    api.getPersonTimelineMap.mockResolvedValue({
      person: makeTimelinePayload().person,
      timezone: 'UTC',
      policy: 'confirmed_and_pending',
      legend: 'Numbers show the order of sightings, not a route. Gaps are unknown.',
      disclaimer: makeTimelinePayload().disclaimer,
      plans: [],
      unplaced_cameras: [],
      stale_placements: [],
      unplaced_events: [],
      warnings: [],
    })
  })

  it('renders Phase 7 chronological timeline with clock offsets, gaps, unplaced events, by-camera records, and zero forbidden words or route SVGs', async () => {
    renderWithApp('/tracking', OPERATOR_USER)

    await waitFor(() => {
      expect(screen.getByTestId('timeline-order-uncertainty-banner')).toBeInTheDocument()
    })

    // Real page without DEMO badge in top navbar or main
    expect(within(screen.getByRole('banner')).queryByText('DEMO DATA')).not.toBeInTheDocument()
    expect(within(screen.getByRole('main')).queryByText('DEMO DATA')).not.toBeInTheDocument()

    // Person selector, review policy filter, and authenticated thumbnail loaders
    expect(screen.getByLabelText(/Select Enrolled Person/i)).toBeInTheDocument()
    expect(screen.getByLabelText(/Review Policy Filter/i)).toHaveValue('confirmed_and_pending')
    await waitFor(() => {
      expect(api.fetchPersonImageBlob).toHaveBeenCalledWith(7, 'reference')
      expect(api.fetchDetectionEvidenceBlob).toHaveBeenCalledWith(101)
      expect(api.fetchDetectionEvidenceBlob).toHaveBeenCalledWith(102)
    })

    // Policy switch triggers re-fetch with selected status filter
    fireEvent.change(screen.getByLabelText(/Review Policy Filter/i), { target: { value: 'confirmed_only' } })
    await waitFor(() => {
      expect(api.getPersonTimeline).toHaveBeenCalledWith(
        '7',
        expect.objectContaining({ status_filter: 'confirmed_only' }),
      )
    })

    // Order uncertainty, clock adjustment explanation, unknown gaps + coverage details
    expect(screen.getByText(/\+120s \(adjusted = raw \+ offset\)/i)).toBeInTheDocument()
    expect(screen.getByTestId('gap-unknown-clock-badge')).toHaveTextContent('1 session(s) with unknown clock time')
    expect(screen.getByTestId('gap-low-coverage-badge')).toHaveTextContent('1 low-coverage session(s)')

    fireEvent.click(screen.getByRole('button', { name: /Camera coverage \(1\)/i }))
    expect(screen.getByText(/32\/100 frames \(32%\)/)).toBeInTheDocument()

    // Unplaced NULL event_time section
    expect(screen.getByTestId('timeline-unplaced-section')).toBeInTheDocument()
    expect(screen.getByText(/time unknown \(video 00:45\)/i)).toBeInTheDocument()

    // Phase 9 spatial summary replaces Phase 7 placeholder without route SVG polylines or canvas
    const summaryCard = screen.getByTestId('tracking-map-summary-card')
    expect(summaryCard).toHaveTextContent('Spatial Floor & Area Sighting Map')
    expect(summaryCard.querySelector('svg polyline')).toBeNull()
    expect(summaryCard.querySelector('canvas')).toBeNull()

    // Switch to By-Camera Records tab
    fireEvent.click(screen.getByRole('tab', { name: /By-Camera Records/i }))
    expect(screen.getByTestId('timeline-by-camera-view')).toBeInTheDocument()
    expect(screen.getByText(/offset \+120s/i)).toBeInTheDocument()

    // Check forbidden wording across main workspace and header (excluding required Hard Rule 3 non-route legend)
    const mainText = (screen.getByRole('main').textContent || '').replace(
      /Numbers show the order of sightings, not a route\. Gaps are unknown\./gi,
      '',
    )
    expect(mainText).not.toMatch(FORBIDDEN_TIMELINE_WORD_RE)
  })

  it('shows Last Confirmed Sighting as None confirmed when only pending events exist, and updates after inline human verification', async () => {
    const pendingOnly = makeTimelinePayload({
      confirmed_count: 0,
      pending_count: 1,
      last_confirmed_sighting: null,
      visits: [makeTimelinePayload().visits[1]],
      gaps: [],
      unplaced_events: [],
    })
    const verifiedAfter = makeTimelinePayload()

    api.getPersonTimeline.mockResolvedValueOnce(pendingOnly).mockResolvedValueOnce(verifiedAfter)
    api.getDetectionDetail.mockResolvedValue({
      ...makeTimelinePayload().visits[1].detections[0],
      model_name: 'buffalo_l/w600k_r50',
      model_version: 'v1',
      det_score: 0.91,
      face_px: 120,
      local_track_session_id: 'sess-cam2',
      has_reference_image: true,
      reviews: [],
      score_context: { calibrated: false, note: 'not calibrated' },
    })
    api.reviewRealDetection.mockResolvedValue({
      ...makeTimelinePayload().visits[1].detections[0],
      review_status: 'verified',
      model_name: 'buffalo_l/w600k_r50',
      model_version: 'v1',
      det_score: 0.91,
      face_px: 120,
      local_track_session_id: 'sess-cam2',
      has_reference_image: true,
      reviews: [],
      score_context: { calibrated: false, note: 'not calibrated' },
    })

    renderWithApp('/tracking', OPERATOR_USER)

    await waitFor(() => {
      expect(screen.getByTestId('kpi-last-confirmed')).toHaveTextContent('None confirmed yet')
    })

    fireEvent.click(screen.getByRole('button', { name: /Inspect \/ Review/i }))

    await waitFor(() => {
      expect(screen.getByTestId('detail-track-conflict-banner')).toBeInTheDocument()
      expect(screen.getByTestId('detail-local-track')).toHaveTextContent('#4')
      expect(screen.getByTestId('detail-local-track')).toHaveTextContent('never an identity')
    })

    fireEvent.change(screen.getByLabelText(/Human Review Reason/i), {
      target: { value: 'Confirmed facial geometry match' },
    })
    fireEvent.click(screen.getByRole('button', { name: /Verify Candidate/i }))

    await waitFor(() => {
      expect(api.reviewRealDetection).toHaveBeenCalledWith(102, {
        decision: 'verified',
        reason: 'Confirmed facial geometry match',
        expected_review_status: 'pending',
      })
      expect(screen.getByTestId('kpi-last-confirmed')).toHaveTextContent('CAM-01')
    })
  })

  it('shows read-only banner for archived persons and allows admin camera clock offset update + Processing tracker telemetry', async () => {
    const archivedTimeline = makeTimelinePayload({
      person: {
        ...makeTimelinePayload().person,
        status: 'archived',
        is_read_only: true,
      },
    })
    api.getTimelinePersons.mockResolvedValue({ items: [archivedTimeline.person], total: 1 })
    api.getPersonTimeline.mockResolvedValue(archivedTimeline)

    renderWithApp('/tracking?person=7', OPERATOR_USER)
    await waitFor(() => {
      expect(screen.getByTestId('timeline-readonly-banner')).toHaveTextContent('read-only historical record')
    })

    // Processing page ByteTrack telemetry
    cleanup()
    renderWithApp('/processing', ADMIN_USER)
    await waitFor(() => {
      expect(screen.getByTestId('processing-tracker-CAM-01')).toHaveTextContent('Within-camera ByteTrack: ON')
      expect(screen.getByTestId('processing-tracker-CAM-01')).toHaveTextContent('tracks 3')
    })

    // Camera management Clock Offset modal validation and save
    cleanup()
    api.updateCameraClock.mockResolvedValue({ ...makeTimelinePayload(), camera_id: 'CAM-01', clock_offset_seconds: -90 })
    renderWithApp('/cameras', ADMIN_USER)
    await waitFor(() => {
      expect(screen.getByRole('button', { name: 'Clock CAM-01' })).toBeInTheDocument()
    })

    fireEvent.click(screen.getByRole('button', { name: 'Clock CAM-01' }))
    fireEvent.change(screen.getByLabelText(/Clock Offset \(seconds\)/i), { target: { value: '90000' } })
    fireEvent.click(screen.getByRole('button', { name: /Save Clock Offset/i }))
    expect(screen.getByRole('alert')).toHaveTextContent('-86400 and 86400')

    fireEvent.change(screen.getByLabelText(/Clock Offset \(seconds\)/i), { target: { value: '-90' } })
    fireEvent.change(screen.getByLabelText(/Clock Note/i), { target: { value: 'NVR runs ahead' } })
    fireEvent.click(screen.getByRole('button', { name: /Save Clock Offset/i }))

    await waitFor(() => {
      expect(api.updateCameraClock).toHaveBeenCalledWith(1, {
        clock_offset_seconds: -90,
        clock_note: 'NVR runs ahead',
      })
    })
  })

  it('shows truncation banner, same-person overlap alert, and camera reassignment indicator without forbidden words', async () => {
    const base = makeTimelinePayload({
      has_same_person_overlap: true,
      truncated: true,
      truncation_message: 'Showing first 1000 matching events (timeline capped by TIMELINE_MAX_EVENTS=1000). Narrow camera or date filters to inspect more.',
    })
    base.visits[0].same_person_overlap = true
    base.visits[0].camera_relocated = true
    base.visits[0].current_camera_location_path = 'Central Station / South Wing'
    api.getPersonTimeline.mockResolvedValue(base)

    renderWithApp('/tracking', OPERATOR_USER)
    await waitFor(() => {
      expect(screen.getByTestId('timeline-truncated-banner')).toHaveTextContent('TIMELINE_MAX_EVENTS=1000')
      expect(screen.getByTestId('timeline-same-person-overlap-banner')).toBeInTheDocument()
      expect(screen.getByTestId('visit-same-person-overlap-badge')).toHaveTextContent('Overlapping Cameras')
      expect(screen.getByTestId('visit-camera-relocated-badge')).toHaveTextContent('Camera Reassigned')
      expect(screen.getByText(/camera now assigned to: Central Station \/ South Wing/i)).toBeInTheDocument()
    })
    const mainText = (screen.getByRole('main').textContent || '').replace(
      /Numbers show the order of sightings, not a route\. Gaps are unknown\./gi,
      '',
    )
    expect(mainText).not.toMatch(FORBIDDEN_TIMELINE_WORD_RE)
  })
})
