import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { DetectionDetailModal } from '../components/DetectionDetailModal'
import { FaceOverlay } from '../components/FaceOverlay'
import { NotificationsProvider, useNotifications } from '../hooks/useNotifications'
import { ToastProvider } from '../context/ToastContext'
import * as api from '../services/api'
import * as wsSvc from '../services/ws'
import { ADMIN_USER, renderWithApp } from './testUtils'

const toastSpy = vi.fn()

vi.mock('../services/api', async (importOriginal) => {
  const actual = await importOriginal()
  return {
    ...actual,
    getDashboardSummary: vi.fn(),
    getDashboardSeries: vi.fn(),
    getDashboardLatestDetections: vi.fn(),
    getDemoStatus: vi.fn(),
    getCameras: vi.fn(),
    getPersons: vi.fn(),
    getRealDetections: vi.fn(),
    getDetectionDetail: vi.fn(),
    getAlertsSummary: vi.fn(),
    getAlerts: vi.fn(),
    getStoredToken: vi.fn(() => 'tok'),
    createWsTicket: vi.fn(),
    fetchDetectionEvidenceBlob: vi.fn(),
    fetchPersonImageBlob: vi.fn(),
    fetchFloorPlanImageBlob: vi.fn(),
  }
})

vi.mock('../services/ws', async (importOriginal) => {
  const actual = await importOriginal()
  return {
    ...actual,
    connectAuthenticatedWs: vi.fn(),
  }
})

vi.mock('../hooks/useToast', async (importOriginal) => {
  const actual = await importOriginal()
  return {
    ...actual,
    useToast: () => ({ addToast: toastSpy }),
  }
})

function NotificationProbe() {
  const { latestAlerts, summary } = useNotifications()
  return (
    <div>
      <span data-testid="notif-open-total">{summary?.open_total ?? 0}</span>
      <ul data-testid="notif-alerts-list">
        {latestAlerts.map((a) => (
          <li key={a.id}>{a.camera_code}:{a.source_label || ''}</li>
        ))}
      </ul>
    </div>
  )
}

