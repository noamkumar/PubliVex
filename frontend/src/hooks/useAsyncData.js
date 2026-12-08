import { useCallback, useEffect, useState } from 'react'

export function useAsyncData(fetcher) {
  const [data, setData] = useState(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [refreshToken, setRefreshToken] = useState(0)

  const reload = useCallback(() => {
    setLoading(true)
    setError('')
    setRefreshToken((n) => n + 1)
  }, [])

  useEffect(() => {
    let active = true
    const controller = typeof AbortController === 'function' ? new AbortController() : null
    Promise.resolve()
      .then(() => fetcher({ signal: controller?.signal }))
      .then((result) => {
        if (active) {
          setData(result)
          setError('')
        }
      })
      .catch((err) => {
        if (err?.name === 'AbortError' || controller?.signal?.aborted) {
          return
        }
        if (active) {
          setError(err?.message || 'Failed to load data.')
        }
      })
      .finally(() => {
        if (active) {
          setLoading(false)
        }
      })

    return () => {
      active = false
      if (controller) {
        try {
          controller.abort()
        } catch {
          // Ignore abort cleanup errors
        }
      }
    }
  }, [fetcher, refreshToken])

  return { data, setData, loading, error, reload }
}
