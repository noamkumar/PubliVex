import { fireEvent, screen, waitFor, within } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import * as api from '../services/api'
import { ADMIN_USER, OPERATOR_USER, renderWithApp } from './testUtils'

vi.mock('../services/api', async (importOriginal) => {
  const actual = await importOriginal()
  return {
    ...actual,
    getPersons: vi.fn(),
    getPerson: vi.fn(),
    fetchPersonImageBlob: vi.fn(),
    getPersonDeletePreview: vi.fn(),
    deletePersonDemo: vi.fn(),
    getPersonErasurePreview: vi.fn(),
    erasePersonData: vi.fn(),
    getAlertsSummary: vi.fn(),
    createWsTicket: vi.fn(),
  }
})

const SAMPLE_PERSON = {
  id: 77,
  case_ref: 'CASE-DEL-77',
  display_name: 'Face Delete Subject',
  case_type: 'missing_child',
  status: 'active',
  enrollment_status: 'enrolled',
  has_reference_image: true,
  active_photo_count: 2,
  max_reference_photos: 5,
  model: { name: 'buffalo_l/w600k_r50', dimension: 512 },
}

const DEMO_OP_ENROLL = {
  ...OPERATOR_USER,
  deployment_mode: 'demo',
  review_policy: 'off',
  permissions: ['biometric_view', 'enroll', 'processing_control'],
}

const DEMO_OP_NO_ENROLL = {
  ...OPERATOR_USER,
  deployment_mode: 'demo',
  review_policy: 'off',
  permissions: ['biometric_view', 'processing_control'],
}

describe('Update Pass U4 Part D: Demo Delete Face & Enroll Permissions', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    window.localStorage.clear()
    globalThis.URL.createObjectURL = vi.fn(() => 'blob:mock-face-url')
    globalThis.URL.revokeObjectURL = vi.fn()

    api.getPersons.mockResolvedValue({ items: [SAMPLE_PERSON], total: 1, page: 1, page_size: 20 })
    api.fetchPersonImageBlob.mockResolvedValue(new Blob(['img'], { type: 'image/jpeg' }))
    api.getAlertsSummary.mockResolvedValue({
      open_total: 0,
      elevated_open: 0,
      acknowledged_total: 0,
      open_by_type: { potential_match: 0, camera_offline: 0 },
      oldest_open_age_seconds: null,
    })
    api.createWsTicket.mockRejectedValue(new Error('no ws'))
    api.getPersonDeletePreview.mockResolvedValue({
      person_id: 77,
      case_ref: 'CASE-DEL-77',
      display_name: 'Face Delete Subject',
      embeddings_count: 2,
      media_count: 5,
      detections_count: 14,
      samples_count: 32,
      reviews_count: 0,
      track_links_count: 3,
    })
  })

  it('hides Deactivate/Reactivate and Delete face for operators without enroll permission', async () => {
    renderWithApp('/faces', DEMO_OP_NO_ENROLL)
    expect(await screen.findByText('CASE-DEL-77')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Deactivate|Reactivate/i })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Delete face/i })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Erase all data/i })).not.toBeInTheDocument()
  })

  it('shows simplified Delete face dialog in demo mode with counts, 2 options, and Deleting... lock', async () => {
    let resolveDelete
    api.deletePersonDemo.mockImplementation(
      () =>
        new Promise((resolve) => {
          resolveDelete = resolve
        }),
    )

    renderWithApp('/faces', DEMO_OP_ENROLL)
    expect(await screen.findByText('CASE-DEL-77')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /^Deactivate$/i })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Erase all data/i })).not.toBeInTheDocument()

    fireEvent.click(screen.getByTestId('delete-person-btn-77'))
    const modal = await screen.findByTestId('delete-person-modal')
    expect(await within(modal).findByTestId('delete-preview-counts')).toHaveTextContent('Detections: 14')
    expect(within(modal).getByTestId('delete-preview-counts')).toHaveTextContent('Video samples: 32')

    const deleteAllRadio = within(modal).getByRole('radio', {
      name: /Delete this person and all their detections, snapshots and samples/i,
    })
    const recoOnlyRadio = within(modal).getByRole('radio', {
      name: /Remove from recognition only \(keep history\)/i,
    })
    expect(deleteAllRadio).toBeChecked()
    expect(recoOnlyRadio).not.toBeChecked()

    fireEvent.click(recoOnlyRadio)
    expect(recoOnlyRadio).toBeChecked()

    const submitBtn = within(modal).getByTestId('confirm-demo-delete-btn')
    fireEvent.click(submitBtn)
    await waitFor(() => {
      expect(submitBtn).toBeDisabled()
      expect(submitBtn).toHaveTextContent(/Deleting\.\.\./i)
    })
    expect(api.deletePersonDemo).toHaveBeenCalledTimes(1)
    expect(api.deletePersonDemo).toHaveBeenCalledWith(77, 'recognition_only')

    resolveDelete({
      person_id: 77,
      mode: 'recognition_only',
      person_deleted: false,
      embeddings_deleted: 2,
      media_purged: 2,
      detections_deleted: 0,
      samples_deleted: 0,
      enrollment_status: 'not_enrolled',
      audit_action: 'person_removed_recognition',
    })

    await waitFor(() => {
      expect(screen.queryByTestId('delete-person-modal')).not.toBeInTheDocument()
    })
  })

  it('keeps Admin-only Erase all data in operational mode without Delete face', async () => {
    renderWithApp('/faces', { ...ADMIN_USER, deployment_mode: 'operational', review_policy: 'required' })
    expect(await screen.findByText('CASE-DEL-77')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Erase all data/i })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Delete face/i })).not.toBeInTheDocument()
  })
})
