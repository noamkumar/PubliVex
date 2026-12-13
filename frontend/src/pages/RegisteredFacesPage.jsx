import { useCallback, useEffect, useRef, useState } from 'react'
import {
  AlertTriangle,
  CheckCircle2,
  Eye,
  LayoutGrid,
  List,
  Pencil,
  Plus,
  Power,
  RefreshCw,
  ShieldCheck,
  Trash2,
  Upload,
  User,
  X,
  XCircle,
} from 'lucide-react'
import { ConfirmModal } from '../components/ConfirmModal'
import { DataTable } from '../components/DataTable'
import { EmptyState } from '../components/EmptyState'
import { ErrorState } from '../components/ErrorState'
import { FilterBar } from '../components/FilterBar'
import { FormField } from '../components/FormField'
import { LoadingSpinner } from '../components/LoadingSpinner'
import { StatusBadge } from '../components/StatusBadge'
import { useAuth } from '../hooks/useAuth'
import { useAuthedImage } from '../hooks/useAuthedImage'
import { useNotifications } from '../hooks/useNotifications'
import { useToast } from '../hooks/useToast'
import {
  addPersonReferencePhoto,
  analyzePhoto,
  deletePersonDemo,
  enrollPerson,
  erasePersonData,
  getPerson,
  getPersonDeletePreview,
  getPersonErasurePreview,
  getPersons,
  removePersonReferencePhoto,
  setPersonActive,
  updatePerson,
} from '../services/api'
import { formatDateTime } from '../utils/formatters'
import { withRequestSignal } from '../services/requestSignal'
import { validateFaceFile, validatePersonEditForm } from '../utils/validators'

const PAGE_SIZE = 20

function formatCaseTypeStatus(caseType) {
  return caseType === 'missing_child' ? 'missing child' : caseType
}

function AuthedPersonImage({ personId, variant = 'thumbnail', embeddingId = null, hasImage, alt, className = '' }) {
  const { hasPermission } = useAuth()
  const canViewBiometric = typeof hasPermission === 'function' ? hasPermission('biometric_view') : true
  const { src, loading, error } = useAuthedImage(
    personId,
    variant,
    Boolean(hasImage && canViewBiometric),
    embeddingId,
  )

  if (!canViewBiometric && hasImage) {
    return (
      <div
        data-testid="person-biometric-restricted"
        className={`flex items-center justify-center rounded-lg border border-slate-300 bg-slate-100 px-1 text-center text-[10px] font-medium text-slate-600 ${className}`}
      >
        Restricted
      </div>
    )
  }

  if (!hasImage) {
    return (
      <div
        className={`flex items-center justify-center rounded-lg border border-slate-200 bg-slate-100 text-slate-400 ${className}`}
        aria-label={`${alt} (no reference image)`}
      >
        <User className="h-5 w-5" />
      </div>
    )
  }

  if (loading && !src) {
    return (
      <div
        className={`flex items-center justify-center rounded-lg border border-slate-200 bg-slate-100 text-[10px] text-slate-400 ${className}`}
      >
        Loading
      </div>
    )
  }

  if (error || !src) {
    return (
      <div
        className={`flex items-center justify-center rounded-lg border border-red-200 bg-red-50 text-[10px] text-red-600 ${className}`}
        title={error || 'Unable to load image'}
      >
        Unavailable
      </div>
    )
  }

  return <img src={src} alt={alt} loading="lazy" decoding="async" className={`rounded-lg object-cover border border-slate-200 bg-slate-100 ${className}`} />
}

