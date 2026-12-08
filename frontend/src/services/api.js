import { getActiveRequestSignal } from './requestSignal'

const API_BASE = (import.meta.env?.VITE_API_BASE_URL || '').replace(/\/+$/, '')
const TOKEN_STORAGE_KEY = 'publivex_access_token'
const USER_STORAGE_KEY = 'publivex_user'

let unauthorizedHandler = null
let activityHandler = null

export class ApiError extends Error {
  constructor(status, code, message, fields = {}, retryAfter = null) {
    super(message)
    this.name = 'ApiError'
    this.status = status
    this.code = code
    this.fields = fields || {}
    this.retryAfter = retryAfter
  }
}

export function setUnauthorizedHandler(fn) {
  unauthorizedHandler = fn
}

export function setActivityHandler(fn) {
  activityHandler = fn
}

export function getStoredToken() {
  if (typeof window === 'undefined' || !window.sessionStorage) return null
  return window.sessionStorage.getItem(TOKEN_STORAGE_KEY)
}

export function getStoredUser() {
  if (typeof window === 'undefined' || !window.sessionStorage) return null
  const raw = window.sessionStorage.getItem(USER_STORAGE_KEY)
  if (!raw) return null
  try {
    return JSON.parse(raw)
  } catch {
    return null
  }
}

export function clearStoredAuth() {
  if (typeof window === 'undefined' || !window.sessionStorage) return
  window.sessionStorage.removeItem(TOKEN_STORAGE_KEY)
  window.sessionStorage.removeItem(USER_STORAGE_KEY)
}

function storeAuth(token, user) {
  if (typeof window === 'undefined' || !window.sessionStorage) return
  window.sessionStorage.setItem(TOKEN_STORAGE_KEY, token)
  window.sessionStorage.setItem(USER_STORAGE_KEY, JSON.stringify(user))
}

async function apiRequest(path, options = {}) {
  const activeSignal = options.signal || getActiveRequestSignal() || undefined
  const token = getStoredToken()
  const headers = new Headers(options.headers || {})
  if (!headers.has('Accept')) {
    headers.set('Accept', 'application/json')
  }
  if (token && !headers.has('Authorization')) {
    headers.set('Authorization', `Bearer ${token}`)
  }
  if (options.body && !(options.body instanceof FormData) && !headers.has('Content-Type')) {
    headers.set('Content-Type', 'application/json')
  }

  const response = await fetch(`${API_BASE}${path}`, {
    ...options,
    ...(activeSignal ? { signal: activeSignal } : {}),
    headers,
  })

  if (response.status === 204) {
    return null
  }

  let data = null
  const text = await response.text()
  if (text) {
    try {
      data = JSON.parse(text)
    } catch {
      data = null
    }
  }

  if (!response.ok) {
    if (response.status === 401 && !options.skipAuthRedirect) {
      clearStoredAuth()
      if (unauthorizedHandler) {
        unauthorizedHandler()
      }
    }
    const errPayload = data?.error
    const rawRetry = response.headers?.get?.('Retry-After')
    const parsedRetry =
      rawRetry && !Number.isNaN(Number(rawRetry))
        ? Number(rawRetry)
        : (errPayload?.fields?.retry_after_seconds ?? null)
    throw new ApiError(
      response.status,
      errPayload?.code || `HTTP_${response.status}`,
      errPayload?.message || response.statusText || 'Request failed.',
      errPayload?.fields || {},
      parsedRetry,
    )
  }

  if (activityHandler && !options.skipActivity) {
    try {
      activityHandler()
    } catch {
      // Ignore activity hook errors
    }
  }
  return data
}

// ============================================================
// Phase 2 Real Backend Endpoints (Auth, Facilities, Cameras)
// ============================================================

export async function login(username, password) {
  const data = await apiRequest('/api/auth/login', {
    method: 'POST',
    body: JSON.stringify({ username, password }),
    skipAuthRedirect: true,
  })
  storeAuth(data.access_token, data.user)
  return data.user
}

export async function logout() {
  const token = getStoredToken()
  clearStoredAuth()
  if (typeof window !== 'undefined') {
    window.dispatchEvent(new CustomEvent('publivex:logout'))
  }
  if (token) {
    try {
      await apiRequest('/api/auth/logout', {
        method: 'POST',
        headers: { Authorization: `Bearer ${token}` },
        skipAuthRedirect: true,
        skipActivity: true,
      })
    } catch {
      // Local auth already cleared; ignore network errors during best-effort revoke
    }
  }
}

export async function changePassword(currentPassword, newPassword) {
  const data = await apiRequest('/api/auth/change-password', {
    method: 'POST',
    body: JSON.stringify({ current_password: currentPassword, new_password: newPassword }),
    skipAuthRedirect: true,
  })
  if (data?.access_token && data?.user) {
    storeAuth(data.access_token, data.user)
  }
  return data
}

export async function getMe() {
  return apiRequest('/api/auth/me')
}

export async function getFacilities() {
  return apiRequest('/api/facilities')
}

