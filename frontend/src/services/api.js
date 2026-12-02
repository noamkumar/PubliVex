import { DEMO_CAMERAS } from '../data/demo/cameras'
import { DEMO_PERSONS } from '../data/demo/persons'
import { createInitialDemoDetections } from '../data/demo/detections'
import { createInitialDemoAlerts } from '../data/demo/alerts'
import { DEMO_FLOOR_PLANS } from '../data/demo/floorPlans'
import { DEMO_AUDIT_LOGS, DEMO_SETTINGS, DEMO_USERS } from '../data/demo/users'
import { MAX_MONITORED_CAMERAS } from '../utils/validators'
import { buildChronologicalTimeline } from '../utils/timeline'

const API_BASE = (import.meta.env?.VITE_API_BASE_URL || '').replace(/\/+$/, '')
const TOKEN_STORAGE_KEY = 'publivex_access_token'
const USER_STORAGE_KEY = 'publivex_user'

let unauthorizedHandler = null
let simulateError = false
let simulatedDelayMs = typeof import.meta !== 'undefined' && import.meta.env?.MODE === 'test' ? 10 : 60

let state = createFreshState()

export class ApiError extends Error {
  constructor(status, code, message, fields = {}) {
    super(message)
    this.name = 'ApiError'
    this.status = status
    this.code = code
    this.fields = fields || {}
  }
}

export function setUnauthorizedHandler(fn) {
  unauthorizedHandler = fn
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
  if (simulateError) {
    throw new ApiError(500, 'SIMULATED_ERROR', 'Simulated error toggle is active. Turn off Error Sim to retry.')
  }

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
    throw new ApiError(
      response.status,
      errPayload?.code || `HTTP_${response.status}`,
      errPayload?.message || response.statusText || 'Request failed.',
      errPayload?.fields || {},
    )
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
  clearStoredAuth()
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
  if (filters.source_mode && filters.source_mode !== 'all') params.set('source_mode', filters.source_mode)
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

export async function uploadCameraSource(cameraId, file, onProgress = null) {
  if (simulateError) {
    throw new ApiError(500, 'SIMULATED_ERROR', 'Simulated error toggle is active. Turn off Error Sim to retry.')
  }

  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest()
    xhr.open('POST', `${API_BASE}/api/cameras/${cameraId}/source-upload`)

    const token = getStoredToken()
    if (token) {
      xhr.setRequestHeader('Authorization', `Bearer ${token}`)
    }

    if (xhr.upload && typeof onProgress === 'function') {
      xhr.upload.onprogress = (evt) => {
        if (evt.lengthComputable && evt.total > 0) {
          onProgress(Math.round((evt.loaded / evt.total) * 100))
        }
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
        if (typeof onProgress === 'function') onProgress(100)
        resolve(data)
        return
      }
      if (xhr.status === 401) {
        clearStoredAuth()
        if (unauthorizedHandler) unauthorizedHandler()
      }
      const err = data?.error
      reject(
        new ApiError(
          xhr.status,
          err?.code || `HTTP_${xhr.status}`,
          err?.message || 'Upload failed.',
          err?.fields || {},
        ),
      )
    }

    xhr.onerror = () => {
      reject(new ApiError(0, 'NETWORK_ERROR', 'Network error while uploading video file.'))
    }

    const formData = new FormData()
    formData.append('file', file)
    xhr.send(formData)
  })
}

// ============================================================
// Phase 1 Demo Store (Detections, Faces, Alerts, Tracking, Reports, Settings)
// ============================================================

function createFreshState() {
  const detections = createInitialDemoDetections()
  const alerts = createInitialDemoAlerts(detections)
  return {
    demoCameras: DEMO_CAMERAS.map((c) => ({ ...c })),
    persons: DEMO_PERSONS.map((p) => ({ ...p })),
    detections: detections.map((d) => ({ ...d })),
    alerts: alerts.map((a) => ({ ...a })),
    floorPlans: DEMO_FLOOR_PLANS.map((fp) => ({ ...fp, zones: fp.zones.map((z) => ({ ...z })) })),
    users: DEMO_USERS.map((u) => ({ ...u })),
    settings: { ...DEMO_SETTINGS },
    auditLogs: DEMO_AUDIT_LOGS.map((l) => ({ ...l })),
  }
}

export function resetDemoData() {
  simulateError = false
  state = createFreshState()
}

