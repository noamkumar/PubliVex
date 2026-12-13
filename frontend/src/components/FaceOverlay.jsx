import { useContext, useEffect, useRef, useState } from 'react'
import { AuthContext } from '../context/authContextObject'
import { PersonRefThumb } from './PersonRefThumb'
import {
  clampLabelPosition,
  computeResponsiveOverlayScale,
  formatMachineMatchTag,
  mapNormalizedBoxToContainer,
  mapNormalizedPointToContainer,
  normalizeBboxNorm,
  normalizePointNorm,
} from '../utils/faceOverlayGeometry'

export const LIVE_NAMES_DISCLAIMER = 'Names are machine matches from enrolled faces, not human-verified.'

export function FaceOverlay({
  faces = [],
  mediaWidth = 0,
  mediaHeight = 0,
  showNames = true,
  uncertainShowsName = true,
  showScore = false,
  showNoMatchLabel = false,
  showLandmarks = false,
  overlayStyle = 'reference',
  nameBarSize = 'standard',
  showUnregisteredBoxes = false,
  showCaseTypeTag = false,
  isOperationalMode = false,
  opacity = 1,
  containerSizeOverride = null,
  showDisclaimer = true,
  dataTestId = 'face-overlay-layer',
}) {
  const authCtx = useContext(AuthContext)
  const canViewBiometric = authCtx?.hasPermission ? authCtx.hasPermission('biometric_view') : true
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
  const isGreenStyle = overlayStyle === 'green'

  const validFaces = (Array.isArray(faces) ? faces : [])
    .map((f) => {
      const normTuple = normalizeBboxNorm(f?.bbox_norm)
      return f && normTuple ? { ...f, _normTuple: normTuple } : null
    })
    .filter((f) => {
      if (!f) return false
      const kind = f.kind || 'no_match'
      const isRegistered = kind === 'candidate' || kind === 'uncertain' || kind === 'ambiguous' || f.uncertain || f.ambiguous
      if (isRegistered) return true
      return Boolean(showUnregisteredBoxes)
    })

  const anyNameVisible =
    showNames &&
    validFaces.some(
      (f) =>
        (f.kind === 'candidate' || ((f.kind === 'uncertain' || f.kind === 'ambiguous' || f.uncertain || f.ambiguous) && uncertainShowsName)) &&
        typeof f.label === 'string' &&
        f.label.trim().length > 0,
    )

  const scaleMetrics = computeResponsiveOverlayScale(ch || 360, nameBarSize)
  const placedRects = []
  const effShowDisclaimer = Boolean(showDisclaimer && (isOperationalMode ? anyNameVisible || showNames : anyNameVisible))

  return (
    <>
      <div
        ref={layerRef}
        data-testid={dataTestId}
        className="pointer-events-none absolute inset-0 overflow-hidden"
        style={{ opacity: Math.max(0, Math.min(1, Number(opacity) || 0)) }}
      >
        {validFaces.map((f, idx) => {
          const isUnc = Boolean(
            f.kind === 'uncertain' ||
              f.kind === 'ambiguous' ||
              f.uncertain ||
              f.ambiguous ||
              f.identity_state === 'temporarily_uncertain',
          )
          const kind = f.kind === 'candidate' && isUnc ? 'uncertain' : f.kind || 'no_match'
          const identityState =
            f.identity_state ||
            (kind === 'candidate' ? 'recognized' : isUnc ? 'temporarily_uncertain' : kind === 'no_match' ? 'unknown' : 'detected')
          const tag = formatMachineMatchTag({
            kind,
            label: f.label,
            score: f.score,
            showNames,
            showScore,
            showNoMatchLabel,
            uncertainShowsName,
            showCaseTypeTag,
            caseType: f.case_type,
          })

          const isUnregistered = !isUnc && kind !== 'candidate'
          const showLabelHere = isUnregistered ? Boolean(showNoMatchLabel && tag.visible && tag.text) : Boolean(tag.visible && tag.text)
          const showConfirmedRefPhoto = Boolean(kind === 'candidate' && !isUnc && canViewBiometric && f.person_id != null)
          const refThumbSizePx = Math.max(18, Math.min(28, scaleMetrics.barHeightPx - 2))

          const boxClass =
            kind === 'candidate'
              ? isGreenStyle
                ? 'border-[3px] border-[#22c55e]'
                : 'border-[3px] border-[#ef4444]'
              : isUnc
                ? identityState === 'temporarily_uncertain'
                  ? 'border-[3px] border-dashed border-[#f59e0b]'
                  : 'border-[3px] border-[#f59e0b]'
                : kind === 'low_quality'
                  ? 'border border-dashed border-slate-400/80'
                  : 'border border-slate-400/80'

          const barClass =
            kind === 'candidate'
              ? isGreenStyle
                ? 'bg-[#16a34a] text-white font-bold'
                : 'bg-[#ef4444] text-white font-bold'
              : isUnc
                ? 'bg-[#f59e0b] text-slate-950 font-bold'
                : 'bg-slate-900/75 text-slate-200 border border-slate-500/60'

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
            const [minXNorm, minYNorm, maxXNorm, maxYNorm] = f._normTuple
            const minX = minXNorm * 100
            const minY = minYNorm * 100
            const wPct = Math.max(1, (maxXNorm - minXNorm) * 100)
            const hPct = Math.max(1, (maxYNorm - minYNorm) * 100)
            return (
              <div
                key={`face-${idx}-${f.local_track_id ?? ''}`}
                data-testid={`face-box-${kind}`}
                data-identity-state={identityState}
                data-overlay-style={overlayStyle}
                style={{ left: `${minX}%`, top: `${minY}%`, width: `${wPct}%`, height: `${hPct}%` }}
                className={`absolute ${boxClass}`}
              >
                {showLabelHere ? (
                  <div
                    data-testid={`face-label-${kind}`}
                    title={tag.fullText || tag.text}
                    style={{ minWidth: '80px', fontSize: `${scaleMetrics.fontSizePx}px`, lineHeight: 1.25 }}
                    className={`pointer-events-auto absolute top-full left-0 inline-flex items-center gap-1.5 max-w-[280px] truncate px-2 py-0.5 font-sans shadow-sm ${barClass}`}
                  >
                    {showConfirmedRefPhoto && (
                      <PersonRefThumb
                        personId={f.person_id}
                        canView={canViewBiometric}
                        sizePx={refThumbSizePx}
                        alt={f.label ? `Reference: ${f.label}` : 'Enrolled reference photograph'}
                      />
                    )}
                    <span className="truncate">{tag.text}</span>
                  </div>
                ) : (
                  showConfirmedRefPhoto && (
                    <div className="pointer-events-none absolute top-full left-0 mt-0.5 shadow-sm">
                      <PersonRefThumb
                        personId={f.person_id}
                        canView={canViewBiometric}
                        sizePx={refThumbSizePx}
                        alt={f.label ? `Reference: ${f.label}` : 'Enrolled reference photograph'}
                      />
                    </div>
                  )
                )}
              </div>
            )
          }

          const extraRefWidth = showConfirmedRefPhoto ? refThumbSizePx + 8 : 0
          const approxLabelWidth = Math.min(
            cw - 8,
            Math.max(
              80,
              Math.round(pxBox.width),
              Math.round(tag.text.length * scaleMetrics.charWidthPx + scaleMetrics.paddingX * 2 + extraRefWidth),
            ),
          )
          const labelPos =
            showLabelHere || showConfirmedRefPhoto
              ? clampLabelPosition({
                  boxLeft: pxBox.left,
                  boxTop: pxBox.top,
                  boxHeight: pxBox.height,
                  labelWidth: showLabelHere ? approxLabelWidth : refThumbSizePx + 4,
                  labelHeight: Math.max(scaleMetrics.barHeightPx, showConfirmedRefPhoto ? refThumbSizePx + 4 : 0),
                  containerWidth: cw,
                  containerHeight: ch,
                  gap: 0,
                  preferBelow: true,
                  placedRects,
                })
              : { left: pxBox.left, top: pxBox.top + pxBox.height }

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
                data-identity-state={identityState}
                data-overlay-style={overlayStyle}
                style={{
                  left: `${pxBox.left}px`,
                  top: `${pxBox.top}px`,
                  width: `${pxBox.width}px`,
                  height: `${pxBox.height}px`,
                }}
                className={`absolute ${boxClass}`}
              />
              {showLabelHere ? (
                <div
                  data-testid={`face-label-${kind}`}
                  title={tag.fullText || tag.text}
                  style={{
                    left: `${labelPos.left}px`,
                    top: `${labelPos.top}px`,
                    minWidth: '80px',
                    maxWidth: `${Math.max(120, cw - 8)}px`,
                    fontSize: `${scaleMetrics.fontSizePx}px`,
                    lineHeight: `${Math.max(18, scaleMetrics.barHeightPx - 4)}px`,
                  }}
                  className={`pointer-events-auto absolute inline-flex items-center gap-1.5 truncate px-2 py-0.5 font-sans shadow-sm ${barClass}`}
                >
                  {showConfirmedRefPhoto && (
                    <PersonRefThumb
                      personId={f.person_id}
                      canView={canViewBiometric}
                      sizePx={refThumbSizePx}
                      alt={f.label ? `Reference: ${f.label}` : 'Enrolled reference photograph'}
                    />
                  )}
                  <span className="truncate">{tag.text}</span>
                </div>
              ) : (
                showConfirmedRefPhoto && (
                  <div
                    style={{ left: `${labelPos.left}px`, top: `${labelPos.top}px` }}
                    className="pointer-events-none absolute shadow-sm"
                  >
                    <PersonRefThumb
                      personId={f.person_id}
                      canView={canViewBiometric}
                      sizePx={refThumbSizePx}
                      alt={f.label ? `Reference: ${f.label}` : 'Enrolled reference photograph'}
                    />
                  </div>
                )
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

      {effShowDisclaimer && (
        <div
          data-testid="live-names-disclaimer"
          className="mt-1 px-1 text-[10px] text-slate-500"
        >
          {LIVE_NAMES_DISCLAIMER}
        </div>
      )}
    </>
  )
}