export async function saveFacility(payload, facilityId = null) {
  if (facilityId) {
    return apiRequest(`/api/facilities/${facilityId}`, {
      method: 'PATCH',
      body: JSON.stringify(payload),
    })
  }
  return apiRequest('/api/facilities', {
    method: 'POST',
    body: JSON.stringify(payload),
  })
}

export async function saveLocation(facilityId, payload, locationId = null) {
  if (locationId) {
    return apiRequest(`/api/locations/${locationId}`, {
      method: 'PATCH',
      body: JSON.stringify(payload),
    })
  }
  return apiRequest(`/api/facilities/${facilityId}/locations`, {
    method: 'POST',
    body: JSON.stringify(payload),
  })
}

export async function deleteLocation(locationId) {
  return apiRequest(`/api/locations/${locationId}`, {
    method: 'DELETE',
  })
}

export async function getCameras(filters = {}) {
  const params = new URLSearchParams()
  if (filters.status && filters.status !== 'all') params.set('status', filters.status)
  if (filters.source_type && filters.source_type !== 'all') params.set('source_type', filters.source_type)
  if (filters.facility_id && filters.facility_id !== 'all') params.set('facility_id', String(filters.facility_id))
  if (filters.q && filters.q.trim()) params.set('q', filters.q.trim())

  const qs = params.toString()
  return apiRequest(`/api/cameras${qs ? `?${qs}` : ''}`)
}

export async function getCamera(cameraId) {
  return apiRequest(`/api/cameras/${cameraId}`)
}

export async function saveCamera(payload, editingId = null) {
  if (editingId) {
    return apiRequest(`/api/cameras/${editingId}`, {
      method: 'PATCH',
      body: JSON.stringify(payload),
    })
  }
  return apiRequest('/api/cameras', {
    method: 'POST',
    body: JSON.stringify(payload),
  })
}

export async function setCameraEnabled(cameraId, enabled) {
  const action = enabled ? 'enable' : 'disable'
  return apiRequest(`/api/cameras/${cameraId}/${action}`, {
    method: 'POST',
  })
}

export async function testCamera(cameraId) {
  return apiRequest(`/api/cameras/${cameraId}/test`, {
    method: 'POST',
  })
}

export async function getCameraDeletePreview(cameraId) {
  return apiRequest(`/api/cameras/${cameraId}/delete-preview`)
}

export async function deleteCamera(cameraId) {
  return apiRequest(`/api/cameras/${cameraId}`, {
    method: 'DELETE',
  })
}

export async function eraseCamera(cameraId, payload) {
  return apiRequest(`/api/cameras/${cameraId}/erase`, {
    method: 'POST',
    body: JSON.stringify(payload),
  })
}

// ============================================================
// Real Backend Endpoints (Mobile WebRTC, Assignments, WS Tickets)
// ============================================================

export async function getUsers() {
  return apiRequest('/api/users')
}

export async function createUser(payload) {
  return apiRequest('/api/users', {
    method: 'POST',
    body: JSON.stringify(payload),
  })
}

export async function updateUser(userId, payload) {
  return apiRequest(`/api/users/${userId}`, {
    method: 'PATCH',
    body: JSON.stringify(payload),
  })
}

export async function resetUserPassword(userId) {
  return apiRequest(`/api/users/${userId}/reset-password`, {
    method: 'POST',
  })
}

export async function revokeUserSessions(userId) {
  return apiRequest(`/api/admin/users/${userId}/revoke-sessions`, {
    method: 'POST',
  })
}

export async function unlockUser(userId) {
  return apiRequest(`/api/admin/users/${userId}/unlock`, {
    method: 'POST',
  })
}

export async function getAdminSessions() {
  return apiRequest('/api/admin/sessions')
}

export async function getAuthorizationRecords({ facility_id = '', status = '' } = {}) {
  const sp = new URLSearchParams()
  if (facility_id) sp.set('facility_id', String(facility_id))
  if (status && status !== 'all') sp.set('status', String(status))
  const qs = sp.toString()
  return apiRequest(`/api/authorization-records${qs ? `?${qs}` : ''}`)
}

export async function createAuthorizationRecord(payload) {
  return apiRequest('/api/authorization-records', {
    method: 'POST',
    body: JSON.stringify(payload),
  })
}

export async function revokeAuthorizationRecord(recordId, note = null) {
  return apiRequest(`/api/authorization-records/${recordId}/revoke`, {
    method: 'POST',
    body: JSON.stringify({ note }),
  })
}

export async function getAdminAuditLogs(filters = {}) {
  const sp = new URLSearchParams()
  if (filters.user_id) sp.set('user_id', String(filters.user_id))
  if (filters.action && filters.action !== 'all') sp.set('action', String(filters.action))
  if (filters.entity_type && filters.entity_type !== 'all') sp.set('entity_type', String(filters.entity_type))
  if (filters.date_from) sp.set('date_from', String(filters.date_from))
  if (filters.date_to) sp.set('date_to', String(filters.date_to))
  if (filters.q) sp.set('q', String(filters.q))
  if (filters.tz) sp.set('tz', String(filters.tz))
  if (filters.page) sp.set('page', String(filters.page))
  if (filters.page_size) sp.set('page_size', String(filters.page_size))
  const qs = sp.toString()
  return apiRequest(`/api/admin/audit${qs ? `?${qs}` : ''}`)
}