export function getSimulateError() {
  return simulateError
}

export function setSimulateError(enabled) {
  simulateError = Boolean(enabled)
}

export function setSimulatedDelay(ms) {
  simulatedDelayMs = Math.max(0, Number(ms) || 0)
}

async function runMockRequest(fn) {
  if (simulatedDelayMs > 0) {
    await new Promise((resolve) => setTimeout(resolve, simulatedDelayMs))
  }
  if (simulateError) {
    throw new Error('Simulated demo service error is active (dev toggle). Disable error simulation to continue.')
  }
  return fn()
}

function appendAuditLog(actor, action, target, details) {
  const entry = {
    id: `AUD-${9000 + state.auditLogs.length + 1}`,
    timestamp: new Date().toISOString(),
    actor: actor || 'system',
    action,
    target,
    details,
  }
  state.auditLogs = [entry, ...state.auditLogs]
  return entry
}

function sanitizeUser(user) {
  return {
    id: user.id,
    username: user.username,
    displayName: user.displayName,
    role: user.role,
    active: user.active,
    created_at: user.created_at,
  }
}

export async function getDemoCameras() {
  return runMockRequest(() => state.demoCameras.map((c) => ({ ...c })))
}

export async function getDashboardSummary() {
  return runMockRequest(() => {
    const now = Date.now()
    const fifteenMinAgo = now - 15 * 60 * 1000

    const activePersons = state.persons.filter((p) => p.active).length
    const detectionsLast15Min = state.detections.filter(
      (d) => new Date(d.detected_at).getTime() >= fifteenMinAgo,
    ).length
    const totalDetections = state.detections.length
    const pendingReviews = state.detections.filter((d) => d.review_status === 'pending').length

    const detectionsPerCamera = state.demoCameras.map((cam) => ({
      camera_id: cam.camera_id,
      camera_name: cam.camera_name,
      detections: state.detections.filter((d) => d.camera_id === cam.camera_id).length,
    }))

    const bucketHours = [12, 8, 5, 3, 1, 0]
    const detectionsOverTime = bucketHours.map((hrsAgo, idx) => {
      const upper = now - hrsAgo * 3600 * 1000
      const lower = idx === 0 ? 0 : now - bucketHours[idx - 1] * 3600 * 1000
      const label = hrsAgo === 0 ? 'Now (15m-1h)' : `-${hrsAgo}h`
      const count = state.detections.filter((d) => {
        const ts = new Date(d.detected_at).getTime()
        return idx === 0 ? ts <= upper : ts > lower && ts <= upper
      }).length
      return { time: label, detections: count }
    })

    const latestActivity = [...state.detections]
      .sort((a, b) => new Date(b.detected_at) - new Date(a.detected_at))
      .slice(0, 6)

    const recentAlerts = [...state.alerts]
      .sort((a, b) => new Date(b.created_at) - new Date(a.created_at))
      .slice(0, 5)

    return {
      cards: {
        registeredFaces: activePersons,
        totalPersons: state.persons.length,
        detectionsLast15Min,
        totalDetections,
        pendingReviews,
        maxCameras: MAX_MONITORED_CAMERAS,
      },
      detectionsPerCamera,
      detectionsOverTime,
      latestActivity,
      recentAlerts,
    }
  })
}

export async function getDemoPersons(filters = {}) {
  return runMockRequest(() => {
    const search = String(filters.search || '').trim().toLowerCase()
    const status = filters.status || 'all'
    const caseType = filters.caseType || 'all'

    return state.persons
      .filter((person) => {
        if (status === 'active' && !person.active) return false
        if (status === 'inactive' && person.active) return false
        if (caseType !== 'all' && person.case_type !== caseType) return false
        if (search) {
          const matchesName = person.name.toLowerCase().includes(search)
          const matchesRef = person.reference_id.toLowerCase().includes(search)
          if (!matchesName && !matchesRef) return false
        }
        return true
      })
      .map((p) => ({ ...p }))
  })
}

