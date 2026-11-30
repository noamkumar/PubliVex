import { useEffect, useState } from 'react'
import { fetchPersonImageBlob } from '../services/api'

/**
 * Fetches an authenticated binary image (reference photo or 128px thumbnail) via
 * Authorization header, renders it through an in-memory object URL, and revokes
 * previous/active URLs cleanly on unmount or dependency changes. Never puts JWTs in URLs.
 */
export function useAuthedImage(personId, variant = 'thumbnail', enabled = true) {
  const requestKey = enabled && personId ? `${personId}:${variant}` : null
  const [state, setState] = useState({ key: null, src: '', error: '' })

  useEffect(() => {
    if (!requestKey) {
      return undefined
    }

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
        setState({
          key: requestKey,
          src: '',
          error: err?.message || 'Unable to load image.',
        })
      })

    return () => {
      cancelled = true
      if (activeObjectUrl) {
        URL.revokeObjectURL(activeObjectUrl)
      }
    }
  }, [personId, variant, requestKey])

  if (!requestKey) {
    return { src: '', loading: false, error: '' }
  }
  if (state.key !== requestKey) {
    return { src: '', loading: true, error: '' }
  }
  return { src: state.src, loading: false, error: state.error }
}