export async function getSecurityCheck() {
  return apiRequest('/api/admin/security-check')
}

export async function runSecurityCheck() {
  return apiRequest('/api/admin/security-check', {
    method: 'POST',
  })
}

export async function getCameraOperators(cameraId) {
  return apiRequest(`/api/cameras/${cameraId}/operators`)
}

export async function updateCameraOperators(cameraId, userIds) {
  return apiRequest(`/api/cameras/${cameraId}/operators`, {
    method: 'PUT',
    body: JSON.stringify({ user_ids: userIds }),
  })
}

export async function releaseCameraStream(cameraId) {
  return apiRequest(`/api/cameras/${cameraId}/release-stream`, {
    method: 'POST',
  })
}

export async function getCameraSessions(cameraId, limit = 20) {
  return apiRequest(`/api/cameras/${cameraId}/sessions?limit=${limit}`)
}

export async function getMobileConfig() {
  return apiRequest('/api/mobile/config')
}

export async function getMyMobileCameras() {
  return apiRequest('/api/mobile/cameras')
}

export async function sendMobileOffer(cameraId, payload) {
  return apiRequest(`/api/cameras/${cameraId}/mobile/offer`, {
    method: 'POST',
    body: JSON.stringify(payload),
  })
}

export async function stopMobileStream(cameraId, sessionId = null, options = {}) {
  return apiRequest(`/api/cameras/${cameraId}/mobile/stop`, {
    method: 'POST',
    body: JSON.stringify({ session_id: sessionId }),
    keepalive: Boolean(options.keepalive),
  })
}

export async function sendViewerOffer(cameraId, payload) {
  return apiRequest(`/api/cameras/${cameraId}/viewer/offer`, {
    method: 'POST',
    body: JSON.stringify(payload),
  })
}

export async function stopViewerStream(cameraId, viewerId, options = {}) {
  return apiRequest(`/api/cameras/${cameraId}/viewer/stop`, {
    method: 'POST',
    body: JSON.stringify({ viewer_id: viewerId }),
    keepalive: Boolean(options.keepalive),
  })
}

export async function createWsTicket(purpose, sessionId = null, cameraId = null) {
  const body = { purpose, session_id: sessionId }
  if (cameraId !== null && cameraId !== undefined) {
    body.camera_id = cameraId
  }
  return apiRequest('/api/ws-ticket', {
    method: 'POST',
    body: JSON.stringify(body),
  })
}

// ============================================================
// Phase 4 Real Backend Endpoints (Persons, Face Analysis & Biometrics)
// ============================================================

export async function analyzePhoto(photoFile) {
  const formData = new FormData()
  formData.append('photo', photoFile)
  return apiRequest('/api/face-analysis', {
    method: 'POST',
    body: formData,
  })
}

export async function createPersonProfile(payload) {
  return apiRequest('/api/persons', {
    method: 'POST',
    body: JSON.stringify(payload),
  })
}

export async function registerPerson({
  photo,
  case_ref,
  display_name,
  case_type,
  notes = '',
  authorization_confirmed,
  acknowledge_warnings = false,
}) {
  const formData = new FormData()
  formData.append('photo', photo)
  formData.append('case_ref', case_ref)
  formData.append('display_name', display_name)
  formData.append('case_type', case_type)
  if (notes) {
    formData.append('notes', notes)
  }
  formData.append('authorization_confirmed', authorization_confirmed ? 'true' : 'false')
  formData.append('acknowledge_warnings', acknowledge_warnings ? 'true' : 'false')
  return apiRequest('/api/persons/register', {
    method: 'POST',
    body: formData,
  })
}

function emitPersonBiometricUpdated(personId) {
  if (typeof window !== 'undefined') {
    window.dispatchEvent(
      new CustomEvent('publivex:person-biometric-removed', {
        detail: { person_id: personId != null ? Number(personId) : null },
      }),
    )
  }
}

export async function enrollPerson(
  personId,
  { photo, authorization_confirmed, acknowledge_warnings = false, replace = false, replace_reason = '' },
) {
  const formData = new FormData()
  formData.append('photo', photo)
  formData.append('authorization_confirmed', authorization_confirmed ? 'true' : 'false')
  formData.append('acknowledge_warnings', acknowledge_warnings ? 'true' : 'false')
  formData.append('replace', replace ? 'true' : 'false')
  if (replace_reason) {
    formData.append('replace_reason', replace_reason)
  }
  const res = await apiRequest(`/api/persons/${personId}/enroll`, {
    method: 'POST',
    body: formData,
  })
  emitPersonBiometricUpdated(personId)
  return res
}