function applyDetectionFilters(detections, filters = {}) {
  const { personId = 'all', cameraId = 'all', dateFrom = '', dateTo = '', minScore = '', maxScore = '', reviewStatus = 'all' } = filters
  const minVal = minScore === '' || minScore === null || minScore === undefined ? null : Number(minScore)
  const maxVal = maxScore === '' || maxScore === null || maxScore === undefined ? null : Number(maxScore)
  const fromMs = dateFrom ? new Date(`${dateFrom}T00:00:00`).getTime() : null
  const toMs = dateTo ? new Date(`${dateTo}T23:59:59.999`).getTime() : null

  return detections.filter((det) => {
    if (personId && personId !== 'all' && det.person_id !== personId && det.person_reference_id !== personId) return false
    if (cameraId && cameraId !== 'all' && det.camera_id !== cameraId) return false
    if (reviewStatus && reviewStatus !== 'all' && det.review_status !== reviewStatus) return false
    if (minVal !== null && !Number.isNaN(minVal) && det.demo_score < minVal) return false
    if (maxVal !== null && !Number.isNaN(maxVal) && det.demo_score > maxVal) return false
    const detMs = new Date(det.detected_at).getTime()
    if (fromMs !== null && !Number.isNaN(fromMs) && detMs < fromMs) return false
    if (toMs !== null && !Number.isNaN(toMs) && detMs > toMs) return false
    return true
  })
}

export async function getDetections(filters = {}) {
  return runMockRequest(() => {
    const filtered = applyDetectionFilters(state.detections, filters).sort(
      (a, b) => new Date(b.detected_at) - new Date(a.detected_at),
    )

    const byPerson = new Map()
    for (const det of filtered) {
      const existing = byPerson.get(det.person_id)
      const ts = new Date(det.detected_at).getTime()
      if (!existing) {
        byPerson.set(det.person_id, {
          person_id: det.person_id,
          person_reference_id: det.person_reference_id,
          person_name: det.person_name,
          firstDetection: det,
          latestDetection: det,
          totalCount: 1,
        })
      } else {
        existing.totalCount += 1
        if (ts < new Date(existing.firstDetection.detected_at).getTime()) {
          existing.firstDetection = det
        }
        if (ts > new Date(existing.latestDetection.detected_at).getTime()) {
          existing.latestDetection = det
        }
      }
    }

    return {
      detections: filtered.map((d) => ({ ...d })),
      personBounds: Array.from(byPerson.values()),
    }
  })
}

export async function reviewDetection(detectionId, decision, reason = '', actor = 'operator') {
  return runMockRequest(() => {
    const idx = state.detections.findIndex((d) => d.id === detectionId)
    if (idx === -1) {
      throw new Error('Detection record not found.')
    }
    const updated = {
      ...state.detections[idx],
      review_status: decision,
      review_reason: String(reason || '').trim(),
      reviewed_by: actor,
      reviewed_at: new Date().toISOString(),
    }
    state.detections[idx] = updated

    state.alerts = state.alerts.map((a) =>
      a.detection_id === detectionId
        ? {
            ...a,
            acknowledged: true,
            acknowledged_by: a.acknowledged_by || actor,
            verification_status: decision,
            verification_reason: updated.review_reason,
          }
        : a,
    )

    appendAuditLog(
      actor,
      `DETECTION_${decision.toUpperCase()}`,
      detectionId,
      `Marked detection for ${updated.person_reference_id} at ${updated.camera_id} as ${decision}.`,
    )
    return { ...updated }
  })
}

export async function getTimeline(personId) {
  return runMockRequest(() => {
    const targetPerson = state.persons.find((p) => p.id === personId || p.reference_id === personId) || state.persons[0]
    const personEvents = targetPerson ? state.detections.filter((d) => d.person_id === targetPerson.id) : []

    const timeline = buildChronologicalTimeline(personEvents)
    return {
      person: targetPerson ? { ...targetPerson } : null,
      events: personEvents.map((e) => ({ ...e })),
      timeline,
      floorPlans: state.floorPlans.map((fp) => ({ ...fp, zones: fp.zones.map((z) => ({ ...z })) })),
      cameras: state.demoCameras.map((c) => ({ ...c })),
    }
  })
}

export async function getFloorPlans() {
  return runMockRequest(() => state.floorPlans.map((fp) => ({ ...fp, zones: fp.zones.map((z) => ({ ...z })) })))
}

export async function getAlerts(tab = 'all') {
  return runMockRequest(() => {
    const sorted = [...state.alerts].sort((a, b) => new Date(b.created_at) - new Date(a.created_at))
    if (tab === 'potential_match' || tab === 'camera_disconnected') {
      return sorted.filter((a) => a.type === tab).map((a) => ({ ...a }))
    }
    return sorted.map((a) => ({ ...a }))
  })
}

