import { useCallback, useMemo, useState } from 'react'
import {
  Activity,
  Building2,
  Camera,
  CheckCircle2,
  Clock,
  Copy,
  Eye,
  Loader2,
  Pencil,
  Plus,
  Power,
  StopCircle,
  Users,
  X,
} from 'lucide-react'
import { DataTable } from '../components/DataTable'
import { ErrorState } from '../components/ErrorState'
import { FacilitiesManager } from '../components/FacilitiesManager'
import { FilterBar } from '../components/FilterBar'
import { FormField } from '../components/FormField'
import { LoadingSpinner } from '../components/LoadingSpinner'
import { MobileOperatorsDialog } from '../components/MobileOperatorsDialog'
import { StatusBadge } from '../components/StatusBadge'
import { useAsyncData } from '../hooks/useAsyncData'
import { useStreamStatus } from '../hooks/useStreamStatus'
import { useToast } from '../hooks/useToast'
import {
  getCameras,
  getFacilities,
  releaseCameraStream,
  saveCamera,
  setCameraEnabled,
  testCamera,
  updateCameraClock,
  deleteCamera,
  eraseCamera,
  getCameraDeletePreview,
} from '../services/api'
import { formatDateTime, formatRelativeTime } from '../utils/formatters'
import { suggestNextCameraCode, validateCameraForm } from '../utils/validators'

function buildFacilityHierarchyHelpers(facility) {
  if (!facility) return { levels: [], byId: {} }

  const byId = {}
  const walkAll = (nodes) => {
    for (const node of nodes) {
      byId[node.id] = node
      if (node.children?.length) walkAll(node.children)
    }
  }
  walkAll(facility.locations || [])

  const levels = []
  for (const root of facility.locations || []) {
    if (!root.is_active) continue
    if (root.location_type === 'building' && root.children?.some((c) => c.is_active)) {
      for (const floor of root.children) {
        if (!floor.is_active) continue
        levels.push({
          id: floor.id,
          label: `${root.name} > ${floor.name}`,
          node: floor,
        })
      }
    } else {
      levels.push({
        id: root.id,
        label: root.name,
        node: root,
      })
    }
  }
  return { levels, byId }
}

function getAreasForLevel(levelNode) {
  if (!levelNode) return []
  const descendants = []
  const collect = (nodes, prefix = '') => {
    for (const child of nodes) {
      if (!child.is_active) continue
      const label = prefix ? `${prefix} > ${child.name}` : child.name
      descendants.push({ id: child.id, label: `${label} (${child.location_type})`, node: child })
      if (child.children?.length) {
        collect(child.children, label)
      }
    }
  }
  collect(levelNode.children || [])
  if (descendants.length === 0) {
    return [{ id: levelNode.id, label: `${levelNode.name} (${levelNode.location_type})`, node: levelNode }]
  }
  return descendants
}

function findLevelForLocation(levels, targetLocationId) {
  if (!targetLocationId) return levels[0]?.id || ''
  for (const lvl of levels) {
    if (lvl.id === targetLocationId) return lvl.id
    const areas = getAreasForLevel(lvl.node)
    if (areas.some((a) => a.id === targetLocationId)) {
      return lvl.id
    }
  }
  return levels[0]?.id || ''
}

function createInitialForm(facilities, cameras) {
  const firstFac = facilities?.[0] || null
  const { levels } = buildFacilityHierarchyHelpers(firstFac)
  const firstLevel = levels[0] || null
  const areas = getAreasForLevel(firstLevel?.node)
  return {
    name: '',
    camera_code: suggestNextCameraCode(cameras),
    source_type: 'CCTV',
    facility_id: firstFac ? String(firstFac.id) : '',
    level_id: firstLevel ? String(firstLevel.id) : '',
    location_id: areas[0] ? String(areas[0].id) : '',
    is_enabled: true,
    protocol: 'RTSP',
    stream_url: '',
    host: '',
    port: '80',
    username: '',
    password: '',
    clear_stream: false,
    sample_fps: '',
    max_frame_side: '',
    clock_offset_seconds: '0',
    clock_note: '',
  }
}