export async function getPersons(filters = {}) {
  const params = new URLSearchParams()
  if (filters.q && String(filters.q).trim()) params.set('q', String(filters.q).trim())
  if (filters.status && filters.status !== 'all') params.set('status', filters.status)
  if (filters.enrollment_status && filters.enrollment_status !== 'all') {
    params.set('enrollment_status', filters.enrollment_status)
  }
  if (filters.case_type && filters.case_type !== 'all') params.set('case_type', filters.case_type)
  if (filters.page) params.set('page', String(filters.page))
  if (filters.page_size) params.set('page_size', String(filters.page_size))
  const qs = params.toString()
  return apiRequest(`/api/persons${qs ? `?${qs}` : ''}`)
}

export async function getPerson(personId) {
  return apiRequest(`/api/persons/${personId}`)
}

export async function updatePerson(personId, payload) {
  return apiRequest(`/api/persons/${personId}`, {
    method: 'PATCH',
    body: JSON.stringify(payload),
  })
}

export async function setPersonActive(personId, active, reason = '') {
  const res = active
    ? await apiRequest(`/api/persons/${personId}/reactivate`, { method: 'POST' })
    : await apiRequest(`/api/persons/${personId}/deactivate`, {
        method: 'POST',
        body: JSON.stringify({ reason }),
      })
  emitPersonBiometricUpdated(personId)
  return res
}

export async function fetchPersonImageBlob(personId, variant = 'thumbnail', embeddingId = null, fetchOpts = undefined) {
  let path = variant === 'reference' ? `/api/persons/${personId}/reference-image` : `/api/persons/${personId}/thumbnail`
  if (embeddingId) {
    path = `${path}?embedding_id=${encodeURIComponent(embeddingId)}`
  }
  const token = getStoredToken()
  const headers = new Headers()
  if (token) {
    headers.set('Authorization', `Bearer ${token}`)
  }
  const reqInit = fetchOpts?.signal ? { headers, signal: fetchOpts.signal } : { headers }
  const response = await fetch(`${API_BASE}${path}`, reqInit)
  if (!response.ok) {
    if (response.status === 401) {
      clearStoredAuth()
      if (unauthorizedHandler) unauthorizedHandler()
    }
    throw new ApiError(response.status, `HTTP_${response.status}`, 'Unable to load biometric image.')
  }
  return response.blob()
}

export async function listPersonEmbeddings(personId) {
  return apiRequest(`/api/persons/${personId}/embeddings`)
}

export async function addPersonReferencePhoto(
  personId,
  { photo, authorization_confirmed = false, acknowledge_warnings = false },
) {
  const formData = new FormData()
  formData.append('photo', photo)
  formData.append('authorization_confirmed', authorization_confirmed ? 'true' : 'false')
  formData.append('acknowledge_warnings', acknowledge_warnings ? 'true' : 'false')
  const res = await apiRequest(`/api/persons/${personId}/embeddings`, {
    method: 'POST',
    body: formData,
  })
  emitPersonBiometricUpdated(personId)
  return res
}

export async function removePersonReferencePhoto(personId, embeddingId, reason = 'removed') {
  const qs = reason ? `?reason=${encodeURIComponent(reason)}` : ''
  const res = await apiRequest(`/api/persons/${personId}/embeddings/${embeddingId}${qs}`, {
    method: 'DELETE',
  })
  emitPersonBiometricUpdated(personId)
  return res
}

export const getPersonImage = fetchPersonImageBlob

export async function getSystemHealth() {
  return apiRequest('/api/system/health')
}

export async function warmupEngine() {
  return apiRequest('/api/face-engine/warmup', { method: 'POST' })
}

// ============================================================
// Phase 5 Real Backend Endpoints (Video Ingestion & Processing)
// ============================================================

export async function startCameraProcessing(cameraId, payload = {}) {
  return apiRequest(`/api/cameras/${cameraId}/processing/start`, {
    method: 'POST',
    body: JSON.stringify(payload),
  })
}

export async function stopCameraProcessing(cameraId, sessionId = null) {
  const qs = sessionId ? `?session_id=${encodeURIComponent(sessionId)}` : ''
  return apiRequest(`/api/cameras/${cameraId}/processing/stop${qs}`, {
    method: 'POST',
  })
}

export async function stopProcessingSession(sessionId) {
  return apiRequest(`/api/processing/sessions/${encodeURIComponent(sessionId)}/stop`, {
    method: 'POST',
  })
}

export async function getCameraProcessingStatus(cameraId) {
  return apiRequest(`/api/cameras/${cameraId}/processing/status`)
}

export async function getAllProcessingStatus() {
  return apiRequest('/api/processing/status')
}

export async function getProcessingSessions(filters = {}) {
  const params = new URLSearchParams()
  if (filters.camera_id) params.set('camera_id', String(filters.camera_id))
  if (filters.status) params.set('status', String(filters.status))
  if (filters.active_only) params.set('active_only', 'true')
  if (filters.limit) params.set('limit', String(filters.limit))
  const qs = params.toString()
  return apiRequest(`/api/processing/sessions${qs ? `?${qs}` : ''}`)
}