export async function acknowledgeAlert(alertId, actor = 'operator') {
  return runMockRequest(() => {
    const idx = state.alerts.findIndex((a) => a.id === alertId)
    if (idx === -1) {
      throw new Error('Alert not found.')
    }
    const updated = {
      ...state.alerts[idx],
      acknowledged: true,
      acknowledged_by: actor,
    }
    state.alerts[idx] = updated
    appendAuditLog(actor, 'ALERT_ACKNOWLEDGED', alertId, `Acknowledged alert "${updated.title}".`)
    return { ...updated }
  })
}

export async function reviewAlert(alertId, decision, reason = '', actor = 'operator') {
  return runMockRequest(() => {
    const idx = state.alerts.findIndex((a) => a.id === alertId)
    if (idx === -1) {
      throw new Error('Alert not found.')
    }
    if (decision === 'rejected' && !String(reason || '').trim()) {
      throw new Error('A reason is required when rejecting a potential match.')
    }

    const updated = {
      ...state.alerts[idx],
      acknowledged: true,
      acknowledged_by: state.alerts[idx].acknowledged_by || actor,
      verification_status: decision,
      verification_reason: String(reason || '').trim(),
    }
    state.alerts[idx] = updated

    if (updated.detection_id) {
      state.detections = state.detections.map((d) =>
        d.id === updated.detection_id
          ? {
              ...d,
              review_status: decision,
              review_reason: updated.verification_reason,
              reviewed_by: actor,
              reviewed_at: new Date().toISOString(),
            }
          : d,
      )
    }

    appendAuditLog(
      actor,
      `ALERT_${decision.toUpperCase()}`,
      alertId,
      `Marked alert "${updated.title}" as ${decision}${updated.verification_reason ? ` (${updated.verification_reason})` : ''}.`,
    )
    return { ...updated }
  })
}

export async function getReportData(filters = {}) {
  return runMockRequest(() => {
    const filtered = applyDetectionFilters(state.detections, filters)
    const grouped = new Map()

    for (const det of filtered) {
      const entry = grouped.get(det.person_id) || {
        person_id: det.person_id,
        reference_id: det.person_reference_id,
        person_name: det.person_name,
        case_type: det.case_type,
        total_detections: 0,
        first_detection_at: det.detected_at,
        first_camera_id: det.camera_id,
        latest_detection_at: det.detected_at,
        latest_camera_id: det.camera_id,
        verified_count: 0,
        pending_count: 0,
        rejected_count: 0,
      }

      entry.total_detections += 1
      if (new Date(det.detected_at) < new Date(entry.first_detection_at)) {
        entry.first_detection_at = det.detected_at
        entry.first_camera_id = det.camera_id
      }
      if (new Date(det.detected_at) > new Date(entry.latest_detection_at)) {
        entry.latest_detection_at = det.detected_at
        entry.latest_camera_id = det.camera_id
      }

      if (det.review_status === 'verified') entry.verified_count += 1
      else if (det.review_status === 'rejected') entry.rejected_count += 1
      else entry.pending_count += 1

      grouped.set(det.person_id, entry)
    }

    const rows = Array.from(grouped.values()).sort((a, b) => a.reference_id.localeCompare(b.reference_id))
    const uniqueCameras = new Set(filtered.map((d) => d.camera_id))

    return {
      summary: {
        totalEvents: filtered.length,
        uniquePersons: rows.length,
        verifiedMatches: filtered.filter((d) => d.review_status === 'verified').length,
        pendingReviews: filtered.filter((d) => d.review_status === 'pending').length,
        rejectedMatches: filtered.filter((d) => d.review_status === 'rejected').length,
        camerasInvolved: uniqueCameras.size,
      },
      rows,
    }
  })
}

export async function getSettings() {
  return runMockRequest(() => ({
    settings: { ...state.settings },
    users: state.users.map(sanitizeUser),
  }))
}

export async function saveSettings(payload, actor = 'admin') {
  return runMockRequest(() => {
    const next = {
      ...state.settings,
      detection_threshold: Number(payload.detection_threshold),
      data_retention_days: Number(payload.data_retention_days),
      updated_at: new Date().toISOString(),
      updated_by: actor,
    }
    state.settings = next
    appendAuditLog(
      actor,
      'SETTINGS_UPDATED',
      'System Policy',
      `Updated demo threshold to ${next.detection_threshold.toFixed(2)} and retention to ${next.data_retention_days} days.`,
    )
    return { ...next }
  })
}

