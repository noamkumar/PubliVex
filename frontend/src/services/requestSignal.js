let _activeRequestSignal = null

export function withRequestSignal(signal, fn) {
  const prev = _activeRequestSignal
  _activeRequestSignal = signal || null
  try {
    return fn()
  } finally {
    _activeRequestSignal = prev
  }
}

export function getActiveRequestSignal() {
  return _activeRequestSignal
}
