import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { MemoryRouter } from 'react-router-dom'
import { AuthProvider } from '../context/AuthContext'
import { ToastProvider } from '../context/ToastContext'
import { DetectionDetailModal, EvidenceThumbnail } from '../components/DetectionDetailModal'
import * as api from '../services/api'
import { renderWithApp } from './testUtils'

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
    getProcessingSessions: vi.fn(),
    getRealDetections: vi.fn(),
    getDetectionDetail: vi.fn(),
    fetchDetectionEvidenceBlob: vi.fn(),
    fetchPersonImageBlob: vi.fn(),
    getPersons: vi.fn(),
    getPerson: vi.fn(),
    getTimelinePersons: vi.fn(),
    getPersonTimeline: vi.fn(),
    getAlerts: vi.fn(),
    getAlertsSummary: vi.fn(),
    getVideos: vi.fn(),
    getPersonReport: vi.fn(),
    getCameraReport: vi.fn(),
    getDateReport: vi.fn(),
    getFirstLastReport: vi.fn(),
    getReportExports: vi.fn(),
    createWsTicket: vi.fn(),
    getMyMobileCameras: vi.fn(),
    getMobileConfig: vi.fn(),
    getMatchingSettings: vi.fn(),
    getLiveOverlaySettings: vi.fn(),
    getDetectionReviewStats: vi.fn(),
    getUsers: vi.fn(),
    getRetentionOverview: vi.fn(),
    getAdminStorageSummary: vi.fn(),
    getIntegrityStatus: vi.fn(),
    getBackupInventory: vi.fn(),
    getAuthorizationRecords: vi.fn(),
  }
})

const FORBIDDEN_REVIEW_RE = /\b(review|verify|verified|rejected|pending|confirm sighting)\b/i

const DEMO_ADMIN_OFF = {
  id: 1,
  username: 'admin',
  displayName: 'Demo Admin',
  role: 'admin',
  deployment_mode: 'demo',
  review_policy: 'off',
  permissions: ['biometric_view', 'enroll', 'processing_control'],
  live_overlay: {
    show_names: true,
    uncertain_shows_name: true,
    show_score: false,
    show_no_match_label: false,
    show_landmarks: false,
    snapshot_draw_box: false,
  },
}