export async function saveUser(payload, editingUserId = null, actor = 'admin') {
  return runMockRequest(() => {
    const username = String(payload.username || '').trim()
    if (editingUserId) {
      const idx = state.users.findIndex((u) => u.id === editingUserId)
      if (idx === -1) throw new Error('User not found.')
      const updated = {
        ...state.users[idx],
        username,
        displayName: String(payload.displayName || '').trim(),
        role: payload.role,
        password: payload.password ? payload.password : state.users[idx].password,
      }
      state.users[idx] = updated
      appendAuditLog(actor, 'USER_UPDATED', updated.username, `Updated demo user (${updated.role}).`)
      return sanitizeUser(updated)
    }

    if (state.users.some((u) => u.username.toLowerCase() === username.toLowerCase())) {
      throw new Error(`Username "${username}" already exists.`)
    }
    const created = {
      id: `user-${state.users.length + 1}`,
      username,
      password: payload.password,
      displayName: String(payload.displayName || '').trim(),
      role: payload.role,
      active: true,
      created_at: new Date().toISOString(),
    }
    state.users = [...state.users, created]
    appendAuditLog(actor, 'USER_CREATED', created.username, `Created demo user with role "${created.role}".`)
    return sanitizeUser(created)
  })
}

export async function setUserActive(userId, active, actor = 'admin') {
  return runMockRequest(() => {
    const idx = state.users.findIndex((u) => u.id === userId)
    if (idx === -1) throw new Error('User not found.')
    const updated = {
      ...state.users[idx],
      active: Boolean(active),
    }
    state.users[idx] = updated
    appendAuditLog(
      actor,
      active ? 'USER_REACTIVATED' : 'USER_DEACTIVATED',
      updated.username,
      `${active ? 'Reactivated' : 'Deactivated'} demo user "${updated.username}".`,
    )
    return sanitizeUser(updated)
  })
}

export async function getAuditLogs() {
  return runMockRequest(() => state.auditLogs.map((l) => ({ ...l })))
}

// ============================================================
// Phase 3 Real Backend Endpoints (Mobile WebRTC, Assignments, WS Tickets)
// ============================================================

export async function getUsers() {
  return apiRequest('/api/users')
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
  return apiRequest(`/api/persons/${personId}/enroll`, {
    method: 'POST',
    body: formData,
  })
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
  if (active) {
    return apiRequest(`/api/persons/${personId}/reactivate`, { method: 'POST' })
  }
  return apiRequest(`/api/persons/${personId}/deactivate`, {
    method: 'POST',
    body: JSON.stringify({ reason }),
  })
}

export async function fetchPersonImageBlob(personId, variant = 'thumbnail') {
  if (simulateError) {
    throw new ApiError(500, 'SIMULATED_ERROR', 'Simulated error toggle is active.')
  }
  const path = variant === 'reference' ? `/api/persons/${personId}/reference-image` : `/api/persons/${personId}/thumbnail`
  const token = getStoredToken()
  const headers = new Headers()
  if (token) {
    headers.set('Authorization', `Bearer ${token}`)
  }
  const response = await fetch(`${API_BASE}${path}`, { headers })
  if (!response.ok) {
    if (response.status === 401) {
      clearStoredAuth()
      if (unauthorizedHandler) unauthorizedHandler()
    }
    throw new ApiError(response.status, `HTTP_${response.status}`, 'Unable to load biometric image.')
  }
  return response.blob()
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

export async function stopCameraProcessing(cameraId) {
  return apiRequest(`/api/cameras/${cameraId}/processing/stop`, {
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

export async function fetchDetectionEvidenceBlob(detectionId) {
  if (simulateError) {
    throw new ApiError(500, 'SIMULATED_ERROR', 'Simulated error toggle is active.')
  }
  const token = getStoredToken()
  const headers = new Headers()
  if (token) {
    headers.set('Authorization', `Bearer ${token}`)
  }
  const response = await fetch(`${API_BASE}/api/detections/${detectionId}/evidence`, { headers })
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
  return apiRequest(`/api/persons/${personId}/erase`, {
    method: 'POST',
    body: JSON.stringify(payload),
  })
}
