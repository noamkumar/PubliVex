import { useEffect, useState } from 'react'
import { fetchDetectionEvidenceBlob, fetchPersonImageBlob } from '../services/api'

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
export function useAuthedImage(personId, variant = 'thumbnail', enabled = true, embeddingId = null) {
  const requestKey = enabled && personId ? `person:${personId}:${variant}:${embeddingId || 'primary'}` : null
  const [loaderFn] = useState(() => null)
  void loaderFn

  const [state, setState] = useState({ key: null, src: '', error: '' })
  useEffect(() => {
    if (!requestKey) return undefined
    let cancelled = false
    let activeObjectUrl = ''
    const blobPromise =
      embeddingId != null
        ? fetchPersonImageBlob(personId, variant, embeddingId)
        : fetchPersonImageBlob(personId, variant)
    blobPromise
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
  }, [personId, variant, embeddingId, requestKey])

  if (!requestKey) return { src: '', loading: false, error: '' }
  if (state.key !== requestKey) return { src: '', loading: true, error: '' }
  return { src: state.src, loading: false, error: state.error }
}

/**
 * Fetches an authenticated encrypted evidence crop image (/api/detections/{id}/evidence)
 * with Cache-Control: no-store and clean ObjectURL revocation.
 */
export function useAuthedEvidenceImage(detectionId, versionKey = '', enabled = true, maxSide = null) {
  const requestKey = enabled && detectionId ? `det:${detectionId}:${versionKey}:${maxSide || 'full'}` : null
  const [state, setState] = useState({ key: null, src: '', error: '' })

  useEffect(() => {
    if (!requestKey) return undefined
    let cancelled = false
    let activeObjectUrl = ''
    const controller = maxSide != null && typeof AbortController === 'function' ? new AbortController() : null
    const promise =
      maxSide != null
        ? fetchDetectionEvidenceBlob(detectionId, { maxSide, signal: controller?.signal })
        : fetchDetectionEvidenceBlob(detectionId)
    promise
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
        if (cancelled || err?.name === 'AbortError' || controller?.signal?.aborted) return
        setState({ key: requestKey, src: '', error: err?.message || 'Unable to load evidence image.' })
      })
    return () => {
      cancelled = true
      if (controller) {
        try {
          controller.abort()
        } catch {
          // Ignore abort errors
        }
      }
      if (activeObjectUrl) URL.revokeObjectURL(activeObjectUrl)
    }
  }, [detectionId, maxSide, requestKey])

  if (!requestKey) return { src: '', loading: false, error: '' }
  if (state.key !== requestKey) return { src: '', loading: true, error: '' }
  return { src: state.src, loading: false, error: state.error }
}

void useBlobLoader