describe('Update Pass U4 Parts B & C (Plain Snapshots & Review Completely Off in Demo)', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    window.localStorage.clear()
    globalThis.URL.createObjectURL = vi.fn(() => 'blob:mock-snap-url')
    globalThis.URL.revokeObjectURL = vi.fn()
    globalThis.ResizeObserver = class {
      observe() {}
      unobserve() {}
      disconnect() {}
    }

    api.fetchDetectionEvidenceBlob.mockResolvedValue(new Blob(['img'], { type: 'image/jpeg' }))
    api.fetchPersonImageBlob.mockResolvedValue(new Blob(['ref'], { type: 'image/jpeg' }))
    api.createWsTicket.mockRejectedValue(new Error('no ws in unit test'))

    const offHeader = {
      report_type: 'person',
      policy: 'confirmed_and_pending',
      review_policy: 'off',
      review_policy_note: 'Machine-match mode (off) in demo mode; no human confirmation queue.',
      timezone: 'UTC',
      generated_by: 'admin',
      generated_at_utc: '2026-12-06T10:00:00Z',
      generated_at_local: '2026-12-06 10:00:00 UTC',
      calibration: { calibrated: false, label: 'NOT CALIBRATED' },
      disclaimer: 'Similarity scores are not probabilities.',
      deployment_mode: 'demo',
    }

    api.getSystemHealth.mockResolvedValue({
      status: 'ok',
      phase: '10B',
      deployment_mode: 'demo',
      review_policy: 'off',
      demo_banner_text: 'DEMONSTRATION MODE - use only with consenting participants. Names shown are machine matches.',
      face_engine: { state: 'ready', model_name: 'buffalo_l', providers_in_use: ['CPUExecutionProvider'] },
    })

    api.getDashboardSummary.mockResolvedValue({
      review_policy: 'off',
      timezone: 'UTC',
      generated_at: '2026-12-06T10:00:00Z',
      generated_at_local: '2026-12-06 10:00:00 UTC',
      calibration: { calibrated: false, label: 'NOT CALIBRATED' },
      kpis: {
        registered_faces: 1,
        total_active_persons: 1,
        cameras_online: 1,
        cameras_enabled: 1,
        cameras_total: 1,
        active_processing_sources: 0,
        max_live_panel_sessions: 4,
        max_batch_video_sessions: 4,
        max_concurrent_processing: 8,
        candidate_events_today: 1,
        total_detections: 1,
        open_alerts: 0,
        elevated_open_alerts: 0,
      },
      live_candidate_feed: [
        {
          id: 91,
          detection_ref: 'DET-000091',
          person_id: 7,
          person_display_name: 'Priya Nair',
          case_ref: 'CASE-U4',
          camera_code: 'CAM-1',
          location_path: 'Demo / Lobby',
          source_label: 'Offline video (uploaded file)',
          similarity_score: 0.78,
          review_status: 'pending',
          has_evidence: true,
          evidence_state: 'active',
          evidence_replacements: 0,
          bbox_json: { context_margin: 0.4, crop_bbox_norm: { x1: 0.25, y1: 0.25, x2: 0.75, y2: 0.75 } },
          event_time_display: '2026-12-06 09:50:00 UTC',
        },
      ],
      recent_alerts: [],
      processing_rows: [],
      camera_strip: [],
    })
    api.getDashboardLatestDetections.mockResolvedValue({ items: [] })
    api.getDashboardSeries.mockResolvedValue({ buckets: [], by_camera: [], totals: {} })
    api.getDemoStatus.mockResolvedValue({ enabled: true, cameras: [] })

    const camObj = {
      id: 1,
      camera_id: 'CAM-1',
      name: 'Gate Cam',
      source_type: 'CCTV',
      source_mode: 'LIVE',
      is_enabled: true,
      status: 'online',
      location_id: 1,
      location: { id: 1, path: 'Demo / Lobby' },
      facility_name: 'Demo',
      has_stream_url: true,
    }
    api.getCameras.mockResolvedValue([camObj])
    api.getFacilities.mockResolvedValue([{ id: 1, name: 'Demo', locations: [{ id: 1, name: 'Lobby' }] }])
    api.getProcessingSessions.mockResolvedValue([])
    api.getMyMobileCameras.mockResolvedValue([])
    api.getMobileConfig.mockResolvedValue({ max_side: 640, target_fps: 4 })
    api.getVideos.mockResolvedValue([])

    const personObj = {
      id: 7,
      case_ref: 'CASE-U4',
      display_name: 'Priya Nair',
      case_type: 'missing_child',
      status: 'active',
      enrollment_status: 'enrolled',
      has_reference_image: true,
      reference_count: 1,
    }
    api.getPersons.mockResolvedValue({ items: [personObj], total: 1 })
    api.getPerson.mockResolvedValue(personObj)

    const detItem = {
      id: 91,
      detection_ref: 'DET-000091',
      person_id: 7,
      case_ref_snapshot: 'CASE-U4',
      person_display_name: 'Priya Nair',
      camera_id: 1,
      camera_code_snapshot: 'CAM-1',
      camera_name_snapshot: 'Gate Cam',
      location_path_snapshot: 'Demo / Lobby',
      source_label: 'Live CCTV',
      event_time: '2026-12-06T09:50:00Z',
      ingested_at: '2026-12-06T09:50:01Z',
      timestamp_source: 'server_receive',
      similarity_score: 0.78,
      threshold_used: 0.45,
      det_score: 0.94,
      face_px: 120,
      sighting_count: 1,
      evidence_replacements: 0,
      review_status: 'pending',
      evidence_state: 'active',
      has_evidence: true,
      has_reference_image: true,
      bbox_json: { context_margin: 0.4, crop_bbox_norm: { x1: 0.25, y1: 0.25, x2: 0.75, y2: 0.75 } },
      reviews: [],
    }
    api.getRealDetections.mockResolvedValue({ items: [detItem], total: 1, page: 1, page_size: 20 })
    api.getDetectionDetail.mockResolvedValue(detItem)

    api.getTimelinePersons.mockResolvedValue({
      items: [{ person_id: 7, case_ref: 'CASE-U4', display_name: 'Priya Nair', status: 'active', total_events: 1 }],
      total: 1,
    })
    api.getPersonTimeline.mockResolvedValue({
      person: { person_id: 7, case_ref: 'CASE-U4', display_name: 'Priya Nair', case_type: 'other', status: 'active' },
      review_policy: 'off',
      disclaimer: 'Chronological detections across registered cameras.',
      total_matching_events: 1,
      confirmed_count: 0,
      pending_count: 1,
      rejected_count: 0,
      unplaced_count: 0,
      track_conflict_count: 0,
      last_confirmed_sighting: null,
      last_machine_matched_event: {
        id: 91,
        camera_code_snapshot: 'CAM-1',
        location_path_snapshot: 'Demo / Lobby',
        source_label: 'Live CCTV',
        event_time: '2026-12-06T09:50:00Z',
        adjusted_event_time: '2026-12-06T09:50:00Z',
      },
      first_sighting: {
        id: 91,
        camera_code_snapshot: 'CAM-1',
        location_path_snapshot: 'Demo / Lobby',
        event_time: '2026-12-06T09:50:00Z',
      },
      visits: [
        {
          visit_id: 'v-1',
          camera_id: 1,
          camera_code: 'CAM-1',
          camera_name: 'Gate Cam',
          location_path: 'Demo / Lobby',
          source_label: 'Live CCTV',
          first_seen_at: '2026-12-06T09:50:00Z',
          last_seen_at: '2026-12-06T09:50:00Z',
          detections: [{ ...detItem, adjusted_event_time: '2026-12-06T09:50:00Z' }],
        },
      ],
      gaps: [],
      unplaced_events: [],
      camera_records: [
        {
          camera_id: 1,
          camera_code: 'CAM-1',
          camera_name: 'Gate Cam',
          location_path: 'Demo / Lobby',
          source_label: 'Live CCTV',
          clock_offset_seconds: 0,
          event_count: 1,
          verified_count: 0,
          pending_count: 1,
          rejected_count: 0,
          unplaced_count: 0,
          best_similarity_score: 0.78,
          first_seen_at: '2026-12-06T09:50:00Z',
          last_seen_at: '2026-12-06T09:50:00Z',
        },
      ],
    })

    api.getAlerts.mockResolvedValue({ items: [], total: 0, page: 1, page_size: 25 })
    api.getAlertsSummary.mockResolvedValue({ open_total: 0, elevated_open: 0, acknowledged_total: 0, unacked_warn_count: 0 })

    api.getPersonReport.mockResolvedValue({
      header: { ...offHeader, report_type: 'person' },
      sections: [
        {
          person: { person_id: 7, case_ref: 'CASE-U4', display_name: 'Priya Nair', case_type: 'other', status: 'active' },
          counts: { total: 1, verified: 0, pending: 1, rejected: 0 },
          first_sighting: { camera_code: 'CAM-1', event_time_local: '09:50', location_path: 'Demo / Lobby' },
          last_machine_matched_event: { camera_code: 'CAM-1', event_time_local: '09:50', location_path: 'Demo / Lobby' },
          visits: [
            {
              order: 1,
              camera_code: 'CAM-1',
              location_path: 'Demo / Lobby',
              first_seen_local: '09:50',
              last_seen_local: '09:50',
              time_basis: 'server_receive',
              event_count: 1,
              best_similarity_score: 0.78,
            },
          ],
        },
      ],
      totals: { persons: 1, total_events: 1, unplaced_events: 0 },
    })
    api.getCameraReport.mockResolvedValue({
      header: { ...offHeader, report_type: 'camera' },
      rows: [
        {
          camera_id: 1,
          camera_code: 'CAM-1',
          camera_name: 'Gate Cam',
          location_path: 'Demo / Lobby',
          total: 1,
          distinct_persons: 1,
          coverage: { processed_seconds: 10, ratio: 1.0, frames_analyzed: 10, frames_sampled: 10, low_coverage_sessions: 0, offline_alerts_count: 0, caveat: 'Coverage note.' },
          flags: [],
        },
      ],
      totals: { cameras: 1, total: 1, distinct_persons: 1 },
    })
    api.getDateReport.mockResolvedValue({
      header: { ...offHeader, report_type: 'date' },
      rows: [{ date: '2026-12-06', total: 1, distinct_persons: 1, active_cameras: 1 }],
      time_unknown_row: { label: 'time unknown: 0 events', count: 0 },
      totals: { placed_total: 1, time_unknown_count: 0 },
    })
    api.getFirstLastReport.mockResolvedValue({
      header: { ...offHeader, report_type: 'first_last' },
      rows: [
        {
          person_id: 7,
          case_ref: 'CASE-U4',
          case_type: 'other',
          display_name: 'Priya Nair',
          total: 1,
          first_sighting: { camera_code: 'CAM-1', event_time_local: '09:50', location_path: 'Demo / Lobby' },
          last_machine_matched_event: { camera_code: 'CAM-1', event_time_local: '09:50', location_path: 'Demo / Lobby' },
        },
      ],
      totals: { persons: 1, total_events: 1 },
    })
    api.getReportExports.mockResolvedValue({ items: [] })
  })

  afterEach(() => {
    cleanup()
  })

  it('Part B: renders plain snapshots without boxes by default, zooms legacy wide crops, and refetches on replacement', async () => {
    const rowInitial = {
      id: 501,
      case_ref_snapshot: 'CASE-P7',
      person_display_name: 'Priya Nair',
      uncertain: true,
      has_evidence: true,
      evidence_replacements: 0,
      bbox_json: {
        context_margin: 1.0,
        crop_bbox_norm: { x1: 0.35, y1: 0.35, x2: 0.65, y2: 0.65 },
      },
    }

    const { rerender } = render(
      <MemoryRouter>
        <AuthProvider initialUser={DEMO_ADMIN_OFF}>
          <EvidenceThumbnail row={rowInitial} />
        </AuthProvider>
      </MemoryRouter>,
    )

    const plain = await screen.findByTestId('snapshot-plain')
    expect(plain).toHaveAttribute('data-legacy-zoom', 'true')
    expect(plain.querySelector('svg')).toBeNull()
    expect(screen.queryByTestId('snapshot-box-tag')).not.toBeInTheDocument()
    const img = plain.querySelector('img')
    expect(img?.style.transform).toMatch(/scale\(/)
    expect(img?.style.transformOrigin).toMatch(/^50(\.0+)?% 50(\.0+)?%$/)
    expect(api.fetchDetectionEvidenceBlob).toHaveBeenCalledTimes(1)

    // Evidence replacement refetches blob cleanly
    rerender(
      <MemoryRouter>
        <AuthProvider initialUser={DEMO_ADMIN_OFF}>
          <EvidenceThumbnail row={{ ...rowInitial, evidence_replacements: 1 }} />
        </AuthProvider>
      </MemoryRouter>,
    )
    await waitFor(() => expect(api.fetchDetectionEvidenceBlob).toHaveBeenCalledTimes(2))

    // Opt-in snapshot_draw_box draws box & name tag
    render(
      <MemoryRouter>
        <AuthProvider
          initialUser={{
            ...DEMO_ADMIN_OFF,
            live_overlay: { ...DEMO_ADMIN_OFF.live_overlay, snapshot_draw_box: true },
          }}
        >
          <EvidenceThumbnail row={{ ...rowInitial, id: 502 }} />
        </AuthProvider>
      </MemoryRouter>,
    )
    const boxed = await screen.findByTestId('snapshot-with-context-box')
    expect(boxed).toHaveTextContent('Priya Nair?')
  })

  it('Part C: sweeps all application routes and DetectionDetailModal in review_policy=off with zero review wording', async () => {
    const routes = [
      '/login',
      '/',
      '/monitoring',
      '/mobile-camera',
      '/register',
      '/faces',
      '/cameras',
      '/video-processing',
      '/history',
      '/tracking?person=7',
      '/alerts',
      '/reports',
    ]

    for (const route of routes) {
      renderWithApp(route, route === '/login' ? null : DEMO_ADMIN_OFF)
      await waitFor(() => {
        const bodyText = document.body.textContent || ''
        expect(bodyText.length).toBeGreaterThan(20)
      })
      // Let async data settle cleanly
      await waitFor(() => {
        if (route === '/tracking?person=7') {
          expect(screen.getByText('Last Detected Sighting')).toBeInTheDocument()
        }
        if (route === '/reports') {
          expect(screen.getByText('Last Detected Sighting')).toBeInTheDocument()
        }
      })

      if (route === '/reports') {
        for (const tabLabel of ['Camera-wise', 'Date-wise', 'First & Last Detection']) {
          fireEvent.click(screen.getByRole('tab', { name: tabLabel }))
          await waitFor(() => {
            expect(document.body.textContent).not.toMatch(FORBIDDEN_REVIEW_RE)
          })
        }
      }

      expect(document.body.textContent || '').not.toMatch(FORBIDDEN_REVIEW_RE)
      cleanup()
    }

    // Also inspect DetectionDetailModal in review_policy=off
    render(
      <ToastProvider>
        <AuthProvider initialUser={DEMO_ADMIN_OFF}>
          <DetectionDetailModal
            detail={{
              id: 91,
              detection_ref: 'DET-000091',
              case_ref_snapshot: 'CASE-U4',
              person_id: 7,
              person_display_name: 'Priya Nair',
              has_evidence: true,
              has_reference_image: true,
              similarity_score: 0.78,
              threshold_used: 0.45,
              review_status: 'pending',
              track_conflict: true,
              model_name: 'buffalo_l',
              model_version: 'v1',
              det_score: 0.94,
              face_px: 120,
              reviews: [],
            }}
            detailLoading={false}
            reviewReason=""
            onChangeReason={() => {}}
            onReview={() => {}}
            onClose={() => {}}
          />
        </AuthProvider>
      </ToastProvider>,
    )
    expect(await screen.findByText('Detected (machine match)')).toBeInTheDocument()
    expect(document.body.textContent || '').not.toMatch(FORBIDDEN_REVIEW_RE)
  })
})
