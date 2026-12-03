/**
 * Synchronized local video playback + overlay time alignment and mobile live overlay age fade.
 */

export const HOLD_SECONDS = 1.2
export const RESUME_BUFFER_SECONDS = 0.1
export const PHONE_OVERLAY_FADE_START_SECONDS = 0.5
export const PHONE_OVERLAY_MAX_AGE_SECONDS = 1.5

export function computeLiveOverlayOpacity(
  receivedAtMs,
  nowMs = Date.now(),
  { fadeStartSeconds = PHONE_OVERLAY_FADE_START_SECONDS, maxAgeSeconds = PHONE_OVERLAY_MAX_AGE_SECONDS } = {},
) {
  if (!Number.isFinite(receivedAtMs)) return 0
  const ageMs = Math.max(0, Number(nowMs) - Number(receivedAtMs))
  const fadeStartMs = fadeStartSeconds * 1000
  const maxAgeMs = maxAgeSeconds * 1000
  if (ageMs <= fadeStartMs) return 1
  if (ageMs >= maxAgeMs) return 0
  const span = Math.max(1, maxAgeMs - fadeStartMs)
  return Math.max(0, Math.min(1, 1 - (ageMs - fadeStartMs) / span))
}

export function createSyncPlaybackController({
  holdSeconds = HOLD_SECONDS,
  resumeBufferSeconds = RESUME_BUFFER_SECONDS,
} = {}) {
  let frames = []
  let maxAnalyzedMs = -1
  let analysisCompleted = false
  let analysisFailed = false

  function reset() {
    frames = []
    maxAnalyzedMs = -1
    analysisCompleted = false
    analysisFailed = false
  }

  function pushAnalysisFrame(msg) {
    if (!msg || typeof msg.video_time_ms !== 'number' || !Number.isFinite(msg.video_time_ms)) {
      return
    }
    const tMs = Math.max(0, Number(msg.video_time_ms))
    const entry = {
      video_time_ms: tMs,
      faces: Array.isArray(msg.faces) ? msg.faces : [],
      frame_width: msg.frame_width ?? null,
      frame_height: msg.frame_height ?? null,
      analyzed_at: msg.analyzed_at ?? null,
      captured_at: msg.captured_at ?? null,
      session_id: msg.session_id ?? null,
    }

    const idx = frames.findIndex((f) => Math.abs(f.video_time_ms - tMs) < 1)
    if (idx >= 0) {
      frames[idx] = entry
    } else if (frames.length === 0 || tMs >= frames[frames.length - 1].video_time_ms) {
      frames.push(entry)
    } else {
      frames.push(entry)
      frames.sort((a, b) => a.video_time_ms - b.video_time_ms)
    }
    if (tMs > maxAnalyzedMs) {
      maxAnalyzedMs = tMs
    }
  }

  function loadHistory(list) {
    if (!Array.isArray(list)) return
    for (const item of list) {
      pushAnalysisFrame(item)
    }
  }

  function setAnalysisCompleted(flag) {
    analysisCompleted = Boolean(flag)
  }

  function setAnalysisFailed(flag) {
    analysisFailed = Boolean(flag)
  }

  function getOverlayForVideoTime(videoTimeMs, opts = {}) {
    const holdMs = Number(opts.holdSeconds ?? holdSeconds) * 1000
    if (frames.length === 0 || !Number.isFinite(videoTimeMs)) return null
    const targetMs = Math.max(0, Number(videoTimeMs))

    // Binary search last frame with video_time_ms <= targetMs + 40ms
    let lo = 0
    let hi = frames.length - 1
    let bestIdx = -1
    while (lo <= hi) {
      const mid = (lo + hi) >> 1
      if (frames[mid].video_time_ms <= targetMs + 40) {
        bestIdx = mid
        lo = mid + 1
      } else {
        hi = mid - 1
      }
    }
    if (bestIdx < 0) return null
    const chosen = frames[bestIdx]
    const ageMs = targetMs - chosen.video_time_ms
    if (ageMs > holdMs) {
      return null
    }
    return chosen
  }

  function evaluatePlaybackSync({ currentTimeSeconds = 0, currentlyHeldPaused = false } = {}) {
    const curS = Math.max(0, Number(currentTimeSeconds) || 0)
    if (analysisFailed) {
      return {
        shouldPauseForBuffer: false,
        statusText: '',
        bufferAheadSeconds: null,
        maxAnalyzedSeconds: maxAnalyzedMs >= 0 ? maxAnalyzedMs / 1000 : 0,
      }
    }
    if (analysisCompleted) {
      return {
        shouldPauseForBuffer: false,
        statusText: '',
        bufferAheadSeconds: Infinity,
        maxAnalyzedSeconds: maxAnalyzedMs >= 0 ? maxAnalyzedMs / 1000 : 0,
      }
    }

    const maxAnalyzedS = maxAnalyzedMs >= 0 ? maxAnalyzedMs / 1000 : -1
    const bufferAhead = maxAnalyzedS >= 0 ? maxAnalyzedS - curS : -1

    if (currentlyHeldPaused) {
      if (maxAnalyzedS >= 0 && bufferAhead >= resumeBufferSeconds) {
        return {
          shouldPauseForBuffer: false,
          statusText: '',
          bufferAheadSeconds: bufferAhead,
          maxAnalyzedSeconds: maxAnalyzedS,
        }
      }
      return {
        shouldPauseForBuffer: true,
        statusText: 'Analysing...',
        bufferAheadSeconds: bufferAhead,
        maxAnalyzedSeconds: Math.max(0, maxAnalyzedS),
      }
    }

    if (maxAnalyzedS < 0 || bufferAhead < 0) {
      return {
        shouldPauseForBuffer: true,
        statusText: 'Analysing...',
        bufferAheadSeconds: bufferAhead,
        maxAnalyzedSeconds: Math.max(0, maxAnalyzedS),
      }
    }

    return {
      shouldPauseForBuffer: false,
      statusText: '',
      bufferAheadSeconds: bufferAhead,
      maxAnalyzedSeconds: maxAnalyzedS,
    }
  }

  function getStats() {
    return {
      frameCount: frames.length,
      maxAnalyzedMs,
      analysisCompleted,
      analysisFailed,
    }
  }

  return {
    reset,
    pushAnalysisFrame,
    loadHistory,
    setAnalysisCompleted,
    setAnalysisFailed,
    getOverlayForVideoTime,
    evaluatePlaybackSync,
    getStats,
  }
}

