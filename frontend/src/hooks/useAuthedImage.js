import { useEffect, useState } from 'react'
import { fetchDetectionEvidenceBlob, fetchFloorPlanImageBlob, fetchPersonImageBlob } from '../services/api'

function useBlobLoader(requestKey, loaderFn, defaultError) {
  const [state, setState] = useState({ key: null, src: '', error: '' })

  useEffect(() => {
    if (!requestKey) {
      return undefined
    }

    let cancelled = false
    let activeObjectUrl = ''

    loaderFn()
      .then((blob) => {
        const nextUrl = URL.createObjectURL(blob)
        if (cancelled) {
          URL.revokeObjectURL(nextUrl)
          return
        }
        activeObjectUrl = nextUrl
        setState({ key: requestKey, src: nextUrl, error: '' })
      })
      .catch((err) => {
        if (cancelled) return
        setState({
          key: requestKey,
          src: '',
          error: err?.message || defaultError,
        })
      })

    return () => {
      cancelled = true
      if (activeObjectUrl) {
        URL.revokeObjectURL(activeObjectUrl)
      }
    }
  }, [requestKey, loaderFn, defaultError])

  if (!requestKey) {
    return { src: '', loading: false, error: '' }
  }
  if (state.key !== requestKey) {
    return { src: '', loading: true, error: '' }
  }
  return { src: state.src, loading: false, error: state.error }
}

/**
 * Fetches an authenticated biometric image (reference photo or 128px thumbnail) via
 * Authorization header and revokes its ObjectURL cleanly on cleanup.
 */
export function useAuthedImage(personId, variant = 'thumbnail', enabled = true) {
  const requestKey = enabled && personId ? `person:${personId}:${variant}` : null
  const [loaderFn] = useState(() => null)
  void loaderFn

  const [state, setState] = useState({ key: null, src: '', error: '' })
  useEffect(() => {
    if (!requestKey) return undefined
    let cancelled = false
    let activeObjectUrl = ''
    fetchPersonImageBlob(personId, variant)
      .then((blob) => {
        const nextUrl = URL.createObjectURL(blob)
        if (cancelled) {
          URL.revokeObjectURL(nextUrl)
          return
        }
        activeObjectUrl = nextUrl
        setState({ key: requestKey, src: nextUrl, error: '' })
      })
      .catch((err) => {
        if (cancelled) return
        setState({ key: requestKey, src: '', error: err?.message || 'Unable to load image.' })
      })
    return () => {
      cancelled = true
      if (activeObjectUrl) URL.revokeObjectURL(activeObjectUrl)
    }
  }, [personId, variant, requestKey])

  if (!requestKey) return { src: '', loading: false, error: '' }
  if (state.key !== requestKey) return { src: '', loading: true, error: '' }
  return { src: state.src, loading: false, error: state.error }
}

/**
 * Fetches an authenticated encrypted evidence crop image (/api/detections/{id}/evidence)
 * with Cache-Control: no-store and clean ObjectURL revocation.
 */
export function useAuthedEvidenceImage(detectionId, versionKey = '', enabled = true) {
  const requestKey = enabled && detectionId ? `det:${detectionId}:${versionKey}` : null
  const [state, setState] = useState({ key: null, src: '', error: '' })

  useEffect(() => {
    if (!requestKey) return undefined
    let cancelled = false
    let activeObjectUrl = ''
    fetchDetectionEvidenceBlob(detectionId)
      .then((blob) => {
        const nextUrl = URL.createObjectURL(blob)
        if (cancelled) {
          URL.revokeObjectURL(nextUrl)
          return
        }
        activeObjectUrl = nextUrl
        setState({ key: requestKey, src: nextUrl, error: '' })
      })
      .catch((err) => {
        if (cancelled) return
        setState({ key: requestKey, src: '', error: err?.message || 'Unable to load evidence image.' })
      })
    return () => {
      cancelled = true
      if (activeObjectUrl) URL.revokeObjectURL(activeObjectUrl)
    }
  }, [detectionId, requestKey])

  if (!requestKey) return { src: '', loading: false, error: '' }
  if (state.key !== requestKey) return { src: '', loading: true, error: '' }
  return { src: state.src, loading: false, error: state.error }
}

/**
 * Fetches an authenticated floor-plan image (/api/floor-plans/{id}/image)
 * via Bearer token (Cache-Control: no-store) and revokes its ObjectURL on unmount.
 */
export function useAuthedFloorPlanImage(planId, versionKey = '', enabled = true) {
  const requestKey = enabled && planId ? `fp:${planId}:${versionKey}` : null
  const [state, setState] = useState({ key: null, src: '', error: '' })

  useEffect(() => {
    if (!requestKey) return undefined
    let cancelled = false
    let activeObjectUrl = ''
    fetchFloorPlanImageBlob(planId)
      .then((blob) => {
        const nextUrl = URL.createObjectURL(blob)
        if (cancelled) {
          URL.revokeObjectURL(nextUrl)
          return
        }
        activeObjectUrl = nextUrl
        setState({ key: requestKey, src: nextUrl, error: '' })
      })
      .catch((err) => {
        if (cancelled) return
        setState({ key: requestKey, src: '', error: err?.message || 'Unable to load floor plan image.' })
      })
    return () => {
      cancelled = true
      if (activeObjectUrl) URL.revokeObjectURL(activeObjectUrl)
    }
  }, [planId, requestKey])

  if (!requestKey) return { src: '', loading: false, error: '' }
  if (state.key !== requestKey) return { src: '', loading: true, error: '' }
  return { src: state.src, loading: false, error: state.error }
}

void useBlobLoader