export async function getProcessingSession(sessionId) {
  return apiRequest(`/api/processing/sessions/${sessionId}`)
}

export async function updateCameraProcessingSettings(cameraId, payload) {
  return apiRequest(`/api/cameras/${cameraId}/processing-settings`, {
    method: 'PATCH',
    body: JSON.stringify(payload),
  })
}

// ============================================================
// Phase 6 Real Backend Endpoints (Detections, Human Review, Matching Settings)
// ============================================================

export async function getRealDetections(filters = {}) {
  const params = new URLSearchParams()
  if (filters.q) params.set('q', String(filters.q))
  if (filters.person && filters.person !== 'all') params.set('person', String(filters.person))
  if (filters.camera_id && filters.camera_id !== 'all') params.set('camera_id', String(filters.camera_id))
  if (filters.source && filters.source !== 'all') params.set('source', String(filters.source))
  if (filters.date_from) params.set('date_from', String(filters.date_from))
  if (filters.date_to) params.set('date_to', String(filters.date_to))
  if (filters.min_score !== '' && filters.min_score !== null && filters.min_score !== undefined) {
    params.set('min_score', String(filters.min_score))
  }
  if (filters.max_score !== '' && filters.max_score !== null && filters.max_score !== undefined) {
    params.set('max_score', String(filters.max_score))
  }
  if (filters.review_status && filters.review_status !== 'all') params.set('review_status', String(filters.review_status))
  if (filters.session_id) params.set('session_id', String(filters.session_id))
  if (filters.ambiguous === true) params.set('ambiguous', 'true')
  if (filters.uncertain === true) params.set('uncertain', 'true')
  if (filters.sort) params.set('sort', String(filters.sort))
  if (filters.page) params.set('page', String(filters.page))
  if (filters.page_size) params.set('page_size', String(filters.page_size))
  const qs = params.toString()
  return apiRequest(`/api/detections${qs ? `?${qs}` : ''}`)
}

export async function getDetectionDetail(detectionId) {
  return apiRequest(`/api/detections/${detectionId}`)
}

export async function fetchDetectionEvidenceBlob(detectionId, fetchOpts = undefined) {
  const token = getStoredToken()
  const headers = new Headers()
  if (token) {
    headers.set('Authorization', `Bearer ${token}`)
  }
  const sp = new URLSearchParams()
  if (fetchOpts?.maxSide != null) {
    sp.set('max_side', String(fetchOpts.maxSide))
  }
  const suffix = sp.toString() ? `?${sp.toString()}` : ''
  const reqInit = fetchOpts?.signal ? { headers, signal: fetchOpts.signal } : { headers }
  const response = await fetch(`${API_BASE}/api/detections/${detectionId}/evidence${suffix}`, reqInit)
  if (!response.ok) {
    if (response.status === 401) {
      clearStoredAuth()
      if (unauthorizedHandler) unauthorizedHandler()
    }
    throw new ApiError(response.status, `HTTP_${response.status}`, 'Unable to load evidence image.')
  }
  return response.blob()
}

export async function reviewRealDetection(detectionId, payload) {
  return apiRequest(`/api/detections/${detectionId}/review`, {
    method: 'POST',
    body: JSON.stringify(payload),
  })
}

export async function getDetectionReviewStats(since = null) {
  const qs = since ? `?since=${encodeURIComponent(since)}` : ''
  return apiRequest(`/api/detections/review-stats${qs}`)
}

export async function getDetectionsSummary() {
  return apiRequest('/api/detections/summary')
}

export async function getMatchingSettings() {
  return apiRequest('/api/settings/matching')
}

export async function updateMatchingSettings(payload) {
  return apiRequest('/api/settings/matching', {
    method: 'PATCH',
    body: JSON.stringify(payload),
  })
}

// ============================================================
// Phase 7 Real Backend Endpoints (Camera Clock & Chronological Person Timeline)
// ============================================================

export async function updateCameraClock(cameraId, payload) {
  return apiRequest(`/api/cameras/${cameraId}/clock`, {
    method: 'PATCH',
    body: JSON.stringify(payload),
  })
}

export async function getTimelinePersons(filters = {}) {
  const params = new URLSearchParams()
  if (filters.q) params.set('q', String(filters.q))
  if (filters.case_type && filters.case_type !== 'all') params.set('case_type', String(filters.case_type))
  if (filters.status && filters.status !== 'all') params.set('status', String(filters.status))
  if (filters.with_events_only === true) params.set('with_events_only', 'true')
  const qs = params.toString()
  return apiRequest(`/api/timeline/persons${qs ? `?${qs}` : ''}`)
}

export async function getPersonTimeline(personId, filters = {}) {
  const params = new URLSearchParams()
  if (filters.status_filter) params.set('status_filter', String(filters.status_filter))
  if (filters.from_ts) params.set('from_ts', String(filters.from_ts))
  if (filters.to_ts) params.set('to_ts', String(filters.to_ts))
  if (filters.camera_id && filters.camera_id !== 'all') params.set('camera_id', String(filters.camera_id))
  const qs = params.toString()
  return apiRequest(`/api/persons/${personId}/timeline${qs ? `?${qs}` : ''}`)
}

