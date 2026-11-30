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
  }
})

describe('Detection History Filters, Chronological Timeline Gaps, Alerts, and Reports', () => {
  beforeEach(() => {
    api.resetDemoData()
    vi.clearAllMocks()
    api.getCameras.mockResolvedValue([])
    api.getPersons.mockResolvedValue({ items: [], total: 7, page: 1, page_size: 1 })
  })

  it('filters detection history rows by demo camera, status, and score range', async () => {
    renderWithApp('/history', OPERATOR_USER)

    await waitFor(() => {
      expect(screen.getAllByRole('row').length).toBeGreaterThan(5)
    })
    expect(screen.getByText(/A score is not a probability; human review is required\./i)).toBeInTheDocument()

    // Filter by demo camera DEMO-CAM-03 and reviewStatus = verified
    fireEvent.change(screen.getByLabelText('Camera'), { target: { value: 'DEMO-CAM-03' } })
    fireEvent.change(screen.getByLabelText('Review Status'), { target: { value: 'verified' } })

    await waitFor(() => {
      const rows = screen.getAllByRole('row')
      expect(rows.length).toBeGreaterThan(1)
      for (const row of rows.slice(1)) {
        expect(row.textContent).toContain('DEMO-CAM-03')
        expect(row.textContent.toLowerCase()).toContain('verified')
      }
    })

    // Filter with narrow high score range (0.90 - 0.99)
    fireEvent.change(screen.getByLabelText('Min Score'), { target: { value: '0.90' } })
    await waitFor(() => {
      const rows = screen.getAllByRole('row')
      expect(rows.length).toBe(2) // header + 1 row (DEMO-PERSON-03 at DEMO-CAM-03, score 0.92)
      expect(rows[1].textContent).toContain('DEMO-PERSON-03')
      expect(rows[1].textContent).toContain('0.92')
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
      expect(screen.getByText('Person Observation Timeline')).toBeInTheDocument()
    })

    await waitFor(() => {
      expect(screen.getAllByTestId('timeline-gap').length).toBeGreaterThan(0)
      expect(screen.getAllByText('Unknown').length).toBeGreaterThan(0)
      expect(screen.getByText('First Confirmed Detection')).toBeInTheDocument()
      expect(screen.getByText('Last Confirmed Detection')).toBeInTheDocument()
    })
  })

  it('renders Alerts tabs, Reports with disabled Phase 9 PDF button, and Dashboard real camera status without DEMO badge', async () => {
    renderWithApp('/alerts', OPERATOR_USER)
    await waitFor(() => {
      expect(screen.getByText(/Camera-disconnect alerts are demo only/i)).toBeInTheDocument()
    })
    fireEvent.click(screen.getByRole('tab', { name: 'Camera disconnected' }))
    await waitFor(() => {
      expect(screen.getByText(/Demo Camera Disconnect: DEMO-CAM-05/i)).toBeInTheDocument()
    })

    renderWithApp('/reports', OPERATOR_USER)
    await waitFor(() => {
      expect(screen.getByText('Demo Incident & Detection Reports')).toBeInTheDocument()
    })
    const pdfBtn = screen.getByRole('button', { name: /Export PDF \(Phase 9\)/i })
    expect(pdfBtn).toBeDisabled()

    cleanup()
    renderWithApp('/', OPERATOR_USER)
    await waitFor(() => {
      expect(screen.getByText('Detections per Camera (Demo)')).toBeInTheDocument()
      expect(screen.getByTestId('dashboard-camera-status')).toBeInTheDocument()
    })
    expect(screen.getByTestId('dashboard-camera-status').textContent).not.toContain('DEMO DATA')
    const cardsSection = screen.getByLabelText('Dashboard summary cards')
    const facesCardTitle = within(cardsSection).getByText('Registered Faces')
    const facesCard = facesCardTitle.closest('div').parentElement.parentElement
    expect(facesCard.textContent).toContain('7')
    expect(facesCard.textContent).toContain('Active enrolled in DB')
    expect(facesCard.textContent).not.toContain('DEMO DATA')
  })
})
