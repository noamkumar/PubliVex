import { fireEvent, screen, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import * as api from '../services/api'
import { ADMIN_USER, OPERATOR_USER, renderWithApp } from './testUtils'

vi.mock('../services/api', async (importOriginal) => {
  const actual = await importOriginal()
  return {
    ...actual,
    getFacilities: vi.fn(),
    getCameras: vi.fn(),
    saveCamera: vi.fn(),
    setCameraEnabled: vi.fn(),
    testCamera: vi.fn(),
    getCameraDeletePreview: vi.fn(),
    deleteCamera: vi.fn(),
    eraseCamera: vi.fn(),
    getDashboardSummary: vi.fn(),
    getDashboardSeries: vi.fn(),
    getDashboardLatestDetections: vi.fn(),
    getSystemHealth: vi.fn(),
  }
})

const MOCK_FACILITIES = [
  {
    id: 1,
    name: 'Station A',
    facility_type: 'railway_station',
    address_label: 'Central Rail',
    created_at: '2026-11-29T05:00:00Z',
    locations: [
      {
        id: 10,
        facility_id: 1,
        parent_id: null,
        name: 'Station Building',
        location_type: 'building',
        is_active: true,
        path: 'Station A / Station Building',
        created_at: '2026-11-29T05:00:00Z',
        children: [
          {
            id: 11,
            facility_id: 1,
            parent_id: 10,
            name: 'Ground Floor',
            location_type: 'floor',
            is_active: true,
            path: 'Station A / Station Building / Ground Floor',
            created_at: '2026-11-29T05:00:00Z',
            children: [
              {
                id: 12,
                facility_id: 1,
                parent_id: 11,
                name: 'Entrance',
                location_type: 'zone',
                is_active: true,
                path: 'Station A / Station Building / Ground Floor / Entrance',
                created_at: '2026-11-29T05:00:00Z',
                children: [],
              },
            ],
          },
        ],
      },
      {
        id: 13,
        facility_id: 1,
        parent_id: null,
        name: 'Platform 1',
        location_type: 'platform',
        is_active: true,
        path: 'Station A / Platform 1',
        created_at: '2026-11-29T05:00:00Z',
        children: [],
      },
    ],
  },
  {
    id: 2,
    name: 'Mall B',
    facility_type: 'mall',
    address_label: 'Metro Plaza',
    created_at: '2026-11-29T05:00:00Z',
    locations: [
      {
        id: 20,
        facility_id: 2,
        parent_id: null,
        name: 'Ground Floor',
        location_type: 'floor',
        is_active: true,
        path: 'Mall B / Ground Floor',
        created_at: '2026-11-29T05:00:00Z',
        children: [
          {
            id: 21,
            facility_id: 2,
            parent_id: 20,
            name: 'Food Court',
            location_type: 'zone',
            is_active: true,
            path: 'Mall B / Ground Floor / Food Court',
            created_at: '2026-11-29T05:00:00Z',
            children: [],
          },
        ],
      },
    ],
  },
]

const MOCK_CAMERAS = [
  {
    id: 1,
    camera_id: 'CAM-001',
    name: 'Gate Cam',
    source_type: 'CCTV',
    source_mode: 'LIVE',
    is_enabled: true,
    status: 'online',
    last_tested_at: '2026-11-29T05:10:00Z',
    last_test_message: 'RTSP stream reachable',
    created_at: '2026-11-29T05:00:00Z',
    updated_at: '2026-11-29T05:10:00Z',
    facility: { id: 1, name: 'Station A', facility_type: 'railway_station' },
    location: {
      id: 12,
      name: 'Entrance',
      type: 'zone',
      path: 'Station A / Station Building / Ground Floor / Entrance',
    },
    source: {
      protocol: 'RTSP',
      masked_url: 'rtsp://192.168.1.20:554/stream1',
      has_credentials: true,
      media: null,
    },
  },
  {
    id: 2,
    camera_id: 'CAM-002',
    name: 'Disabled Cam',
    source_type: 'MOBILE',
    source_mode: 'LIVE',
    is_enabled: false,
    status: 'disabled',
    last_tested_at: null,
    last_test_message: 'Camera disabled',
    created_at: '2026-11-29T05:00:00Z',
    updated_at: '2026-11-29T05:00:00Z',
    facility: { id: 2, name: 'Mall B', facility_type: 'mall' },
    location: { id: 21, name: 'Food Court', type: 'zone', path: 'Mall B / Ground Floor / Food Court' },
    source: { protocol: 'WEBRTC', masked_url: null, has_credentials: false, media: null },
  },
]

describe('Phase 2 Camera Management & Monitoring Integration', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    localStorage.clear()
    api.getFacilities.mockResolvedValue(MOCK_FACILITIES)
    api.getCameras.mockResolvedValue(MOCK_CAMERAS)
    api.getDashboardSummary.mockResolvedValue({
      timezone: 'UTC',
      generated_at_local: '2026-11-29 05:10',
      calibration: { calibrated: false },
      kpis: {},
      live_candidate_feed: [],
      recent_alerts: [],
      processing_rows: [],
      camera_strip: [],
      compact_floor_plans: [],
    })
    api.getDashboardSeries.mockResolvedValue({ timezone: 'UTC', buckets: [], by_camera: [], totals: {} })
    api.getDashboardLatestDetections.mockResolvedValue({ items: [], total: 0 })
    api.getSystemHealth.mockResolvedValue({ status: 'ok', webrtc_available: true })
  })

  it('validates required/conditional fields, cascading locations, edit password masking, server duplicate ID, and ACTIVE_SOURCE_LIMIT', async () => {
    renderWithApp('/cameras', ADMIN_USER)

    await waitFor(() => {
      expect(screen.getByText('Gate Cam')).toBeInTheDocument()
    })

    const saveBtn = screen.getByRole('button', { name: /Save Camera/i })
    expect(saveBtn).toBeDisabled()

    // Required name & URL checks
    const nameInput = screen.getByLabelText(/Camera name/i)
    fireEvent.blur(nameInput)
    expect(screen.getByText('Camera name is required.')).toBeInTheDocument()

    // Cascading location selects: default Station A -> switch to Mall B
    expect(
      screen.getByText('Selected location: Station A / Station Building / Ground Floor / Entrance'),
    ).toBeInTheDocument()
    fireEvent.change(screen.getByLabelText(/Facility/i, { selector: '#cam-facility' }), { target: { value: '2' } })
    expect(screen.getByText('Selected location: Mall B / Ground Floor / Food Court')).toBeInTheDocument()

    // Simpler U3 form: no Video source / source_mode or Recorded video upload controls
    expect(screen.queryByLabelText(/Video source/i)).not.toBeInTheDocument()
    expect(screen.queryByLabelText(/Recorded video upload/i)).not.toBeInTheDocument()

    // Conditional fields per camera type (Stream URL is optional for CCTV)
    expect(screen.getByLabelText(/Stream URL/i)).toBeInTheDocument()
    fireEvent.change(screen.getByLabelText(/Camera type/i), { target: { value: 'MOBILE' } })
    expect(screen.getByText('The operator grants camera permission on the phone (Phase 3)')).toBeInTheDocument()

    // Switch back to CCTV: blank Stream URL shows "No live stream (offline videos only)"
    fireEvent.change(screen.getByLabelText(/Camera type/i), { target: { value: 'CCTV' } })
    expect(screen.getByText('No live stream (offline videos only)')).toBeInTheDocument()

    fireEvent.change(nameInput, { target: { value: 'Food Court Live' } })
    fireEvent.change(screen.getByLabelText(/Camera ID/i), { target: { value: 'CAM-001' } })
    expect(saveBtn).toBeEnabled()
    fireEvent.change(screen.getByLabelText(/Stream URL/i), { target: { value: 'rtsp://192.168.1.90:554/live' } })
    expect(saveBtn).toBeEnabled()

    // Server duplicate-ID error mapped onto field
    api.saveCamera.mockRejectedValueOnce(
      new api.ApiError(409, 'DUPLICATE_CAMERA_CODE', 'Camera ID "CAM-001" already exists.', {
        camera_code: 'Camera ID "CAM-001" already exists.',
      }),
    )
    fireEvent.click(saveBtn)
    await waitFor(() => {
      const alerts = screen.getAllByRole('alert')
      expect(alerts.some((el) => el.textContent === 'Camera ID "CAM-001" already exists.')).toBe(true)
    })

    // Change ID -> server ACTIVE_SOURCE_LIMIT -> shows "Save as disabled" -> clicking saves disabled
    fireEvent.change(screen.getByLabelText(/Camera ID/i), { target: { value: 'CAM-005' } })
    api.saveCamera.mockRejectedValueOnce(
      new api.ApiError(409, 'ACTIVE_SOURCE_LIMIT', 'Maximum of 4 enabled cameras reached.'),
    )
    fireEvent.click(saveBtn)
    await waitFor(() => {
      expect(screen.getByRole('button', { name: /Save as disabled/i })).toBeInTheDocument()
    })

    api.saveCamera.mockResolvedValueOnce({ ...MOCK_CAMERAS[1], id: 5, camera_id: 'CAM-005' })
    fireEvent.click(screen.getByRole('button', { name: /Save as disabled/i }))
    await waitFor(() => {
      expect(api.saveCamera).toHaveBeenLastCalledWith(
        expect.objectContaining({ camera_code: 'CAM-005', is_enabled: false }),
        null,
      )
    })

    // Edit existing camera: camera_code read-only, password empty with placeholder "Leave blank to keep current"
    const editButtons = screen.getAllByRole('button', { name: /^Edit$/i })
    fireEvent.click(editButtons[0])
    expect(screen.getByLabelText(/Camera ID/i)).toHaveAttribute('readonly')
    const pwdInput = screen.getByLabelText(/Password/i)
    expect(pwdInput).toHaveValue('')
    expect(pwdInput).toHaveAttribute('placeholder', 'Leave blank to keep current')
  })

  it('handles Test button disabled state for disabled cameras, renders probe result, and blocks operator', async () => {
    api.testCamera.mockResolvedValueOnce({
      status: 'online',
      message: 'RTSP stream reachable',
      latency_ms: 42,
      details: { codec: 'h264', width: 1280, height: 720, fps: 25 },
      tested_at: '2026-11-29T05:15:00Z',
    })

    renderWithApp('/cameras', ADMIN_USER)
    await waitFor(() => {
      expect(screen.getByText('CAM-001')).toBeInTheDocument()
    })

    // Disabled camera Test button is disabled with tooltip
    const disabledTestBtn = screen.getByRole('button', { name: 'Test CAM-002' })
    expect(disabledTestBtn).toBeDisabled()
    expect(disabledTestBtn).toHaveAttribute('title', 'Enable the camera before testing')

    // Enabled camera Test button calls testCamera and renders result panel
    const enabledTestBtn = screen.getByRole('button', { name: 'Test CAM-001' })
    expect(enabledTestBtn).toBeEnabled()
    fireEvent.click(enabledTestBtn)

    await waitFor(() => {
      expect(screen.getByText('Connectivity Test Result: CAM-001')).toBeInTheDocument()
      expect(screen.getByText(/h264 • 1280x720 @ 25 fps/i)).toBeInTheDocument()
    })

    // Operator cannot reach /cameras
    renderWithApp('/cameras', OPERATOR_USER)
    expect(screen.getByRole('heading', { name: 'Access denied' })).toBeInTheDocument()
  })

  it('Dashboard live panels list only enabled real cameras, support /monitoring redirect, and omit sample-file mode', async () => {
    renderWithApp('/monitoring', OPERATOR_USER)

    await waitFor(() => {
      expect(screen.getByText('Live Monitoring Panels')).toBeInTheDocument()
    })

    expect(screen.queryByText('SAMPLE VIDEO - NOT A LIVE CCTV FEED')).not.toBeInTheDocument()
    expect(screen.getByTestId('panel-idle-badge-1')).toHaveTextContent('IDLE')
    expect(screen.getAllByText(/Registry status \(from last connectivity test\):/i).length).toBeGreaterThan(0)

    const select1 = screen.getByLabelText('Registered Camera:', { selector: '#panel-select-1' })
    const optionsText = Array.from(select1.querySelectorAll('option')).map((o) => o.textContent)
    expect(optionsText.some((t) => t.includes('CAM-001'))).toBe(true)
    expect(optionsText.some((t) => t.includes('CAM-002'))).toBe(false)
  })
})