export async function getTimelineCameras() {
  return apiRequest('/api/timeline/cameras')
}

// ============================================================
// Phase 8 Real Backend Endpoints (Storage, Retention, Erasure, Integrity, Backups)
// ============================================================

export async function getRetentionOverview() {
  return apiRequest('/api/admin/retention')
}

export async function updateRetentionPolicy(payload) {
  return apiRequest('/api/admin/retention', {
    method: 'PUT',
    body: JSON.stringify(payload),
  })
}

export async function runRetentionDryRun() {
  return apiRequest('/api/admin/retention/dry-run', { method: 'POST' })
}

export async function executeRetention(confirmPhrase) {
  return apiRequest('/api/admin/retention/execute', {
    method: 'POST',
    body: JSON.stringify({ confirm_phrase: confirmPhrase }),
  })
}

export async function getAdminStorageSummary() {
  return apiRequest('/api/admin/storage/summary')
}

export async function getIntegrityStatus() {
  return apiRequest('/api/admin/integrity')
}

export async function runIntegrityCheck(payload = { deep: false, mark_missing: false }) {
  return apiRequest('/api/admin/integrity/check', {
    method: 'POST',
    body: JSON.stringify(payload),
  })
}

export async function runDbMaintenance(payload = { checkpoint_only: false }) {
  return apiRequest('/api/admin/db/maintenance', {
    method: 'POST',
    body: JSON.stringify(payload),
  })
}

export async function getBackupInventory() {
  return apiRequest('/api/admin/backups')
}

export async function getPersonErasurePreview(personId) {
  return apiRequest(`/api/persons/${personId}/erase/preview`)
}

export async function erasePersonData(personId, payload) {
  const res = await apiRequest(`/api/persons/${personId}/erase`, {
    method: 'POST',
    body: JSON.stringify(payload),
  })
  emitPersonBiometricUpdated(personId)
  return res
}

export async function getPersonDeletePreview(personId) {
  return apiRequest(`/api/persons/${personId}/delete-preview`)
}

export async function deletePersonDemo(personId, mode = 'all') {
  const res = await apiRequest(`/api/persons/${personId}?mode=${encodeURIComponent(mode)}`, {
    method: 'DELETE',
  })
  emitPersonBiometricUpdated(personId)
  return res
}

// ============================================================
// Phase 9 Real Backend Endpoints (Dashboard, Alerts, Reports)
// ============================================================

export async function getDashboardSummary(tz = '') {
  const qs = tz ? `?tz=${encodeURIComponent(tz)}` : ''
  return apiRequest(`/api/dashboard/summary${qs}`)
}

export async function getDashboardBootstrap(params = {}) {
  const sp = new URLSearchParams()
  if (params.tz) sp.set('tz', String(params.tz))
  if (params.bucket) sp.set('bucket', String(params.bucket))
  if (params.from) sp.set('from', String(params.from))
  if (params.to) sp.set('to', String(params.to))
  if (params.group) sp.set('group', String(params.group))
  if (params.limit) sp.set('limit', String(params.limit))
  const qs = sp.toString()
  return apiRequest(`/api/dashboard/bootstrap${qs ? `?${qs}` : ''}`)
}

export async function getDashboardLatestDetections({ limit = 10, source = '' } = {}) {
  const sp = new URLSearchParams()
  sp.set('limit', String(limit))
  if (source && source !== 'all') sp.set('source', String(source))
  return apiRequest(`/api/dashboard/latest-detections?${sp.toString()}`)
}

export async function getDashboardSeries(params = {}) {
  const sp = new URLSearchParams()
  if (params.bucket) sp.set('bucket', params.bucket)
  if (params.from) sp.set('from', params.from)
  if (params.to) sp.set('to', params.to)
  if (params.tz) sp.set('tz', params.tz)
  if (params.group) sp.set('group', params.group)
  const qs = sp.toString()
  return apiRequest(`/api/dashboard/series${qs ? `?${qs}` : ''}`)
}

export async function getAlertsSummary() {
  return apiRequest('/api/alerts/summary')
}

export async function getAlerts(filters = {}) {
  const sp = new URLSearchParams()
  if (filters.alert_type && filters.alert_type !== 'all') sp.set('alert_type', filters.alert_type)
  if (filters.status && filters.status !== 'all') sp.set('status', filters.status)
  if (filters.priority && filters.priority !== 'all') sp.set('priority', filters.priority)
  if (filters.camera_id && filters.camera_id !== 'all') sp.set('camera_id', String(filters.camera_id))
  if (filters.from_ts) sp.set('from_ts', filters.from_ts)
  if (filters.to_ts) sp.set('to_ts', filters.to_ts)
  if (filters.tz) sp.set('tz', filters.tz)
  if (filters.page) sp.set('page', String(filters.page))
  if (filters.page_size) sp.set('page_size', String(filters.page_size))
  const qs = sp.toString()
  return apiRequest(`/api/alerts${qs ? `?${qs}` : ''}`)
}

