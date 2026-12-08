import { useEffect, useState } from 'react'
import { fetchPersonImageBlob, getStoredToken } from '../services/api'

const MAX_CACHE_ENTRIES = 64
const _cache = new Map() // key: String(personId) -> { src: string }
const _inflight = new Map() // key: String(personId) -> { promise, controller, gen }
const _generations = new Map() // key: String(personId) -> number
const _listeners = new Set()
let _globalGeneration = 0
let _eventsBound = false

function _notify() {
  for (const fn of _listeners) {
    try {
      fn()
    } catch {
      // Ignore listener errors
    }
  }
}

function _safeRevoke(url) {
  if (!url || typeof URL === 'undefined' || typeof URL.revokeObjectURL !== 'function') return
  try {
    URL.revokeObjectURL(url)
  } catch {
    // Ignore revoke failures
  }
}

function _ensureWindowEvents() {
  if (_eventsBound || typeof window === 'undefined') return
  _eventsBound = true
  window.addEventListener('publivex:logout', () => {
    clearAllPersonRefPhotos()
  })
  window.addEventListener('publivex:person-biometric-removed', (ev) => {
    const pid = ev?.detail?.person_id
    if (pid != null) {
      evictPersonRefPhoto(pid)
    } else {
      clearAllPersonRefPhotos()
    }
  })
}

export function getCachedPersonRefPhotoUrl(personId) {
  if (personId == null) return ''
  const key = String(personId)
  const entry = _cache.get(key)
  if (!entry) return ''
  // Touch LRU order
  _cache.delete(key)
  _cache.set(key, entry)
  return entry.src || ''
}

export function evictPersonRefPhoto(personId) {
  if (personId == null) return
  const key = String(personId)
  _generations.set(key, (_generations.get(key) || 0) + 1)
  const pending = _inflight.get(key)
  if (pending) {
    try {
      pending.controller?.abort()
    } catch {
      // Ignore abort errors
    }
    _inflight.delete(key)
  }
  const existing = _cache.get(key)
  if (existing) {
    _cache.delete(key)
    _safeRevoke(existing.src)
  }
  _notify()
}

export function clearAllPersonRefPhotos() {
  _globalGeneration += 1
  for (const pending of _inflight.values()) {
    try {
      pending.controller?.abort()
    } catch {
      // Ignore abort errors
    }
  }
  _inflight.clear()
  for (const entry of _cache.values()) {
    _safeRevoke(entry?.src)
  }
  _cache.clear()
  _generations.clear()
  _notify()
}

export function ensurePersonRefPhotoLoaded(personId) {
  _ensureWindowEvents()
  if (personId == null || !getStoredToken()) return
  const key = String(personId)
  if (_cache.has(key) || _inflight.has(key)) return

  const controller = typeof AbortController === 'function' ? new AbortController() : null
  const gen = _generations.get(key) || 0
  const globalGen = _globalGeneration

  const promise = Promise.resolve()
    .then(() =>
      fetchPersonImageBlob(
        Number(personId),
        'thumbnail',
        null,
        controller ? { signal: controller.signal } : undefined,
      ),
    )
    .then((blob) => {
      if (
        !blob ||
        globalGen !== _globalGeneration ||
        (_generations.get(key) || 0) !== gen ||
        !getStoredToken()
      ) {
        return
      }
      if (typeof URL === 'undefined' || typeof URL.createObjectURL !== 'function') return
      const url = URL.createObjectURL(blob)
      while (_cache.size >= MAX_CACHE_ENTRIES) {
        const oldestKey = _cache.keys().next().value
        const evicted = _cache.get(oldestKey)
        _cache.delete(oldestKey)
        _safeRevoke(evicted?.src)
      }
      _cache.set(key, { src: url })
      _notify()
    })
    .catch(() => {
      // Missing/revoked/forbidden thumbnail renders nothing rather than placeholder crops
    })
    .finally(() => {
      const cur = _inflight.get(key)
      if (cur && cur.gen === gen && cur.globalGen === globalGen) {
        _inflight.delete(key)
      }
    })

  _inflight.set(key, { promise, controller, gen, globalGen })
}

export function usePersonRefPhotoUrl(personId, enabled = true) {
  _ensureWindowEvents()
  const key = enabled && personId != null ? String(personId) : ''
  const [, setTick] = useState(0)

  useEffect(() => {
    const listener = () => setTick((t) => t + 1)
    _listeners.add(listener)
    if (key && getStoredToken()) {
      ensurePersonRefPhotoLoaded(key)
    }
    return () => {
      _listeners.delete(listener)
    }
  }, [key])

  if (!key || !getStoredToken()) return ''
  return getCachedPersonRefPhotoUrl(key)
}
