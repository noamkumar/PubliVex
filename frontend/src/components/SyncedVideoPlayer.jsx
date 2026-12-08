import { useEffect, useRef, useState } from 'react'
import { Loader2, VideoOff } from 'lucide-react'
import { FaceOverlay } from './FaceOverlay'
import { createSyncPlaybackController, subscribeVideoFrameTick } from '../utils/syncPlayback'

/**
 * Shared synchronized recorded video + face-overlay player.
 * Supports ticketed HTTP Range playback URLs or authenticated ObjectURLs,
 * aligning overlays strictly by video_time_ms across play, pause, seek, and reload.
 */
export function SyncedVideoPlayer({
  videoSrc = '',
  sessionKey = '',
  initialFrames = [],
  liveFrameMessage = null,
  processingState = 'idle',
  analysisState = 'off',
  overlaySettings = null,
  showDisclaimer = true,
  fallbackFrameSrc = '',
  loadingVideo = false,
  videoError = '',
  emptyMessage = 'Select an uploaded video to preview synchronized playback.',
  onVideoError = null,
  testIdPrefix = 'synced-video',
}) {
  const videoRef = useRef(null)
  const [syncCtrl] = useState(() => createSyncPlaybackController())
  const ctrlRef = useRef(syncCtrl)
  const syncHeldPausedRef = useRef(false)
  const userPausedRef = useRef(false)
  const updateTickRef = useRef(null)
  const prevKeyRef = useRef('')

  const [mediaDims, setMediaDims] = useState({ width: 0, height: 0 })
  const [overlayState, setOverlayState] = useState({ key: '', value: null })
  const [statusBanner, setStatusBanner] = useState({ key: '', text: '' })
  const [pausedByUserKey, setPausedByUserKey] = useState('')
  const [codecFallbackKey, setCodecFallbackKey] = useState('')

  const isActive = ['starting', 'running', 'reconnecting', 'waiting_for_source'].includes(processingState)
  const isAnalysisFailed =
    processingState === 'failed' || analysisState === 'error' || analysisState === 'disabled'

  useEffect(() => {
    if (prevKeyRef.current !== sessionKey) {
      ctrlRef.current.reset()
      syncHeldPausedRef.current = false
      userPausedRef.current = false
      prevKeyRef.current = sessionKey
    }
  }, [sessionKey])

  useEffect(() => {
    if (Array.isArray(initialFrames) && initialFrames.length > 0) {
      ctrlRef.current.loadHistory(initialFrames)
      updateTickRef.current?.()
    }
  }, [initialFrames, sessionKey])

  useEffect(() => {
    if (liveFrameMessage && typeof liveFrameMessage.video_time_ms === 'number') {
      ctrlRef.current.pushAnalysisFrame(liveFrameMessage)
      updateTickRef.current?.()
    }
  }, [liveFrameMessage])

  useEffect(() => {
    if (
      processingState === 'completed' ||
      processingState === 'completed_with_errors' ||
      (!isActive && (processingState === 'idle' || processingState === 'stopped'))
    ) {
      ctrlRef.current.setAnalysisCompleted(true)
      updateTickRef.current?.()
    } else if (isAnalysisFailed) {
      ctrlRef.current.setAnalysisFailed(true)
      updateTickRef.current?.()
    }
  }, [processingState, isAnalysisFailed, isActive])

  const useCodecFallback = Boolean(sessionKey && codecFallbackKey === sessionKey)
  const canShowVideo = Boolean(videoSrc) && !useCodecFallback
  const activeOverlay = sessionKey && overlayState.key === sessionKey ? overlayState.value : null
  const activeStatus = isAnalysisFailed
    ? 'Analysis unavailable; playing video without overlays.'
    : sessionKey && statusBanner.key === sessionKey
      ? statusBanner.text
      : ''
  const isPausedByUser = Boolean(sessionKey && pausedByUserKey === sessionKey)

  useEffect(() => {
    const vid = videoRef.current
    if (!canShowVideo || !vid) {
      updateTickRef.current = null
      return undefined
    }
    const ctrl = ctrlRef.current
    const curKey = sessionKey

    const updateTick = () => {
      const tMs = (vid.currentTime || 0) * 1000
      setOverlayState({ key: curKey, value: ctrl.getOverlayForVideoTime(tMs) })
      const evalRes = ctrl.evaluatePlaybackSync({
        currentTimeSeconds: vid.currentTime || 0,
        currentlyHeldPaused: syncHeldPausedRef.current,
      })
      if (evalRes.shouldPauseForBuffer) {
        syncHeldPausedRef.current = true
        setStatusBanner({ key: curKey, text: evalRes.statusText || 'Analysing...' })
        if (!vid.paused && typeof vid.pause === 'function') {
          try {
            vid.pause()
          } catch {
            // Ignore jsdom pause error
          }
        }
      } else if (syncHeldPausedRef.current) {
        syncHeldPausedRef.current = false
        setStatusBanner({ key: curKey, text: '' })
        if (!userPausedRef.current && !vid.ended && typeof vid.play === 'function') {
          try {
            const p = vid.play()
            if (p && typeof p.catch === 'function') p.catch(() => {})
          } catch {
            // Ignore autoplay restriction
          }
        }
      } else if (evalRes.statusText === '') {
        setStatusBanner((prev) =>
          prev.key === curKey && prev.text === 'Analysing...' ? { key: curKey, text: '' } : prev,
        )
      }
    }

    updateTickRef.current = updateTick
    updateTick()
    const unsub = subscribeVideoFrameTick(vid, updateTick)
    const onSeeked = () => updateTick()
    vid.addEventListener('seeked', onSeeked)
    return () => {
      updateTickRef.current = null
      unsub()
      vid.removeEventListener('seeked', onSeeked)
    }
  }, [canShowVideo, sessionKey])

  const showNames = overlaySettings ? Boolean(overlaySettings.show_names) : true
  const uncertainShowsName = overlaySettings ? overlaySettings.uncertain_shows_name !== false : true
  const showScore = overlaySettings ? Boolean(overlaySettings.show_score) : false
  const showNoMatchLabel = overlaySettings ? Boolean(overlaySettings.show_no_match_label) : false
  const showLandmarks = overlaySettings ? Boolean(overlaySettings.show_landmarks) : false
  const overlayStyle = overlaySettings?.overlay_style || 'reference'
  const nameBarSize = overlaySettings?.name_bar_size || 'standard'
  const showUnregisteredBoxes = Boolean(overlaySettings?.show_unregistered_boxes)
  const showCaseTypeTag = Boolean(overlaySettings?.show_case_type_tag)
  const isOperationalMode = overlaySettings?.deployment_mode === 'operational'

  return (
    <div className="relative aspect-video w-full overflow-hidden rounded-xl bg-slate-950 flex items-center justify-center">
      {canShowVideo ? (
        <>
          <video
            ref={videoRef}
            key={sessionKey}
            src={videoSrc}
            data-testid={`${testIdPrefix}-element`}
            controls
            playsInline
            muted
            onLoadedMetadata={(e) => {
              const v = e.currentTarget
              setMediaDims({ width: v.videoWidth || 640, height: v.videoHeight || 360 })
              updateTickRef.current?.()
            }}
            onPlay={() => {
              userPausedRef.current = false
              setPausedByUserKey('')
              const playEval = ctrlRef.current.evaluatePlaybackSync({
                currentTimeSeconds: videoRef.current?.currentTime || 0,
                currentlyHeldPaused: syncHeldPausedRef.current,
              })
              if (playEval.shouldPauseForBuffer) {
                syncHeldPausedRef.current = true
                setStatusBanner({ key: sessionKey, text: playEval.statusText || 'Analysing...' })
                try {
                  videoRef.current?.pause?.()
                } catch {
                  // Ignore
                }
              } else {
                updateTickRef.current?.()
              }
            }}
            onPause={() => {
              if (!syncHeldPausedRef.current && !videoRef.current?.ended) {
                userPausedRef.current = true
                setPausedByUserKey(sessionKey)
              }
            }}
            onError={() => {
              setCodecFallbackKey(sessionKey)
              onVideoError?.('Browser could not decode this video format natively.')
            }}
            className="h-full w-full object-contain bg-black"
          />
          {!isAnalysisFailed && (
            <FaceOverlay
              faces={activeOverlay?.faces || []}
              mediaWidth={activeOverlay?.frame_width || mediaDims.width}
              mediaHeight={activeOverlay?.frame_height || mediaDims.height}
              showNames={showNames}
              uncertainShowsName={uncertainShowsName}
              showScore={showScore}
              showNoMatchLabel={showNoMatchLabel}
              showLandmarks={showLandmarks}
              overlayStyle={overlayStyle}
              nameBarSize={nameBarSize}
              showUnregisteredBoxes={showUnregisteredBoxes}
              showCaseTypeTag={showCaseTypeTag}
              isOperationalMode={isOperationalMode}
              showDisclaimer={showDisclaimer}
              dataTestId={`${testIdPrefix}-overlay`}
            />
          )}
          {activeStatus && (
            <span
              data-testid={`${testIdPrefix}-status`}
              className="pointer-events-none absolute top-3 left-3 rounded bg-slate-900/90 px-2.5 py-1 text-[11px] font-semibold text-white shadow"
            >
              {activeStatus}
            </span>
          )}
          {isPausedByUser && (
            <span className="pointer-events-none absolute top-3 right-3 rounded bg-amber-900/85 px-2 py-0.5 text-[10px] font-semibold text-amber-100">
              Paused
            </span>
          )}
        </>
      ) : fallbackFrameSrc ? (
        <img
          src={fallbackFrameSrc}
          alt="Recorded video sampled frame"
          className="h-full w-full object-contain"
        />
      ) : loadingVideo ? (
        <div className="flex flex-col items-center gap-2 text-slate-300 text-xs">
          <Loader2 className="h-6 w-6 animate-spin text-sky-400" />
          <span>Preparing video stream...</span>
        </div>
      ) : (
        <div className="flex flex-col items-center gap-2 px-4 text-center text-slate-400">
          <VideoOff className="h-8 w-8 text-slate-500" />
          <p className="text-xs font-medium text-slate-200">{videoError || emptyMessage}</p>
        </div>
      )}
    </div>
  )
}