export function RegisteredFacesPage() {
  const { role, hasPermission, deploymentMode } = useAuth()
  const isAdmin = role === 'admin'
  const isOperationalMode = deploymentMode === 'operational'
  const canEnroll = typeof hasPermission === 'function' ? hasPermission('enroll') : role !== 'viewer'
  const { addToast } = useToast()
  const { lastPersonEvent } = useNotifications()

  const [searchInput, setSearchInput] = useState('')
  const [debouncedSearch, setDebouncedSearch] = useState('')
  const [statusFilter, setStatusFilter] = useState('all')
  const [enrollmentFilter, setEnrollmentFilter] = useState('all')
  const [caseFilter, setCaseFilter] = useState('all')
  const [page, setPage] = useState(1)
  const [viewMode, setViewMode] = useState('table')

  const [listData, setListData] = useState({ items: [], total: 0, page: 1, page_size: PAGE_SIZE })
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')

  const [viewingPersonId, setViewingPersonId] = useState(null)
  const [viewingDetail, setViewingDetail] = useState(null)
  const [loadingDetail, setLoadingDetail] = useState(false)
  const [detailError, setDetailError] = useState('')

  const [editingPerson, setEditingPerson] = useState(null)
  const [editForm, setEditForm] = useState({ display_name: '', case_type: 'missing_child', notes: '' })
  const [editTouched, setEditTouched] = useState({})
  const [savingEdit, setSavingEdit] = useState(false)

  const [deactivateTarget, setDeactivateTarget] = useState(null)
  const [deactivateReason, setDeactivateReason] = useState('')
  const [reactivateTarget, setReactivateTarget] = useState(null)
  const [togglingStatus, setTogglingStatus] = useState(false)

  const [enrollTarget, setEnrollTarget] = useState(null)
  const [enrollMode, setEnrollMode] = useState('enroll')
  const [enrollFile, setEnrollFile] = useState(null)
  const [enrollPreviewUrl, setEnrollPreviewUrl] = useState('')
  const [enrollAnalysis, setEnrollAnalysis] = useState(null)
  const [analyzingEnroll, setAnalyzingEnroll] = useState(false)
  const [enrollAnalysisError, setEnrollAnalysisError] = useState('')
  const [enrollAuthConfirmed, setEnrollAuthConfirmed] = useState(false)
  const [enrollAckWarnings, setEnrollAckWarnings] = useState(false)
  const [replaceReason, setReplaceReason] = useState('')
  const [savingEnroll, setSavingEnroll] = useState(false)
  const [removingEmbeddingId, setRemovingEmbeddingId] = useState(null)
  const [removePhotoError, setRemovePhotoError] = useState('')

  const [eraseTarget, setEraseTarget] = useState(null)
  const [erasePreview, setErasePreview] = useState(null)
  const [loadingErasePreview, setLoadingErasePreview] = useState(false)
  const [erasePreviewError, setErasePreviewError] = useState('')
  const [eraseReasonCategory, setEraseReasonCategory] = useState('request')
  const [eraseReason, setEraseReason] = useState('')
  const [eraseConfirmRef, setEraseConfirmRef] = useState('')
  const [erasingPerson, setErasingPerson] = useState(false)
  const [eraseError, setEraseError] = useState('')

  const [deleteTarget, setDeleteTarget] = useState(null)
  const [deleteMode, setDeleteMode] = useState('all')
  const [deletePreview, setDeletePreview] = useState(null)
  const [loadingDeletePreview, setLoadingDeletePreview] = useState(false)
  const [deletePreviewError, setDeletePreviewError] = useState('')
  const [deletingPerson, setDeletingPerson] = useState(false)
  const [deleteError, setDeleteError] = useState('')

  useEffect(() => {
    const timer = setTimeout(() => {
      setDebouncedSearch(searchInput)
      setPage(1)
    }, 250)
    return () => clearTimeout(timer)
  }, [searchInput])

  useEffect(() => {
    return () => {
      if (enrollPreviewUrl) URL.revokeObjectURL(enrollPreviewUrl)
    }
  }, [enrollPreviewUrl])

  const loadAbortRef = useRef(null)

  const loadPersons = useCallback(async () => {
    if (loadAbortRef.current) {
      try {
        loadAbortRef.current.abort()
      } catch {
        // Ignore abort cleanup error
      }
    }
    const controller = typeof AbortController === 'function' ? new AbortController() : null
    loadAbortRef.current = controller
    setLoading(true)
    setError('')
    try {
      const res = await withRequestSignal(controller?.signal, () =>
        getPersons({
          q: debouncedSearch.trim(),
          status: statusFilter,
          enrollment_status: enrollmentFilter,
          case_type: caseFilter,
          page,
          page_size: PAGE_SIZE,
        }),
      )
      if (!controller?.signal?.aborted) {
        setListData(res || { items: [], total: 0, page: 1, page_size: PAGE_SIZE })
      }
    } catch (err) {
      if (err?.name === 'AbortError' || controller?.signal?.aborted) return
      setError(err?.message || 'Failed to load registered profiles.')
    } finally {
      if (!controller?.signal?.aborted) {
        setLoading(false)
      }
    }
  }, [debouncedSearch, statusFilter, enrollmentFilter, caseFilter, page])

  useEffect(() => {
    let active = true
    Promise.resolve().then(() => {
      if (active) {
        loadPersons()
      }
    })
    return () => {
      active = false
    }
  }, [loadPersons])

  useEffect(() => {
    if (!lastPersonEvent?.type) return undefined
    let active = true
    Promise.resolve().then(() => {
      if (!active) return
      loadPersons()
      if (viewingPersonId !== null && lastPersonEvent.person_id === viewingPersonId) {
        if (lastPersonEvent.type === 'person_deleted') {
          setViewingPersonId(null)
          setViewingDetail(null)
        } else {
          getPerson(viewingPersonId)
            .then((detail) => {
              if (active) setViewingDetail(detail)
            })
            .catch(() => {})
        }
      }
    })
    return () => {
      active = false
    }
  }, [lastPersonEvent, loadPersons, viewingPersonId])

  const openViewModal = async (row) => {
    setViewingPersonId(row.id)
    setViewingDetail(null)
    setDetailError('')
    setRemovePhotoError('')
    setLoadingDetail(true)
    try {
      const detail = await getPerson(row.id)
      setViewingDetail(detail)
    } catch (err) {
      setDetailError(err?.message || 'Failed to load person details.')
    } finally {
      setLoadingDetail(false)
    }
  }

  const handleRemoveReferencePhoto = async (personId, embeddingId) => {
    setRemovingEmbeddingId(embeddingId)
    setRemovePhotoError('')
    try {
      const updated = await removePersonReferencePhoto(personId, embeddingId, 'Operator removed photo')
      setViewingDetail(updated)
      addToast('Removed reference photo.', 'success')
      await loadPersons()
    } catch (err) {
      setRemovePhotoError(err?.message || 'Failed to remove reference photo.')
    } finally {
      setRemovingEmbeddingId(null)
    }
  }

  const openEditModal = async (row) => {
    setEditingPerson(row)
    setEditForm({
      display_name: row.display_name || '',
      case_type: row.case_type || 'missing_child',
      notes: '',
    })
    setEditTouched({})
    try {
      const detail = await getPerson(row.id)
      setEditingPerson(detail)
      setEditForm({
        display_name: detail.display_name || '',
        case_type: detail.case_type || 'missing_child',
        notes: detail.notes || '',
      })
    } catch {
      // Keep basic list row fields if detail refresh fails
    }
  }

  const editErrors = validatePersonEditForm(editForm)
  const isEditValid = Object.keys(editErrors).length === 0

  const handleSaveEdit = async (e) => {
    e.preventDefault()
    setEditTouched({ display_name: true, case_type: true, notes: true })
    if (!isEditValid || !editingPerson) return

    setSavingEdit(true)
    try {
      await updatePerson(editingPerson.id, {
        display_name: editForm.display_name.trim(),
        case_type: editForm.case_type,
        notes: editForm.notes.trim(),
      })
      addToast(`Updated profile ${editingPerson.case_ref}.`, 'success')
      setEditingPerson(null)
      await loadPersons()
    } catch (err) {
      addToast(err?.message || 'Failed to update profile.', 'error')
    } finally {
      setSavingEdit(false)
    }
  }

  const openEraseModal = async (row) => {
    setEraseTarget(row)
    setErasePreview(null)
    setErasePreviewError('')
    setEraseReasonCategory('request')
    setEraseReason('')
    setEraseConfirmRef('')
    setEraseError('')
    setLoadingErasePreview(true)
    try {
      const preview = await getPersonErasurePreview(row.id)
      setErasePreview(preview)
    } catch (err) {
      setErasePreviewError(err?.message || 'Unable to load erasure impact summary.')
    } finally {
      setLoadingErasePreview(false)
    }
  }

  const closeEraseModal = () => {
    if (erasingPerson) return
    setEraseTarget(null)
    setErasePreview(null)
    setErasePreviewError('')
    setEraseError('')
  }

  const handleConfirmErase = async (e) => {
    e.preventDefault()
    if (!eraseTarget) return
    if (eraseConfirmRef.trim() !== eraseTarget.case_ref || eraseReason.trim().length < 10) return
    setErasingPerson(true)
    setEraseError('')
    try {
      const res = await erasePersonData(eraseTarget.id, {
        confirm_case_ref: eraseConfirmRef.trim(),
        reason_category: eraseReasonCategory,
        reason: eraseReason.trim(),
      })
      addToast(
        `Permanently erased data (${res?.erasure_ref || 'tombstone recorded'}).`,
        'success',
      )
      setEraseTarget(null)
      setErasePreview(null)
      if (viewingPersonId === eraseTarget.id) {
        setViewingPersonId(null)
        setViewingDetail(null)
      }
      await loadPersons()
    } catch (err) {
      const msg = err?.message || 'Failed to erase person data.'
      setEraseError(msg)
      addToast(msg, 'error')
    } finally {
      setErasingPerson(false)
    }
  }

  const openDeleteModal = async (row) => {
    setDeleteTarget(row)
    setDeleteMode('all')
    setDeletePreview(null)
    setDeletePreviewError('')
    setDeleteError('')
    setLoadingDeletePreview(true)
    try {
      const preview = await getPersonDeletePreview(row.id)
      setDeletePreview(preview)
    } catch (err) {
      setDeletePreviewError(err?.message || 'Unable to load deletion impact summary.')
    } finally {
      setLoadingDeletePreview(false)
    }
  }

  const closeDeleteModal = () => {
    if (deletingPerson) return
    setDeleteTarget(null)
    setDeletePreview(null)
    setDeletePreviewError('')
    setDeleteError('')
  }

  const handleConfirmDemoDelete = async (e) => {
    e.preventDefault()
    if (!deleteTarget || deletingPerson) return
    setDeletingPerson(true)
    setDeleteError('')
    try {
      const targetId = deleteTarget.id
      const res = await deletePersonDemo(targetId, deleteMode)
      const isFull = (res?.mode || deleteMode) === 'all'
      addToast(
        isFull
          ? `Deleted ${deleteTarget.display_name} and ${res?.detections_deleted ?? 0} detections.`
          : `Removed ${deleteTarget.display_name} from recognition (history retained).`,
        'success',
      )
      setDeleteTarget(null)
      setDeletePreview(null)
      if (viewingPersonId === targetId) {
        if (isFull) {
          setViewingPersonId(null)
          setViewingDetail(null)
        } else {
          getPerson(targetId)
            .then((d) => setViewingDetail(d))
            .catch(() => {})
        }
      }
      if (editingPerson?.id === targetId && isFull) {
        setEditingPerson(null)
      }
      await loadPersons()
    } catch (err) {
      const msg = err?.message || 'Failed to delete face profile.'
      setDeleteError(msg)
      addToast(msg, 'error')
    } finally {
      setDeletingPerson(false)
    }
  }

  const handleConfirmDeactivate = async (e) => {
    e.preventDefault()
    if (!deactivateTarget) return
    const trimmed = deactivateReason.trim()
    if (trimmed.length < 3) {
      addToast('Deactivation reason must be at least 3 characters.', 'error')
      return
    }
    setTogglingStatus(true)
    try {
      await setPersonActive(deactivateTarget.id, false, trimmed)
      addToast(`Deactivated profile ${deactivateTarget.case_ref}.`, 'success')
      setDeactivateTarget(null)
      setDeactivateReason('')
      await loadPersons()
    } catch (err) {
      addToast(err?.message || 'Failed to deactivate profile.', 'error')
    } finally {
      setTogglingStatus(false)
    }
  }

  const handleConfirmReactivate = async () => {
    if (!reactivateTarget) return
    setTogglingStatus(true)
    try {
      await setPersonActive(reactivateTarget.id, true)
      addToast(`Reactivated profile ${reactivateTarget.case_ref}.`, 'success')
      setReactivateTarget(null)
      await loadPersons()
    } catch (err) {
      addToast(err?.message || 'Failed to reactivate profile.', 'error')
    } finally {
      setTogglingStatus(false)
    }
  }

  const openEnrollModal = (row, explicitMode = null) => {
    const activeCount = Number(row.active_photo_count ?? (row.has_reference_image ? 1 : 0))
    const maxPhotos = Number(row.max_reference_photos || 5)
    let nextMode = explicitMode
    if (!row.has_reference_image) {
      nextMode = 'enroll'
    } else if (!nextMode) {
      nextMode = activeCount < maxPhotos ? 'add_photo' : 'replace'
    }
    setEnrollTarget(row)
    setEnrollMode(nextMode)
    setEnrollFile(null)
    if (enrollPreviewUrl) URL.revokeObjectURL(enrollPreviewUrl)
    setEnrollPreviewUrl('')
    setEnrollAnalysis(null)
    setEnrollAnalysisError('')
    setEnrollAuthConfirmed(false)
    setEnrollAckWarnings(false)
    setReplaceReason('')
  }

  const closeEnrollModal = () => {
    setEnrollTarget(null)
    setEnrollFile(null)
    if (enrollPreviewUrl) URL.revokeObjectURL(enrollPreviewUrl)
    setEnrollPreviewUrl('')
    setEnrollAnalysis(null)
    setEnrollAnalysisError('')
  }

  const handleEnrollFileChange = (e) => {
    const file = e.target.files?.[0] || null
    setEnrollAnalysis(null)
    setEnrollAnalysisError('')
    setEnrollAckWarnings(false)

    if (enrollPreviewUrl) {
      URL.revokeObjectURL(enrollPreviewUrl)
      setEnrollPreviewUrl('')
    }

    if (!file) {
      setEnrollFile(null)
      return
    }

    const fileErr = validateFaceFile(file)
    if (fileErr) {
      setEnrollFile(null)
      setEnrollAnalysisError(fileErr)
      return
    }

    setEnrollFile(file)
    setEnrollPreviewUrl(URL.createObjectURL(file))
  }

  const handleRunEnrollCheck = async () => {
    if (!enrollFile) {
      setEnrollAnalysisError('Select a JPG or PNG photo first.')
      return
    }
    setAnalyzingEnroll(true)
    setEnrollAnalysisError('')
    setEnrollAnalysis(null)
    try {
      const res = await analyzePhoto(enrollFile)
      setEnrollAnalysis(res)
    } catch (err) {
      setEnrollAnalysisError(err?.message || 'Face analysis failed.')
    } finally {
      setAnalyzingEnroll(false)
    }
  }

  const targetActivePhotoCount = Number(
    enrollTarget?.active_photo_count ?? (enrollTarget?.has_reference_image ? 1 : 0),
  )
  const targetMaxPhotos = Number(enrollTarget?.max_reference_photos || 5)
  const canAddMorePhotos = Boolean(enrollTarget?.has_reference_image) && targetActivePhotoCount < targetMaxPhotos
  const isReplacement = Boolean(enrollTarget?.has_reference_image) && enrollMode === 'replace'
  const isAddPhoto = Boolean(enrollTarget?.has_reference_image) && enrollMode === 'add_photo'
  const hasAnalysisWarnings = Boolean(enrollAnalysis?.warnings?.length)
  const enrollCanSubmit =
    Boolean(enrollTarget) &&
    Boolean(enrollFile) &&
    Boolean(enrollAuthConfirmed) &&
    (!isAddPhoto || canAddMorePhotos) &&
    (!isReplacement || replaceReason.trim().length >= 5) &&
    (!enrollAnalysis || enrollAnalysis.can_enroll) &&
    (!hasAnalysisWarnings || enrollAckWarnings)

  const handleSubmitEnroll = async (e) => {
    e.preventDefault()
    if (!enrollTarget || !enrollFile) return
    setSavingEnroll(true)
    setEnrollAnalysisError('')
    try {
      let res
      if (isAddPhoto) {
        res = await addPersonReferencePhoto(enrollTarget.id, {
          photo: enrollFile,
          authorization_confirmed: enrollAuthConfirmed,
          acknowledge_warnings: enrollAckWarnings,
        })
        addToast(
          `Added reference photo (${res?.person?.active_photo_count ?? targetActivePhotoCount + 1}/${targetMaxPhotos}) for ${res?.person?.case_ref || enrollTarget.case_ref}.`,
          'success',
        )
      } else {
        res = await enrollPerson(enrollTarget.id, {
          photo: enrollFile,
          authorization_confirmed: enrollAuthConfirmed,
          acknowledge_warnings: enrollAckWarnings,
          replace: isReplacement,
          replace_reason: isReplacement ? replaceReason.trim() : '',
        })
        addToast(
          `${isReplacement ? 'Re-enrolled' : 'Enrolled'} ${res?.person?.case_ref || enrollTarget.case_ref}.`,
          'success',
        )
      }
      const targetId = enrollTarget.id
      closeEnrollModal()
      await loadPersons()
      if (viewingPersonId === targetId) {
        try {
          const refreshed = await getPerson(targetId)
          setViewingDetail(refreshed)
        } catch {
          // Best-effort refresh of already-open detail dialog.
        }
      }
    } catch (err) {
      if (err?.data?.analysis) {
        setEnrollAnalysis(err.data.analysis)
      }
      setEnrollAnalysisError(err?.message || 'Enrollment failed.')
    } finally {
      setSavingEnroll(false)
    }
  }

  const persons = listData?.items || []
  const total = listData?.total || 0
  const totalPages = Math.max(1, Math.ceil(total / PAGE_SIZE))

  const columns = [
    {
      key: 'photo',
      header: 'Photo',
      render: (row) => (
        <AuthedPersonImage
          personId={row.id}
          variant="thumbnail"
          hasImage={row.has_reference_image}
          alt={row.display_name}
          className="h-11 w-11"
        />
      ),
    },
    {
      key: 'case_ref',
      header: 'Case Reference',
      render: (row) => <span className="font-mono font-semibold text-slate-900">{row.case_ref}</span>,
    },
    {
      key: 'display_name',
      header: 'Name / Case Identifier',
      render: (row) => (
        <div>
          <p className="font-medium text-slate-900">{row.display_name}</p>
          <p className="text-xs text-slate-500">
            {row.model ? `${row.model.name} (${row.model.dimension}D)` : 'No active embedding'}
            {' · '}
            <span data-testid={`person-photo-count-${row.id}`}>
              {row.active_photo_count ?? (row.has_reference_image ? 1 : 0)} / {row.max_reference_photos || 5} photos
            </span>
          </p>
        </div>
      ),
    },
    {
      key: 'case_type',
      header: 'Case Type',
      render: (row) => (
        <StatusBadge status={formatCaseTypeStatus(row.case_type)} label={formatCaseTypeStatus(row.case_type)} />
      ),
    },
    {
      key: 'enrollment_status',
      header: 'Enrollment',
      render: (row) => <StatusBadge status={row.enrollment_status} />,
    },
    {
      key: 'status',
      header: 'Status',
      render: (row) => <StatusBadge status={row.status} />,
    },
    {
      key: 'actions',
      header: 'Actions',
      render: (row) => (
        <div className="flex flex-wrap items-center gap-1.5">
          <button
            type="button"
            onClick={() => openViewModal(row)}
            className="inline-flex items-center gap-1 rounded-md border border-slate-300 bg-white px-2.5 py-1 text-xs font-medium text-slate-700 hover:bg-slate-50"
          >
            <Eye className="h-3.5 w-3.5" />
            View
          </button>
          <button
            type="button"
            onClick={() => openEditModal(row)}
            className="inline-flex items-center gap-1 rounded-md border border-slate-300 bg-white px-2.5 py-1 text-xs font-medium text-slate-700 hover:bg-slate-50"
          >
            <Pencil className="h-3.5 w-3.5" />
            Edit
          </button>
          {canEnroll && (!row.has_reference_image || (row.active_photo_count ?? 1) < (row.max_reference_photos || 5)) && (
            <button
              type="button"
              onClick={() => openEnrollModal(row, row.has_reference_image ? 'add_photo' : 'enroll')}
              data-testid={`add-photo-btn-${row.id}`}
              className="inline-flex items-center gap-1 rounded-md border border-sky-200 bg-sky-50 px-2.5 py-1 text-xs font-medium text-sky-700 hover:bg-sky-100"
            >
              <Plus className="h-3.5 w-3.5" />
              {row.has_reference_image ? 'Add Photo' : 'Enroll Photo'}
            </button>
          )}
          {canEnroll && row.has_reference_image && (
            <button
              type="button"
              onClick={() => openEnrollModal(row, 'replace')}
              className="inline-flex items-center gap-1 rounded-md border border-slate-300 bg-white px-2.5 py-1 text-xs font-medium text-slate-700 hover:bg-slate-50"
            >
              <RefreshCw className="h-3.5 w-3.5" />
              Replace Photo
            </button>
          )}
          {canEnroll && (
            <button
              type="button"
              onClick={() => {
                if (row.status === 'active') {
                  setDeactivateTarget(row)
                  setDeactivateReason('')
                } else {
                  setReactivateTarget(row)
                }
              }}
              className={`inline-flex items-center gap-1 rounded-md border px-2.5 py-1 text-xs font-medium ${
                row.status === 'active'
                  ? 'border-red-200 bg-red-50 text-red-700 hover:bg-red-100'
                  : 'border-emerald-200 bg-emerald-50 text-emerald-700 hover:bg-emerald-100'
              }`}
            >
              <Power className="h-3.5 w-3.5" />
              {row.status === 'active' ? 'Deactivate' : 'Reactivate'}
            </button>
          )}
          {isOperationalMode ? (
            isAdmin && (
              <button
                type="button"
                onClick={() => openEraseModal(row)}
                data-testid={`erase-person-btn-${row.id}`}
                className="inline-flex items-center gap-1 rounded-md border border-red-300 bg-red-50 px-2.5 py-1 text-xs font-semibold text-red-800 hover:bg-red-100"
              >
                <Trash2 className="h-3.5 w-3.5" />
                Erase all data
              </button>
            )
          ) : (
            canEnroll && (
              <button
                type="button"
                onClick={() => openDeleteModal(row)}
                data-testid={`delete-person-btn-${row.id}`}
                className="inline-flex items-center gap-1 rounded-md border border-red-300 bg-red-50 px-2.5 py-1 text-xs font-semibold text-red-800 hover:bg-red-100"
              >
                <Trash2 className="h-3.5 w-3.5" />
                Delete face
              </button>
            )
          )}
        </div>
      ),
    },
  ]

  return (
    <div className="space-y-4">
      <div className="rounded-xl border border-emerald-200 bg-emerald-50/70 px-4 py-3 text-xs text-emerald-900 flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <ShieldCheck className="h-4 w-4 text-emerald-700 shrink-0" />
          <span>
            Real encrypted person registry & CNN embeddings (Phase 4). Raw vectors are stored encrypted at rest and are never exposed in API responses.
          </span>
        </div>
        <span className="font-semibold">Total profiles: {total}</span>
      </div>

      <FilterBar
        searchValue={searchInput}
        onSearchChange={setSearchInput}
        searchPlaceholder="Search by case reference or name..."
        filters={[
          {
            key: 'status',
            label: 'Status',
            type: 'select',
            value: statusFilter,
            onChange: (val) => {
              setStatusFilter(val)
              setPage(1)
            },
            options: [
              { value: 'all', label: 'All statuses' },
              { value: 'active', label: 'Active' },
              { value: 'inactive', label: 'Inactive' },
            ],
          },
          {
            key: 'enrollment_status',
            label: 'Enrollment Status',
            type: 'select',
            value: enrollmentFilter,
            onChange: (val) => {
              setEnrollmentFilter(val)
              setPage(1)
            },
            options: [
              { value: 'all', label: 'All enrollment states' },
              { value: 'enrolled', label: 'Enrolled' },
              { value: 'not_enrolled', label: 'Not enrolled' },
              { value: 'needs_reenrollment', label: 'Needs re-enrollment' },
              { value: 'unknown', label: 'Unknown (engine not loaded)' },
            ],
          },
          {
            key: 'case_type',
            label: 'Case Type',
            type: 'select',
            value: caseFilter,
            onChange: (val) => {
              setCaseFilter(val)
              setPage(1)
            },
            options: [
              { value: 'all', label: 'All case types' },
              { value: 'missing_child', label: 'missing child' },
              { value: 'criminal', label: 'criminal' },
              { value: 'other', label: 'other' },
            ],
          },
        ]}
        onReset={() => {
          setSearchInput('')
          setDebouncedSearch('')
          setStatusFilter('all')
          setEnrollmentFilter('all')
          setCaseFilter('all')
          setPage(1)
        }}
      >
        <div className="flex items-center gap-1 ml-auto border border-slate-300 rounded-lg p-0.5 bg-slate-50">
          <button
            type="button"
            onClick={() => setViewMode('table')}
            aria-label="Table view"
            className={`inline-flex items-center gap-1 rounded-md px-2.5 py-1 text-xs font-medium ${
              viewMode === 'table' ? 'bg-white text-slate-900 shadow-sm' : 'text-slate-600'
            }`}
          >
            <List className="h-3.5 w-3.5" />
            Table
          </button>
          <button
            type="button"
            onClick={() => setViewMode('cards')}
            aria-label="Card view"
            className={`inline-flex items-center gap-1 rounded-md px-2.5 py-1 text-xs font-medium ${
              viewMode === 'cards' ? 'bg-white text-slate-900 shadow-sm' : 'text-slate-600'
            }`}
          >
            <LayoutGrid className="h-3.5 w-3.5" />
            Cards
          </button>
        </div>
      </FilterBar>

      {loading ? (
        <LoadingSpinner label="Loading registered profiles..." />
      ) : error ? (
        <ErrorState message={error} onRetry={loadPersons} />
      ) : persons.length === 0 ? (
        <EmptyState title="No matching profiles" description="No registered person profiles match your current filters." />
      ) : viewMode === 'table' ? (
        <DataTable columns={columns} data={persons} keyField="id" />
      ) : (
        <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-3">
          {persons.map((row) => (
            <div key={row.id} className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm flex flex-col gap-3">
              <div className="flex items-start gap-3">
                <AuthedPersonImage
                  personId={row.id}
                  variant="thumbnail"
                  hasImage={row.has_reference_image}
                  alt={row.display_name}
                  className="h-16 w-16 shrink-0"
                />
                <div className="min-w-0 flex-1">
                  <div className="flex items-center justify-between gap-1">
                    <span className="font-mono text-xs font-bold text-slate-900 truncate">{row.case_ref}</span>
                    <StatusBadge status={row.status} />
                  </div>
                  <p className="mt-1 text-sm font-semibold text-slate-900 truncate">{row.display_name}</p>
                  <div className="mt-1 flex flex-wrap gap-1.5">
                    <StatusBadge
                      status={formatCaseTypeStatus(row.case_type)}
                      label={formatCaseTypeStatus(row.case_type)}
                    />
                    <StatusBadge status={row.enrollment_status} />
                  </div>
                </div>
              </div>
              <p className="text-[11px] text-slate-500">
                Model: {row.model ? `${row.model.name} (${row.model.dimension}D)` : 'Not enrolled'} ·{' '}
                {row.active_photo_count ?? (row.has_reference_image ? 1 : 0)} / {row.max_reference_photos || 5} photos
              </p>
              <div className="mt-auto flex flex-wrap gap-1.5 border-t border-slate-100 pt-3">
                <button
                  type="button"
                  onClick={() => openViewModal(row)}
                  className="rounded-md border border-slate-300 px-2.5 py-1 text-xs font-medium text-slate-700 hover:bg-slate-50"
                >
                  View
                </button>
                <button
                  type="button"
                  onClick={() => openEditModal(row)}
                  className="rounded-md border border-slate-300 px-2.5 py-1 text-xs font-medium text-slate-700 hover:bg-slate-50"
                >
                  Edit
                </button>
                {canEnroll && (!row.has_reference_image || (row.active_photo_count ?? 1) < (row.max_reference_photos || 5)) && (
                  <button
                    type="button"
                    onClick={() => openEnrollModal(row, row.has_reference_image ? 'add_photo' : 'enroll')}
                    className="rounded-md border border-sky-200 bg-sky-50 px-2.5 py-1 text-xs font-medium text-sky-700 hover:bg-sky-100"
                  >
                    {row.has_reference_image ? 'Add Photo' : 'Enroll Photo'}
                  </button>
                )}
                {canEnroll && row.has_reference_image && (
                  <button
                    type="button"
                    onClick={() => openEnrollModal(row, 'replace')}
                    className="rounded-md border border-slate-300 px-2.5 py-1 text-xs font-medium text-slate-700 hover:bg-slate-50"
                  >
                    Replace Photo
                  </button>
                )}
                {canEnroll && (
                  <button
                    type="button"
                    onClick={() => {
                      if (row.status === 'active') {
                        setDeactivateTarget(row)
                        setDeactivateReason('')
                      } else {
                        setReactivateTarget(row)
                      }
                    }}
                    className="ml-auto rounded-md border border-slate-300 px-2.5 py-1 text-xs font-medium text-slate-700 hover:bg-slate-50"
                  >
                    {row.status === 'active' ? 'Deactivate' : 'Reactivate'}
                  </button>
                )}
                {isOperationalMode ? (
                  isAdmin && (
                    <button
                      type="button"
                      onClick={() => openEraseModal(row)}
                      className="rounded-md border border-red-300 bg-red-50 px-2.5 py-1 text-xs font-semibold text-red-800 hover:bg-red-100"
                    >
                      Erase all data
                    </button>
                  )
                ) : (
                  canEnroll && (
                    <button
                      type="button"
                      onClick={() => openDeleteModal(row)}
                      data-testid={`card-delete-person-btn-${row.id}`}
                      className="rounded-md border border-red-300 bg-red-50 px-2.5 py-1 text-xs font-semibold text-red-800 hover:bg-red-100"
                    >
                      Delete face
                    </button>
                  )
                )}
              </div>
            </div>
          ))}
        </div>
      )}

      {total > PAGE_SIZE && (
        <div className="flex items-center justify-between rounded-xl border border-slate-200 bg-white px-4 py-3 text-xs text-slate-600">
          <span>
            Page {page} of {totalPages} ({total} total profiles)
          </span>
          <div className="flex gap-2">
            <button
              type="button"
              disabled={page <= 1}
              onClick={() => setPage((p) => Math.max(1, p - 1))}
              className="rounded-md border border-slate-300 px-3 py-1 font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-40"
            >
              Previous
            </button>
            <button
              type="button"
              disabled={page >= totalPages}
              onClick={() => setPage((p) => Math.min(totalPages, p + 1))}
              className="rounded-md border border-slate-300 px-3 py-1 font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-40"
            >
              Next
            </button>
          </div>
        </div>
      )}

      {/* View Detail Modal */}
      {viewingPersonId !== null && (
        <div
          role="dialog"
          aria-modal="true"
          aria-label="View person profile"
          className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/50 p-4 overflow-y-auto"
        >
          <div className="w-full max-w-2xl rounded-xl border border-slate-200 bg-white p-5 shadow-xl space-y-4">
            <div className="flex items-center justify-between border-b border-slate-100 pb-3">
              <h3 className="text-base font-bold text-slate-900">
                Profile Details {viewingDetail?.case_ref ? `— ${viewingDetail.case_ref}` : ''}
              </h3>
              <button
                type="button"
                onClick={() => {
                  setViewingPersonId(null)
                  setViewingDetail(null)
                }}
                aria-label="Close view modal"
                className="rounded p-1 text-slate-400 hover:bg-slate-100"
              >
                <X className="h-4 w-4" />
              </button>
            </div>

            {loadingDetail ? (
              <LoadingSpinner label="Decrypting profile details..." />
            ) : detailError ? (
              <ErrorState message={detailError} />
            ) : (
              viewingDetail && (
                <>
                  <div className="flex flex-col sm:flex-row gap-4">
                    <AuthedPersonImage
                      personId={viewingDetail.id}
                      variant="reference"
                      hasImage={viewingDetail.has_reference_image}
                      alt={viewingDetail.display_name}
                      className="h-36 w-36 shrink-0"
                    />
                    <div className="space-y-1.5 text-sm min-w-0 flex-1">
                      <p className="font-mono text-xs font-semibold text-slate-500">{viewingDetail.case_ref}</p>
                      <p className="text-base font-bold text-slate-900">{viewingDetail.display_name}</p>
                      <div className="flex flex-wrap gap-2">
                        <StatusBadge
                          status={formatCaseTypeStatus(viewingDetail.case_type)}
                          label={formatCaseTypeStatus(viewingDetail.case_type)}
                        />
                        <StatusBadge status={viewingDetail.status} />
                        <StatusBadge status={viewingDetail.enrollment_status} />
                      </div>
                      <p className="text-xs text-slate-600">
                        Created by {viewingDetail.created_by} on {formatDateTime(viewingDetail.created_at)}
                      </p>
                      {viewingDetail.enrolled_at && (
                        <p className="text-xs text-slate-600">
                          Enrolled by {viewingDetail.enrolled_by} on {formatDateTime(viewingDetail.enrolled_at)} (replacements: {viewingDetail.replace_count})
                        </p>
                      )}
                      {viewingDetail.enrollment_status === 'needs_reenrollment' && (
                        <p className="text-xs text-orange-700 font-medium">
                          Stored embedding belongs to an older or different model version/dimension. Re-enroll photo before future matching.
                        </p>
                      )}
                    </div>
                  </div>

                  <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 rounded-lg bg-slate-50 p-3 text-xs text-slate-700">
                    <div>
                      <p className="font-semibold text-slate-900 mb-1">Biometric Model Metadata</p>
                      {viewingDetail.model ? (
                        <ul className="space-y-0.5">
                          <li>Model: {viewingDetail.model.name}</li>
                          <li>Version: {viewingDetail.model.version}</li>
                          <li>Dimension: {viewingDetail.model.dimension}D</li>
                          <li>Detector: {viewingDetail.detector?.name || 'N/A'} ({viewingDetail.detector?.version || 'N/A'})</li>
                          <li>Alignment: {viewingDetail.alignment_spec || 'N/A'}</li>
                          <li>Normalization: {viewingDetail.embedding_normalization || 'L2'} ({viewingDetail.similarity_metric || 'cosine'})</li>
                        </ul>
                      ) : (
                        <p className="text-slate-500">No active face embedding extracted yet.</p>
                      )}
                    </div>
                    <div>
                      <p className="font-semibold text-slate-900 mb-1">Detection & Quality Snapshot</p>
                      {viewingDetail.det_score !== null && viewingDetail.det_score !== undefined ? (
                        <ul className="space-y-0.5">
                          <li>Detector confidence: {Number(viewingDetail.det_score).toFixed(3)}</li>
                          <li>Face box min edge: {viewingDetail.face_px ? `${Math.round(viewingDetail.face_px)} px` : 'N/A'}</li>
                          <li>Authorization confirmed: {viewingDetail.authorization_confirmed ? 'Yes' : 'No'}</li>
                          <li>Warnings acknowledged: {viewingDetail.warnings_acknowledged ? 'Yes' : 'No'}</li>
                        </ul>
                      ) : (
                        <p className="text-slate-500">No quality telemetry recorded.</p>
                      )}
                      <p className="mt-2 text-[11px] text-slate-500">
                        Embedding vectors are encrypted at rest and never returned by API endpoints.
                      </p>
                    </div>
                  </div>

                  <div
                    data-testid="person-reference-photos-section"
                    className="rounded-lg border border-slate-200 bg-slate-50 p-3 text-xs text-slate-700 space-y-2.5"
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div>
                        <p className="font-semibold text-slate-900">
                          Active Reference Photos (
                          {viewingDetail.active_photo_count ?? (viewingDetail.has_reference_image ? 1 : 0)} /{' '}
                          {viewingDetail.max_reference_photos || 5})
                        </p>
                        <p className="text-[11px] text-slate-500">
                          Matching compares live detections against each active reference photo and keeps the best score.
                        </p>
                      </div>
                      {canEnroll &&
                        (viewingDetail.active_photo_count ?? (viewingDetail.has_reference_image ? 1 : 0)) <
                          (viewingDetail.max_reference_photos || 5) && (
                          <button
                            type="button"
                            onClick={() =>
                              openEnrollModal(
                                viewingDetail,
                                viewingDetail.has_reference_image ? 'add_photo' : 'enroll',
                              )
                            }
                            data-testid="detail-add-photo-btn"
                            className="inline-flex items-center gap-1 rounded-md border border-sky-300 bg-sky-50 px-2.5 py-1 text-xs font-semibold text-sky-800 hover:bg-sky-100"
                          >
                            <Plus className="h-3.5 w-3.5" />
                            Add another photo
                          </button>
                        )}
                    </div>

                    {removePhotoError && (
                      <div className="rounded border border-red-200 bg-red-50 px-2.5 py-1.5 text-red-800">
                        {removePhotoError}
                      </div>
                    )}

                    {(viewingDetail.embeddings || []).filter((emb) => emb.is_active).length > 0 ? (
                      <div className="grid grid-cols-1 gap-2 sm:grid-cols-2 lg:grid-cols-3">
                        {(viewingDetail.embeddings || [])
                          .filter((emb) => emb.is_active)
                          .map((emb, idx) => (
                            <div
                              key={emb.id}
                              data-testid={`detail-ref-photo-card-${emb.id}`}
                              className="flex items-start gap-2.5 rounded-lg border border-slate-200 bg-white p-2"
                            >
                              <AuthedPersonImage
                                personId={viewingDetail.id}
                                embeddingId={emb.id}
                                variant="thumbnail"
                                hasImage={emb.has_image}
                                alt={`${viewingDetail.display_name} photo ${idx + 1}`}
                                className="h-14 w-14 shrink-0"
                              />
                              <div className="min-w-0 flex-1 space-y-0.5 text-[11px]">
                                <div className="flex flex-wrap items-center gap-1">
                                  <p className="font-semibold text-slate-900">
                                    Photo #{idx + 1}
                                  </p>
                                  {emb.is_primary_reference && (
                                    <span className="rounded bg-emerald-100 border border-emerald-300 px-1.5 py-0.5 text-[10px] font-bold text-emerald-900">
                                      Primary
                                    </span>
                                  )}
                                  {emb.quality_tier && (
                                    <span
                                      className={`rounded px-1.5 py-0.5 text-[10px] font-semibold uppercase ${
                                        emb.quality_tier === 'high'
                                          ? 'bg-sky-100 text-sky-900'
                                          : 'bg-amber-100 text-amber-950'
                                      }`}
                                    >
                                      {emb.quality_tier}
                                    </span>
                                  )}
                                </div>
                                <p className="text-slate-600">
                                  Det: {emb.det_score !== null && emb.det_score !== undefined ? Number(emb.det_score).toFixed(2) : 'N/A'}
                                  {emb.face_px ? ` · ${Math.round(emb.face_px)} px` : ''}
                                  {emb.pose_label ? ` · ${emb.pose_label}` : ''}
                                </p>
                                {canEnroll && (
                                  <button
                                    type="button"
                                    disabled={removingEmbeddingId === emb.id}
                                    onClick={() => handleRemoveReferencePhoto(viewingDetail.id, emb.id)}
                                    data-testid={`remove-ref-photo-${emb.id}`}
                                    className="inline-flex items-center gap-1 rounded border border-red-200 bg-red-50 px-2 py-0.5 text-[11px] font-medium text-red-700 hover:bg-red-100 disabled:opacity-50"
                                  >
                                    <Trash2 className="h-3 w-3" />
                                    {removingEmbeddingId === emb.id ? 'Removing...' : 'Remove'}
                                  </button>
                                )}
                              </div>
                            </div>
                          ))}
                      </div>
                    ) : (
                      <p className="text-slate-500">No active reference photos stored for this profile.</p>
                    )}
                  </div>

                  <div className="rounded-lg bg-slate-50 p-3 text-xs text-slate-700">
                    <p className="font-semibold text-slate-900 mb-1">Case Notes</p>
                    <p>{viewingDetail.notes || 'No notes provided.'}</p>
                  </div>
                </>
              )
            )}
          </div>
        </div>
      )}

      {/* Edit Modal */}
      {editingPerson && (
        <div
          role="dialog"
          aria-modal="true"
          aria-label="Edit person profile"
          className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/50 p-4"
        >
          <form
            onSubmit={handleSaveEdit}
            noValidate
            className="w-full max-w-md rounded-xl border border-slate-200 bg-white p-5 shadow-xl space-y-4"
          >
            <div className="flex items-center justify-between border-b border-slate-100 pb-3">
              <h3 className="text-base font-bold text-slate-900">Edit Profile: {editingPerson.case_ref}</h3>
              <button
                type="button"
                onClick={() => setEditingPerson(null)}
                aria-label="Close edit modal"
                className="rounded p-1 text-slate-400 hover:bg-slate-100"
              >
                <X className="h-4 w-4" />
              </button>
            </div>

            <FormField id="edit-case-ref" label="Case Reference ID" hint="Immutable identifier (cannot be changed).">
              <input
                id="edit-case-ref"
                type="text"
                value={editingPerson.case_ref}
                readOnly
                disabled
                className="rounded-lg border border-slate-200 bg-slate-100 px-3 py-2 text-sm font-mono text-slate-600"
              />
            </FormField>

            <FormField
              id="edit-person-name"
              label="Name or Case Identifier"
              required
              error={editTouched.display_name ? editErrors.display_name : ''}
            >
              <input
                id="edit-person-name"
                type="text"
                value={editForm.display_name}
                onChange={(e) => setEditForm((prev) => ({ ...prev, display_name: e.target.value }))}
                onBlur={() => setEditTouched((prev) => ({ ...prev, display_name: true }))}
                className="rounded-lg border border-slate-300 px-3 py-2 text-sm focus:border-sky-500 focus:outline-none"
              />
            </FormField>

            <FormField
              id="edit-person-case"
              label="Case Type"
              required
              error={editTouched.case_type ? editErrors.case_type : ''}
            >
              <select
                id="edit-person-case"
                value={editForm.case_type}
                onChange={(e) => setEditForm((prev) => ({ ...prev, case_type: e.target.value }))}
                className="rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm focus:border-sky-500 focus:outline-none"
              >
                <option value="missing_child">missing child</option>
                <option value="criminal">criminal</option>
                <option value="other">other</option>
              </select>
            </FormField>

            <FormField id="edit-person-notes" label="Notes" error={editTouched.notes ? editErrors.notes : ''}>
              <textarea
                id="edit-person-notes"
                rows={3}
                value={editForm.notes}
                onChange={(e) => setEditForm((prev) => ({ ...prev, notes: e.target.value }))}
                className="rounded-lg border border-slate-300 px-3 py-2 text-sm focus:border-sky-500 focus:outline-none"
              />
            </FormField>

            <div className="flex justify-end gap-2 pt-2">
              <button
                type="button"
                onClick={() => setEditingPerson(null)}
                className="rounded-lg border border-slate-300 px-4 py-2 text-sm font-medium text-slate-700 hover:bg-slate-50"
              >
                Cancel
              </button>
              <button
                type="submit"
                disabled={!isEditValid || savingEdit}
                className="rounded-lg bg-sky-600 px-4 py-2 text-sm font-semibold text-white hover:bg-sky-700 disabled:opacity-50"
              >
                {savingEdit ? 'Saving...' : 'Save Changes'}
              </button>
            </div>
          </form>
        </div>
      )}

      {/* Deactivate Modal with Required Reason */}
      {deactivateTarget && (
        <div
          role="dialog"
          aria-modal="true"
          aria-label="Deactivate person profile"
          className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/50 p-4"
        >
          <form
            onSubmit={handleConfirmDeactivate}
            noValidate
            className="w-full max-w-md rounded-xl border border-slate-200 bg-white p-5 shadow-xl space-y-4"
          >
            <div className="flex items-center justify-between border-b border-slate-100 pb-3">
              <h3 className="text-base font-bold text-slate-900">Deactivate Profile</h3>
              <button
                type="button"
                onClick={() => setDeactivateTarget(null)}
                aria-label="Close deactivate modal"
                className="rounded p-1 text-slate-400 hover:bg-slate-100"
              >
                <X className="h-4 w-4" />
              </button>
            </div>

            <p className="text-sm text-slate-700">
              Deactivate <span className="font-semibold">{deactivateTarget.display_name}</span> ({deactivateTarget.case_ref})?
            </p>
            <p className="rounded-lg border border-amber-200 bg-amber-50 p-3 text-xs text-amber-900">
              Deactivating hides this profile from future matching but does not erase stored biometric data. Admins can
              permanently remove all records and encrypted media via &ldquo;Erase all data&rdquo;.
            </p>

            <FormField id="deactivate-reason" label="Deactivation Reason" required hint="Minimum 3 characters for audit trail.">
              <input
                id="deactivate-reason"
                type="text"
                value={deactivateReason}
                onChange={(e) => setDeactivateReason(e.target.value)}
                placeholder="e.g., Case closed or superseded"
                className="rounded-lg border border-slate-300 px-3 py-2 text-sm focus:border-sky-500 focus:outline-none"
              />
            </FormField>

            <div className="flex justify-end gap-2">
              <button
                type="button"
                onClick={() => setDeactivateTarget(null)}
                className="rounded-lg border border-slate-300 px-4 py-2 text-sm font-medium text-slate-700 hover:bg-slate-50"
              >
                Cancel
              </button>
              <button
                type="submit"
                disabled={deactivateReason.trim().length < 3 || togglingStatus}
                className="rounded-lg bg-red-600 px-4 py-2 text-sm font-semibold text-white hover:bg-red-700 disabled:opacity-50"
              >
                {togglingStatus ? 'Deactivating...' : 'Confirm Deactivate'}
              </button>
            </div>
          </form>
        </div>
      )}

      <ConfirmModal
        open={Boolean(reactivateTarget)}
        title="Reactivate Profile"
        message={`Reactivate "${reactivateTarget?.display_name}" (${reactivateTarget?.case_ref})?`}
        confirmLabel="Reactivate"
        variant="primary"
        loading={togglingStatus}
        onConfirm={handleConfirmReactivate}
        onCancel={() => setReactivateTarget(null)}
      />

      {/* Enroll / Re-enroll Photo Modal */}
      {enrollTarget && (
        <div
          role="dialog"
          aria-modal="true"
          aria-label={
            isAddPhoto
              ? 'Add reference photo'
              : isReplacement
                ? 'Replace reference photos'
                : 'Enroll reference photo'
          }
          className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/50 p-4 overflow-y-auto"
        >
          <form
            onSubmit={handleSubmitEnroll}
            noValidate
            className="w-full max-w-xl rounded-xl border border-slate-200 bg-white p-5 shadow-xl space-y-4"
          >
            <div className="flex items-center justify-between border-b border-slate-100 pb-3">
              <div>
                <h3 className="text-base font-bold text-slate-900">
                  {isAddPhoto
                    ? `Add Reference Photo (${targetActivePhotoCount}/${targetMaxPhotos})`
                    : isReplacement
                      ? 'Replace Reference Photos'
                      : 'Enroll Reference Photo'}{' '}
                  — {enrollTarget.case_ref}
                </h3>
                <p className="text-xs text-slate-500">{enrollTarget.display_name}</p>
              </div>
              <button
                type="button"
                onClick={closeEnrollModal}
                aria-label="Close enrollment modal"
                className="rounded p-1 text-slate-400 hover:bg-slate-100"
              >
                <X className="h-4 w-4" />
              </button>
            </div>

            {enrollTarget.has_reference_image && (
              <div className="flex flex-wrap gap-2">
                <button
                  type="button"
                  disabled={!canAddMorePhotos}
                  onClick={() => setEnrollMode('add_photo')}
                  data-testid="enroll-mode-add-btn"
                  className={`rounded-lg border px-3 py-1.5 text-xs font-semibold transition-colors ${
                    enrollMode === 'add_photo'
                      ? 'border-sky-600 bg-sky-600 text-white'
                      : 'border-slate-300 bg-white text-slate-700 hover:bg-slate-50 disabled:opacity-40'
                  }`}
                >
                  Add Another Photo ({targetActivePhotoCount}/{targetMaxPhotos})
                </button>
                <button
                  type="button"
                  onClick={() => setEnrollMode('replace')}
                  data-testid="enroll-mode-replace-btn"
                  className={`rounded-lg border px-3 py-1.5 text-xs font-semibold transition-colors ${
                    enrollMode === 'replace'
                      ? 'border-sky-600 bg-sky-600 text-white'
                      : 'border-slate-300 bg-white text-slate-700 hover:bg-slate-50'
                  }`}
                >
                  Replace All Photos
                </button>
              </div>
            )}

            {isAddPhoto && (
              <p className="rounded-lg border border-sky-200 bg-sky-50 p-2.5 text-xs text-sky-900">
                Adds a frontal, left-side, right-side, 3/4, or alternate lighting photo (up to {targetMaxPhotos} active
                reference photos) alongside existing photos without overwriting them.
              </p>
            )}

            {isReplacement && (
              <p className="rounded-lg border border-sky-200 bg-sky-50 p-2.5 text-xs text-sky-900">
                Replacing marks the existing active embedding(s) inactive for rollback audit history without deleting
                previous media objects.
              </p>
            )}

            <FormField id="reenroll-photo-input" label="Reference Photo (JPG/PNG, max 5 MB)" required>
              <label
                htmlFor="reenroll-photo-input"
                className="flex cursor-pointer items-center justify-between gap-2 rounded-lg border border-dashed border-slate-300 bg-slate-50 px-3 py-2.5 text-xs text-slate-700 hover:bg-slate-100"
              >
                <span className="inline-flex items-center gap-2 truncate">
                  <Upload className="h-4 w-4 text-slate-500 shrink-0" />
                  {enrollFile ? enrollFile.name : 'Choose JPG or PNG file...'}
                </span>
                <input
                  id="reenroll-photo-input"
                  type="file"
                  accept="image/jpeg,image/png,.jpg,.jpeg,.png"
                  onChange={handleEnrollFileChange}
                  className="sr-only"
                />
              </label>
            </FormField>

            {enrollPreviewUrl && (
              <div className="flex flex-wrap items-center gap-4">
                <img
                  src={enrollPreviewUrl}
                  alt="Selected preview"
                  className="h-24 w-24 rounded-lg object-cover border border-slate-200"
                />
                {enrollAnalysis?.aligned_preview && (
                  <img
                    src={enrollAnalysis.aligned_preview}
                    alt="Aligned face preview"
                    className="h-24 w-24 rounded-lg object-cover border border-emerald-300"
                  />
                )}
                <button
                  type="button"
                  onClick={handleRunEnrollCheck}
                  disabled={analyzingEnroll}
                  className="rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-xs font-semibold text-slate-700 hover:bg-slate-50 disabled:opacity-50"
                >
                  {analyzingEnroll ? 'Checking Photo...' : 'Check Photo'}
                </button>
              </div>
            )}

            {enrollAnalysisError && (
              <div className="rounded-lg border border-red-200 bg-red-50 p-3 text-xs text-red-800">
                {enrollAnalysisError}
              </div>
            )}

            {enrollAnalysis && (
              <div className="rounded-lg border border-slate-200 bg-slate-50 p-3 space-y-2 text-xs">
                <div className="flex items-center justify-between">
                  <span className="font-semibold text-slate-900">
                    Analysis: {enrollAnalysis.faces_found} face(s) found
                  </span>
                  <span className={enrollAnalysis.can_enroll ? 'text-emerald-700 font-semibold' : 'text-red-700 font-semibold'}>
                    {enrollAnalysis.can_enroll ? 'Passed required checks' : 'Blocked by quality check'}
                  </span>
                </div>
                {enrollAnalysis.quality_summary && (
                  <p className="text-[11px] text-slate-700">
                    <strong>{String(enrollAnalysis.quality_summary.quality_tier || '').toUpperCase()} QUALITY</strong> ·{' '}
                    {enrollAnalysis.quality_summary.pose?.pose_label || 'Frontal'} ·{' '}
                    {enrollAnalysis.quality_summary.face_px ?? '—'} px · Role:{' '}
                    {enrollAnalysis.quality_summary.recommended_role || 'supplementary'}
                  </p>
                )}
                <ul className="space-y-1">
                  {(enrollAnalysis.checks || []).map((chk) => (
                    <li key={chk.code} className="flex items-start gap-1.5">
                      {chk.status === 'pass' ? (
                        <CheckCircle2 className="h-3.5 w-3.5 text-emerald-600 shrink-0 mt-0.5" />
                      ) : chk.status === 'warn' ? (
                        <AlertTriangle className="h-3.5 w-3.5 text-amber-600 shrink-0 mt-0.5" />
                      ) : (
                        <XCircle className="h-3.5 w-3.5 text-red-600 shrink-0 mt-0.5" />
                      )}
                      <span className="text-slate-700">{chk.message}</span>
                    </li>
                  ))}
                </ul>
              </div>
            )}

            {isReplacement && (
              <FormField id="replace-reason-input" label="Replacement Reason" required hint="Minimum 5 characters.">
                <input
                  id="replace-reason-input"
                  type="text"
                  value={replaceReason}
                  onChange={(e) => setReplaceReason(e.target.value)}
                  placeholder="e.g., Clearer frontal image or model upgrade"
                  className="rounded-lg border border-slate-300 px-3 py-2 text-sm focus:border-sky-500 focus:outline-none"
                />
              </FormField>
            )}

            <div className="space-y-2 text-xs text-slate-700">
              {hasAnalysisWarnings && (
                <label className="flex items-start gap-2 cursor-pointer">
                  <input
                    type="checkbox"
                    checked={enrollAckWarnings}
                    onChange={(e) => setEnrollAckWarnings(e.target.checked)}
                    className="mt-0.5 rounded border-slate-300"
                  />
                  <span>I acknowledged the photo quality warnings and choose to proceed anyway.</span>
                </label>
              )}

              <label className="flex items-start gap-2 cursor-pointer">
                <input
                  type="checkbox"
                  checked={enrollAuthConfirmed}
                  onChange={(e) => setEnrollAuthConfirmed(e.target.checked)}
                  className="mt-0.5 rounded border-slate-300"
                />
                <span>I confirm this photograph is authorized for enrollment on this case profile.</span>
              </label>
            </div>

            <div className="flex justify-end gap-2 border-t border-slate-100 pt-3">
              <button
                type="button"
                onClick={closeEnrollModal}
                className="rounded-lg border border-slate-300 px-4 py-2 text-sm font-medium text-slate-700 hover:bg-slate-50"
              >
                Cancel
              </button>
              <button
                type="submit"
                disabled={!enrollCanSubmit || savingEnroll}
                className="rounded-lg bg-sky-600 px-4 py-2 text-sm font-semibold text-white hover:bg-sky-700 disabled:opacity-50"
              >
                {savingEnroll
                  ? 'Saving...'
                  : isAddPhoto
                    ? 'Add Reference Photo'
                    : isReplacement
                      ? 'Replace Embedding'
                      : 'Extract & Enroll'}
              </button>
            </div>
          </form>
        </div>
      )}

      {/* Operational Admin-only Permanent Erasure Modal */}
      {isOperationalMode && isAdmin && eraseTarget && (
        <div
          role="dialog"
          aria-modal="true"
          aria-label="Erase all person data"
          data-testid="erase-person-modal"
          className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/60 p-4 overflow-y-auto"
        >
          <form
            onSubmit={handleConfirmErase}
            noValidate
            className="w-full max-w-lg rounded-xl border border-red-200 bg-white p-5 shadow-xl space-y-4"
          >
            <div className="flex items-center justify-between border-b border-slate-100 pb-3">
              <div>
                <h3 className="text-base font-bold text-red-900">Erase All Personal &amp; Biometric Data</h3>
                <p className="text-xs text-slate-600">
                  {eraseTarget.display_name} (<span className="font-mono">{eraseTarget.case_ref}</span>)
                </p>
              </div>
              <button
                type="button"
                onClick={closeEraseModal}
                aria-label="Close erase modal"
                className="rounded p-1 text-slate-400 hover:bg-slate-100"
              >
                <X className="h-4 w-4" />
              </button>
            </div>

            <div className="rounded-lg border border-red-200 bg-red-50 p-3 text-xs text-red-900 space-y-1">
              <p className="font-semibold">
                This permanently deletes this profile, encrypted embeddings, encrypted reference photos, detection events,
                review history, and evidence crops, then removes plaintext residues from SQLite storage.
              </p>
              <p>A non-PII erasure tombstone (reference ID + counts + category) is retained for compliance audit.</p>
            </div>

            {loadingErasePreview ? (
              <LoadingSpinner label="Calculating records to erase..." />
            ) : erasePreviewError ? (
              <ErrorState message={erasePreviewError} />
            ) : (
              erasePreview && (
                <div
                  data-testid="erase-preview-counts"
                  className="grid grid-cols-2 sm:grid-cols-3 gap-2 rounded-lg border border-slate-200 bg-slate-50 p-3 text-xs"
                >
                  <div>
                    <span className="text-slate-500">Embeddings:</span>{' '}
                    <span className="font-mono font-bold text-slate-900">{erasePreview.embeddings_count}</span>
                  </div>
                  <div>
                    <span className="text-slate-500">Encrypted media:</span>{' '}
                    <span className="font-mono font-bold text-slate-900">{erasePreview.media_count}</span>
                  </div>
                  <div>
                    <span className="text-slate-500">Detections:</span>{' '}
                    <span className="font-mono font-bold text-slate-900">{erasePreview.detections_count}</span>
                  </div>
                  <div>
                    <span className="text-slate-500">Reviews:</span>{' '}
                    <span className="font-mono font-bold text-slate-900">{erasePreview.reviews_count}</span>
                  </div>
                  <div>
                    <span className="text-slate-500">Track links:</span>{' '}
                    <span className="font-mono font-bold text-slate-900">{erasePreview.track_links_count}</span>
                  </div>
                </div>
              )
            )}

            <FormField id="erase-reason-category" label="Reason Category" required>
              <select
                id="erase-reason-category"
                value={eraseReasonCategory}
                onChange={(e) => setEraseReasonCategory(e.target.value)}
                className="rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm focus:border-red-500 focus:outline-none"
              >
                <option value="request">Subject / guardian deletion request</option>
                <option value="error_entry">Entered in error</option>
                <option value="court_order">Legal / court order</option>
                <option value="test_data">Test / validation data cleanup</option>
                <option value="retention_policy">Retention policy completion</option>
                <option value="other">Other authorized reason</option>
              </select>
            </FormField>

            <FormField
              id="erase-reason-input"
              label="Detailed Erasure Reason"
              required
              hint="Minimum 10 characters (stored internally for review; never include PII if avoidable)."
            >
              <input
                id="erase-reason-input"
                type="text"
                value={eraseReason}
                onChange={(e) => setEraseReason(e.target.value)}
                placeholder="e.g., Guardian verified erasure request ref #441"
                className="rounded-lg border border-slate-300 px-3 py-2 text-sm focus:border-red-500 focus:outline-none"
              />
            </FormField>

            <FormField
              id="erase-confirm-ref-input"
              label={`Type "${eraseTarget.case_ref}" to confirm`}
              required
              hint="Exact case reference match is required before erasure runs."
            >
              <input
                id="erase-confirm-ref-input"
                type="text"
                value={eraseConfirmRef}
                onChange={(e) => setEraseConfirmRef(e.target.value)}
                placeholder={eraseTarget.case_ref}
                className="rounded-lg border border-slate-300 px-3 py-2 font-mono text-sm focus:border-red-500 focus:outline-none"
              />
            </FormField>

            {eraseError && (
              <div role="alert" className="rounded-lg border border-red-200 bg-red-50 p-2.5 text-xs text-red-800">
                {eraseError}
              </div>
            )}

            <div className="flex justify-end gap-2 border-t border-slate-100 pt-3">
              <button
                type="button"
                onClick={closeEraseModal}
                disabled={erasingPerson}
                className="rounded-lg border border-slate-300 px-4 py-2 text-sm font-medium text-slate-700 hover:bg-slate-50"
              >
                Cancel
              </button>
              <button
                type="submit"
                disabled={
                  erasingPerson ||
                  eraseReason.trim().length < 10 ||
                  eraseConfirmRef.trim() !== eraseTarget.case_ref
                }
                className="rounded-lg bg-red-700 px-4 py-2 text-sm font-semibold text-white hover:bg-red-800 disabled:opacity-50"
              >
                {erasingPerson ? 'Erasing & verifying DB...' : 'Permanently Erase All Data'}
              </button>
            </div>
          </form>
        </div>
      )}

      {/* Demo Mode Simplified Delete Face Modal */}
      {!isOperationalMode && canEnroll && deleteTarget && (
        <div
          role="dialog"
          aria-modal="true"
          aria-label="Delete face profile"
          data-testid="delete-person-modal"
          className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/60 p-4 overflow-y-auto"
        >
          <form
            onSubmit={handleConfirmDemoDelete}
            noValidate
            className="w-full max-w-lg rounded-xl border border-red-200 bg-white p-5 shadow-xl space-y-4"
          >
            <div className="flex items-center justify-between border-b border-slate-100 pb-3">
              <div>
                <h3 className="text-base font-bold text-slate-900">Delete Face Profile</h3>
                <p className="text-xs text-slate-600">
                  {deleteTarget.display_name} (<span className="font-mono">{deleteTarget.case_ref}</span>)
                </p>
              </div>
              <button
                type="button"
                onClick={closeDeleteModal}
                disabled={deletingPerson}
                aria-label="Close delete modal"
                className="rounded p-1 text-slate-400 hover:bg-slate-100"
              >
                <X className="h-4 w-4" />
              </button>
            </div>

            {loadingDeletePreview ? (
              <LoadingSpinner label="Loading impact summary..." />
            ) : deletePreviewError ? (
              <ErrorState message={deletePreviewError} />
            ) : (
              deletePreview && (
                <div
                  data-testid="delete-preview-counts"
                  className="grid grid-cols-2 sm:grid-cols-3 gap-2 rounded-lg border border-slate-200 bg-slate-50 p-3 text-xs"
                >
                  <div>
                    <span className="text-slate-500">Reference photos:</span>{' '}
                    <span className="font-mono font-bold text-slate-900">{deletePreview.embeddings_count}</span>
                  </div>
                  <div>
                    <span className="text-slate-500">Encrypted media:</span>{' '}
                    <span className="font-mono font-bold text-slate-900">{deletePreview.media_count}</span>
                  </div>
                  <div>
                    <span className="text-slate-500">Detections:</span>{' '}
                    <span className="font-mono font-bold text-slate-900">{deletePreview.detections_count}</span>
                  </div>
                  <div>
                    <span className="text-slate-500">Video samples:</span>{' '}
                    <span className="font-mono font-bold text-slate-900">{deletePreview.samples_count ?? 0}</span>
                  </div>
                  <div>
                    <span className="text-slate-500">Track links:</span>{' '}
                    <span className="font-mono font-bold text-slate-900">{deletePreview.track_links_count}</span>
                  </div>
                </div>
              )
            )}

            <fieldset className="space-y-2.5" disabled={deletingPerson}>
              <legend className="text-xs font-semibold uppercase tracking-wide text-slate-700">
                Choose deletion scope
              </legend>
              <label className="flex items-start gap-2.5 rounded-lg border border-slate-200 p-3 text-xs cursor-pointer hover:bg-slate-50">
                <input
                  type="radio"
                  name="demo-delete-mode"
                  value="all"
                  checked={deleteMode === 'all'}
                  onChange={() => setDeleteMode('all')}
                  className="mt-0.5"
                />
                <span>
                  <span className="font-semibold text-slate-900 block">
                    Delete this person and all their detections, snapshots and samples (cannot be undone)
                  </span>
                  <span className="text-slate-500">
                    Immediately removes this profile, reference photos, snapshots, replay samples, and tracking records.
                  </span>
                </span>
              </label>

              <label className="flex items-start gap-2.5 rounded-lg border border-slate-200 p-3 text-xs cursor-pointer hover:bg-slate-50">
                <input
                  type="radio"
                  name="demo-delete-mode"
                  value="recognition_only"
                  checked={deleteMode === 'recognition_only'}
                  onChange={() => setDeleteMode('recognition_only')}
                  className="mt-0.5"
                />
                <span>
                  <span className="font-semibold text-slate-900 block">
                    Remove from recognition only (keep history)
                  </span>
                  <span className="text-slate-500">
                    Removes reference photos and stops matching, leaving past detections, snapshots, and profile notes intact.
                  </span>
                </span>
              </label>
            </fieldset>

            {deleteError && (
              <div role="alert" className="rounded-lg border border-red-200 bg-red-50 p-2.5 text-xs text-red-800">
                {deleteError}
              </div>
            )}

            <div className="flex justify-end gap-2 border-t border-slate-100 pt-3">
              <button
                type="button"
                onClick={closeDeleteModal}
                disabled={deletingPerson}
                className="rounded-lg border border-slate-300 px-4 py-2 text-sm font-medium text-slate-700 hover:bg-slate-50"
              >
                Cancel
              </button>
              <button
                type="submit"
                disabled={deletingPerson}
                data-testid="confirm-demo-delete-btn"
                className="rounded-lg bg-red-600 px-4 py-2 text-sm font-semibold text-white hover:bg-red-700 disabled:opacity-50"
              >
                {deletingPerson
                  ? 'Deleting...'
                  : deleteMode === 'all'
                    ? 'Delete Face & History'
                    : 'Remove from Recognition'}
              </button>
            </div>
          </form>
        </div>
      )}
    </div>
  )
}
