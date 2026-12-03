import { useCallback, useMemo, useRef, useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import {
  AlertTriangle,
  ArrowDown,
  ArrowUp,
  Camera,
  CheckCircle2,
  ImagePlus,
  Layers,
  MapPin,
  Move,
  Pencil,
  Save,
  Trash2,
  Upload,
} from 'lucide-react'
import { EmptyState } from '../components/EmptyState'
import { ErrorState } from '../components/ErrorState'
import { FormField } from '../components/FormField'
import { LoadingSpinner } from '../components/LoadingSpinner'
import { StatusBadge } from '../components/StatusBadge'
import { useAsyncData } from '../hooks/useAsyncData'
import { useAuthedFloorPlanImage } from '../hooks/useAuthedImage'
import { useToast } from '../hooks/useToast'
import {
  getCameras,
  getFacilities,
  getFloorPlans,
  removeCameraPlacement,
  replaceFloorPlanImage,
  saveCameraPlacement,
  updateFloorPlan,
  uploadFloorPlan,
} from '../services/api'
import { validateFloorPlanFile } from '../utils/validators'

function clamp01(val) {
  return Math.max(0, Math.min(1, Number(val) || 0))
}

function markerColorClass(status) {
  if (status === 'online') return 'bg-emerald-600 border-white text-white ring-emerald-300'
  if (status === 'offline' || status === 'error') return 'bg-red-600 border-white text-white ring-red-300'
  if (status === 'connecting') return 'bg-amber-500 border-white text-slate-950 ring-amber-300'
  return 'bg-slate-600 border-white text-white ring-slate-300'
}

export function FloorPlansPage() {
  const { addToast } = useToast()
  const [searchParams, setSearchParams] = useSearchParams()
  const queryCameraId = searchParams.get('camera') || ''

  const [facilityFilter, setFacilityFilter] = useState('all')
  const [selectedPlanId, setSelectedPlanId] = useState('')
  const [selectedCameraId, setSelectedCameraId] = useState(queryCameraId)

  // Upload form
  const [uploadFacilityId, setUploadFacilityId] = useState('')
  const [uploadLocationId, setUploadLocationId] = useState('')
  const [uploadName, setUploadName] = useState('')
  const [uploadSortOrder, setUploadSortOrder] = useState(0)
  const [replaceActive, setReplaceActive] = useState(false)
  const [uploadFile, setUploadFile] = useState(null)
  const [uploadFileError, setUploadFileError] = useState('')
  const [uploading, setUploading] = useState(false)

  // Plan edit form (keyed override over selectedPlan to avoid effect setState)
  const [planMetaEdit, setPlanMetaEdit] = useState(null)
  const [savingMeta, setSavingMeta] = useState(false)
  const replaceInputRef = useRef(null)

  // Placement interaction state (keyed override over existing camera marker)
  const canvasRef = useRef(null)
  const draggingRef = useRef(false)
  const [draftEdit, setDraftEdit] = useState(null)
  const [savingPlacement, setSavingPlacement] = useState(false)

  const fetcher = useCallback(async () => {
    const [facilitiesRes, plansOverview, camerasRes] = await Promise.all([
      getFacilities(),
      getFloorPlans({
        facility_id: facilityFilter !== 'all' ? Number(facilityFilter) : null,
        include_inactive: true,
      }),
      getCameras(),
    ])
    return {
      facilities: facilitiesRes || [],
      overview: plansOverview || { plans: [], unplaced_cameras: [], stale_placements: [] },
      cameras: camerasRes || [],
    }
  }, [facilityFilter])

  const { data, loading, error, reload } = useAsyncData(fetcher)

  const facilities = useMemo(() => data?.facilities || [], [data])
  const plans = useMemo(() => data?.overview?.plans || [], [data])
  const unplacedCameras = useMemo(() => data?.overview?.unplaced_cameras || [], [data])
  const stalePlacements = useMemo(() => data?.overview?.stale_placements || [], [data])
  const allCameras = useMemo(() => data?.cameras || [], [data])

  // Sync default upload facility/location cleanly
  const effectiveUploadFacilityId = useMemo(() => {
    if (uploadFacilityId && facilities.some((f) => String(f.id) === String(uploadFacilityId))) {
      return String(uploadFacilityId)
    }
    return facilities[0] ? String(facilities[0].id) : ''
  }, [facilities, uploadFacilityId])

  const uploadLocations = useMemo(() => {
    const fac = facilities.find((f) => String(f.id) === String(effectiveUploadFacilityId))
    return fac?.locations || []
  }, [facilities, effectiveUploadFacilityId])

  const effectiveUploadLocationId = useMemo(() => {
    if (uploadLocationId && uploadLocations.some((l) => String(l.id) === String(uploadLocationId))) {
      return String(uploadLocationId)
    }
    return uploadLocations[0] ? String(uploadLocations[0].id) : ''
  }, [uploadLocations, uploadLocationId])

  const selectedPlan = useMemo(() => {
    if (selectedPlanId && plans.some((p) => String(p.id) === String(selectedPlanId))) {
      return plans.find((p) => String(p.id) === String(selectedPlanId)) || null
    }
    if (queryCameraId) {
      const targetCam = allCameras.find((c) => String(c.id) === String(queryCameraId))
      const placedMatch = plans.find((p) => p.id === targetCam?.placement?.floor_plan_id)
      if (placedMatch) return placedMatch
      const unplacedRec = unplacedCameras.find((u) => String(u.camera_id) === String(queryCameraId))
      const firstElig = unplacedRec?.eligible_floor_plan_ids?.[0]
      if (firstElig) {
        const p = plans.find((x) => x.id === firstElig)
        if (p) return p
      }
    }
    return plans.find((p) => p.is_active) || plans[0] || null
  }, [plans, selectedPlanId, queryCameraId, allCameras, unplacedCameras])

  const editingPlanName =
    planMetaEdit && planMetaEdit.planId === selectedPlan?.id
      ? planMetaEdit.name
      : selectedPlan?.name || ''
  const editingSortOrder =
    planMetaEdit && planMetaEdit.planId === selectedPlan?.id
      ? planMetaEdit.sortOrder
      : Number(selectedPlan?.sort_order ?? 0)

  const eligibleCamerasForPlan = useMemo(() => {
    if (!selectedPlan) return []
    const placedIds = new Set((selectedPlan.markers || []).map((m) => m.camera_id))
    const eligibleUnplacedIds = new Set(
      unplacedCameras
        .filter((u) => (u.eligible_floor_plan_ids || []).includes(selectedPlan.id))
        .map((u) => u.camera_id),
    )
    return allCameras.filter(
      (c) =>
        c.facility?.id === selectedPlan.facility_id &&
        (placedIds.has(c.id) || eligibleUnplacedIds.has(c.id) || c.location?.id === selectedPlan.location_id),
    )
  }, [selectedPlan, allCameras, unplacedCameras])

  const activeCameraId = useMemo(() => {
    if (selectedCameraId && eligibleCamerasForPlan.some((c) => String(c.id) === String(selectedCameraId))) {
      return String(selectedCameraId)
    }
    return eligibleCamerasForPlan[0] ? String(eligibleCamerasForPlan[0].id) : ''
  }, [selectedCameraId, eligibleCamerasForPlan])

  const activeCameraObj = useMemo(
    () => allCameras.find((c) => String(c.id) === String(activeCameraId)) || null,
    [allCameras, activeCameraId],
  )

  const placementTargetKey = selectedPlan && activeCameraObj ? `${selectedPlan.id}:${activeCameraObj.id}` : ''
  const existingMarker = useMemo(() => {
    if (!selectedPlan || !activeCameraObj) return null
    return (selectedPlan.markers || []).find((m) => m.camera_id === activeCameraObj.id) || null
  }, [selectedPlan, activeCameraObj])

  const draftCoords =
    draftEdit && draftEdit.key === placementTargetKey
      ? draftEdit.coords
      : existingMarker
        ? { x_norm: Number(existingMarker.x_norm), y_norm: Number(existingMarker.y_norm) }
        : null
  const placementNote =
    draftEdit && draftEdit.key === placementTargetKey
      ? draftEdit.note
      : existingMarker?.note || ''

  const setDraftCoords = (coords) => {
    setDraftEdit((prev) => ({
      key: placementTargetKey,
      coords,
      note: prev?.key === placementTargetKey ? prev.note : existingMarker?.note || '',
    }))
  }

  const setPlacementNote = (note) => {
    setDraftEdit((prev) => ({
      key: placementTargetKey,
      coords: prev?.key === placementTargetKey ? prev.coords : draftCoords,
      note,
    }))
  }

  const planImageUrl = selectedPlan ? selectedPlan.image_url : null
  const imageState = useAuthedFloorPlanImage(planImageUrl)

  const handleSelectCamera = (camIdStr) => {
    setSelectedCameraId(camIdStr)
    const next = new URLSearchParams(searchParams)
    if (camIdStr) next.set('camera', camIdStr)
    else next.delete('camera')
    setSearchParams(next, { replace: true })
  }

  const updateCoordsFromPointer = (clientX, clientY) => {
    if (!canvasRef.current || !selectedPlan || !selectedPlan.is_active || !activeCameraId) return
    const rect = canvasRef.current.getBoundingClientRect()
    if (!rect.width || !rect.height) return
    const x_norm = clamp01((clientX - rect.left) / rect.width)
    const y_norm = clamp01((clientY - rect.top) / rect.height)
    setDraftCoords({
      x_norm: Number(x_norm.toFixed(4)),
      y_norm: Number(y_norm.toFixed(4)),
    })
  }

  const handleUploadSubmit = async (e) => {
    e.preventDefault()
    const fileErr = validateFloorPlanFile(uploadFile)
    if (fileErr) {
      setUploadFileError(fileErr)
      return
    }
    if (!effectiveUploadFacilityId || !effectiveUploadLocationId) {
      addToast('Please select a facility and location first.', 'error')
      return
    }
    if (uploadName.trim().length < 2) {
      addToast('Floor plan name must be at least 2 characters.', 'error')
      return
    }
    setUploading(true)
    setUploadFileError('')
    try {
      const created = await uploadFloorPlan({
        facility_id: Number(effectiveUploadFacilityId),
        location_id: Number(effectiveUploadLocationId),
        name: uploadName.trim(),
        sort_order: Number(uploadSortOrder || 0),
        replace_active: replaceActive,
        file: uploadFile,
      })
      addToast(`Uploaded floor plan "${created.name}".`, 'success')
      setUploadName('')
      setUploadFile(null)
      setSelectedPlanId(String(created.id))
      await reload()
    } catch (err) {
      addToast(err?.message || 'Failed to upload floor plan.', 'error')
    } finally {
      setUploading(false)
    }
  }

  const handleReplaceImage = async (ev) => {
    const file = ev.target.files?.[0]
    ev.target.value = ''
    if (!file || !selectedPlan) return
    const fileErr = validateFloorPlanFile(file)
    if (fileErr) {
      addToast(fileErr, 'error')
      return
    }
    setSavingMeta(true)
    try {
      await replaceFloorPlanImage(selectedPlan.id, file)
      addToast(`Updated image for "${selectedPlan.name}".`, 'success')
      await reload()
    } catch (err) {
      addToast(err?.message || 'Failed to replace floor plan image.', 'error')
    } finally {
      setSavingMeta(false)
    }
  }

  const handleSavePlanMeta = async (e) => {
    e.preventDefault()
    if (!selectedPlan) return
    setSavingMeta(true)
    try {
      await updateFloorPlan(selectedPlan.id, {
        name: editingPlanName.trim(),
        sort_order: Number(editingSortOrder || 0),
      })
      addToast('Saved floor plan metadata.', 'success')
      await reload()
    } catch (err) {
      addToast(err?.message || 'Failed to update floor plan.', 'error')
    } finally {
      setSavingMeta(false)
    }
  }

  const handleTogglePlanActive = async (plan) => {
    setSavingMeta(true)
    try {
      await updateFloorPlan(plan.id, { is_active: !plan.is_active })
      addToast(`${plan.is_active ? 'Deactivated' : 'Activated'} "${plan.name}".`, 'success')
      await reload()
    } catch (err) {
      addToast(err?.message || 'Failed to toggle floor plan active state.', 'error')
    } finally {
      setSavingMeta(false)
    }
  }

  const handleMoveSort = async (plan, delta) => {
    setSavingMeta(true)
    try {
      await updateFloorPlan(plan.id, { sort_order: Number(plan.sort_order ?? 0) + delta })
      await reload()
    } catch (err) {
      addToast(err?.message || 'Failed to update sort order.', 'error')
    } finally {
      setSavingMeta(false)
    }
  }

  const handleSavePlacement = async () => {
    if (!selectedPlan || !activeCameraId || !draftCoords) return
    setSavingPlacement(true)
    try {
      await saveCameraPlacement(Number(activeCameraId), {
        floor_plan_id: selectedPlan.id,
        x_norm: clamp01(draftCoords.x_norm),
        y_norm: clamp01(draftCoords.y_norm),
        note: placementNote.trim() || null,
      })
      addToast(`Saved placement for ${activeCameraObj?.camera_code || 'camera'} on ${selectedPlan.name}.`, 'success')
      await reload()
    } catch (err) {
      addToast(err?.message || 'Failed to save camera placement.', 'error')
    } finally {
      setSavingPlacement(false)
    }
  }

  const handleRemovePlacement = async (camIdToRemove) => {
    setSavingPlacement(true)
    try {
      await removeCameraPlacement(Number(camIdToRemove))
      addToast('Camera placement removed.', 'success')
      setDraftCoords(null)
      await reload()
    } catch (err) {
      addToast(err?.message || 'Failed to remove camera placement.', 'error')
    } finally {
      setSavingPlacement(false)
    }
  }

  const handleCanvasKeyDown = (e) => {
    if (!selectedPlan?.is_active || !activeCameraId) return
    const step = e.shiftKey ? 0.002 : 0.02
    const cur = draftCoords || { x_norm: 0.5, y_norm: 0.5 }
    if (e.key === 'ArrowLeft') {
      e.preventDefault()
      setDraftCoords({ x_norm: Number(clamp01(cur.x_norm - step).toFixed(4)), y_norm: cur.y_norm })
    } else if (e.key === 'ArrowRight') {
      e.preventDefault()
      setDraftCoords({ x_norm: Number(clamp01(cur.x_norm + step).toFixed(4)), y_norm: cur.y_norm })
    } else if (e.key === 'ArrowUp') {
      e.preventDefault()
      setDraftCoords({ x_norm: cur.x_norm, y_norm: Number(clamp01(cur.y_norm - step).toFixed(4)) })
    } else if (e.key === 'ArrowDown') {
      e.preventDefault()
      setDraftCoords({ x_norm: cur.x_norm, y_norm: Number(clamp01(cur.y_norm + step).toFixed(4)) })
    } else if (e.key === 'Enter' && draftCoords) {
      e.preventDefault()
      handleSavePlacement()
    }
  }

  if (loading && !data) return <LoadingSpinner label="Loading floor plans and camera placements..." />
  if (error) return <ErrorState message={error} onRetry={reload} />

  return (
    <div className="space-y-6">
      {/* Header & Filter */}
      <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm flex flex-wrap items-center justify-between gap-4">
        <div className="flex items-start gap-2.5">
          <Layers className="h-5 w-5 text-sky-600 mt-0.5 shrink-0" />
          <div>
            <h2 className="text-base font-semibold text-slate-900">Floor Plans &amp; Camera Placement</h2>
            <p className="text-xs text-slate-500">
              Upload JPEG/PNG floor or area schematics per facility location and position cameras using normalized coordinates.
            </p>
          </div>
        </div>

        <div className="flex items-center gap-2">
          <label htmlFor="fp-facility-filter" className="text-xs font-medium text-slate-600">
            Facility Filter:
          </label>
          <select
            id="fp-facility-filter"
            value={facilityFilter}
            onChange={(e) => {
              setFacilityFilter(e.target.value)
              setSelectedPlanId('')
            }}
            className="rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-xs font-medium text-slate-900"
          >
            <option value="all">All Facilities</option>
            {facilities.map((f) => (
              <option key={f.id} value={String(f.id)}>
                {f.name}
              </option>
            ))}
          </select>
        </div>
      </div>

      {/* Main Layout: Plans List + Interactive Placement Canvas */}
      <div className="grid grid-cols-1 gap-6 xl:grid-cols-12">
        {/* Left column: Plans & Upload */}
        <div className="xl:col-span-4 space-y-5">
          <section className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm space-y-3">
            <h3 className="text-sm font-semibold text-slate-900">Registered Floor Plans ({plans.length})</h3>
            {plans.length === 0 ? (
              <EmptyState
                title="No floor plans uploaded yet"
                description="Upload a JPEG or PNG schematic below for a registered facility location."
              />
            ) : (
              <div className="space-y-2">
                {plans.map((plan) => {
                  const isSel = selectedPlan?.id === plan.id
                  return (
                    <div
                      key={plan.id}
                      className={`rounded-lg border p-3 transition-colors ${
                        isSel ? 'border-sky-500 bg-sky-50/70' : 'border-slate-200 bg-white hover:bg-slate-50'
                      }`}
                    >
                      <div className="flex items-start justify-between gap-2">
                        <button
                          type="button"
                          onClick={() => setSelectedPlanId(String(plan.id))}
                          className="text-left flex-1"
                        >
                          <p className="text-sm font-semibold text-slate-900">{plan.name}</p>
                          <p className="text-[11px] text-slate-600">{plan.location_path}</p>
                          <p className="text-[10px] font-mono text-slate-500 mt-0.5">
                            {plan.width_px}x{plan.height_px} • order {plan.sort_order} • {plan.marker_count ?? 0} cameras
                          </p>
                        </button>
                        <StatusBadge status={plan.is_active ? 'active' : 'inactive'} />
                      </div>

                      <div className="mt-2 flex flex-wrap items-center gap-1.5 border-t border-slate-100 pt-2">
                        <button
                          type="button"
                          disabled={savingMeta}
                          onClick={() => handleMoveSort(plan, -1)}
                          aria-label={`Move ${plan.name} up`}
                          className="rounded border border-slate-200 bg-white px-2 py-0.5 text-[11px] text-slate-700 hover:bg-slate-100"
                        >
                          <ArrowUp className="h-3 w-3 inline" />
                        </button>
                        <button
                          type="button"
                          disabled={savingMeta}
                          onClick={() => handleMoveSort(plan, 1)}
                          aria-label={`Move ${plan.name} down`}
                          className="rounded border border-slate-200 bg-white px-2 py-0.5 text-[11px] text-slate-700 hover:bg-slate-100"
                        >
                          <ArrowDown className="h-3 w-3 inline" />
                        </button>
                        <button
                          type="button"
                          disabled={savingMeta}
                          onClick={() => handleTogglePlanActive(plan)}
                          className="rounded border border-slate-200 bg-white px-2 py-0.5 text-[11px] font-medium text-slate-700 hover:bg-slate-100"
                        >
                          {plan.is_active ? 'Deactivate' : 'Activate'}
                        </button>
                      </div>
                    </div>
                  )
                })}
              </div>
            )}
          </section>

          {/* Upload Floor Plan Form */}
          <form onSubmit={handleUploadSubmit} className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm space-y-3">
            <h3 className="text-sm font-semibold text-slate-900 flex items-center gap-2">
              <ImagePlus className="h-4 w-4 text-sky-600" />
              Upload New Floor Plan
            </h3>

            <FormField id="fp-upload-fac" label="Facility" required>
              <select
                id="fp-upload-fac"
                value={effectiveUploadFacilityId}
                onChange={(e) => {
                  setUploadFacilityId(e.target.value)
                  setUploadLocationId('')
                }}
                className="w-full rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-sm"
              >
                {facilities.map((f) => (
                  <option key={f.id} value={String(f.id)}>
                    {f.name}
                  </option>
                ))}
              </select>
            </FormField>

            <FormField id="fp-upload-loc" label="Location" required>
              <select
                id="fp-upload-loc"
                value={effectiveUploadLocationId}
                onChange={(e) => setUploadLocationId(e.target.value)}
                className="w-full rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-sm"
              >
                {uploadLocations.map((l) => (
                  <option key={l.id} value={String(l.id)}>
                    {l.path || l.name} ({l.type})
                  </option>
                ))}
              </select>
            </FormField>

            <FormField id="fp-upload-name" label="Floor Plan Name" required>
              <input
                id="fp-upload-name"
                type="text"
                value={uploadName}
                onChange={(e) => setUploadName(e.target.value)}
                placeholder="e.g. Ground Floor Concourse"
                className="w-full rounded-lg border border-slate-300 px-3 py-1.5 text-sm"
              />
            </FormField>

            <div className="grid grid-cols-2 gap-3">
              <FormField id="fp-upload-sort" label="Sort Order">
                <input
                  id="fp-upload-sort"
                  type="number"
                  value={uploadSortOrder}
                  onChange={(e) => setUploadSortOrder(Number(e.target.value))}
                  className="w-full rounded-lg border border-slate-300 px-3 py-1.5 text-sm font-mono"
                />
              </FormField>

              <div className="flex items-end pb-1">
                <label className="flex items-center gap-2 text-xs text-slate-700 cursor-pointer">
                  <input
                    type="checkbox"
                    checked={replaceActive}
                    onChange={(e) => setReplaceActive(e.target.checked)}
                    className="h-4 w-4 rounded border-slate-300 text-sky-600"
                  />
                  <span>Replace existing active plan for location</span>
                </label>
              </div>
            </div>

            <FormField
              id="fp-upload-file"
              label="Floor Plan Image (JPEG or PNG, <= 10 MB)"
              required
              error={uploadFileError}
            >
              <input
                id="fp-upload-file"
                type="file"
                accept="image/jpeg,image/png,.jpg,.jpeg,.png"
                onChange={(e) => {
                  const f = e.target.files?.[0] || null
                  setUploadFile(f)
                  setUploadFileError(f ? validateFloorPlanFile(f) : '')
                }}
                className="block w-full text-xs text-slate-600 file:mr-2 file:rounded-md file:border file:border-slate-300 file:bg-slate-50 file:px-2.5 file:py-1 file:text-xs file:font-semibold"
              />
            </FormField>

            <button
              type="submit"
              disabled={uploading || !uploadFile || !uploadName.trim() || !effectiveUploadLocationId}
              className="w-full inline-flex items-center justify-center gap-1.5 rounded-lg bg-sky-600 px-4 py-2 text-sm font-semibold text-white hover:bg-sky-700 disabled:opacity-50"
            >
              <Upload className="h-4 w-4" />
              {uploading ? 'Uploading...' : 'Upload Floor Plan'}
            </button>
          </form>
        </div>

        {/* Right column: Selected Plan Interactive Placement Canvas */}
        <div className="xl:col-span-8 space-y-5">
          {!selectedPlan ? (
            <div className="rounded-xl border border-slate-200 bg-white p-8 shadow-sm">
              <EmptyState
                title="Select or upload a floor plan"
                description="Choose a registered floor plan from the left list to place cameras or update its schematic."
              />
            </div>
          ) : (
            <section className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm space-y-4">
              {/* Plan metadata & replace image toolbar */}
              <div className="flex flex-wrap items-end justify-between gap-3 border-b border-slate-100 pb-3">
                <form onSubmit={handleSavePlanMeta} className="flex flex-wrap items-end gap-2">
                  <div>
                    <label htmlFor="edit-plan-name" className="block text-[11px] font-medium text-slate-600">
                      Plan Name
                    </label>
                    <input
                      id="edit-plan-name"
                      type="text"
                      value={editingPlanName}
                      onChange={(e) =>
                        setPlanMetaEdit({
                          planId: selectedPlan.id,
                          name: e.target.value,
                          sortOrder: editingSortOrder,
                        })
                      }
                      className="rounded-lg border border-slate-300 px-2.5 py-1 text-sm font-medium"
                    />
                  </div>
                  <div>
                    <label htmlFor="edit-plan-sort" className="block text-[11px] font-medium text-slate-600">
                      Sort
                    </label>
                    <input
                      id="edit-plan-sort"
                      type="number"
                      value={editingSortOrder}
                      onChange={(e) =>
                        setPlanMetaEdit({
                          planId: selectedPlan.id,
                          name: editingPlanName,
                          sortOrder: Number(e.target.value),
                        })
                      }
                      className="w-20 rounded-lg border border-slate-300 px-2 py-1 text-sm font-mono"
                    />
                  </div>
                  <button
                    type="submit"
                    disabled={savingMeta || editingPlanName.trim().length < 2}
                    className="inline-flex items-center gap-1 rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-xs font-semibold text-slate-700 hover:bg-slate-50"
                  >
                    <Pencil className="h-3.5 w-3.5" />
                    Save Plan Details
                  </button>
                </form>

                <div className="flex items-center gap-2">
                  <input
                    ref={replaceInputRef}
                    type="file"
                    accept="image/jpeg,image/png,.jpg,.jpeg,.png"
                    onChange={handleReplaceImage}
                    className="hidden"
                  />
                  <button
                    type="button"
                    disabled={savingMeta}
                    onClick={() => replaceInputRef.current?.click()}
                    className="inline-flex items-center gap-1.5 rounded-lg border border-sky-300 bg-sky-50 px-3 py-1.5 text-xs font-semibold text-sky-900 hover:bg-sky-100"
                  >
                    <Upload className="h-3.5 w-3.5" />
                    Replace Image
                  </button>
                </div>
              </div>

              {!selectedPlan.is_active && (
                <div className="rounded-lg border border-amber-300 bg-amber-50 px-3 py-2 text-xs text-amber-950">
                  This floor plan is inactive. Activate it before saving new camera placements.
                </div>
              )}

              {/* Camera Selector & Placement Controls */}
              <div className="rounded-lg border border-slate-200 bg-slate-50 p-3 grid grid-cols-1 gap-3 md:grid-cols-12 items-end">
                <div className="md:col-span-5">
                  <label htmlFor="fp-place-camera" className="block text-xs font-medium text-slate-700 mb-1">
                    Camera to Place / Reposition
                  </label>
                  <select
                    id="fp-place-camera"
                    value={activeCameraId}
                    onChange={(e) => handleSelectCamera(e.target.value)}
                    className="w-full rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 text-sm"
                  >
                    {eligibleCamerasForPlan.length === 0 ? (
                      <option value="">No eligible cameras in this plan location</option>
                    ) : (
                      eligibleCamerasForPlan.map((cam) => (
                        <option key={cam.id} value={String(cam.id)}>
                          {cam.camera_id} — {cam.name} ({cam.placement?.status || 'unplaced'})
                        </option>
                      ))
                    )}
                  </select>
                </div>

                <div className="md:col-span-4">
                  <label htmlFor="fp-place-note" className="block text-xs font-medium text-slate-700 mb-1">
                    Placement Note (optional, max 100 chars)
                  </label>
                  <input
                    id="fp-place-note"
                    type="text"
                    maxLength={100}
                    value={placementNote}
                    onChange={(e) => setPlacementNote(e.target.value)}
                    placeholder="e.g. Ceiling pillar facing gate"
                    className="w-full rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 text-sm"
                  />
                </div>

                <div className="md:col-span-3 flex flex-wrap gap-1.5">
                  <button
                    type="button"
                    disabled={savingPlacement || !selectedPlan.is_active || !activeCameraId || !draftCoords}
                    onClick={handleSavePlacement}
                    data-testid="save-placement-button"
                    className="flex-1 inline-flex items-center justify-center gap-1 rounded-lg bg-sky-600 px-3 py-1.5 text-xs font-semibold text-white hover:bg-sky-700 disabled:opacity-50"
                  >
                    <Save className="h-3.5 w-3.5" />
                    Save Placement
                  </button>
                  {activeCameraObj?.placement?.floor_plan_id === selectedPlan.id && (
                    <button
                      type="button"
                      disabled={savingPlacement}
                      onClick={() => handleRemovePlacement(activeCameraObj.id)}
                      aria-label="Remove camera placement"
                      className="inline-flex items-center gap-1 rounded-lg border border-red-300 bg-red-50 px-2.5 py-1.5 text-xs font-semibold text-red-800 hover:bg-red-100"
                    >
                      <Trash2 className="h-3.5 w-3.5" />
                      Remove
                    </button>
                  )}
                </div>

                <div className="md:col-span-12 flex flex-wrap items-center justify-between gap-2 text-[11px] text-slate-600">
                  <span className="inline-flex items-center gap-1">
                    <Move className="h-3.5 w-3.5 text-sky-600" />
                    Click or drag on the plan to set coordinates. Focus the canvas and use Arrow keys (hold Shift for fine nudge), then press Enter or Save Placement.
                  </span>
                  <span data-testid="draft-coords-readout" className="font-mono font-semibold text-slate-900">
                    {draftCoords
                      ? `x=${draftCoords.x_norm.toFixed(4)}, y=${draftCoords.y_norm.toFixed(4)}`
                      : 'Click canvas to position camera'}
                  </span>
                </div>
              </div>

              {/* Aspect-ratio-locked Floor Plan Placement Canvas */}
              <div className="rounded-xl border border-slate-300 bg-slate-100 p-2 overflow-hidden">
                <div
                  ref={canvasRef}
                  tabIndex={0}
                  role="application"
                  aria-label={`Floor plan placement canvas for ${selectedPlan.name}`}
                  data-testid="floorplan-placement-canvas"
                  onKeyDown={handleCanvasKeyDown}
                  onPointerDown={(e) => {
                    draggingRef.current = true
                    updateCoordsFromPointer(e.clientX, e.clientY)
                  }}
                  onPointerMove={(e) => {
                    if (draggingRef.current) {
                      updateCoordsFromPointer(e.clientX, e.clientY)
                    }
                  }}
                  onPointerUp={() => {
                    draggingRef.current = false
                  }}
                  onPointerLeave={() => {
                    draggingRef.current = false
                  }}
                  style={{ aspectRatio: `${selectedPlan.width_px} / ${selectedPlan.height_px}` }}
                  className="relative w-full overflow-hidden rounded-lg bg-slate-200 cursor-crosshair select-none focus:outline-none focus:ring-2 focus:ring-sky-500"
                >
                  {imageState.src ? (
                    <img
                      src={imageState.src}
                      alt={selectedPlan.name}
                      draggable={false}
                      className="h-full w-full object-fill pointer-events-none select-none"
                    />
                  ) : (
                    <div className="flex h-full w-full items-center justify-center text-xs text-slate-500">
                      {imageState.loading ? 'Loading schematic...' : imageState.error || 'Floor plan image unavailable'}
                    </div>
                  )}

                  {/* Existing placed camera markers (skipping currently drafted camera to avoid double pin) */}
                  {(selectedPlan.markers || [])
                    .filter((m) => String(m.camera_id) !== String(activeCameraId))
                    .map((mk) => (
                      <button
                        key={mk.camera_id}
                        type="button"
                        onPointerDown={(e) => {
                          e.stopPropagation()
                          handleSelectCamera(String(mk.camera_id))
                        }}
                        style={{ left: `${mk.x_norm * 100}%`, top: `${mk.y_norm * 100}%` }}
                        title={`${mk.camera_code} — ${mk.name} (${mk.status})`}
                        className={`absolute -translate-x-1/2 -translate-y-1/2 flex items-center gap-1 rounded-full border-2 px-2 py-0.5 text-[10px] font-mono font-bold shadow-md ring-2 ${markerColorClass(mk.status)}`}
                      >
                        <Camera className="h-3 w-3" />
                        <span>{mk.camera_code}</span>
                      </button>
                    ))}

                  {/* Draft / Active Selected Camera Marker */}
                  {activeCameraId && draftCoords && (
                    <div
                      data-testid="active-placement-marker"
                      style={{ left: `${draftCoords.x_norm * 100}%`, top: `${draftCoords.y_norm * 100}%` }}
                      className="pointer-events-none absolute -translate-x-1/2 -translate-y-1/2 flex items-center gap-1 rounded-full border-2 border-white bg-sky-600 px-2.5 py-1 text-[11px] font-mono font-bold text-white shadow-lg ring-4 ring-sky-300"
                    >
                      <MapPin className="h-3.5 w-3.5" />
                      <span>{activeCameraObj?.camera_code || 'CAM'}</span>
                    </div>
                  )}
                </div>
              </div>

              {/* Camera operational status legend */}
              <div className="flex flex-wrap items-center gap-4 text-[11px] text-slate-600">
                <span className="inline-flex items-center gap-1.5">
                  <span className="h-2.5 w-2.5 rounded-full bg-emerald-600" /> Online
                </span>
                <span className="inline-flex items-center gap-1.5">
                  <span className="h-2.5 w-2.5 rounded-full bg-amber-500" /> Connecting
                </span>
                <span className="inline-flex items-center gap-1.5">
                  <span className="h-2.5 w-2.5 rounded-full bg-red-600" /> Offline / Error
                </span>
                <span className="inline-flex items-center gap-1.5">
                  <span className="h-2.5 w-2.5 rounded-full bg-slate-600" /> Configured / Disabled
                </span>
              </div>
            </section>
          )}
        </div>
      </div>

      {/* Unplaced Cameras & Stale Placements Panels */}
      <div className="grid grid-cols-1 gap-6 lg:grid-cols-2">
        <section className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm space-y-3" data-testid="unplaced-cameras-panel">
          <div className="flex items-center justify-between">
            <h3 className="text-sm font-semibold text-slate-900">Unplaced Cameras ({unplacedCameras.length})</h3>
            <CheckCircle2 className="h-4 w-4 text-slate-400" />
          </div>
          {unplacedCameras.length === 0 ? (
            <p className="text-xs text-slate-500">All cameras for the selected filter are placed on active floor plans.</p>
          ) : (
            <div className="space-y-2 max-h-64 overflow-y-auto">
              {unplacedCameras.map((u) => (
                <div
                  key={u.camera_id}
                  className="rounded-lg border border-slate-200 bg-slate-50 p-2.5 flex flex-wrap items-center justify-between gap-2 text-xs"
                >
                  <div>
                    <p className="font-semibold text-slate-900">
                      <span className="font-mono">{u.camera_code}</span> — {u.name}
                    </p>
                    <p className="text-[11px] text-slate-600">{u.location_path}</p>
                    <p className="text-[10px] text-slate-500">
                      Status: {u.placement_status === 'plan_inactive' ? 'Needs re-placement (plan inactive)' : 'Unplaced'}
                      {(u.eligible_floor_plan_ids || []).length > 0
                        ? ` • ${u.eligible_floor_plan_ids.length} eligible plan(s)`
                        : ' • No matching active floor plan yet'}
                    </p>
                  </div>
                  {(u.eligible_floor_plan_ids || []).length > 0 && (
                    <button
                      type="button"
                      onClick={() => {
                        setSelectedPlanId(String(u.eligible_floor_plan_ids[0]))
                        handleSelectCamera(String(u.camera_id))
                      }}
                      className="rounded-md border border-sky-300 bg-white px-2.5 py-1 text-[11px] font-semibold text-sky-800 hover:bg-sky-50"
                    >
                      Select to Place
                    </button>
                  )}
                </div>
              ))}
            </div>
          )}
        </section>

        <section className="rounded-xl border border-amber-200 bg-white p-4 shadow-sm space-y-3" data-testid="stale-placements-panel">
          <div className="flex items-center justify-between">
            <h3 className="text-sm font-semibold text-slate-900 flex items-center gap-1.5">
              <AlertTriangle className="h-4 w-4 text-amber-600" />
              Stale Placements ({stalePlacements.length})
            </h3>
          </div>
          {stalePlacements.length === 0 ? (
            <p className="text-xs text-slate-500">No stale or location-mismatched camera placements.</p>
          ) : (
            <div className="space-y-2 max-h-64 overflow-y-auto">
              {stalePlacements.map((s) => (
                <div
                  key={s.camera_id}
                  className="rounded-lg border border-amber-300 bg-amber-50/70 p-2.5 flex flex-wrap items-center justify-between gap-2 text-xs"
                >
                  <div>
                    <p className="font-semibold text-amber-950">
                      <span className="font-mono">{s.camera_code}</span> — {s.name}
                    </p>
                    <p className="text-[11px] text-amber-900">
                      Previous plan: {s.floor_plan_name} • Needs re-placement ({s.reason})
                    </p>
                  </div>
                  <button
                    type="button"
                    disabled={savingPlacement}
                    onClick={() => handleRemovePlacement(s.camera_id)}
                    className="rounded-md border border-amber-400 bg-white px-2.5 py-1 text-[11px] font-semibold text-amber-950 hover:bg-amber-100"
                  >
                    Clear Stale Placement
                  </button>
                </div>
              ))}
            </div>
          )}
        </section>
      </div>
    </div>
  )
}