export function CameraManagementPage() {
  const { addToast } = useToast()

  const [activeTab, setActiveTab] = useState('cameras')
  const [filters, setFilters] = useState({
    q: '',
    status: 'all',
    source_type: 'all',
    facility_id: 'all',
  })

  const fetcher = useCallback(async () => {
    const [cameras, facilities] = await Promise.all([getCameras(filters), getFacilities()])
    return { cameras, facilities }
  }, [filters])

  const { data, loading, error, reload } = useAsyncData(fetcher)

  const [editingCamera, setEditingCamera] = useState(null)
  const [formDraft, setFormDraft] = useState(null)
  const [touched, setTouched] = useState({})
  const [serverFieldErrors, setServerFieldErrors] = useState({})
  const [activeLimitError, setActiveLimitError] = useState('')
  const [saving, setSaving] = useState(false)

  const [testingCameraId, setTestingCameraId] = useState(null)
  const [testResult, setTestResult] = useState(null)
  const [operatorsCamera, setOperatorsCamera] = useState(null)
  const [releasingCameraId, setReleasingCameraId] = useState(null)
  const [clockCamera, setClockCamera] = useState(null)
  const [clockOffsetDraft, setClockOffsetDraft] = useState('0')
  const [clockNoteDraft, setClockNoteDraft] = useState('')
  const [clockError, setClockError] = useState('')
  const [clockSaving, setClockSaving] = useState(false)

  const [deleteTarget, setDeleteTarget] = useState(null)
  const [deletePreview, setDeletePreview] = useState(null)
  const [deletePreviewLoading, setDeletePreviewLoading] = useState(false)
  const [deletePreviewError, setDeletePreviewError] = useState('')
  const [permanentErase, setPermanentErase] = useState(false)
  const [eraseConfirmCode, setEraseConfirmCode] = useState('')
  const [eraseReasonCategory, setEraseReasonCategory] = useState('admin_request')
  const [eraseReason, setEraseReason] = useState('')
  const [deleteSubmitting, setDeleteSubmitting] = useState(false)
  const [deleteSubmitError, setDeleteSubmitError] = useState('')

  const { streamStates } = useStreamStatus(true)
  const cameraList = useMemo(() => {
    const raw = data?.cameras || []
    return raw.map((cam) => {
      const live = streamStates[cam.id]
      if (!live) return cam
      return {
        ...cam,
        status: live.status || cam.status,
        stream: live.stream || cam.stream,
        processing: live.processing || cam.processing,
      }
    })
  }, [data?.cameras, streamStates])
  const facilities = useMemo(() => data?.facilities || [], [data?.facilities])

  const form = useMemo(
    () => formDraft ?? createInitialForm(facilities, cameraList),
    [formDraft, facilities, cameraList],
  )

  const selectedFacility = facilities.find((f) => String(f.id) === String(form.facility_id)) || null
  const { levels, byId: locationById } = useMemo(
    () => buildFacilityHierarchyHelpers(selectedFacility),
    [selectedFacility],
  )
  const selectedLevel = levels.find((l) => String(l.id) === String(form.level_id)) || levels[0] || null
  const areaOptions = useMemo(() => getAreasForLevel(selectedLevel?.node), [selectedLevel])
  const selectedLocationNode = locationById[Number(form.location_id)] || null

  const clientErrors = validateCameraForm(form, Boolean(editingCamera))
  const combinedErrors = { ...clientErrors, ...serverFieldErrors }
  const isValid = Object.keys(clientErrors).length === 0

  const updateForm = (patch) => {
    setFormDraft((prev) => ({ ...(prev ?? form), ...patch }))
  }

  const handleFacilityChange = (nextFacId) => {
    const fac = facilities.find((f) => String(f.id) === String(nextFacId)) || null
    const { levels: nextLevels } = buildFacilityHierarchyHelpers(fac)
    const firstLevel = nextLevels[0] || null
    const nextAreas = getAreasForLevel(firstLevel?.node)
    setTouched((p) => ({ ...p, facility_id: true, location_id: true }))
    setServerFieldErrors((p) => ({ ...p, facility_id: '', location_id: '' }))
    updateForm({
      facility_id: nextFacId,
      level_id: firstLevel ? String(firstLevel.id) : '',
      location_id: nextAreas[0] ? String(nextAreas[0].id) : '',
    })
  }

  const handleLevelChange = (nextLevelId) => {
    const lvl = levels.find((l) => String(l.id) === String(nextLevelId)) || null
    const nextAreas = getAreasForLevel(lvl?.node)
    setTouched((p) => ({ ...p, location_id: true }))
    setServerFieldErrors((p) => ({ ...p, location_id: '' }))
    updateForm({
      level_id: nextLevelId,
      location_id: nextAreas[0] ? String(nextAreas[0].id) : '',
    })
  }

  const startEdit = (cam) => {
    const fac = facilities.find((f) => f.id === cam.facility.id) || null
    const { levels: facLevels } = buildFacilityHierarchyHelpers(fac)
    const levelId = findLevelForLocation(facLevels, cam.location.id)
    setEditingCamera(cam)
    setTouched({})
    setServerFieldErrors({})
    setActiveLimitError('')
    setFormDraft({
      name: cam.name,
      camera_code: cam.camera_id,
      source_type: cam.source_type,
      facility_id: String(cam.facility.id),
      level_id: String(levelId),
      location_id: String(cam.location.id),
      is_enabled: cam.is_enabled,
      protocol: cam.source?.protocol === 'ONVIF' ? 'ONVIF' : 'RTSP',
      stream_url: cam.source?.protocol === 'RTSP' ? cam.source.masked_url || '' : '',
      host: cam.source?.protocol === 'ONVIF' ? (cam.source.masked_url || '').replace(/^onvif:\/\//, '').split(':')[0] || '' : '',
      port: cam.source?.protocol === 'ONVIF' ? (cam.source.masked_url || '').split(':')[2] || '80' : '80',
      username: '',
      password: '',
      clear_stream: false,
      sample_fps: cam.source?.sample_fps ?? '',
      max_frame_side: cam.source?.max_frame_side ?? '',
      clock_offset_seconds: String(cam.clock_offset_seconds ?? 0),
      clock_note: cam.clock_note || '',
    })
  }

  const resetForm = () => {
    setEditingCamera(null)
    setFormDraft(null)
    setTouched({})
    setServerFieldErrors({})
    setActiveLimitError('')
  }

  const buildPayload = (overrideEnabled = null) => {
    const enabledVal = overrideEnabled !== null ? overrideEnabled : Boolean(form.is_enabled)
    const base = {
      name: form.name.trim(),
      source_type: form.source_type,
      facility_id: Number(form.facility_id),
      location_id: Number(form.location_id),
      is_enabled: enabledVal,
    }
    if (!editingCamera) {
      base.camera_code = form.camera_code.trim().toUpperCase()
    }
    if (form.source_type === 'CCTV') {
      const protocol = form.protocol || 'RTSP'
      const trimmedUrl = (form.stream_url || '').trim()
      const trimmedHost = (form.host || '').trim()
      const wantsClear = Boolean(
        editingCamera &&
          editingCamera.has_live_stream &&
          (form.clear_stream || (protocol === 'RTSP' && !trimmedUrl) || (protocol === 'ONVIF' && !trimmedHost)),
      )
      if (wantsClear) {
        base.clear_stream = true
      } else if (protocol === 'RTSP' && trimmedUrl) {
        base.protocol = 'RTSP'
        base.stream_url = trimmedUrl
        if (form.username.trim()) base.username = form.username.trim()
        if (form.password) base.password = form.password
      } else if (protocol === 'ONVIF' && trimmedHost) {
        base.protocol = 'ONVIF'
        base.host = trimmedHost
        base.port = Number(form.port || 80)
        if (form.username.trim()) base.username = form.username.trim()
        if (form.password) base.password = form.password
      }
    }
    base.sample_fps = form.sample_fps === '' || form.sample_fps === null ? null : Number(form.sample_fps)
    base.max_frame_side =
      form.max_frame_side === '' || form.max_frame_side === null ? null : Number(form.max_frame_side)
    base.clock_offset_seconds =
      form.clock_offset_seconds === '' || form.clock_offset_seconds === null ? 0 : Number(form.clock_offset_seconds)
    base.clock_note = (form.clock_note || '').trim() || null
    return base
  }

  const submitCamera = async (overrideEnabled = null) => {
    setServerFieldErrors({})
    setActiveLimitError('')
    setSaving(true)
    try {
      const saved = await saveCamera(buildPayload(overrideEnabled), editingCamera?.id ?? null)
      addToast(`${editingCamera ? 'Updated' : 'Registered'} camera ${saved.camera_id}.`, 'success')
      resetForm()
      reload()
    } catch (err) {
      if (err?.code === 'ACTIVE_SOURCE_LIMIT') {
        setActiveLimitError(err.message)
      } else if (err?.fields && Object.keys(err.fields).length > 0) {
        setServerFieldErrors(err.fields)
      }
      addToast(err?.message || 'Unable to save camera.', 'error')
    } finally {
      setSaving(false)
    }
  }

  const handleSubmit = async (e) => {
    e.preventDefault()
    setTouched({
      name: true,
      camera_code: true,
      facility_id: true,
      location_id: true,
      stream_url: true,
      host: true,
      port: true,
    })
    if (!isValid) return
    await submitCamera()
  }

  const handleToggleEnabled = async (cam) => {
    try {
      await setCameraEnabled(cam.id, !cam.is_enabled)
      addToast(`${cam.is_enabled ? 'Disabled' : 'Enabled'} ${cam.camera_id}.`, 'success')
      reload()
    } catch (err) {
      addToast(err?.message || 'Unable to update camera state.', 'error')
    }
  }

  const handleReleaseStream = async (cam) => {
    setReleasingCameraId(cam.id)
    try {
      const res = await releaseCameraStream(cam.id)
      addToast(res?.message || `Released mobile stream for ${cam.camera_id}.`, 'info')
      reload()
    } catch (err) {
      addToast(err?.message || 'Unable to release active stream.', 'error')
    } finally {
      setReleasingCameraId(null)
    }
  }

  const openClockModal = (cam) => {
    setClockCamera(cam)
    setClockOffsetDraft(String(cam.clock_offset_seconds ?? 0))
    setClockNoteDraft(cam.clock_note || '')
    setClockError('')
  }

  const handleSaveClock = async (e) => {
    e.preventDefault()
    if (!clockCamera) return
    const offsetNum = Number(clockOffsetDraft)
    if (!Number.isInteger(offsetNum) || offsetNum < -86400 || offsetNum > 86400) {
      setClockError('Clock offset must be a whole number of seconds between -86400 and 86400.')
      return
    }
    setClockError('')
    setClockSaving(true)
    try {
      const updated = await updateCameraClock(clockCamera.id, {
        clock_offset_seconds: offsetNum,
        clock_note: clockNoteDraft.trim() || null,
      })
      addToast(
        `Updated clock offset for ${updated.camera_id} (${updated.clock_offset_seconds >= 0 ? '+' : ''}${updated.clock_offset_seconds}s).`,
        'success',
      )
      setClockCamera(null)
      reload()
    } catch (err) {
      setClockError(err?.message || 'Unable to update camera clock offset.')
    } finally {
      setClockSaving(false)
    }
  }

  const handleRunTest = async (cam) => {
    if (!cam.is_enabled) return
    setTestingCameraId(cam.id)
    try {
      const result = await testCamera(cam.id)
      setTestResult({ camera_id: cam.camera_id, ...result })
      if (editingCamera && editingCamera.id === cam.id) {
        setEditingCamera((prev) =>
          prev
            ? {
                ...prev,
                status: result.status,
                last_tested_at: result.tested_at,
                last_test_message: result.message,
              }
            : prev,
        )
      }
      addToast(`Test finished for ${cam.camera_id}: ${result.status}`, result.status === 'online' ? 'success' : 'info')
      reload()
    } catch (err) {
      addToast(err?.message || 'Connectivity test failed.', 'error')
    } finally {
      setTestingCameraId(null)
    }
  }

  const openDeleteModal = async (cam) => {
    setDeleteTarget(cam)
    setDeletePreview(null)
    setDeletePreviewError('')
    setDeletePreviewLoading(true)
    setPermanentErase(false)
    setEraseConfirmCode('')
    setEraseReasonCategory('request')
    setEraseReason('')
    setDeleteSubmitError('')
    try {
      const preview = await getCameraDeletePreview(cam.id)
      setDeletePreview(preview)
    } catch (err) {
      setDeletePreviewError(err?.message || 'Unable to load camera deletion impact summary.')
    } finally {
      setDeletePreviewLoading(false)
    }
  }

  const closeDeleteModal = () => {
    if (deleteSubmitting) return
    setDeleteTarget(null)
    setDeletePreview(null)
    setDeletePreviewError('')
    setDeleteSubmitError('')
  }

  const handleConfirmDelete = async (e) => {
    e.preventDefault()
    if (!deleteTarget) return
    setDeleteSubmitError('')
    setDeleteSubmitting(true)
    try {
      if (permanentErase) {
        const res = await eraseCamera(deleteTarget.id, {
          confirm_camera_code: eraseConfirmCode.trim().toUpperCase(),
          reason_category: eraseReasonCategory,
          reason: eraseReason.trim(),
        })
        addToast(
          `Permanently erased camera (${res.detections_deleted ?? 0} detections, ${res.samples_deleted ?? 0} box samples deleted).`,
          'success',
        )
      } else {
        await deleteCamera(deleteTarget.id)
        addToast(`Deleted camera ${deleteTarget.camera_id}. Historical detections remain labeled (deleted camera).`, 'success')
      }
      if (editingCamera && editingCamera.id === deleteTarget.id) {
        resetForm()
      }
      setDeleteTarget(null)
      setDeletePreview(null)
      reload()
    } catch (err) {
      const msg = err?.message || 'Camera deletion failed.'
      setDeleteSubmitError(msg)
      addToast(msg, 'error')
    } finally {
      setDeleteSubmitting(false)
    }
  }

  const handleCopyExampleConfig = async () => {
    const hasConfiguredStream =
      form.source_type === 'CCTV' &&
      !form.clear_stream &&
      (form.protocol === 'ONVIF' ? Boolean((form.host || '').trim()) : Boolean((form.stream_url || '').trim()))
    const example = {
      camera_code: form.camera_code.trim().toUpperCase() || 'CAM-001',
      name: form.name.trim() || 'Camera Name',
      source_type: form.source_type,
      facility_id: Number(form.facility_id) || null,
      location_id: Number(form.location_id) || null,
      location_path: selectedLocationNode?.path || '',
      is_enabled: Boolean(form.is_enabled),
      source:
        form.source_type === 'CCTV'
          ? hasConfiguredStream
            ? {
                protocol: form.protocol,
                masked_url:
                  form.protocol === 'ONVIF'
                    ? `onvif://${form.host || '192.168.1.10'}:${form.port || 80}`
                    : form.stream_url || 'rtsp://192.168.1.10:554/stream',
                username: form.username ? '***' : null,
                password: '***',
              }
            : { status: 'No live stream (offline videos only)' }
          : { protocol: 'WEBRTC' },
    }
    const text = JSON.stringify(example, null, 2)
    if (navigator?.clipboard?.writeText) {
      await navigator.clipboard.writeText(text)
    }
    addToast('Copied sanitized configuration JSON (credentials replaced with "***").', 'success')
  }

  if (loading && !data) return <LoadingSpinner label="Loading camera registry..." />
  if (error) return <ErrorState message={error} onRetry={reload} />

  const enabledCount = cameraList.filter((c) => c.is_enabled).length

  const columns = [
    {
      key: 'camera_id',
      header: 'Code',
      render: (row) => <span className="font-mono font-bold text-slate-900">{row.camera_id}</span>,
    },
    {
      key: 'name',
      header: 'Name',
      render: (row) => <span className="font-medium text-slate-900">{row.name}</span>,
    },
    {
      key: 'source_type',
      header: 'Type',
      render: (row) => {
        const noLiveStream =
          row.source_type === 'CCTV' &&
          (row.has_live_stream === false ||
            (row.has_live_stream === undefined && !row.source?.masked_url && row.source_mode !== 'LIVE'))
        return (
          <div className="space-y-0.5 text-xs">
            <span className="font-medium text-slate-800">
              {row.source_type === 'MOBILE' ? 'Mobile phone' : 'CCTV'}
            </span>
            {noLiveStream && (
              <p className="text-[11px] text-slate-500">
                {row.stream_status_label || 'No live stream (offline videos only)'}
              </p>
            )}
          </div>
        )
      },
    },
    {
      key: 'location',
      header: 'Facility / Location',
      render: (row) => <span className="text-xs text-slate-700">{row.location?.path}</span>,
    },
    {
      key: 'sampling',
      header: 'Processing Defaults',
      render: (row) => (
        <div className="space-y-0.5 text-xs text-slate-600">
          <span>
            {row.source?.sample_fps ?? 2.0} fps / {row.source?.max_frame_side ?? 960}px
            {row.processing && ['starting', 'running', 'reconnecting', 'waiting_for_source'].includes(row.processing.state)
              ? ` • ${row.processing.state}`
              : ''}
          </span>
          {Number(row.clock_offset_seconds || 0) !== 0 && (
            <p className="font-mono text-[11px] text-amber-800">
              clock {row.clock_offset_seconds > 0 ? '+' : ''}
              {row.clock_offset_seconds}s
            </p>
          )}
        </div>
      ),
    },
    {
      key: 'status',
      header: 'Status',
      render: (row) => (
        <div className="space-y-0.5">
          <StatusBadge status={row.status} />
          <p className="text-[11px] text-slate-500">
            {row.last_tested_at ? `last tested ${formatRelativeTime(row.last_tested_at)}` : 'Never tested'}
          </p>
        </div>
      ),
    },
    {
      key: 'operators_stream',
      header: 'Operators / Stream',
      render: (row) => {
        if (row.source_type !== 'MOBILE') {
          return <span className="text-[11px] text-slate-400">—</span>
        }
        const assigned = row.assigned_operators || []
        const st = row.stream
        const isActiveStream = Boolean(st && ['connecting', 'connected', 'reconnecting'].includes(st.state))
        return (
          <div className="space-y-1 text-xs">
            <p className="text-slate-700">
              {assigned.length > 0 ? assigned.map((o) => o.username).join(', ') : 'Unassigned'}
            </p>
            {isActiveStream && (
              <p className="font-mono text-[11px] text-emerald-700 font-semibold">
                @{st.operator_username} • {st.state}
                {st.state === 'connected' ? ` (${Number(st.fps || 0).toFixed(1)} fps, ${st.viewer_count}v)` : ''}
              </p>
            )}
          </div>
        )
      },
    },
    {
      key: 'actions',
      header: 'Actions',
      render: (row) => {
        const isTestingThis = testingCameraId === row.id
        const isReleasingThis = releasingCameraId === row.id
        const isMobileStreamActive = Boolean(
          row.stream && ['connecting', 'connected', 'reconnecting'].includes(row.stream.state),
        )
        return (
          <div className="flex flex-wrap items-center gap-1.5">
            <button
              type="button"
              onClick={() => startEdit(row)}
              className="inline-flex items-center gap-1 rounded-md border border-slate-300 bg-white px-2.5 py-1 text-xs font-medium text-slate-700 hover:bg-slate-50"
            >
              <Pencil className="h-3.5 w-3.5" />
              Edit
            </button>
            {row.source_type === 'MOBILE' && (
              <button
                type="button"
                onClick={() => setOperatorsCamera(row)}
                aria-label={`Operators ${row.camera_id}`}
                className="inline-flex items-center gap-1 rounded-md border border-slate-300 bg-white px-2.5 py-1 text-xs font-medium text-slate-700 hover:bg-slate-50"
              >
                <Users className="h-3.5 w-3.5" />
                Operators
              </button>
            )}
            <button
              type="button"
              disabled={!row.is_enabled || isTestingThis}
              title={!row.is_enabled ? 'Enable the camera before testing' : 'Run real connectivity test'}
              onClick={() => handleRunTest(row)}
              aria-label={`Test ${row.camera_id}`}
              className="inline-flex items-center gap-1 rounded-md border border-sky-300 bg-sky-50 px-2.5 py-1 text-xs font-semibold text-sky-800 hover:bg-sky-100 disabled:cursor-not-allowed disabled:opacity-45"
            >
              {isTestingThis ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Activity className="h-3.5 w-3.5" />}
              Test
            </button>
            {isMobileStreamActive && (
              <button
                type="button"
                disabled={isReleasingThis}
                onClick={() => handleReleaseStream(row)}
                aria-label={`Release ${row.camera_id}`}
                className="inline-flex items-center gap-1 rounded-md border border-red-300 bg-red-50 px-2.5 py-1 text-xs font-semibold text-red-800 hover:bg-red-100 disabled:opacity-50"
              >
                {isReleasingThis ? (
                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                ) : (
                  <StopCircle className="h-3.5 w-3.5" />
                )}
                Release
              </button>
            )}
            <button
              type="button"
              onClick={() => openClockModal(row)}
              aria-label={`Clock ${row.camera_id}`}
              title="Set recorded/camera clock offset (adjusted = raw + offset)"
              className="inline-flex items-center gap-1 rounded-md border border-slate-300 bg-white px-2.5 py-1 text-xs font-medium text-slate-700 hover:bg-slate-50"
            >
              <Clock className="h-3.5 w-3.5" />
              Clock
            </button>
            <button
              type="button"
              onClick={() => handleToggleEnabled(row)}
              aria-label={`${row.is_enabled ? 'Disable' : 'Enable'} ${row.camera_id}`}
              className={`inline-flex items-center gap-1 rounded-md border px-2.5 py-1 text-xs font-medium ${
                row.is_enabled
                  ? 'border-slate-300 bg-slate-50 text-slate-700 hover:bg-slate-100'
                  : 'border-emerald-300 bg-emerald-50 text-emerald-800 hover:bg-emerald-100'
              }`}
            >
              <Power className="h-3.5 w-3.5" />
              {row.is_enabled ? 'Disable' : 'Enable'}
            </button>
            {!row.is_system && (
              <button
                type="button"
                onClick={() => openDeleteModal(row)}
                aria-label={`Delete ${row.camera_id}`}
                className="inline-flex items-center gap-1 rounded-md border border-red-300 bg-red-50 px-2.5 py-1 text-xs font-semibold text-red-700 hover:bg-red-100"
              >
                Delete
              </button>
            )}
          </div>
        )
      },
    },
  ]

  return (
    <div className="space-y-6">
      {/* Header + Sub-tabs */}
      <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-2.5">
          <Camera className="h-5 w-5 text-sky-600" />
          <div>
            <h2 className="text-sm sm:text-base font-semibold text-slate-900">Camera Registry & Source Configuration</h2>
            <p className="text-xs text-slate-500">
              Active enabled cameras: {enabledCount}. Credentials are encrypted at rest and never returned.
            </p>
          </div>
        </div>

        <div role="tablist" aria-label="Camera management tabs" className="flex gap-2">
          <button
            type="button"
            role="tab"
            aria-selected={activeTab === 'cameras'}
            onClick={() => setActiveTab('cameras')}
            className={`rounded-lg px-3.5 py-1.5 text-xs sm:text-sm font-semibold transition-colors ${
              activeTab === 'cameras'
                ? 'bg-sky-600 text-white'
                : 'border border-slate-300 bg-white text-slate-700 hover:bg-slate-50'
            }`}
          >
            Cameras
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={activeTab === 'facilities'}
            onClick={() => setActiveTab('facilities')}
            className={`inline-flex items-center gap-1.5 rounded-lg px-3.5 py-1.5 text-xs sm:text-sm font-semibold transition-colors ${
              activeTab === 'facilities'
                ? 'bg-sky-600 text-white'
                : 'border border-slate-300 bg-white text-slate-700 hover:bg-slate-50'
            }`}
          >
            <Building2 className="h-4 w-4" />
            Facilities & locations
          </button>
        </div>
      </div>

      {activeTab === 'facilities' ? (
        <FacilitiesManager facilities={facilities} onChanged={reload} />
      ) : (
        <>
          <FilterBar
            searchValue={filters.q}
            onSearchChange={(val) => setFilters((p) => ({ ...p, q: val }))}
            searchPlaceholder="Search camera code or name..."
            filters={[
              {
                key: 'status',
                label: 'Status',
                type: 'select',
                value: filters.status,
                onChange: (val) => setFilters((p) => ({ ...p, status: val })),
                options: [
                  { value: 'all', label: 'All statuses' },
                  { value: 'configured', label: 'configured' },
                  { value: 'online', label: 'online' },
                  { value: 'connecting', label: 'connecting' },
                  { value: 'offline', label: 'offline' },
                  { value: 'error', label: 'error' },
                  { value: 'disabled', label: 'disabled' },
                ],
              },
              {
                key: 'source_type',
                label: 'Type',
                type: 'select',
                value: filters.source_type,
                onChange: (val) => setFilters((p) => ({ ...p, source_type: val })),
                options: [
                  { value: 'all', label: 'All types' },
                  { value: 'CCTV', label: 'CCTV' },
                  { value: 'MOBILE', label: 'MOBILE' },
                ],
              },
              {
                key: 'facility_id',
                label: 'Facility',
                type: 'select',
                value: filters.facility_id,
                onChange: (val) => setFilters((p) => ({ ...p, facility_id: val })),
                options: [
                  { value: 'all', label: 'All facilities' },
                  ...facilities.map((f) => ({ value: String(f.id), label: f.name })),
                ],
              },
            ]}
            onReset={() => setFilters({ q: '', status: 'all', source_type: 'all', facility_id: 'all' })}
          />

          <DataTable
            columns={columns}
            data={cameraList}
            keyField="id"
            emptyTitle="No cameras registered yet"
            emptyDescription="Use the Add camera form below to register your first CCTV or mobile source."
          />

          {/* Test Result Panel */}
          {testResult && (
            <section
              aria-label="Connectivity test result"
              className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm space-y-2"
            >
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex items-center gap-2">
                  <CheckCircle2 className="h-4 w-4 text-sky-600" />
                  <h3 className="text-sm font-semibold text-slate-900">
                    Connectivity Test Result: {testResult.camera_id}
                  </h3>
                </div>
                <StatusBadge status={testResult.status} />
              </div>
              <p className="text-sm text-slate-800">{testResult.message}</p>
              <div className="flex flex-wrap gap-4 text-xs text-slate-600">
                <span>Latency: {testResult.latency_ms} ms</span>
                <span>Tested: {formatDateTime(testResult.tested_at)}</span>
                {testResult.details && (
                  <span className="font-mono font-semibold text-slate-800">
                    Stream: {testResult.details.codec} • {testResult.details.width}x{testResult.details.height}
                    {testResult.details.fps ? ` @ ${testResult.details.fps} fps` : ''}
                  </span>
                )}
              </div>
            </section>
          )}

          {/* Add/Edit Form + Preview */}
          <div className="grid grid-cols-1 gap-6 lg:grid-cols-3">
            <form
              onSubmit={handleSubmit}
              noValidate
              className="lg:col-span-2 rounded-xl border border-slate-200 bg-white p-5 shadow-sm space-y-4"
            >
              <div className="flex items-center justify-between border-b border-slate-100 pb-3">
                <h3 className="text-base font-semibold text-slate-900 flex items-center gap-2">
                  <Plus className="h-4 w-4 text-sky-600" />
                  {editingCamera ? `Edit camera (${editingCamera.camera_id})` : 'Add camera'}
                </h3>
                {editingCamera && (
                  <button type="button" onClick={resetForm} className="text-xs font-medium text-sky-700 hover:underline">
                    Cancel Edit / Add New
                  </button>
                )}
              </div>

              {/* Exact Field Order Required */}
              <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
                {/* 1. Camera name */}
                <FormField
                  id="cam-name"
                  label="Camera name"
                  required
                  error={touched.name || serverFieldErrors.name ? combinedErrors.name : ''}
                >
                  <input
                    id="cam-name"
                    type="text"
                    value={form.name}
                    onChange={(e) => {
                      setTouched((p) => ({ ...p, name: true }))
                      setServerFieldErrors((p) => ({ ...p, name: '' }))
                      updateForm({ name: e.target.value })
                    }}
                    onBlur={() => setTouched((p) => ({ ...p, name: true }))}
                    placeholder="Station Main Entrance"
                    className="rounded-lg border border-slate-300 px-3 py-2 text-sm focus:border-sky-500 focus:outline-none"
                  />
                </FormField>

                {/* 2. Camera ID */}
                <FormField
                  id="cam-code"
                  label="Camera ID"
                  required
                  error={touched.camera_code || serverFieldErrors.camera_code ? combinedErrors.camera_code : ''}
                  helpText={editingCamera ? 'Camera ID is immutable after creation' : 'Auto-suggested; uppercase A-Z, 0-9, _ or -'}
                >
                  <input
                    id="cam-code"
                    type="text"
                    readOnly={Boolean(editingCamera)}
                    value={form.camera_code}
                    onChange={(e) => {
                      setTouched((p) => ({ ...p, camera_code: true }))
                      setServerFieldErrors((p) => ({ ...p, camera_code: '' }))
                      updateForm({ camera_code: e.target.value.toUpperCase() })
                    }}
                    onBlur={() => setTouched((p) => ({ ...p, camera_code: true }))}
                    placeholder="CAM-001"
                    className={`rounded-lg border border-slate-300 px-3 py-2 text-sm font-mono focus:border-sky-500 focus:outline-none ${
                      editingCamera ? 'bg-slate-100 text-slate-600 cursor-not-allowed' : ''
                    }`}
                  />
                </FormField>

                {/* 3. Camera type */}
                <FormField id="cam-source-type" label="Camera type" required>
                  <select
                    id="cam-source-type"
                    value={form.source_type}
                    onChange={(e) => updateForm({ source_type: e.target.value })}
                    className="rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm focus:border-sky-500 focus:outline-none"
                  >
                    <option value="CCTV">CCTV</option>
                    <option value="MOBILE">Mobile phone camera</option>
                  </select>
                </FormField>

                {/* 4. Facility */}
                <FormField
                  id="cam-facility"
                  label="Facility"
                  required
                  error={touched.facility_id || serverFieldErrors.facility_id ? combinedErrors.facility_id : ''}
                >
                  <select
                    id="cam-facility"
                    value={form.facility_id}
                    onChange={(e) => handleFacilityChange(e.target.value)}
                    className="rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm focus:border-sky-500 focus:outline-none"
                  >
                    {facilities.length === 0 && <option value="">No facilities available</option>}
                    {facilities.map((fac) => (
                      <option key={fac.id} value={String(fac.id)}>
                        {fac.name}
                      </option>
                    ))}
                  </select>
                </FormField>

                {/* 5. Floor / Level */}
                <FormField id="cam-level" label="Floor / Level" required>
                  <select
                    id="cam-level"
                    value={selectedLevel ? String(selectedLevel.id) : ''}
                    onChange={(e) => handleLevelChange(e.target.value)}
                    className="rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm focus:border-sky-500 focus:outline-none"
                  >
                    {levels.length === 0 && <option value="">No active levels</option>}
                    {levels.map((lvl) => (
                      <option key={lvl.id} value={String(lvl.id)}>
                        {lvl.label}
                      </option>
                    ))}
                  </select>
                </FormField>

                {/* 6. Specific area / Platform */}
                <FormField
                  id="cam-area"
                  label="Specific area / Platform"
                  required
                  error={touched.location_id || serverFieldErrors.location_id ? combinedErrors.location_id : ''}
                >
                  <select
                    id="cam-area"
                    value={form.location_id}
                    onChange={(e) => {
                      setTouched((p) => ({ ...p, location_id: true }))
                      setServerFieldErrors((p) => ({ ...p, location_id: '' }))
                      updateForm({ location_id: e.target.value })
                    }}
                    className="rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm focus:border-sky-500 focus:outline-none"
                  >
                    {areaOptions.length === 0 && <option value="">No active areas</option>}
                    {areaOptions.map((area) => (
                      <option key={area.id} value={String(area.id)}>
                        {area.label}
                      </option>
                    ))}
                  </select>
                  {selectedLocationNode && (
                    <p className="text-xs font-medium text-sky-800 mt-1">
                      Selected location: {selectedLocationNode.path}
                    </p>
                  )}
                </FormField>
              </div>

              {/* 7. Optional CCTV Stream URL or Mobile info */}
              {form.source_type === 'CCTV' && (
                <div className="rounded-lg border border-slate-200 bg-slate-50 p-4 space-y-4">
                  <p className="text-xs text-slate-600">
                    Optional live stream configuration. Leave Stream URL blank for cameras used with offline videos only.
                  </p>
                  {editingCamera && editingCamera.has_live_stream && (
                    <label className="flex items-center gap-2 text-xs font-medium text-slate-700 cursor-pointer">
                      <input
                        id="cam-clear-stream"
                        type="checkbox"
                        checked={Boolean(form.clear_stream)}
                        onChange={(e) =>
                          updateForm({
                            clear_stream: e.target.checked,
                            ...(e.target.checked ? { stream_url: '', host: '', username: '', password: '' } : {}),
                          })
                        }
                        className="h-4 w-4 rounded border-slate-300 text-sky-600 focus:ring-sky-500"
                      />
                      <span>Remove live stream (use for offline videos only)</span>
                    </label>
                  )}
                  {!form.clear_stream && (
                    <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
                      <FormField id="cam-protocol" label="Stream protocol">
                        <select
                          id="cam-protocol"
                          value={form.protocol}
                          onChange={(e) => updateForm({ protocol: e.target.value })}
                          className="rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm focus:border-sky-500 focus:outline-none"
                        >
                          <option value="RTSP">RTSP</option>
                          <option value="ONVIF">ONVIF</option>
                        </select>
                      </FormField>

                      {form.protocol === 'RTSP' ? (
                        <FormField
                          id="cam-stream-url"
                          label="Stream URL (optional)"
                          error={touched.stream_url || serverFieldErrors.stream_url ? combinedErrors.stream_url : ''}
                          helpText="Leave blank for No live stream (offline videos only)"
                        >
                          <input
                            id="cam-stream-url"
                            type="text"
                            value={form.stream_url}
                            onChange={(e) => {
                              setTouched((p) => ({ ...p, stream_url: true }))
                              setServerFieldErrors((p) => ({ ...p, stream_url: '' }))
                              updateForm({ stream_url: e.target.value })
                            }}
                            placeholder="rtsp://192.168.1.50:554/stream1 (optional)"
                            className="rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm font-mono focus:border-sky-500 focus:outline-none"
                          />
                        </FormField>
                      ) : (
                        <>
                          <FormField
                            id="cam-onvif-host"
                            label="ONVIF Host"
                            required
                            error={touched.host || serverFieldErrors.host ? combinedErrors.host : ''}
                          >
                            <input
                              id="cam-onvif-host"
                              type="text"
                              value={form.host}
                              onChange={(e) => {
                                setTouched((p) => ({ ...p, host: true }))
                                setServerFieldErrors((p) => ({ ...p, host: '' }))
                                updateForm({ host: e.target.value })
                              }}
                              placeholder="192.168.1.50"
                              className="rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm font-mono focus:border-sky-500 focus:outline-none"
                            />
                          </FormField>
                          <FormField
                            id="cam-onvif-port"
                            label="ONVIF Port"
                            required
                            error={touched.port || serverFieldErrors.port ? combinedErrors.port : ''}
                          >
                            <input
                              id="cam-onvif-port"
                              type="number"
                              min={1}
                              max={65535}
                              value={form.port}
                              onChange={(e) => {
                                setTouched((p) => ({ ...p, port: true }))
                                updateForm({ port: e.target.value })
                              }}
                              className="rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm focus:border-sky-500 focus:outline-none"
                            />
                          </FormField>
                        </>
                      )}

                      <FormField id="cam-username" label="Username (optional)">
                        <input
                          id="cam-username"
                          type="text"
                          autoComplete="off"
                          value={form.username}
                          onChange={(e) => updateForm({ username: e.target.value })}
                          placeholder={editingCamera?.source?.has_credentials ? 'Leave blank to keep current' : 'Optional'}
                          className="rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm focus:border-sky-500 focus:outline-none"
                        />
                      </FormField>

                      <FormField id="cam-password" label="Password (optional, encrypted)">
                        <input
                          id="cam-password"
                          type="password"
                          autoComplete="new-password"
                          value={form.password}
                          onChange={(e) => updateForm({ password: e.target.value })}
                          placeholder={editingCamera ? 'Leave blank to keep current' : 'Optional'}
                          className="rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm focus:border-sky-500 focus:outline-none"
                        />
                      </FormField>
                    </div>
                  )}
                </div>
              )}

              {form.source_type === 'MOBILE' && (
                <div className="rounded-lg border border-sky-200 bg-sky-50 px-4 py-3 text-xs font-medium text-sky-900">
                  The operator grants camera permission on the phone (Phase 3)
                </div>
              )}

              <div className="rounded-lg border border-slate-200 bg-slate-50 p-4 grid grid-cols-1 gap-4 sm:grid-cols-2">
                {Boolean(
                  editingCamera?.processing &&
                    ['starting', 'running', 'reconnecting', 'waiting_for_source', 'stopping'].includes(
                      editingCamera.processing.state,
                    ),
                ) && (
                  <p className="sm:col-span-2 text-xs font-medium text-amber-800 bg-amber-50 border border-amber-200 rounded px-2.5 py-1.5">
                    Processing settings are disabled while an ingestion session is active on this camera.
                  </p>
                )}
                <FormField
                  id="cam-sample-fps"
                  label="Sample FPS (optional override)"
                  error={touched.sample_fps || serverFieldErrors.sample_fps ? combinedErrors.sample_fps : ''}
                  helpText="Default: 2.0 fps (allowed: 0.2 to 15.0)"
                >
                  <input
                    id="cam-sample-fps"
                    type="number"
                    step="0.2"
                    min={0.2}
                    max={15}
                    disabled={Boolean(
                      editingCamera?.processing &&
                        ['starting', 'running', 'reconnecting', 'waiting_for_source', 'stopping'].includes(
                          editingCamera.processing.state,
                        ),
                    )}
                    value={form.sample_fps}
                    onChange={(e) => {
                      setTouched((p) => ({ ...p, sample_fps: true }))
                      setServerFieldErrors((p) => ({ ...p, sample_fps: '' }))
                      updateForm({ sample_fps: e.target.value })
                    }}
                    placeholder="2.0"
                    className="rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm focus:border-sky-500 focus:outline-none disabled:bg-slate-100"
                  />
                </FormField>

                <FormField
                  id="cam-max-frame-side"
                  label="Max Frame Side px (optional override)"
                  error={
                    touched.max_frame_side || serverFieldErrors.max_frame_side
                      ? combinedErrors.max_frame_side
                      : ''
                  }
                  helpText="Default: 960 px (allowed: 240 to 1920)"
                >
                  <input
                    id="cam-max-frame-side"
                    type="number"
                    step="32"
                    min={240}
                    max={1920}
                    disabled={Boolean(
                      editingCamera?.processing &&
                        ['starting', 'running', 'reconnecting', 'waiting_for_source', 'stopping'].includes(
                          editingCamera.processing.state,
                        ),
                    )}
                    value={form.max_frame_side}
                    onChange={(e) => {
                      setTouched((p) => ({ ...p, max_frame_side: true }))
                      setServerFieldErrors((p) => ({ ...p, max_frame_side: '' }))
                      updateForm({ max_frame_side: e.target.value })
                    }}
                    placeholder="960"
                    className="rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm focus:border-sky-500 focus:outline-none disabled:bg-slate-100"
                  />
                </FormField>
              </div>

              <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 rounded-lg border border-slate-200 bg-slate-50/70 p-3">
                <FormField
                  id="cam-clock-offset"
                  label="Clock Offset Seconds (adjusted = raw + offset)"
                  error={
                    touched.clock_offset_seconds || serverFieldErrors.clock_offset_seconds
                      ? combinedErrors.clock_offset_seconds
                      : ''
                  }
                  helpText="Integer -86400 to +86400s. Compensates NVR/file clock skew when ordering timeline sightings."
                >
                  <input
                    id="cam-clock-offset"
                    type="number"
                    step="1"
                    min={-86400}
                    max={86400}
                    value={form.clock_offset_seconds}
                    onChange={(e) => {
                      setTouched((p) => ({ ...p, clock_offset_seconds: true }))
                      setServerFieldErrors((p) => ({ ...p, clock_offset_seconds: '' }))
                      updateForm({ clock_offset_seconds: e.target.value })
                    }}
                    className="rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm focus:border-sky-500 focus:outline-none"
                  />
                </FormField>

                <FormField id="cam-clock-note" label="Clock Skew Note (optional)" helpText="Reason or reference calibration note">
                  <input
                    id="cam-clock-note"
                    type="text"
                    maxLength={255}
                    value={form.clock_note}
                    onChange={(e) => updateForm({ clock_note: e.target.value })}
                    placeholder="e.g., DVR runs 120s behind NTP"
                    className="rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm focus:border-sky-500 focus:outline-none"
                  />
                </FormField>
              </div>

              <div className="rounded-lg border border-slate-200 bg-slate-50 p-3">
                <label className="flex items-center gap-2.5 text-sm font-medium text-slate-800 cursor-pointer">
                  <input
                    id="cam-enabled"
                    type="checkbox"
                    checked={Boolean(form.is_enabled)}
                    onChange={(e) => updateForm({ is_enabled: e.target.checked })}
                    className="h-4 w-4 rounded border-slate-300 text-sky-600 focus:ring-sky-500"
                  />
                  <span>Enable camera</span>
                </label>
              </div>

              {activeLimitError && (
                <div
                  role="alert"
                  className="rounded-lg border border-amber-300 bg-amber-50 p-3 text-xs text-amber-950 flex flex-wrap items-center justify-between gap-2"
                >
                  <span className="font-medium">{activeLimitError}</span>
                  <button
                    type="button"
                    disabled={saving || !isValid}
                    onClick={() => submitCamera(false)}
                    className="rounded-md bg-slate-900 px-3 py-1.5 text-xs font-semibold text-white hover:bg-slate-800"
                  >
                    Save as disabled
                  </button>
                </div>
              )}

              <div className="flex flex-wrap items-center justify-between gap-3 border-t border-slate-100 pt-4">
                {editingCamera ? (
                  <button
                    type="button"
                    disabled={!editingCamera.is_enabled || testingCameraId === editingCamera.id}
                    title={
                      !editingCamera.is_enabled
                        ? 'Enable the camera before testing'
                        : 'Run real connectivity probe'
                    }
                    onClick={() => handleRunTest(editingCamera)}
                    className="inline-flex items-center gap-1.5 rounded-lg border border-sky-300 bg-sky-50 px-4 py-2 text-xs sm:text-sm font-semibold text-sky-800 hover:bg-sky-100 disabled:cursor-not-allowed disabled:opacity-50"
                  >
                    {testingCameraId === editingCamera.id ? (
                      <Loader2 className="h-4 w-4 animate-spin" />
                    ) : (
                      <Activity className="h-4 w-4" />
                    )}
                    Test connection
                  </button>
                ) : (
                  <span className="text-xs text-slate-500">Save camera first to run Test connection.</span>
                )}

                <button
                  type="submit"
                  disabled={!isValid || saving}
                  className="rounded-lg bg-sky-600 px-5 py-2 text-sm font-semibold text-white hover:bg-sky-700 transition-colors disabled:cursor-not-allowed disabled:opacity-50"
                >
                  {saving ? 'Saving...' : editingCamera ? 'Update Camera' : 'Save Camera'}
                </button>
              </div>
            </form>

            {/* Configuration Preview Panel */}
            <aside className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm space-y-4 h-fit">
              <div className="flex items-center justify-between border-b border-slate-100 pb-3">
                <h3 className="text-sm font-semibold text-slate-900 flex items-center gap-2">
                  <Eye className="h-4 w-4 text-slate-500" />
                  Configuration preview
                </h3>
                <button
                  type="button"
                  onClick={handleCopyExampleConfig}
                  className="inline-flex items-center gap-1 rounded-md border border-slate-300 bg-slate-50 px-2.5 py-1 text-xs font-medium text-slate-700 hover:bg-slate-100"
                >
                  <Copy className="h-3.5 w-3.5" />
                  Copy example configuration
                </button>
              </div>

              <dl className="space-y-2.5 text-xs">
                <div className="flex justify-between gap-2">
                  <dt className="text-slate-500">Camera ID</dt>
                  <dd className="font-mono font-semibold text-slate-900">{form.camera_code || '—'}</dd>
                </div>
                <div className="flex justify-between gap-2">
                  <dt className="text-slate-500">Camera Name</dt>
                  <dd className="font-medium text-slate-900 text-right">{form.name || '—'}</dd>
                </div>
                <div className="flex justify-between gap-2">
                  <dt className="text-slate-500">Camera Type</dt>
                  <dd className="font-medium text-slate-900">
                    {form.source_type === 'MOBILE' ? 'Mobile phone' : 'CCTV'}
                  </dd>
                </div>
                <div className="flex justify-between gap-2">
                  <dt className="text-slate-500">Status</dt>
                  <dd>
                    <StatusBadge status={form.is_enabled ? editingCamera?.status || 'configured' : 'disabled'} />
                  </dd>
                </div>
                <div className="flex justify-between gap-2">
                  <dt className="text-slate-500">Selected Location</dt>
                  <dd className="text-right text-slate-800">{selectedLocationNode?.path || '—'}</dd>
                </div>
                {form.source_type === 'CCTV' && (
                  <>
                    <div>
                      <dt className="text-slate-500 mb-0.5">Live Stream</dt>
                      <dd className="rounded bg-slate-50 p-2 font-mono text-[11px] text-slate-700 break-all border border-slate-200">
                        {form.clear_stream
                          ? 'No live stream (offline videos only)'
                          : form.protocol === 'ONVIF'
                            ? form.host?.trim()
                              ? `onvif://${form.host.trim()}:${form.port || 80}`
                              : 'No live stream (offline videos only)'
                            : form.stream_url?.trim()
                              ? form.stream_url.trim()
                              : 'No live stream (offline videos only)'}
                      </dd>
                    </div>
                    {(form.protocol === 'ONVIF' ? form.host?.trim() : form.stream_url?.trim()) && !form.clear_stream && (
                      <div className="flex justify-between gap-2">
                        <dt className="text-slate-500">Password</dt>
                        <dd className="font-mono text-slate-700">
                          {form.password || editingCamera?.source?.has_credentials ? '*** (encrypted)' : 'Not set'}
                        </dd>
                      </div>
                    )}
                  </>
                )}
              </dl>
            </aside>
          </div>
        </>
      )}

      {operatorsCamera && (
        <MobileOperatorsDialog
          camera={operatorsCamera}
          onClose={() => setOperatorsCamera(null)}
          onSaved={() => {
            setOperatorsCamera(null)
            addToast(`Updated operator assignments for ${operatorsCamera.camera_id}.`, 'success')
            reload()
          }}
        />
      )}

      {clockCamera && (
        <div
          role="dialog"
          aria-modal="true"
          aria-label={`Adjust clock offset for ${clockCamera.camera_id}`}
          className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/50 p-4"
        >
          <form
            noValidate
            onSubmit={handleSaveClock}
            className="w-full max-w-md rounded-xl border border-slate-200 bg-white p-5 shadow-xl space-y-4"
          >
            <div className="flex items-center justify-between border-b border-slate-100 pb-3">
              <div>
                <h3 className="text-sm font-bold text-slate-900">
                  Camera Clock Offset — {clockCamera.camera_id}
                </h3>
                <p className="text-xs text-slate-500">
                  {clockCamera.name} ({clockCamera.source_type})
                </p>
              </div>
              <button
                type="button"
                onClick={() => setClockCamera(null)}
                aria-label="Close clock offset dialog"
                className="rounded p-1 text-slate-400 hover:bg-slate-100"
              >
                <X className="h-4 w-4" />
              </button>
            </div>

            <div className="rounded-lg border border-slate-200 bg-slate-50 p-3 text-xs text-slate-700">
              Timeline displays <span className="font-mono font-semibold">adjusted = raw + offset</span> seconds and
              preserves raw event timestamps untouched. Range: <span className="font-mono">-86400</span> to{' '}
              <span className="font-mono">+86400</span>s.
            </div>

            <div>
              <label htmlFor="modal-clock-offset" className="block text-xs font-medium text-slate-700 mb-1">
                Clock Offset (seconds)
              </label>
              <input
                id="modal-clock-offset"
                type="number"
                step="1"
                min={-86400}
                max={86400}
                value={clockOffsetDraft}
                onChange={(e) => {
                  setClockOffsetDraft(e.target.value)
                  setClockError('')
                }}
                className="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm focus:border-sky-500 focus:outline-none"
              />
            </div>

            <div>
              <label htmlFor="modal-clock-note" className="block text-xs font-medium text-slate-700 mb-1">
                Clock Note (optional)
              </label>
              <input
                id="modal-clock-note"
                type="text"
                maxLength={255}
                value={clockNoteDraft}
                onChange={(e) => setClockNoteDraft(e.target.value)}
                placeholder="Reason for clock offset adjustment"
                className="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm focus:border-sky-500 focus:outline-none"
              />
            </div>

            {clockError && (
              <p role="alert" className="text-xs font-medium text-red-600">
                {clockError}
              </p>
            )}

            <div className="flex justify-end gap-2 border-t border-slate-100 pt-3">
              <button
                type="button"
                onClick={() => setClockCamera(null)}
                className="rounded-lg border border-slate-300 px-3.5 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50"
              >
                Cancel
              </button>
              <button
                type="submit"
                disabled={clockSaving}
                className="rounded-lg bg-sky-600 px-4 py-1.5 text-xs font-semibold text-white hover:bg-sky-700 disabled:opacity-50"
              >
                {clockSaving ? 'Saving...' : 'Save Clock Offset'}
              </button>
            </div>
          </form>
        </div>
      )}

      {deleteTarget && (
        <div
          role="dialog"
          aria-modal="true"
          aria-label={`Delete camera ${deleteTarget.camera_id}`}
          className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/50 p-4"
        >
          <form
            noValidate
            onSubmit={handleConfirmDelete}
            className="w-full max-w-lg rounded-xl border border-slate-200 bg-white p-5 shadow-xl space-y-4 max-h-[90vh] overflow-y-auto"
          >
            <div className="flex items-center justify-between border-b border-slate-100 pb-3">
              <div>
                <h3 className="text-sm font-bold text-slate-900">
                  Delete Camera — {deleteTarget.camera_id}
                </h3>
                <p className="text-xs text-slate-500">{deleteTarget.name}</p>
              </div>
              <button
                type="button"
                disabled={deleteSubmitting}
                onClick={closeDeleteModal}
                aria-label="Close delete camera dialog"
                className="rounded p-1 text-slate-400 hover:bg-slate-100"
              >
                <X className="h-4 w-4" />
              </button>
            </div>

            {deletePreviewLoading ? (
              <LoadingSpinner label="Checking camera history and active sessions..." />
            ) : deletePreviewError ? (
              <p role="alert" className="rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-800">
                {deletePreviewError}
              </p>
            ) : deletePreview ? (
              <div className="rounded-lg border border-slate-200 bg-slate-50 p-3 space-y-2 text-xs">
                <p className="font-semibold text-slate-800">Records linked to this camera</p>
                <div className="grid grid-cols-3 gap-2">
                  <div className="rounded bg-white border border-slate-200 p-2">
                    <p className="text-slate-500">Detections</p>
                    <p className="font-mono font-bold text-slate-900">{deletePreview.detections_count ?? 0}</p>
                  </div>
                  <div className="rounded bg-white border border-slate-200 p-2">
                    <p className="text-slate-500">Sessions</p>
                    <p className="font-mono font-bold text-slate-900">
                      {deletePreview.sessions_count ?? 0}
                      {(deletePreview.active_sessions_count ?? 0) > 0
                        ? ` (${deletePreview.active_sessions_count} active)`
                        : ''}
                    </p>
                  </div>
                  <div className="rounded bg-white border border-slate-200 p-2">
                    <p className="text-slate-500">Videos</p>
                    <p className="font-mono font-bold text-slate-900">{deletePreview.videos_count ?? 0}</p>
                  </div>
                </div>
                <p className="text-slate-600 leading-relaxed">
                  Deleting removes this camera from lists, panels, selectors, and operator scope, stops any running
                  sessions, queues camera-only uploaded videos for deletion, frees ID{' '}
                  <span className="font-mono font-semibold">{deleteTarget.camera_id}</span> for reuse, and keeps
                  historical detections labeled as <span className="font-semibold">(deleted camera)</span>.
                </p>
              </div>
            ) : null}

            <div className="rounded-lg border border-red-200 bg-red-50/50 p-3 space-y-3">
              <label className="flex items-start gap-2 text-xs font-medium text-red-900 cursor-pointer">
                <input
                  id="cam-permanent-erase"
                  type="checkbox"
                  checked={permanentErase}
                  onChange={(e) => {
                    setPermanentErase(e.target.checked)
                    setDeleteSubmitError('')
                  }}
                  className="mt-0.5 h-4 w-4 rounded border-red-300 text-red-600 focus:ring-red-500"
                />
                <span>
                  Also permanently delete this camera&apos;s detections, snapshots, samples, tracks, alerts and videos
                </span>
              </label>

              {permanentErase && (
                <div className="space-y-3 border-t border-red-200 pt-3 text-xs">
                  <p className="text-red-800">
                    Irreversible action: removes all linked detections, encrypted snapshots, replay box samples, reviews,
                    tracks, alerts, sessions, and camera-only videos, deletes the camera record, and stores a
                    counts-only tombstone.
                  </p>
                  <div>
                    <label htmlFor="erase-confirm-code" className="block font-medium text-slate-800 mb-1">
                      Confirm Camera ID ({deleteTarget.camera_id})
                    </label>
                    <input
                      id="erase-confirm-code"
                      type="text"
                      value={eraseConfirmCode}
                      onChange={(e) => setEraseConfirmCode(e.target.value.toUpperCase())}
                      placeholder={deleteTarget.camera_id}
                      className="w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm font-mono focus:border-red-500 focus:outline-none"
                    />
                  </div>
                  <div>
                    <label htmlFor="erase-reason-category" className="block font-medium text-slate-800 mb-1">
                      Reason category
                    </label>
                    <select
                      id="erase-reason-category"
                      value={eraseReasonCategory}
                      onChange={(e) => setEraseReasonCategory(e.target.value)}
                      className="w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm focus:border-red-500 focus:outline-none"
                    >
                      <option value="request">Admin request</option>
                      <option value="retention_policy">Retention policy</option>
                      <option value="error_entry">Entered in error</option>
                      <option value="test_data">Test data cleanup</option>
                      <option value="court_order">Court / legal order</option>
                      <option value="other">Other</option>
                    </select>
                  </div>
                  <div>
                    <label htmlFor="erase-reason-text" className="block font-medium text-slate-800 mb-1">
                      Reason (min 10 characters, no personal names)
                    </label>
                    <textarea
                      id="erase-reason-text"
                      rows={2}
                      value={eraseReason}
                      onChange={(e) => setEraseReason(e.target.value)}
                      placeholder="Document administrative reason for permanent erasure..."
                      className="w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm focus:border-red-500 focus:outline-none"
                    />
                  </div>
                </div>
              )}
            </div>

            {deleteSubmitError && (
              <p role="alert" className="text-xs font-medium text-red-700">
                {deleteSubmitError}
              </p>
            )}

            <div className="flex justify-end gap-2 border-t border-slate-100 pt-3">
              <button
                type="button"
                disabled={deleteSubmitting}
                onClick={closeDeleteModal}
                className="rounded-lg border border-slate-300 px-3.5 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50"
              >
                Cancel
              </button>
              <button
                type="submit"
                disabled={
                  deleteSubmitting ||
                  deletePreviewLoading ||
                  (permanentErase &&
                    (eraseConfirmCode.trim().toUpperCase() !== deleteTarget.camera_id ||
                      eraseReason.trim().length < 10))
                }
                className="rounded-lg bg-red-600 px-4 py-1.5 text-xs font-semibold text-white hover:bg-red-700 disabled:cursor-not-allowed disabled:opacity-50"
              >
                {deleteSubmitting
                  ? permanentErase
                    ? 'Erasing...'
                    : 'Deleting...'
                  : permanentErase
                    ? 'Permanently Erase Camera'
                    : 'Delete Camera'}
              </button>
            </div>
          </form>
        </div>
      )}
    </div>
  )
}
