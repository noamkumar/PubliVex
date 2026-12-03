import { useCallback, useState } from 'react'
import { useToast } from './useToast'
import { getDetectionDetail, reviewRealDetection } from '../services/api'

export function useDetectionReviewModal(onReviewed = null) {
  const { addToast } = useToast()
  const [detail, setDetail] = useState(null)
  const [detailLoading, setDetailLoading] = useState(false)
  const [reviewReason, setReviewReason] = useState('')
  const [reasonError, setReasonError] = useState('')
  const [conflictNotice, setConflictNotice] = useState('')
  const [reviewing, setReviewing] = useState(false)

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

  const closeDetailModal = useCallback(() => {
    setDetail(null)
    setConflictNotice('')
    setReasonError('')
    setReviewReason('')
  }, [])

  const handleReview = useCallback(
    async (decision) => {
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
        if (typeof onReviewed === 'function') {
          await onReviewed(updated)
        }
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
            // Ignore secondary load error
          }
          if (typeof onReviewed === 'function') {
            await onReviewed(null)
          }
        } else {
          setReasonError(err?.message || 'Failed to save human review.')
        }
      } finally {
        setReviewing(false)
      }
    },
    [detail, reviewReason, addToast, onReviewed],
  )

  return {
    detail,
    detailLoading,
    reviewReason,
    reasonError,
    conflictNotice,
    reviewing,
    setReviewReason,
    openDetailModal,
    closeDetailModal,
    handleReview,
  }
}
