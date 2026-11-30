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
    Promise.resolve()
      .then(() => fetcher())
      .then((result) => {
        if (active) {
          setData(result)
          setError('')
        }
      })
      .catch((err) => {
        if (active) {
          setError(err?.message || 'Failed to load demo data.')
        }
      })
      .finally(() => {
        if (active) {
          setLoading(false)
        }
      })

    return () => {
      active = false
    }
  }, [fetcher, refreshToken])

  return { data, setData, loading, error, reload }
}