export async function getAlertDetail(alertId, tz = '') {
  const qs = tz ? `?tz=${encodeURIComponent(tz)}` : ''
  return apiRequest(`/api/alerts/${alertId}${qs}`)
}

export async function acknowledgeAlert(alertId, note = null, tz = '') {
  const qs = tz ? `?tz=${encodeURIComponent(tz)}` : ''
  return apiRequest(`/api/alerts/${alertId}/acknowledge${qs}`, {
    method: 'POST',
    body: JSON.stringify({ note: note || null }),
  })
}

export async function resolveOfflineAlert(alertId, note, tz = '') {
  const qs = tz ? `?tz=${encodeURIComponent(tz)}` : ''
  return apiRequest(`/api/alerts/${alertId}/resolve${qs}`, {
    method: 'POST',
    body: JSON.stringify({ note }),
  })
}

function buildReportQuery(filters = {}) {
  const sp = new URLSearchParams()
  if (filters.person_id) sp.set('person_id', String(filters.person_id))
  if (Array.isArray(filters.camera_ids)) {
    for (const cid of filters.camera_ids) {
      if (cid) sp.append('camera_id', String(cid))
    }
  } else if (filters.camera_id && filters.camera_id !== 'all') {
    sp.append('camera_id', String(filters.camera_id))
  }
  if (filters.from) sp.set('from', String(filters.from))
  if (filters.to) sp.set('to', String(filters.to))
  if (filters.policy) sp.set('policy', String(filters.policy))
  if (filters.tz) sp.set('tz', String(filters.tz))
  if (filters.include_names) sp.set('include_names', 'true')
  const qs = sp.toString()
  return qs ? `?${qs}` : ''
}

export async function getPersonReport(filters = {}) {
  return apiRequest(`/api/reports/person${buildReportQuery(filters)}`)
}

export async function getCameraReport(filters = {}) {
  return apiRequest(`/api/reports/camera${buildReportQuery(filters)}`)
}

export async function getDateReport(filters = {}) {
  return apiRequest(`/api/reports/date${buildReportQuery(filters)}`)
}

export async function getFirstLastReport(filters = {}) {
  return apiRequest(`/api/reports/first-last${buildReportQuery(filters)}`)
}

export async function exportReport(payload) {
  const token = getStoredToken()
  const headers = new Headers({
    'Content-Type': 'application/json',
  })
  if (token) {
    headers.set('Authorization', `Bearer ${token}`)
  }
  const response = await fetch(`${API_BASE}/api/reports/export`, {
    method: 'POST',
    headers,
    body: JSON.stringify(payload),
  })
  if (!response.ok) {
    let errData = null
    try {
      errData = await response.json()
    } catch {
      errData = null
    }
    if (response.status === 401) {
      clearStoredAuth()
      if (unauthorizedHandler) unauthorizedHandler()
    }
    const errPayload = errData?.error
    throw new ApiError(
      response.status,
      errPayload?.code || `HTTP_${response.status}`,
      errPayload?.message || response.statusText || 'Report export failed.',
      errPayload?.fields || {},
    )
  }
  const cd = response.headers.get('content-disposition') || ''
  const fnMatch = /filename="?([^"]+)"?/i.exec(cd)
  const filename = fnMatch ? fnMatch[1] : `publivex_${payload.report_type}_report.${payload.format}`
  const blob = await response.blob()
  return { blob, filename }
}

export async function getReportExports({ limit = 50, offset = 0 } = {}) {
  return apiRequest(`/api/reports/exports?limit=${limit}&offset=${offset}`)
}

// Phase 10B: Demo Quick Start, Review Policy, Live Overlay & Recorded Playback
export async function getDemoStatus() {
  return apiRequest('/api/demo/status')
}

export async function startDemoQuickPhone({ sampleFps = null } = {}) {
  return apiRequest('/api/demo/quick-phone', {
    method: 'POST',
    body: JSON.stringify({ sample_fps: sampleFps }),
  })
}

export async function getReviewPolicy() {
  return apiRequest('/api/settings/review-policy')
}

export async function updateReviewPolicy(reviewPolicy) {
  return apiRequest('/api/settings/review-policy', {
    method: 'PATCH',
    body: JSON.stringify({ review_policy: reviewPolicy }),
  })
}

export async function getLiveOverlaySettings() {
  return apiRequest('/api/settings/live-overlay')
}

export async function updateLiveOverlaySettings(payload) {
  return apiRequest('/api/settings/live-overlay', {
    method: 'PATCH',
    body: JSON.stringify(payload),
  })
}

export async function reextractReferenceEmbeddings({ dryRun = false } = {}) {
  const qs = dryRun ? '?dry_run=true' : ''
  return apiRequest(`/api/settings/reextract-embeddings${qs}`, {
    method: 'POST',
  })
}

