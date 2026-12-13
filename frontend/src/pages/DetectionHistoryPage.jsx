import { useCallback, useContext, useEffect, useRef, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { useSearchParams } from 'react-router-dom'
import { ChevronLeft, ChevronRight, Info } from 'lucide-react'
import { AuthContext } from '../context/authContextObject'
import { DataTable } from '../components/DataTable'
import { DetectionDetailModal, EvidenceThumbnail } from '../components/DetectionDetailModal'
import { ErrorState } from '../components/ErrorState'
import { FilterBar } from '../components/FilterBar'
import { LoadingSpinner } from '../components/LoadingSpinner'
import { StatusBadge } from '../components/StatusBadge'
import { useAsyncData } from '../hooks/useAsyncData'
import { useNotifications } from '../hooks/useNotifications'
import { useSafeQueryClient } from '../utils/queryClient'
import { useToast } from '../hooks/useToast'
import {
  getCameras,
  getDetectionDetail,
  getPersons,
  getRealDetections,
  reviewRealDetection,
} from '../services/api'
import { withRequestSignal } from '../services/requestSignal'
import { formatDateTime, formatEventTimestampDisplay } from '../utils/formatters'

function toUtcRangeIso(dateStr, boundary) {
  if (!dateStr) return ''
  const suffix = boundary === 'end' ? 'T23:59:59.999' : 'T00:00:00.000'
  const dt = new Date(`${dateStr}${suffix}`)
  if (Number.isNaN(dt.getTime())) return ''
  return dt.toISOString()
}

const INITIAL_FILTERS = {
  q: '',
  person: 'all',
  cameraId: 'all',
  source: 'all',
  sessionId: '',
  reviewStatus: 'all',
  ambiguous: 'all',
  uncertain: 'all',
  dateFrom: '',
  dateTo: '',
  minScore: '',
  maxScore: '',
  sort: 'newest',
}

export function DetectionHistoryPage() {
  const authCtx = useContext(AuthContext)
  const reviewPolicy = authCtx?.reviewPolicy || 'off'
  const reviewOff = reviewPolicy === 'off'
  const { addToast } = useToast()
  const { detectionEventSeq, lastDetectionEvent, lastPersonEvent } = useNotifications()
  const [searchParams, setSearchParams] = useSearchParams()
  const [highlightedDetIds, setHighlightedDetIds] = useState({})
  const highlightTimersRef = useRef({})
  const initialSessionId = searchParams.get('session_id') || ''

  const safeQueryClient = useSafeQueryClient()
  const [filters, setFilters] = useState(() => ({
    ...INITIAL_FILTERS,
    sessionId: initialSessionId,
  }))
  const [searchInput, setSearchInput] = useState('')
  const [page, setPage] = useState(1)
  const pageSize = 20

  useEffect(() => {
    const timer = setTimeout(() => {
      setFilters((prev) => (prev.q === searchInput ? prev : { ...prev, q: searchInput }))
    }, 280)
    return () => clearTimeout(timer)
  }, [searchInput])

  const { data: metaData } = useQuery(
    {
      queryKey: ['detection-history-meta'],
      staleTime: 30_000,
      queryFn: async ({ signal }) => {
        const [personsRes, cameras] = await Promise.all([
          withRequestSignal(signal, () => getPersons({ page_size: 50 })).catch(() => ({ items: [] })),
          withRequestSignal(signal, () => getCameras()).catch(() => []),
        ])
        return {
          persons: personsRes?.items || [],
          cameras: cameras || [],
        }
      },
    },
    safeQueryClient,
  )

  const [detail, setDetail] = useState(null)
  const [detailLoading, setDetailLoading] = useState(false)
  const [reviewReason, setReviewReason] = useState('')
  const [reasonError, setReasonError] = useState('')
  const [conflictNotice, setConflictNotice] = useState('')
  const [reviewing, setReviewing] = useState(false)

  const fetcher = useCallback(
    async ({ signal } = {}) => {
      const detResult = await withRequestSignal(signal, () =>
        getRealDetections({
          q: filters.q ? filters.q.trim() : '',
          person: filters.person !== 'all' ? filters.person : '',
          camera_id: filters.cameraId !== 'all' ? filters.cameraId : '',
          source: filters.source !== 'all' ? filters.source : '',
          review_status: !reviewOff && filters.reviewStatus !== 'all' ? filters.reviewStatus : '',
          session_id: filters.sessionId || undefined,
          ambiguous: filters.ambiguous === 'only' ? true : undefined,
          uncertain: filters.uncertain === 'only' ? true : undefined,
          date_from: toUtcRangeIso(filters.dateFrom, 'start'),
          date_to: toUtcRangeIso(filters.dateTo, 'end'),
          min_score: filters.minScore,
          max_score: filters.maxScore,
          sort: filters.sort,
          page,
          page_size: pageSize,
        }),
      )
      return {
        items: detResult?.items || [],
        total: Number(detResult?.total ?? 0),
        page: Number(detResult?.page ?? page),
        pageSize: Number(detResult?.page_size ?? pageSize),
      }
    },
    [filters, page, reviewOff],
  )

  const { data, loading, error, reload } = useAsyncData(fetcher)

  const openDetailModal = useCallback(
    async (detectionId) => {
      if (!detectionId) return
      setDetailLoading(true)
      setConflictNotice('')
      setReasonError('')
      try {
        const loaded = await getDetectionDetail(detectionId)
        setDetail(loaded)
        setReviewReason(loaded?.review_reason || '')
      } catch (err) {
        addToast(err?.message || 'Unable to load candidate detail.', 'error')
      } finally {
        setDetailLoading(false)
      }
    },
    [addToast],
  )

  const queryDetectionId = searchParams.get('detection')
  useEffect(() => {
    if (!queryDetectionId) return undefined
    const parsedId = Number(queryDetectionId)
    if (!Number.isInteger(parsedId) || parsedId <= 0) return undefined
    let cancelled = false
    getDetectionDetail(parsedId)
      .then((loaded) => {
        if (cancelled) return
        setDetail(loaded)
        setReviewReason(loaded?.review_reason || '')
        setConflictNotice('')
        setReasonError('')
      })
      .catch((err) => {
        if (!cancelled) {
          addToast(err?.message || 'Unable to load candidate detail.', 'error')
        }
      })
    return () => {
      cancelled = true
    }
  }, [queryDetectionId, addToast])

  const closeDetailModal = () => {
    setDetail(null)
    setConflictNotice('')
    setReasonError('')
    setReviewReason('')
    if (searchParams.has('detection')) {
      const next = new URLSearchParams(searchParams)
      next.delete('detection')
      setSearchParams(next, { replace: true })
    }
  }

  useEffect(() => {
    const timersMap = highlightTimersRef.current
    return () => {
      Object.values(timersMap).forEach((t) => clearTimeout(t))
    }
  }, [])

  useEffect(() => {
    if (!detectionEventSeq && !lastPersonEvent) return undefined
    const detId = lastDetectionEvent?.detection_id
    const highlightInitTimer = detId
      ? setTimeout(() => {
          setHighlightedDetIds((prev) => ({ ...prev, [detId]: true }))
          if (highlightTimersRef.current[detId]) {
            clearTimeout(highlightTimersRef.current[detId])
          }
          highlightTimersRef.current[detId] = setTimeout(() => {
            setHighlightedDetIds((prev) => {
              if (!prev[detId]) return prev
              const copy = { ...prev }
              delete copy[detId]
              return copy
            })
          }, 2500)
        }, 0)
      : null

    const reloadTimer = setTimeout(() => {
      reload()
      if (detail && detId && detail.id === detId) {
        getDetectionDetail(detail.id)
          .then((loaded) => setDetail(loaded))
          .catch(() => {})
      }
      if (
        detail &&
        lastPersonEvent?.type === 'person_deleted' &&
        lastPersonEvent?.person_id === detail.person_id
      ) {
        setDetail(null)
      }
    }, 200)

    return () => {
      if (highlightInitTimer) clearTimeout(highlightInitTimer)
      clearTimeout(reloadTimer)
    }
  }, [detectionEventSeq, lastDetectionEvent, lastPersonEvent, reload, detail])

  const handleReview = async (decision) => {
    if (!detail) return
    const trimmed = String(reviewReason || '').trim()
    if (trimmed.length < 3) {
      setReasonError('Please enter a review reason (at least 3 characters).')
      return
    }
    setReasonError('')
    setConflictNotice('')
    setReviewing(true)
    try {
      const updated = await reviewRealDetection(detail.id, {
        decision,
        reason: trimmed,
        expected_review_status: detail.review_status,
      })
      setDetail(updated)
      addToast(`Candidate #${updated.id} marked as ${decision}.`, 'success')
      await reload()
    } catch (err) {
      if (err?.code === 'REVIEW_CONFLICT' || err?.status === 409) {
        setConflictNotice(
          'Review conflict: another reviewer updated this event while you were viewing it. Latest state reloaded.',
        )
        try {
          const refreshed = await getDetectionDetail(detail.id)
          setDetail(refreshed)
          setReviewReason(refreshed?.review_reason || '')
        } catch {
          // Ignore follow-up load failure
        }
        await reload()
      } else {
        setReasonError(err?.message || 'Failed to save human review.')
      }
    } finally {
      setReviewing(false)
    }
  }

  const totalPages = Math.max(1, Math.ceil((data?.total ?? 0) / (data?.pageSize ?? pageSize)))

  const columns = [
    {
      key: 'evidence',
      header: 'Evidence Crop',
      render: (row) => (
        <div className="flex items-center gap-2">
          <EvidenceThumbnail row={row} sizeClass="h-16 w-16" maxSide={160} />
          {row.sighting_count > 1 && (
            <span className="rounded-full bg-slate-100 border border-slate-300 px-2 py-0.5 text-[10px] font-mono font-semibold text-slate-700">
              x{row.sighting_count}
            </span>
          )}
        </div>
      ),
    },
    {
      key: 'person',
      header: 'Candidate Profile',
      render: (row) => (
        <div>
          <div className="flex items-center gap-1.5">
            <p className="font-mono text-xs font-bold text-slate-900">{row.case_ref_snapshot}</p>
            {highlightedDetIds[row.id] && (
              <span
                data-testid={`det-live-new-${row.id}`}
                className="rounded-full bg-sky-100 border border-sky-300 px-1.5 py-0.5 text-[10px] font-semibold text-sky-800"
              >
                New
              </span>
            )}
          </div>
          <p className="text-xs text-slate-600">{row.person_display_name || '—'}</p>
          {row.detection_ref && <p className="font-mono text-[10px] text-slate-400">{row.detection_ref}</p>}
        </div>
      ),
    },
    {
      key: 'camera',
      header: 'Camera & Location',
      render: (row) => (
        <div className="space-y-0.5">
          <p className="font-medium text-slate-900 text-xs">
            {row.camera_code_snapshot} • {row.camera_name_snapshot}
          </p>
          <p className="text-xs text-slate-500">
            {row.location_path_snapshot || row.facility_snapshot || 'Unknown location'}
          </p>
          {(row.source_label || row.source?.label) && (
            <div className="flex flex-wrap items-center gap-1 pt-0.5">
              <span className="rounded bg-slate-100 border border-slate-200 px-1.5 py-0.5 text-[10px] font-medium text-slate-700">
                {row.source_label || row.source?.label}
              </span>
              {row.source?.video?.ref && (
                <span className="font-mono text-[10px] text-slate-500">
                  {row.source.video.ref}
                  {row.source.video.title ? ` (${row.source.video.title})` : ''}
                  {row.source.video.available === false ? ' [unavailable]' : ''}
                </span>
              )}
            </div>
          )}
        </div>
      ),
    },
    {
      key: 'event_time',
      header: 'Event Time',
      render: (row) => {
        const ts = formatEventTimestampDisplay(row)
        return (
          <div className="text-xs">
            <p className="text-slate-800 font-medium">{ts.primary}</p>
            <p className="text-[11px] font-mono text-slate-500">{ts.utcPrimary}</p>
            <p className="text-[11px] text-slate-400">
              {row.timestamp_source === 'video_overlay_ocr'
                ? 'Time from on-screen clock (OCR)'
                : ts.secondary}
            </p>
          </div>
        )
      },
    },
    {
      key: 'similarity_score',
      header: 'Similarity Score',
      render: (row) => (
        <div className="text-xs space-y-0.5">
          <p className="font-mono font-bold text-slate-900" title="similarity score (not a probability)">
            {Number(row.similarity_score).toFixed(2)}
          </p>
          <p className="text-[10px] text-slate-500">similarity score (not a probability)</p>
          <p className="text-[10px] font-mono text-slate-400">thresh {Number(row.threshold_used).toFixed(2)}</p>
          <div className="flex flex-wrap gap-1 pt-0.5">
              {reviewOff && (
                <span className="rounded bg-emerald-50 border border-emerald-200 px-1.5 py-0.5 text-[10px] font-medium text-emerald-800">
                  Machine match
                </span>
              )}
              {row.ambiguous && (
                <span className="rounded bg-amber-100 border border-amber-300 px-1.5 py-0.5 text-[10px] font-semibold text-amber-900">
                  Ambiguous
                </span>
              )}
              {row.uncertain && (
                <span className="rounded bg-orange-100 border border-orange-300 px-1.5 py-0.5 text-[10px] font-semibold text-orange-900">
                  Uncertain
                </span>
              )}
              {row.track_conflict && (
                <span className="rounded bg-red-100 border border-red-300 px-1.5 py-0.5 text-[10px] font-semibold text-red-900">
                  Track conflict
                </span>
              )}
              {row.local_track_id !== null && row.local_track_id !== undefined && (
                <span
                  className="rounded bg-slate-100 border border-slate-300 px-1.5 py-0.5 text-[10px] font-mono text-slate-700"
                  title="Within-camera session track only; never an identity"
                >
                  Track #{row.local_track_id}
                </span>
              )}
          </div>
        </div>
      ),
    },
    ...(!reviewOff
      ? [
          {
            key: 'review_status',
            header: 'Review Status',
            render: (row) => (
              <div className="space-y-1">
                <StatusBadge status={row.review_status} />
                {row.review_status === 'pending' ? (
                  <p className="text-[10px] font-medium text-amber-800">
                    {reviewPolicy === 'uncertain_only' && !(row.uncertain || row.ambiguous || row.track_conflict)
                      ? 'Detected (auto-accepted under uncertain-only policy)'
                      : `Machine match${reviewPolicy === 'optional' ? ' • Optional review' : ' • Needs review'}`}
                  </p>
                ) : row.review_status === 'verified' ? (
                  <p className="text-[10px] text-emerald-700 font-medium">
                    Human-verified
                    {row.reviewed_by_username ? ` by @${row.reviewed_by_username} • ${formatDateTime(row.reviewed_at)}` : ''}
                  </p>
                ) : (
                  <p className="text-[10px] text-slate-500">
                    Rejected by reviewer
                    {row.reviewed_by_username ? ` by @${row.reviewed_by_username} • ${formatDateTime(row.reviewed_at)}` : ''}
                  </p>
                )}
              </div>
            ),
          },
        ]
      : []),
  ]

  const personOptions = [
    { value: 'all', label: 'All persons' },
    ...(metaData?.persons || []).map((p) => ({
      value: String(p.id),
      label: `${p.case_ref} — ${p.display_name}`,
    })),
  ]
  const cameraOptions = [
    { value: 'all', label: 'All cameras' },
    ...(metaData?.cameras || []).map((c) => ({
      value: String(c.id),
      label: `${c.camera_id} — ${c.name}`,
    })),
  ]

  return (
    <div className="space-y-4">
      <div className="rounded-xl border border-amber-200 bg-amber-50/70 px-4 py-3 text-xs text-amber-950 flex flex-wrap items-center justify-between gap-2">
        <span className="flex items-center gap-2 font-medium">
          <Info className="h-4 w-4 text-amber-700 shrink-0" />
          {reviewOff
            ? 'Scores are cosine similarities (not probabilities); detections are machine matches from enrolled faces.'
            : 'A score is not a probability; human review is required for every candidate. Date filters convert your local date range to UTC.'}
        </span>
        <span className="text-[11px] font-mono text-amber-900">Total events: {data?.total ?? 0}</span>
      </div>

      <FilterBar
        searchValue={searchInput}
        onSearchChange={(val) => {
          setSearchInput(val)
          setPage(1)
        }}
        searchPlaceholder="Search DET-..., case ref, name, camera..."
        filters={[
          {
            key: 'person',
            label: 'Person',
            type: 'select',
            value: filters.person,
            onChange: (val) => {
              setFilters((prev) => ({ ...prev, person: val }))
              setPage(1)
            },
            options: personOptions,
          },
          {
            key: 'camera',
            label: 'Camera',
            type: 'select',
            value: filters.cameraId,
            onChange: (val) => {
              setFilters((prev) => ({ ...prev, cameraId: val }))
              setPage(1)
            },
            options: cameraOptions,
          },
          {
            key: 'source',
            label: 'Source',
            type: 'select',
            value: filters.source,
            onChange: (val) => {
              setFilters((prev) => ({ ...prev, source: val }))
              setPage(1)
            },
            options: [
              { value: 'all', label: 'All sources' },
              { value: 'live_cctv', label: 'Live CCTV' },
              { value: 'live_mobile', label: 'Live mobile camera' },
              { value: 'offline_video', label: 'Offline video (uploaded file)' },
            ],
          },
          ...(!reviewOff
            ? [
                {
                  key: 'reviewStatus',
                  label: 'Review Status',
                  type: 'select',
                  value: filters.reviewStatus,
                  onChange: (val) => {
                    setFilters((prev) => ({ ...prev, reviewStatus: val }))
                    setPage(1)
                  },
                  options: [
                    { value: 'all', label: 'All statuses' },
                    { value: 'pending', label: 'Pending' },
                    { value: 'verified', label: 'Verified' },
                    { value: 'rejected', label: 'Rejected' },
                  ],
                },
              ]
            : []),
          {
            key: 'sort',
            label: 'Sort By',
            type: 'select',
            value: filters.sort,
            onChange: (val) => {
              setFilters((prev) => ({ ...prev, sort: val }))
              setPage(1)
            },
            options: [
              { value: 'newest', label: 'Newest' },
              { value: 'oldest', label: 'Oldest' },
              { value: 'score_desc', label: 'Highest score' },
              { value: 'uncertain_first', label: 'Uncertain first' },
            ],
          },
          {
            key: 'ambiguous',
            label: 'Ambiguity',
            type: 'select',
            value: filters.ambiguous,
            onChange: (val) => {
              setFilters((prev) => ({ ...prev, ambiguous: val }))
              setPage(1)
            },
            options: [
              { value: 'all', label: 'All events' },
              { value: 'only', label: 'Ambiguous only' },
            ],
          },
          {
            key: 'uncertain',
            label: 'Uncertainty',
            type: 'select',
            value: filters.uncertain,
            onChange: (val) => {
              setFilters((prev) => ({ ...prev, uncertain: val }))
              setPage(1)
            },
            options: [
              { value: 'all', label: 'All events' },
              { value: 'only', label: 'Uncertain only' },
            ],
          },
          {
            key: 'dateFrom',
            label: 'From Date (UTC)',
            type: 'date',
            value: filters.dateFrom,
            onChange: (val) => {
              setFilters((prev) => ({ ...prev, dateFrom: val }))
              setPage(1)
            },
          },
          {
            key: 'dateTo',
            label: 'To Date (UTC)',
            type: 'date',
            value: filters.dateTo,
            onChange: (val) => {
              setFilters((prev) => ({ ...prev, dateTo: val }))
              setPage(1)
            },
          },
          {
            key: 'minScore',
            label: 'Min Score',
            type: 'number',
            min: 0,
            max: 1,
            step: 0.01,
            placeholder: '0.50',
            value: filters.minScore,
            onChange: (val) => {
              setFilters((prev) => ({ ...prev, minScore: val }))
              setPage(1)
            },
          },
          {
            key: 'maxScore',
            label: 'Max Score',
            type: 'number',
            min: 0,
            max: 1,
            step: 0.01,
            placeholder: '0.99',
            value: filters.maxScore,
            onChange: (val) => {
              setFilters((prev) => ({ ...prev, maxScore: val }))
              setPage(1)
            },
          },
        ]}
        onReset={() => {
          setSearchInput('')
          setFilters(INITIAL_FILTERS)
          setPage(1)
        }}
      />

      {loading && !data ? (
        <LoadingSpinner label="Loading candidate detection events..." />
      ) : error ? (
        <ErrorState message={error} onRetry={reload} />
      ) : (
        <>
          <DataTable
            columns={columns}
            data={data?.items || []}
            keyField="id"
            getRowClassName={(row) =>
              highlightedDetIds[row.id] ? 'bg-sky-50/90 ring-1 ring-inset ring-sky-200 transition-all duration-500' : ''
            }
            onRowClick={(row) => openDetailModal(row.id)}
          />

          <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-slate-200 bg-white px-4 py-2.5 text-xs text-slate-600">
            <span>
              Page <strong>{data?.page || 1}</strong> of <strong>{totalPages}</strong> ({data?.total ?? 0} total)
            </span>
            <div className="flex items-center gap-2">
              <button
                type="button"
                disabled={(data?.page || 1) <= 1}
                onClick={() => setPage((p) => Math.max(1, p - 1))}
                className="inline-flex items-center gap-1 rounded border border-slate-300 px-2.5 py-1 font-medium hover:bg-slate-50 disabled:opacity-40"
              >
                <ChevronLeft className="h-3.5 w-3.5" />
                Prev
              </button>
              <button
                type="button"
                disabled={(data?.page || 1) >= totalPages}
                onClick={() => setPage((p) => Math.min(totalPages, p + 1))}
                className="inline-flex items-center gap-1 rounded border border-slate-300 px-2.5 py-1 font-medium hover:bg-slate-50 disabled:opacity-40"
              >
                Next
                <ChevronRight className="h-3.5 w-3.5" />
              </button>
            </div>
          </div>
        </>
      )}

      <DetectionDetailModal
        detail={detail}
        detailLoading={detailLoading}
        conflictNotice={conflictNotice}
        reasonError={reasonError}
        reviewReason={reviewReason}
        reviewing={reviewing}
        hasPrev={(() => {
          const items = data?.items || []
          const idx = detail ? items.findIndex((it) => it.id === detail.id) : -1
          return idx > 0
        })()}
        hasNext={(() => {
          const items = data?.items || []
          const idx = detail ? items.findIndex((it) => it.id === detail.id) : -1
          return idx >= 0 && idx < items.length - 1
        })()}
        onPrev={() => {
          const items = data?.items || []
          const idx = detail ? items.findIndex((it) => it.id === detail.id) : -1
          if (idx > 0) openDetailModal(items[idx - 1].id)
        }}
        onNext={() => {
          const items = data?.items || []
          const idx = detail ? items.findIndex((it) => it.id === detail.id) : -1
          if (idx >= 0 && idx < items.length - 1) openDetailModal(items[idx + 1].id)
        }}
        onChangeReason={(val) => {
          setReviewReason(val)
          setReasonError('')
        }}
        onReview={handleReview}
        onClose={closeDetailModal}
      />
    </div>
  )
}
