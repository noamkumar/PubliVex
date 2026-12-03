import { describe, expect, it } from 'vitest'
import {
  HOLD_SECONDS,
  RESUME_BUFFER_SECONDS,
  computeLiveOverlayOpacity,
  createSyncPlaybackController,
} from '../utils/syncPlayback'

describe('syncPlayback', () => {
  it('aligns overlays by video_time_ms within HOLD_SECONDS and supports backward seek and Replay', () => {
    const ctrl = createSyncPlaybackController()
    ctrl.pushAnalysisFrame({
      video_time_ms: 500,
      faces: [{ kind: 'candidate', label: 'Alice', score: 0.71, bbox_norm: [0.1, 0.1, 0.4, 0.4] }],
    })
    ctrl.pushAnalysisFrame({
      video_time_ms: 2500,
      faces: [{ kind: 'no_match', bbox_norm: [0.2, 0.2, 0.5, 0.5] }],
    })

    // Inside hold window (500ms -> 1500ms is 1.0s <= 1.2s HOLD_SECONDS)
    expect(HOLD_SECONDS).toBe(1.2)
    expect(ctrl.getOverlayForVideoTime(1500)?.video_time_ms).toBe(500)
    // Past hold window (500ms + 1300ms > 1.2s, before next frame at 2500ms) -> clears
    expect(ctrl.getOverlayForVideoTime(1850)).toBeNull()

    // Forward then backward seek (Replay) reuses stored buffer
    expect(ctrl.getOverlayForVideoTime(2600)?.faces?.[0]?.kind).toBe('no_match')
    expect(ctrl.getOverlayForVideoTime(600)?.faces?.[0]?.label).toBe('Alice')
  })

  it('pauses with Analysing... behind analysis buffer and resumes only at 0.1s buffer lead', () => {
    expect(RESUME_BUFFER_SECONDS).toBe(0.1)
    const ctrl = createSyncPlaybackController()

    // No analyzed frames yet -> pause and show Analysing...
    const emptyState = ctrl.evaluatePlaybackSync({ currentTimeSeconds: 0.2, currentlyHeldPaused: false })
    expect(emptyState.shouldPauseForBuffer).toBe(true)
    expect(emptyState.statusText).toBe('Analysing...')

    // Analysis reaches 1.05s while video is held at 1.0s (buffer = 0.05s < 0.1s) -> stay paused
    ctrl.pushAnalysisFrame({ video_time_ms: 1050, faces: [] })
    const almostReady = ctrl.evaluatePlaybackSync({ currentTimeSeconds: 1.0, currentlyHeldPaused: true })
    expect(almostReady.shouldPauseForBuffer).toBe(true)
    expect(almostReady.statusText).toBe('Analysing...')

    // Analysis advances to 1.12s (buffer = 0.12s >= 0.1s) -> resume cleanly
    ctrl.pushAnalysisFrame({ video_time_ms: 1120, faces: [] })
    const ready = ctrl.evaluatePlaybackSync({ currentTimeSeconds: 1.0, currentlyHeldPaused: true })
    expect(ready.shouldPauseForBuffer).toBe(false)
    expect(ready.statusText).toBe('')
  })

  it('unblocks video playback if analysis fails or finishes', () => {
    const ctrl = createSyncPlaybackController()
    ctrl.setAnalysisFailed(true)
    expect(ctrl.evaluatePlaybackSync({ currentTimeSeconds: 10, currentlyHeldPaused: true }).shouldPauseForBuffer).toBe(false)

    const ctrlDone = createSyncPlaybackController()
    ctrlDone.setAnalysisCompleted(true)
    expect(ctrlDone.evaluatePlaybackSync({ currentTimeSeconds: 10, currentlyHeldPaused: true }).shouldPauseForBuffer).toBe(false)
  })

  it('fades phone live overlay smoothly between 0.5s and 1.5s age', () => {
    expect(computeLiveOverlayOpacity(1000, 1200)).toBe(1)
    expect(computeLiveOverlayOpacity(1000, 1500)).toBe(1)
    expect(computeLiveOverlayOpacity(1000, 2000)).toBeCloseTo(0.5, 2)
    expect(computeLiveOverlayOpacity(1000, 2500)).toBe(0)
    expect(computeLiveOverlayOpacity(1000, 4000)).toBe(0)
  })
})
