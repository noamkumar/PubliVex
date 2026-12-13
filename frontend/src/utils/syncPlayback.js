/**
 * Synchronized local video playback + overlay time alignment and mobile live overlay age fade.
 */

import { normalizeBboxNorm, normalizePointNorm } from './faceOverlayGeometry'

export const HOLD_SECONDS = 1.2
export const MAX_EXTRAPOLATE_SECONDS = 0.4
export const RESUME_BUFFER_SECONDS = 0.1
export const PHONE_OVERLAY_FADE_START_SECONDS = 0.5
export const PHONE_OVERLAY_MAX_AGE_SECONDS = 1.5
export const LIVE_OVERLAY_HOLD_FADE_START_SECONDS = 1.6
export const LIVE_OVERLAY_HOLD_MAX_AGE_SECONDS = 2.8

function faceTrackKey(face) {
  if (!face) return null
  if (face.local_track_id !== null && face.local_track_id !== undefined) {
    return `tr:${face.local_track_id}`
  }
  if (face.person_ref) {
    return `ref:${face.person_ref}`
  }
  return null
}

function clamp01(n) {
  return Math.max(0, Math.min(1, Number(n) || 0))
}

function matchFaceCounterpart(face, candidateFaces, usedIndices) {
  const key = faceTrackKey(face)
  if (key) {
    for (let i = 0; i < candidateFaces.length; i += 1) {
      if (usedIndices.has(i)) continue
      if (faceTrackKey(candidateFaces[i]) === key) return i
    }
  }
  const boxA = normalizeBboxNorm(face?.bbox_norm)
  if (!boxA) return -1
  const cxA = (boxA[0] + boxA[2]) / 2
  const cyA = (boxA[1] + boxA[3]) / 2
  let bestIdx = -1
  let bestDist = 0.16
  for (let i = 0; i < candidateFaces.length; i += 1) {
    if (usedIndices.has(i)) continue
    const cand = candidateFaces[i]
    if (!cand) continue
    const boxB = normalizeBboxNorm(cand.bbox_norm)
    if (!boxB) continue
    const dist = Math.hypot((boxB[0] + boxB[2]) / 2 - cxA, (boxB[1] + boxB[3]) / 2 - cyA)
    if (dist <= bestDist) {
      bestDist = dist
      bestIdx = i
    }
  }
  return bestIdx
}

export function interpolateFaceLists(facesA = [], facesB = [], alpha = 0) {
  const a = Array.isArray(facesA) ? facesA : []
  const b = Array.isArray(facesB) ? facesB : []
  const t = clamp01(alpha)
  if (t <= 0) return a
  if (b.length === 0) return []
  if (t >= 1 || a.length === 0) return b

  const usedB = new Set()
  const out = []
  for (const fa of a) {
    const idxB = matchFaceCounterpart(fa, b, usedB)
    const boxA = normalizeBboxNorm(fa?.bbox_norm)
    if (idxB >= 0 && boxA) {
      usedB.add(idxB)
      const fb = b[idxB]
      const boxB = normalizeBboxNorm(fb?.bbox_norm)
      if (boxB) {
        const interpBox = [
          clamp01(boxA[0] + (boxB[0] - boxA[0]) * t),
          clamp01(boxA[1] + (boxB[1] - boxA[1]) * t),
          clamp01(boxA[2] + (boxB[2] - boxA[2]) * t),
          clamp01(boxA[3] + (boxB[3] - boxA[3]) * t),
        ]
        const base = t >= 0.5 ? fb : fa
        let landmarks = base.landmarks_norm || base.landmarks
        if (
          Array.isArray(fa.landmarks_norm) &&
          Array.isArray(fb.landmarks_norm) &&
          fa.landmarks_norm.length === fb.landmarks_norm.length
        ) {
          landmarks = fa.landmarks_norm.map((ptA, lIdx) => {
            const na = normalizePointNorm(ptA)
            const nb = normalizePointNorm(fb.landmarks_norm[lIdx])
            if (!na || !nb) return ptA
            return [clamp01(na[0] + (nb[0] - na[0]) * t), clamp01(na[1] + (nb[1] - na[1]) * t)]
          })
        }
        out.push({
          ...base,
          bbox_norm: interpBox,
          landmarks_norm: landmarks,
          landmarks,
        })
        continue
      }
    }
    if (t < 0.5) out.push(fa)
  }
  for (let i = 0; i < b.length; i += 1) {
    if (!usedB.has(i) && t >= 0.5) {
      out.push(b[i])
    }
  }
  return out
}