export async function acknowledgeAllAlerts({ alertType = 'all', note = null } = {}) {
  const params = new URLSearchParams()
  if (alertType && alertType !== 'all') {
    params.set('alert_type', alertType)
  }
  const suffix = params.toString() ? `?${params.toString()}` : ''
  return apiRequest(`/api/alerts/acknowledge-all${suffix}`, {
    method: 'POST',
    body: JSON.stringify(note ? { note } : {}),
  })
}

export async function fetchRecordedCameraVideoBlobUrl(cameraId) {
  const token = getStoredToken()
  const headers = new Headers()
  if (token) {
    headers.set('Authorization', `Bearer ${token}`)
  }
  const response = await fetch(`${API_BASE}/api/cameras/${cameraId}/video`, { headers })
  if (!response.ok) {
    if (response.status === 401 && unauthorizedHandler) {
      clearStoredAuth()
      unauthorizedHandler()
    }
    throw new ApiError(response.status, `HTTP_${response.status}`, 'Unable to load recorded demo video.')
  }
  const blob = await response.blob()
  return URL.createObjectURL(blob)
}

// ============================================================
// Update Pass U1 Part 5: Video Processing Library & Playback Tickets
// ============================================================

export async function getVideos() {
  return apiRequest('/api/videos')
}

export async function uploadLibraryVideo({
  file,
  title = '',
  cameraId = null,
  recordingStartedAt = null,
  recordingTimeUnknown = true,
  onProgress = null,
}) {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest()
    xhr.open('POST', `${API_BASE}/api/videos/upload`)
    const token = getStoredToken()
    if (token) {
      xhr.setRequestHeader('Authorization', `Bearer ${token}`)
    }
    xhr.upload.onprogress = (ev) => {
      if (ev.lengthComputable && typeof onProgress === 'function') {
        onProgress(Math.round((ev.loaded / ev.total) * 100))
      }
    }
    xhr.onload = () => {
      let data = null
      try {
        data = xhr.responseText ? JSON.parse(xhr.responseText) : null
      } catch {
        data = null
      }
      if (xhr.status >= 200 && xhr.status < 300) {
        resolve(data)
      } else {
        if (xhr.status === 401 && unauthorizedHandler) {
          clearStoredAuth()
          unauthorizedHandler()
        }
        const detail = data?.error || data
        reject(
          new ApiError(
            xhr.status,
            detail?.code || `HTTP_${xhr.status}`,
            detail?.message || 'Unable to upload video file.',
            detail?.fields || null,
          ),
        )
      }
    }
    xhr.onerror = () => {
      reject(new ApiError(0, 'NETWORK_ERROR', 'Network error while uploading video.'))
    }
    const form = new FormData()
    form.append('file', file)
    if (title) form.append('title', String(title))
    if (cameraId !== null && cameraId !== undefined && cameraId !== '') {
      form.append('camera_id', String(cameraId))
    }
    form.append('recording_time_unknown', recordingTimeUnknown ? 'true' : 'false')
    if (recordingStartedAt && !recordingTimeUnknown) {
      form.append('recording_started_at', String(recordingStartedAt))
    }
    xhr.send(form)
  })
}

export async function updateLibraryVideo(mediaId, payload) {
  return apiRequest(`/api/videos/${mediaId}`, {
    method: 'PATCH',
    body: JSON.stringify(payload),
  })
}

export async function deleteLibraryVideo(mediaId) {
  return apiRequest(`/api/videos/${mediaId}`, {
    method: 'DELETE',
  })
}

export async function selectVideoActiveForCamera(mediaId, cameraId) {
  return apiRequest(`/api/videos/${mediaId}/select-active`, {
    method: 'POST',
    body: JSON.stringify({ camera_id: Number(cameraId) }),
  })
}

export async function detectVideoTimeOverlay(mediaId, payload = {}, requestOptions = {}) {
  return apiRequest(`/api/videos/${mediaId}/time-overlay/detect`, {
    method: 'POST',
    body: JSON.stringify(payload),
    ...(requestOptions?.signal ? { signal: requestOptions.signal } : {}),
  })
}

export async function processLibraryVideo(mediaId, payload) {
  return apiRequest(`/api/videos/${mediaId}/process`, {
    method: 'POST',
    body: JSON.stringify(payload),
  })
}

export async function createVideoPlaybackTicket(mediaId) {
  return apiRequest(`/api/videos/${mediaId}/playback-ticket`, {
    method: 'POST',
  })
}

export async function getVideoOverlay(mediaId, sessionId = null) {
  const qs = sessionId ? `?session_id=${encodeURIComponent(sessionId)}` : ''
  return apiRequest(`/api/videos/${mediaId}/overlay${qs}`)
}

export function buildVideoStreamUrl(mediaId, ticket) {
  return `${API_BASE}/api/videos/${mediaId}/stream?ticket=${encodeURIComponent(ticket)}`
}

export async function getRecordedCameraOverlays(cameraId, sessionId = null) {
  const params = new URLSearchParams()
  if (sessionId) params.set('session_id', sessionId)
  const suffix = params.toString() ? `?${params.toString()}` : ''
  return apiRequest(`/api/cameras/${cameraId}/recorded-overlays${suffix}`)
}
