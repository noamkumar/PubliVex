import { useContext } from 'react'
import { QueryClient, QueryClientContext } from '@tanstack/react-query'

export function createAppQueryClient(overrides = {}) {
  return new QueryClient({
    defaultOptions: {
      queries: {
        staleTime: 10_000,
        gcTime: 300_000,
        refetchOnWindowFocus: false,
        retry: (failureCount, error) => {
          const status = Number(error?.status || 0)
          if (status >= 400 && status < 500) return false
          return failureCount < 1
        },
        ...overrides,
      },
    },
  })
}

export const appQueryClient = createAppQueryClient()

export function useSafeQueryClient() {
  const ctx = useContext(QueryClientContext)
  return ctx || appQueryClient
}