export function extrapolateFaceLists(prevFaces = [], currFaces = [], prevTimeMs, currTimeMs, targetTimeMs, maxExtrapMs = MAX_EXTRAPOLATE_SECONDS * 1000) {
  const curr = Array.isArray(currFaces) ? currFaces : []
  const prev = Array.isArray(prevFaces) ? prevFaces : []
  if (curr.length === 0 || prev.length === 0) return curr
  const spanMs = Number(currTimeMs) - Number(prevTimeMs)
  const deltaMs = Number(targetTimeMs) - Number(currTimeMs)
  if (!(spanMs > 10) || deltaMs <= 0) return curr
  const effectiveDeltaMs = Math.min(deltaMs, Math.max(0, Number(maxExtrapMs) || 400))
  const scale = effectiveDeltaMs / spanMs
  const usedPrev = new Set()
  return curr.map((fc) => {
    const idxPrev = matchFaceCounterpart(fc, prev, usedPrev)
    const boxC = normalizeBboxNorm(fc?.bbox_norm)
    if (idxPrev < 0 || !boxC) return fc
    usedPrev.add(idxPrev)
    const boxP = normalizeBboxNorm(prev[idxPrev]?.bbox_norm)
    if (!boxP) return fc
    const w = boxC[2] - boxC[0]
    const h = boxC[3] - boxC[1]
    const cxC = (boxC[0] + boxC[2]) / 2
    const cyC = (boxC[1] + boxC[3]) / 2
    const cxP = (boxP[0] + boxP[2]) / 2
    const cyP = (boxP[1] + boxP[3]) / 2
    const dx = Math.max(-0.18, Math.min(0.18, (cxC - cxP) * scale))
    const dy = Math.max(-0.18, Math.min(0.18, (cyC - cyP) * scale))
    const nx1 = Math.max(0, Math.min(1 - w, boxC[0] + dx))
    const ny1 = Math.max(0, Math.min(1 - h, boxC[1] + dy))
    return {
      ...fc,
      bbox_norm: [nx1, ny1, Math.min(1, nx1 + w), Math.min(1, ny1 + h)],
    }
  })
}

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
    const nextFrame = bestIdx + 1 < frames.length ? frames[bestIdx + 1] : null
    if (nextFrame && targetMs >= chosen.video_time_ms && nextFrame.video_time_ms - chosen.video_time_ms <= holdMs && targetMs <= nextFrame.video_time_ms) {
      const span = Math.max(1, nextFrame.video_time_ms - chosen.video_time_ms)
      const alpha = (targetMs - chosen.video_time_ms) / span
      return {
        ...chosen,
        faces: interpolateFaceLists(chosen.faces, nextFrame.faces, alpha),
      }
    }
    const ageMs = targetMs - chosen.video_time_ms
    if (ageMs > holdMs) {
      return null
    }
    if (bestIdx > 0 && ageMs > 0) {
      const prevFrame = frames[bestIdx - 1]
      if (chosen.video_time_ms - prevFrame.video_time_ms <= holdMs) {
        return {
          ...chosen,
          faces: extrapolateFaceLists(prevFrame.faces, chosen.faces, prevFrame.video_time_ms, chosen.video_time_ms, targetMs),
        }
      }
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