describe('Update Pass U1 Part 3 Certainty, Toast Suppression, Dashboard Top-10 & Source Labels', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    localStorage.clear()
    wsSvc.connectAuthenticatedWs.mockRejectedValue(new Error('No live WS by default'))
    api.createWsTicket.mockRejectedValue(new Error('No live WS'))
    api.fetchDetectionEvidenceBlob.mockRejectedValue(new Error('No image in unit test'))
    api.fetchPersonImageBlob.mockRejectedValue(new Error('No image in unit test'))
    api.fetchFloorPlanImageBlob.mockRejectedValue(new Error('No floor plan image'))
    api.getAlertsSummary.mockResolvedValue({ open_total: 1, open_by_type: { potential_match: 1 } })
    api.getAlerts.mockResolvedValue({ items: [], total: 0 })
    api.getDemoStatus.mockResolvedValue({
      mode: 'demo',
      registered_faces: 1,
      quick_video_camera: null,
      quick_phone_camera: null,
    })
    api.getDashboardSeries.mockResolvedValue({ timezone: 'UTC', series: [], totals: {} })
  })

  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('FaceOverlay renders confident green match tag and amber uncertain tag with question mark', () => {
    render(
      <div className="relative h-64 w-96">
        <FaceOverlay
          showNames
          uncertainShowsName
          showScore
          faces={[
            {
              bbox_norm: [0.05, 0.1, 0.35, 0.6],
              kind: 'uncertain',
              label: null,
              score: 0.57,
              uncertain: true,
            },
            {
              bbox_norm: [0.5, 0.1, 0.85, 0.6],
              kind: 'candidate',
              label: 'Aarav Confident',
              score: 0.79,
              uncertain: false,
            },
          ]}
        />
      </div>,
    )
    expect(screen.getByText(/Uncertain\? \(0\.57\)/i)).toBeInTheDocument()
    expect(screen.getByText(/Aarav Confident \(0\.79\)/i)).toBeInTheDocument()
  })

  it('useNotifications suppresses toast/sound/desktop alerts for RECORDED source alerts while updating list', async () => {
    let messageHandler = null
    const mockWs = { readyState: 1, send: vi.fn(), close: vi.fn() }
    const origWs = globalThis.WebSocket
    globalThis.WebSocket = vi.fn(() => mockWs)
    try {
      wsSvc.connectAuthenticatedWs.mockImplementation(async ({ onOpen, onMessage }) => {
        messageHandler = onMessage
        if (onOpen) onOpen()
        return mockWs
      })

      render(
        <MemoryRouter>
          <ToastProvider>
            <NotificationsProvider enabled>
              <NotificationProbe />
            </NotificationsProvider>
          </ToastProvider>
        </MemoryRouter>,
      )

      await waitFor(() => expect(typeof messageHandler).toBe('function'))

      messageHandler({
        type: 'alert_created',
        alert: {
          id: 701,
          alert_type: 'potential_match',
          priority: 'normal',
          camera_code: 'CAM-REC-01',
          source_mode: 'RECORDED',
          source_label: 'Recorded CCTV video (uploaded file)',
          suppress_live_toast: true,
        },
      })

      await waitFor(() => {
        expect(screen.getByTestId('notif-alerts-list')).toHaveTextContent(
          'CAM-REC-01:Recorded CCTV video (uploaded file)',
        )
      })
      expect(toastSpy).not.toHaveBeenCalled()

      messageHandler({
        type: 'alert_created',
        alert: {
          id: 702,
          alert_type: 'potential_match',
          priority: 'elevated',
          camera_code: 'CAM-LIVE-01',
          source_mode: 'LIVE',
          source_label: 'Live mobile camera',
          suppress_live_toast: false,
        },
      })

      await waitFor(() => expect(toastSpy).toHaveBeenCalledTimes(1))
    } finally {
      globalThis.WebSocket = origWs
    }
  })

  it('Dashboard Top-10 Detection Information loads /api/dashboard/latest-detections with source & video details', async () => {
    api.getDashboardSummary.mockResolvedValue({
      timezone: 'UTC',
      generated_at_local: '2026-12-03 10:00',
      calibration: { calibrated: false },
      kpis: { registered_faces: 2, total_active_persons: 2, cameras_online: 1, cameras_enabled: 2, cameras_total: 2 },
      live_candidate_feed: [],
      recent_alerts: [],
      camera_strip: [],
      processing_rows: [],
      compact_floor_plans: [],
    })
    api.getDashboardLatestDetections.mockResolvedValue({
      items: [
        {
          id: 91,
          detection_ref: 'DET-000091',
          case_ref_snapshot: 'CASE-TOP-1',
          person_display_name: 'Maya Rao',
          camera_code_snapshot: 'CAM-R-MOB',
          location_path_snapshot: 'Campus / East Gate',
          similarity_score: 0.57,
          threshold_used: 0.55,
          uncertain: true,
          ambiguous: false,
          review_status: 'pending',
          sighting_count: 14,
          source_type: 'MOBILE',
          source_mode: 'RECORDED',
          source_label: 'Recorded mobile video (uploaded file)',
          source: {
            type: 'recorded_mobile',
            label: 'Recorded mobile video (uploaded file)',
            video: { ref: 'VID-000044', title: 'Gate Phone Clip', available: true },
          },
          event_time: null,
          ingested_at: '2026-12-03T10:00:00Z',
        },
      ],
      total: 1,
      page: 1,
      page_size: 10,
    })

    renderWithApp('/', ADMIN_USER)

    const feed = await screen.findByTestId('dashboard-candidate-feed')
    expect(api.getDashboardLatestDetections).toHaveBeenCalledWith({ limit: 10 })
    expect(feed).toHaveTextContent('DET-000091')
    expect(feed).toHaveTextContent('Maya Rao')
    expect(feed).toHaveTextContent('Recorded mobile video (uploaded file)')
    expect(feed).toHaveTextContent('VID-000044 (Gate Phone Clip)')
    expect(feed).toHaveTextContent('Uncertain')
    expect(feed).toHaveTextContent('0.57 (not a probability)')
  })

  it('DetectionHistoryPage filters by Source and DetectionDetailModal displays source & video availability', async () => {
    api.getCameras.mockResolvedValue([])
    api.getPersons.mockResolvedValue({ items: [] })
    api.getRealDetections.mockResolvedValue({
      items: [
        {
          id: 55,
          detection_ref: 'DET-000055',
          person_id: 3,
          case_ref_snapshot: 'CASE-H-55',
          person_display_name: 'Ravi Kumar',
          camera_id: 2,
          camera_code_snapshot: 'CAM-REC-CCTV',
          camera_name_snapshot: 'North Hall',
          location_path_snapshot: 'Hub / Hall',
          processing_session_id: 'sess-55',
          event_time: '2026-12-03T09:15:00Z',
          ingested_at: '2026-12-03T09:15:01Z',
          timestamp_source: 'recording_start_plus_pts',
          similarity_score: 0.78,
          threshold_used: 0.55,
          uncertain: false,
          ambiguous: false,
          sighting_count: 5,
          review_status: 'pending',
          source_type: 'CCTV',
          source_mode: 'RECORDED',
          source_label: 'Recorded CCTV video (uploaded file)',
          source: {
            type: 'recorded_cctv',
            label: 'Recorded CCTV video (uploaded file)',
            video: {
              ref: 'VID-000019',
              media_id: 19,
              title: 'North Hall Tape',
              original_filename: 'hall.mp4',
              available: false,
            },
          },
        },
      ],
      total: 1,
      page: 1,
      page_size: 20,
    })

    renderWithApp('/history', ADMIN_USER)

    expect(await screen.findByText('Recorded CCTV video (uploaded file)')).toBeInTheDocument()
    expect(screen.getByText(/VID-000019 \(North Hall Tape\) \[unavailable\]/)).toBeInTheDocument()

    const srcSelect = screen.getByLabelText('Source')
    fireEvent.change(srcSelect, { target: { value: 'live_mobile' } })
    await waitFor(() =>
      expect(api.getRealDetections).toHaveBeenLastCalledWith(
        expect.objectContaining({ source: 'live_mobile' }),
      ),
    )

    // Render DetailModal directly with full record verifying video ref & unavailable status
    const detailRow = (await api.getRealDetections.mock.results[0].value).items[0]
    render(
      <DetectionDetailModal
        detail={{
          ...detailRow,
          model_name: 'buffalo_l/w600k_r50',
          model_version: 'v1',
          det_score: 0.9,
          face_px: 100,
          has_evidence: false,
          has_reference_image: false,
          reviews: [],
          score_context: { calibrated: false, note: 'not calibrated' },
          stored_record: {
            detection_ref: 'DET-000055',
            person_ref: 'CASE-H-55',
            similarity_score: 0.78,
            threshold_used: 0.55,
            review_status: 'pending',
            evidence_state: 'active',
            storage_backend: 'local',
            timestamp_source: 'recording_start_plus_pts',
            timestamp_utc: '2026-12-03T09:15:00Z',
            review_history_count: 0,
          },
        }}
        loading={false}
        onClose={() => {}}
        canReview={false}
      />,
    )

    expect(screen.getByTestId('detail-source-label')).toHaveTextContent(
      'Source: Recorded CCTV video (uploaded file)',
    )
    expect(screen.getByTestId('detail-source-video')).toHaveTextContent(
      'VID-000019 — North Hall Tape (hall.mp4)',
    )
    expect(screen.getByTestId('detail-source-video')).toHaveTextContent('file unavailable')
  })
})
