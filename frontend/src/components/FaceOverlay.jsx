import { useEffect, useRef, useState } from 'react'
import {
  clampLabelPosition,
  formatMachineMatchTag,
  mapNormalizedBoxToContainer,
  mapNormalizedPointToContainer,
  normalizeBboxNorm,
  normalizePointNorm,
} from '../utils/faceOverlayGeometry'

export const LIVE_NAMES_DISCLAIMER =
  'Names are machine matches from enrolled faces, not human-verified. Matching has not been validated (demo).'

export function FaceOverlay({
  faces = [],
  mediaWidth = 0,
  mediaHeight = 0,
  showNames = true,
  showScore = true,
  showNoMatchLabel = true,
  showLandmarks = false,
  opacity = 1,
  containerSizeOverride = null,
  showDisclaimer = true,
  dataTestId = 'face-overlay-layer',
}) {
  const layerRef = useRef(null)
  const [measured, setMeasured] = useState({ width: 0, height: 0 })

  useEffect(() => {
    const el = layerRef.current
    if (!el || containerSizeOverride) return undefined
    const measure = () => {
      const rect = el.getBoundingClientRect()
      setMeasured((prev) =>
        prev.width === rect.width && prev.height === rect.height
          ? prev
          : { width: rect.width, height: rect.height },
      )
    }
    measure()
    if (typeof ResizeObserver !== 'undefined') {
      const ro = new ResizeObserver(measure)
      ro.observe(el)
      return () => ro.disconnect()
    }
    window.addEventListener('resize', measure)
    return () => window.removeEventListener('resize', measure)
  }, [containerSizeOverride])

  const effectiveSize = containerSizeOverride || measured
  const cw = Number(effectiveSize.width) || 0
  const ch = Number(effectiveSize.height) || 0
  const effMediaW = Number(mediaWidth) || cw
  const effMediaH = Number(mediaHeight) || ch

  const validFaces = (Array.isArray(faces) ? faces : [])
    .map((f) => {
      const normTuple = normalizeBboxNorm(f?.bbox_norm)
      return f && normTuple ? { ...f, _normTuple: normTuple } : null
    })
    .filter(Boolean)

  const anyNameVisible =
    showNames &&
    validFaces.some((f) => f.kind === 'candidate' && typeof f.label === 'string' && f.label.trim().length > 0)

  return (
    <>
      <div
        ref={layerRef}
        data-testid={dataTestId}
        className="pointer-events-none absolute inset-0 overflow-hidden transition-opacity duration-150"
        style={{ opacity: Math.max(0, Math.min(1, Number(opacity) || 0)) }}
      >
        {validFaces.map((f, idx) => {
          const kind = f.kind || 'no_match'
          const tag = formatMachineMatchTag({
            kind,
            label: f.label,
            score: f.score,
            showNames,
            showScore,
            showNoMatchLabel,
          })

          const boxClass =
            kind === 'candidate'
              ? 'border-2 border-emerald-400 bg-emerald-400/5'
              : kind === 'low_quality'
                ? 'border-2 border-dashed border-slate-300 bg-slate-300/5'
                : 'border-2 border-slate-300/90 bg-slate-400/5'

          const pillClass =
            kind === 'candidate'
              ? 'bg-emerald-950/90 text-emerald-100 border border-emerald-400/70'
              : kind === 'low_quality'
                ? 'bg-slate-800/85 text-slate-200 border border-slate-500/60'
                : 'bg-slate-800/85 text-slate-100 border border-slate-400/60'

          const pxBox =
            cw > 0 && ch > 0
              ? mapNormalizedBoxToContainer({
                  bboxNorm: f._normTuple,
                  containerWidth: cw,
                  containerHeight: ch,
                  mediaWidth: effMediaW,
                  mediaHeight: effMediaH,
                })
              : null

          if (!pxBox) {
            // Fallback percentage rendering for environments with 0x0 CSS box (e.g. jsdom unit tests)
            const [minXNorm, minYNorm, maxXNorm, maxYNorm] = f._normTuple
            const minX = minXNorm * 100
            const minY = minYNorm * 100
            const wPct = Math.max(1, (maxXNorm - minXNorm) * 100)
            const hPct = Math.max(1, (maxYNorm - minYNorm) * 100)
            return (
              <div
                key={`face-${idx}-${f.local_track_id ?? ''}`}
                data-testid={`face-box-${kind}`}
                style={{ left: `${minX}%`, top: `${minY}%`, width: `${wPct}%`, height: `${hPct}%` }}
                className={`absolute rounded-sm ${boxClass}`}
              >
                {tag.visible && tag.text && (
                  <div
                    data-testid={`face-label-${kind}`}
                    className={`absolute -top-6 left-0 max-w-[280px] truncate rounded px-1.5 py-0.5 text-[10px] font-medium shadow-sm ${pillClass}`}
                  >
                    {tag.text}
                  </div>
                )}
              </div>
            )
          }

          const approxLabelWidth = Math.min(cw - 8, Math.max(90, tag.text.length * 6.1 + 14))
          const labelPos = clampLabelPosition({
            boxLeft: pxBox.left,
            boxTop: pxBox.top,
            boxHeight: pxBox.height,
            labelWidth: approxLabelWidth,
            labelHeight: 22,
            containerWidth: cw,
            containerHeight: ch,
          })

          const rawLandmarks = Array.isArray(f.landmarks_norm)
            ? f.landmarks_norm
            : Array.isArray(f.landmarks)
              ? f.landmarks
              : []
          const landmarksPx =
            showLandmarks && rawLandmarks.length > 0
              ? rawLandmarks
                  .map((pt) => {
                    const normPt = normalizePointNorm(pt)
                    return normPt
                      ? mapNormalizedPointToContainer({
                          xNorm: normPt[0],
                          yNorm: normPt[1],
                          containerWidth: cw,
                          containerHeight: ch,
                          mediaWidth: effMediaW,
                          mediaHeight: effMediaH,
                        })
                      : null
                  })
                  .filter(Boolean)
              : []

          return (
            <div key={`face-${idx}-${f.local_track_id ?? ''}`}>
              <div
                data-testid={`face-box-${kind}`}
                style={{
                  left: `${pxBox.left}px`,
                  top: `${pxBox.top}px`,
                  width: `${pxBox.width}px`,
                  height: `${pxBox.height}px`,
                }}
                className={`absolute rounded-sm ${boxClass}`}
              />
              {tag.visible && tag.text && (
                <div
                  data-testid={`face-label-${kind}`}
                  style={{
                    left: `${labelPos.left}px`,
                    top: `${labelPos.top}px`,
                    maxWidth: `${Math.max(120, cw - 8)}px`,
                  }}
                  className={`absolute truncate rounded px-1.5 py-0.5 text-[10px] font-medium shadow-sm ${pillClass}`}
                >
                  {tag.text}
                </div>
              )}
              {landmarksPx.map((pt, lIdx) => (
                <div
                  key={`lm-${idx}-${lIdx}`}
                  style={{ left: `${pt.x - 2}px`, top: `${pt.y - 2}px` }}
                  className="absolute h-1 w-1 rounded-full bg-cyan-300"
                />
              ))}
            </div>
          )
        })}
      </div>

      {showDisclaimer && anyNameVisible && (
        <div
          data-testid="live-names-disclaimer"
          className="mt-1.5 rounded-md border border-amber-300/80 bg-amber-50/90 px-2.5 py-1 text-[11px] font-medium text-amber-950"
        >
          {LIVE_NAMES_DISCLAIMER}
        </div>
      )}
    </>
  )
}