export function subscribeVideoFrameTick(videoEl, callback) {
  if (!videoEl || typeof callback !== 'function') return () => {}
  let cancelled = false
  let handle = null
  let usingVfc = false

  const invoke = () => {
    if (!cancelled) callback()
  }

  const events = ['timeupdate', 'play', 'pause', 'ended', 'seeked', 'loadedmetadata']
  for (const ev of events) {
    videoEl.addEventListener?.(ev, invoke)
  }
  const pollTimer =
    typeof window !== 'undefined' ? window.setInterval(invoke, 120) : null

  if (typeof videoEl.requestVideoFrameCallback === 'function') {
    usingVfc = true
    const tick = () => {
      if (cancelled) return
      callback()
      handle = videoEl.requestVideoFrameCallback(tick)
    }
    handle = videoEl.requestVideoFrameCallback(tick)
  } else if (typeof window !== 'undefined' && typeof window.requestAnimationFrame === 'function') {
    const rafTick = () => {
      if (cancelled) return
      callback()
      handle = window.requestAnimationFrame(rafTick)
    }
    handle = window.requestAnimationFrame(rafTick)
  }

  return () => {
    cancelled = true
    for (const ev of events) {
      videoEl.removeEventListener?.(ev, invoke)
    }
    if (pollTimer !== null) {
      window.clearInterval(pollTimer)
    }
    if (handle !== null) {
      if (usingVfc && typeof videoEl.cancelVideoFrameCallback === 'function') {
        videoEl.cancelVideoFrameCallback(handle)
      } else if (!usingVfc && typeof window !== 'undefined') {
        window.cancelAnimationFrame(handle)
      }
    }
  }
}
