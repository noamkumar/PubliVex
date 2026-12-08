import { fireEvent, screen, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import * as api from '../services/api'
import { OPERATOR_USER, renderWithApp } from './testUtils'

vi.mock('../services/api', async (importOriginal) => {
  const actual = await importOriginal()
  return {
    ...actual,
    analyzePhoto: vi.fn(),
    registerPerson: vi.fn(),
    getPersons: vi.fn(),
    getPerson: vi.fn(),
    updatePerson: vi.fn(),
    setPersonActive: vi.fn(),
    enrollPerson: vi.fn(),
    fetchPersonImageBlob: vi.fn(),
  }
})

const PASSING_ANALYSIS = {
  engine: {
    state: 'ready',
    model_name: 'buffalo_l/w600k_r50',
    model_version: 'buffalo_l-4c06341c33c2',
    dimension: 512,
    detector_name: 'buffalo_l/det_10g',
    detector_version: 'buffalo_l-5838f7fe0536',
    device: 'cpu',
    providers_in_use: ['CPUExecutionProvider'],
  },
  image: { width: 640, height: 480 },
  faces_found: 1,
  primary_face: {
    det_score: 0.96,
    bbox_norm: { x: 0.25, y: 0.2, w: 0.3, h: 0.4 },
    landmarks_norm: [
      { x: 0.32, y: 0.35 },
      { x: 0.45, y: 0.35 },
      { x: 0.39, y: 0.43 },
      { x: 0.34, y: 0.51 },
      { x: 0.44, y: 0.51 },
    ],
    face_px: 192,
  },
  checks: [
    { id: 'face_count', code: 'SINGLE_FACE', status: 'pass', message: 'Exactly 1 face detected.', measured: 1, threshold: 1 },
    {
      id: 'detection_confidence',
      code: 'DETECTION_CONFIDENCE_OK',
      status: 'pass',
      message: 'Detection confidence 0.960 meets >= 0.70.',
      measured: 0.96,
      threshold: 0.7,
    },
  ],
  warnings: [],
  hard_failures: [],
  can_enroll: true,
  aligned_preview: 'data:image/jpeg;base64,/9j/4AAQ',
  embedding: { extracted: true, dimension: 512, l2_norm: 1.0, normalized: true },
  timings_ms: { decode: 4, detect: 15, embed: 23 },
}

const WARNING_ANALYSIS = {
  ...PASSING_ANALYSIS,
  checks: [
    ...PASSING_ANALYSIS.checks,
    {
      id: 'blur_laplacian',
      code: 'LOW_SHARPNESS',
      status: 'warn',
      message: 'Face crop appears slightly soft/blurry (Laplacian var 22.0 < 40.0).',
      measured: 22.0,
      threshold: 40.0,
    },
  ],
  warnings: [
    {
      id: 'blur_laplacian',
      code: 'LOW_SHARPNESS',
      status: 'warn',
      message: 'Face crop appears slightly soft/blurry (Laplacian var 22.0 < 40.0).',
      measured: 22.0,
      threshold: 40.0,
    },
  ],
}

const HARD_FAIL_ANALYSIS = {
  ...PASSING_ANALYSIS,
  faces_found: 2,
  checks: [
    {
      id: 'multiple_faces',
      code: 'MULTIPLE_FACES',
      status: 'fail',
      message: 'Detected 2 similarly sized faces; upload a photo with one clear person.',
      measured: 2,
      threshold: 1,
    },
  ],
  warnings: [],
  hard_failures: [
    {
      id: 'multiple_faces',
      code: 'MULTIPLE_FACES',
      status: 'fail',
      message: 'Detected 2 similarly sized faces; upload a photo with one clear person.',
      measured: 2,
      threshold: 1,
    },
  ],
  can_enroll: false,
  embedding: { extracted: false, dimension: 512 },
}

const SAMPLE_PERSON_ITEM = {
  id: 11,
  case_ref: 'CASE-2026-011',
  display_name: 'Registered Profile A',
  case_type: 'missing_child',
  status: 'active',
  enrollment_status: 'enrolled',
  created_at: '2026-11-29T10:00:00Z',
  created_by: 'operator',
  has_reference_image: true,
  model: { name: 'buffalo_l/w600k_r50', version: 'buffalo_l-4c06341c33c2', dimension: 512 },
}

const SAMPLE_PERSON_DETAIL = {
  ...SAMPLE_PERSON_ITEM,
  notes: 'Jacket near north concourse',
  updated_at: '2026-11-29T10:00:00Z',
  detector: { name: 'buffalo_l/det_10g', version: 'buffalo_l-5838f7fe0536' },
  alignment_spec: 'arcface_112_5pt_similarity',
  embedding_normalization: 'l2',
  similarity_metric: 'cosine',
  det_score: 0.96,
  face_px: 192,
  bbox: { x: 0.25, y: 0.2, w: 0.3, h: 0.4 },
  checks: PASSING_ANALYSIS.checks,
  warnings: [],
  authorization_confirmed: true,
  warnings_acknowledged: false,
  enrolled_by: 'operator',
  enrolled_at: '2026-11-29T10:00:00Z',
  replace_count: 0,
}

describe('Phase 4 Face Registration & Registered Faces UI', () => {
  let revokeSpy

  beforeEach(() => {
    window.localStorage.clear()
    window.sessionStorage.clear()
    vi.clearAllMocks()
    vi.spyOn(URL, 'createObjectURL').mockImplementation(() => 'blob:mock-object-url')
    revokeSpy = vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {})
    api.analyzePhoto.mockResolvedValue(PASSING_ANALYSIS)
    api.registerPerson.mockResolvedValue({
      person: SAMPLE_PERSON_DETAIL,
      analysis: PASSING_ANALYSIS,
    })
    api.getPersons.mockResolvedValue({
      items: [SAMPLE_PERSON_ITEM],
      total: 1,
      page: 1,
      page_size: 20,
    })
    api.getPerson.mockResolvedValue(SAMPLE_PERSON_DETAIL)
    api.updatePerson.mockResolvedValue({ ...SAMPLE_PERSON_DETAIL, display_name: 'Updated Profile A' })
    api.setPersonActive.mockResolvedValue({ ...SAMPLE_PERSON_DETAIL, status: 'inactive' })
    api.enrollPerson.mockResolvedValue({
      person: { ...SAMPLE_PERSON_DETAIL, replace_count: 1 },
      analysis: PASSING_ANALYSIS,
    })
    api.fetchPersonImageBlob.mockResolvedValue(new Blob(['fake-jpeg'], { type: 'image/jpeg' }))
  })

  it('validates fields/files, resets analysis when file changes, renders normalized overlay, maps server errors, and forbids match/vector wording', async () => {
    renderWithApp('/register', OPERATOR_USER)

    await waitFor(() => {
      expect(screen.getByText('Enrol Reference Profile')).toBeInTheDocument()
    })
    expect(screen.queryByText('DEMO DATA')).not.toBeInTheDocument()
    expect(screen.getByRole('main').textContent.toLowerCase()).not.toContain('match')

    const checkBtn = screen.getByRole('button', { name: /Check photo and extract features/i })
    const submitBtn = screen.getByRole('button', { name: /^Save profile$/i })
    expect(checkBtn).toBeDisabled()
    expect(submitBtn).toBeDisabled()

    // Missing ID blur error
    const refInput = screen.getByLabelText(/Person Reference ID/i)
    fireEvent.blur(refInput)
    expect(screen.getByText('Person reference ID is required.')).toBeInTheDocument()

    const fileInput = screen.getByLabelText(/Reference Photo/i)

    // Wrong file type
    const badTypeFile = new File(['pdf-content'], 'id-scan.pdf', { type: 'application/pdf' })
    fireEvent.change(fileInput, { target: { files: [badTypeFile] } })
    expect(screen.getByText('Unsupported file type. Upload a JPG or PNG image only.')).toBeInTheDocument()
    expect(checkBtn).toBeDisabled()

    // Oversize file (> 5 MB)
    const bigFile = new File(['x'], 'large-photo.jpg', { type: 'image/jpeg' })
    Object.defineProperty(bigFile, 'size', { value: 6 * 1024 * 1024 })
    fireEvent.change(fileInput, { target: { files: [bigFile] } })
    expect(screen.getByText('File size exceeds 5 MB maximum limit.')).toBeInTheDocument()
    expect(checkBtn).toBeDisabled()

    // Valid PNG file stays in memory only (no localStorage)
    const validFile = new File(['png-bytes'], 'valid-face.png', { type: 'image/png' })
    Object.defineProperty(validFile, 'size', { value: 120 * 1024 })
    fireEvent.change(fileInput, { target: { files: [validFile] } })
    expect(checkBtn).toBeEnabled()
    expect(window.localStorage.length).toBe(0)

    // Fill profile metadata + authorization
    fireEvent.change(refInput, { target: { value: 'CASE-2026-011' } })
    fireEvent.change(screen.getByLabelText(/Name or Authorized Case Identifier/i), {
      target: { value: 'Registered Profile A' },
    })
    const authCheckbox = screen.getByLabelText(/I am authorized to enrol this person/i)
    fireEvent.click(authCheckbox)
    expect(submitBtn).toBeDisabled() // Not analyzed yet

    // Hard failure blocks saving
    api.analyzePhoto.mockResolvedValueOnce(HARD_FAIL_ANALYSIS)
    fireEvent.click(checkBtn)
    await waitFor(() => {
      expect(screen.getAllByText(/Detected 2 similarly sized faces/i).length).toBeGreaterThan(0)
    })
    expect(submitBtn).toBeDisabled()

    // Passing analysis renders normalized bbox overlay & 5 landmarks and "Features extracted: 512-D vector (not displayed)"
    api.analyzePhoto.mockResolvedValueOnce(PASSING_ANALYSIS)
    fireEvent.click(checkBtn)
    await waitFor(() => {
      expect(screen.getByTestId('face-bbox-overlay')).toBeInTheDocument()
      expect(screen.getByText(/Features extracted: 512-D vector \(not displayed\)/i)).toBeInTheDocument()
    })
    const overlay = screen.getByTestId('face-bbox-overlay')
    const rect = overlay.querySelector('rect')
    expect(rect.getAttribute('x')).toBe('0.25')
    expect(rect.getAttribute('width')).toBe('0.3')
    expect(overlay.querySelectorAll('circle').length).toBe(5)
    expect(submitBtn).toBeEnabled()

    // Re-picking the file resets prior analysis and disables Save again
    const secondFile = new File(['png-bytes-2'], 'second-face.png', { type: 'image/png' })
    Object.defineProperty(secondFile, 'size', { value: 90 * 1024 })
    fireEvent.change(fileInput, { target: { files: [secondFile] } })
    expect(screen.queryByTestId('face-bbox-overlay')).not.toBeInTheDocument()
    expect(submitBtn).toBeDisabled()

    // Engine error banners on analyzePhoto (ENGINE_UNAVAILABLE, ENGINE_BUSY, ENGINE_TIMEOUT, RATE_LIMITED)
    for (const [code, msg] of [
      ['ENGINE_UNAVAILABLE', 'Face engine offline: place buffalo_l in models dir.'],
      ['ENGINE_BUSY', 'Face engine busy; try again shortly.'],
      ['ENGINE_TIMEOUT', 'Face inference timed out after 30s.'],
      ['RATE_LIMITED', 'Too many enrollment requests.'],
    ]) {
      api.analyzePhoto.mockRejectedValueOnce(new api.ApiError(503, code, msg))
      fireEvent.click(checkBtn)
      await waitFor(() => {
        expect(screen.getByRole('alert')).toHaveTextContent(msg)
      })
    }

    // Warning requires acknowledgement checkbox before Save becomes enabled
    api.analyzePhoto.mockResolvedValueOnce(WARNING_ANALYSIS)
    fireEvent.click(checkBtn)
    await waitFor(() => {
      expect(screen.getByText(/I reviewed the warnings \(1\)/i)).toBeInTheDocument()
    })
    expect(submitBtn).toBeDisabled()

    const warnAck = screen.getByLabelText(/I reviewed the warnings \(1\)/i)
    fireEvent.click(warnAck)
    expect(submitBtn).toBeEnabled()

    // Server DUPLICATE_CASE_REF maps onto the Reference ID field
    api.registerPerson.mockRejectedValueOnce(
      new api.ApiError(409, 'DUPLICATE_CASE_REF', 'Case reference ID "CASE-2026-011" already exists.'),
    )
    fireEvent.click(submitBtn)
    await waitFor(() => {
      expect(screen.getAllByText(/already exists\./i).length).toBeGreaterThan(0)
    })

    // Successful real registration
    fireEvent.click(submitBtn)
    await waitFor(() => {
      expect(api.registerPerson).toHaveBeenCalledTimes(2)
    })
    await waitFor(() => {
      expect(screen.getByText(/Enrolled: CASE-2026-011/i)).toBeInTheDocument()
    })
    expect(window.localStorage.length).toBe(0)
  })

  it('lists real profiles with authenticated thumbnails, search/filters/pagination, View/Edit/Re-enroll/Deactivate, and Needs re-enrollment badge', async () => {
    api.getPersons.mockResolvedValueOnce({
      items: [
        SAMPLE_PERSON_ITEM,
        {
          ...SAMPLE_PERSON_ITEM,
          id: 12,
          case_ref: 'CASE-2026-012',
          display_name: 'Model Mismatch Profile',
          enrollment_status: 'needs_reenrollment',
        },
      ],
      total: 25,
      page: 1,
      page_size: 20,
    })

    const view = renderWithApp('/faces', { ...OPERATOR_USER, deployment_mode: 'operational', review_policy: 'required' })

    await waitFor(() => {
      expect(screen.getByText('CASE-2026-011')).toBeInTheDocument()
      expect(screen.getByText('CASE-2026-012')).toBeInTheDocument()
    })
    expect(screen.getByText('Registered Profile A')).toBeInTheDocument()
    expect(screen.getByText('needs_reenrollment')).toBeInTheDocument()
    expect(screen.getByText(/Real encrypted person registry/i)).toBeInTheDocument()
    expect(screen.queryByText('DEMO DATA')).not.toBeInTheDocument()
    expect(screen.queryByText(/DEMO-PERSON-/i)).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Delete/i })).not.toBeInTheDocument()

    // Thumbnails use blob: object URLs (never bearer tokens in <img> src)
    await waitFor(() => {
      expect(api.fetchPersonImageBlob).toHaveBeenCalledWith(11, 'thumbnail')
    })
    const renderedImg = screen.getByAltText('Registered Profile A')
    expect(renderedImg.getAttribute('src')).toBe('blob:mock-object-url')

    // Pagination Next button triggers page 2 fetch
    fireEvent.click(screen.getByRole('button', { name: /^Next$/i }))
    await waitFor(() => {
      expect(api.getPersons).toHaveBeenCalledWith(expect.objectContaining({ page: 2, page_size: 20 }))
    })

    // Debounced search + filters hit server getPersons with q and filter params
    fireEvent.change(screen.getByLabelText(/Search/i), { target: { value: 'alpha' } })
    fireEvent.change(screen.getByLabelText(/^Status$/i), { target: { value: 'inactive' } })
    fireEvent.change(screen.getByLabelText(/^Enrollment Status$/i), { target: { value: 'needs_reenrollment' } })
    fireEvent.change(screen.getByLabelText(/^Case Type$/i), { target: { value: 'criminal' } })
    await waitFor(() => {
      expect(api.getPersons).toHaveBeenCalledWith(
        expect.objectContaining({
          q: 'alpha',
          status: 'inactive',
          enrollment_status: 'needs_reenrollment',
          case_type: 'criminal',
          page: 1,
        }),
      )
    })

    // View Modal loads full detail + reference image
    await waitFor(() => {
      expect(screen.getAllByRole('button', { name: /^View$/i }).length).toBeGreaterThan(0)
    })
    fireEvent.click(screen.getAllByRole('button', { name: /^View$/i })[0])
    await waitFor(() => {
      expect(api.getPerson).toHaveBeenCalledWith(11)
      expect(api.fetchPersonImageBlob).toHaveBeenCalledWith(11, 'reference')
      expect(screen.getByText(/arcface_112_5pt_similarity/i)).toBeInTheDocument()
    })
    fireEvent.click(screen.getByRole('button', { name: /Close view modal/i }))

    // Edit Modal keeps case_ref immutable/disabled
    fireEvent.click(screen.getAllByRole('button', { name: /^Edit$/i })[0])
    await waitFor(() => {
      expect(screen.getByLabelText(/Case Reference ID/i)).toBeDisabled()
    })
    fireEvent.change(screen.getByLabelText(/Name or Case Identifier/i), {
      target: { value: 'Updated Profile A' },
    })
    fireEvent.click(screen.getByRole('button', { name: /Save Changes/i }))
    await waitFor(() => {
      expect(api.updatePerson).toHaveBeenCalledWith(11, {
        display_name: 'Updated Profile A',
        case_type: 'missing_child',
        notes: 'Jacket near north concourse',
      })
    })

    // Replace / Re-enroll Modal requires replace_reason >= 5 chars and authorization
    fireEvent.click(screen.getAllByRole('button', { name: /Replace Photo/i })[0])
    const reenrollInput = screen.getByLabelText(/Reference Photo \(JPG\/PNG/i)
    const replaceFile = new File(['jpg-bytes'], 'clearer.jpg', { type: 'image/jpeg' })
    Object.defineProperty(replaceFile, 'size', { value: 64 * 1024 })
    fireEvent.change(reenrollInput, { target: { files: [replaceFile] } })
    fireEvent.click(screen.getByRole('button', { name: /Check Photo/i }))
    await waitFor(() => {
      expect(screen.getByText(/Exactly 1 face detected/i)).toBeInTheDocument()
    })
    fireEvent.change(screen.getByLabelText(/Replacement Reason/i), {
      target: { value: 'Higher resolution frontal image' },
    })
    fireEvent.click(screen.getByLabelText(/I confirm this photograph is authorized/i))
    fireEvent.click(screen.getByRole('button', { name: /Replace Embedding/i }))
    await waitFor(() => {
      expect(api.enrollPerson).toHaveBeenCalledWith(
        11,
        expect.objectContaining({
          authorization_confirmed: true,
          replace: true,
          replace_reason: 'Higher resolution frontal image',
        }),
      )
    })

    // Deactivate Modal enforces reason >= 3 chars and displays Phase 8 retention notice
    fireEvent.click(screen.getAllByRole('button', { name: /^Deactivate$/i })[0])
    expect(
      screen.getByText(/Deactivating hides this profile from future matching but does not erase stored biometric data/i),
    ).toBeInTheDocument()
    const confirmDeactivate = screen.getByRole('button', { name: /Confirm Deactivate/i })
    expect(confirmDeactivate).toBeDisabled()
    fireEvent.change(screen.getByLabelText(/Deactivation Reason/i), { target: { value: 'Case resolved' } })
    expect(confirmDeactivate).toBeEnabled()
    fireEvent.click(confirmDeactivate)
    await waitFor(() => {
      expect(api.setPersonActive).toHaveBeenCalledWith(11, false, 'Case resolved')
    })

    // Unmount revokes blob object URLs
    view.unmount()
    expect(revokeSpy).toHaveBeenCalled()
  })

  it('sends Authorization Bearer header on fetchPersonImageBlob without putting token in the request URL', async () => {
    const actualApi = await vi.importActual('../services/api')
    window.sessionStorage.setItem('publivex_access_token', 'secret-jwt-test-value')
    const fetchSpy = vi
      .spyOn(globalThis, 'fetch')
      .mockResolvedValue(new Response(new Blob(['jpeg-data'], { type: 'image/jpeg' }), { status: 200 }))

    const blob = await actualApi.fetchPersonImageBlob(42, 'thumbnail')
    expect(blob).toBeInstanceOf(Blob)
    expect(fetchSpy).toHaveBeenCalledTimes(1)
    const [reqUrl, reqOpts] = fetchSpy.mock.calls[0]
    expect(reqUrl).toBe('/api/persons/42/thumbnail')
    expect(reqUrl).not.toContain('secret-jwt-test-value')
    expect(reqOpts.headers.get('Authorization')).toBe('Bearer secret-jwt-test-value')
    fetchSpy.mockRestore()
  })
})
