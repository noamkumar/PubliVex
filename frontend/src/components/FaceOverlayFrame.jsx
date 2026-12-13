import { useContext } from 'react'
import { AuthContext } from '../context/authContextObject'
import { LIVE_NAMES_DISCLAIMER } from './FaceOverlay'
import { PersonRefThumb } from './PersonRefThumb'
import {
  avoidLabelOverlaps,
  formatMachineMatchTag,
  normalizeBboxNorm,
  normalizePointNorm,
} from '../utils/faceOverlayGeometry'
import { formatDateTime } from '../utils/formatters'

/**
 * Renders a normalized ingested video frame alongside strictly seq-synchronized
 * face bounding boxes and optional landmarks using U4 Reference Highlight Style.
 */
export function FaceOverlayFrame({
  frame,
  analysis = null,
  smoothFaces = null,
  smoothOpacity = 1,
  previewFps = null,
  greyed = false,
  alt = '',
  testId = undefined,
  liveOverlay = null,
  showDisclaimer = true,
  isOperationalMode = false,
}) {
  const authCtx = useContext(AuthContext)
  const canViewBiometric = authCtx?.hasPermission ? authCtx.hasPermission('biometric_view') : true

  if (!frame?.dataUrl) return null

  const useSmooth = Array.isArray(smoothFaces)
  const showOverlay = useSmooth
    ? Number(smoothOpacity) > 0 && smoothFaces.length > 0
    : Boolean(analysis && Number(analysis.seq) === Number(frame.seq))
  const rawFaces = showOverlay ? (useSmooth ? smoothFaces : Array.isArray(analysis.faces) ? analysis.faces : []) : []

  const showNames = liveOverlay?.show_names ?? true
  const uncertainShowsName = liveOverlay?.uncertain_shows_name ?? true
  const showScore = liveOverlay?.show_score ?? false
  const showNoMatchLabel = liveOverlay?.show_no_match_label ?? false
  const showLandmarks = liveOverlay?.show_landmarks ?? false
  const overlayStyle = liveOverlay?.overlay_style || 'reference'
  const isGreenStyle = overlayStyle === 'green'
  const showUnregisteredBoxes = Boolean(liveOverlay?.show_unregistered_boxes)
  const showCaseTypeTag = Boolean(liveOverlay?.show_case_type_tag)
  const nameBarSize = liveOverlay?.name_bar_size || 'standard'

  const faces = rawFaces.filter((f) => {
    if (!f) return false
    const k = f.kind || 'no_match'
    const isReg = k === 'candidate' || k === 'uncertain' || k === 'ambiguous' || f.uncertain || f.ambiguous
    if (isReg) return true
    return showUnregisteredBoxes
  })

  const anyNameVisible =
    showOverlay &&
    showNames &&
    faces.some(
      (f) =>
        (f?.kind === 'candidate' ||
          ((f?.kind === 'uncertain' || f?.kind === 'ambiguous' || f?.uncertain || f?.ambiguous) && uncertainShowsName)) &&
        typeof f.label === 'string' &&
        f.label.trim().length > 0,
    )

  const placedPct = []
  const labelSizeClass =
    nameBarSize === 'compact'
      ? 'text-[12px] leading-tight'
      : nameBarSize === 'large'
        ? 'text-[15px] leading-snug py-1'
        : 'text-[13px] leading-snug'

  return (
    <div className="relative flex h-full w-full items-center justify-center bg-black overflow-hidden">
      <div className="relative inline-flex max-h-full max-w-full items-center justify-center">
        <img
          src={frame.dataUrl}
          alt={alt}
          data-testid={testId}
          className={`block max-h-full max-w-full object-contain transition-all ${
            greyed ? 'grayscale opacity-50' : ''
          }`}
        />

        {showOverlay && (
          <>
            <svg
              viewBox="0 0 1 1"
              preserveAspectRatio="none"
              data-testid="face-overlay-svg"
              data-seq={useSmooth && analysis?.seq != null ? analysis.seq : frame.seq}
              data-overlay-style={overlayStyle}
              className="pointer-events-none absolute inset-0 h-full w-full"
              style={useSmooth ? { opacity: Math.max(0, Math.min(1, Number(smoothOpacity) || 0)) } : undefined}
            >
              {faces.map((face, idx) => {
                const normBox = normalizeBboxNorm(face.bbox_norm)
                if (!normBox) return null
                const [x1, y1, x2, y2] = normBox
                const w = Math.max(0, x2 - x1)
                const h = Math.max(0, y2 - y1)
                const isUnc = Boolean(
                  face.kind === 'uncertain' ||
                    face.kind === 'ambiguous' ||
                    face.uncertain ||
                    face.ambiguous ||
                    face.identity_state === 'temporarily_uncertain',
                )
                const kind = face.kind === 'candidate' && isUnc ? 'uncertain' : face.kind || 'no_match'
                const identityState =
                  face.identity_state ||
                  (kind === 'candidate' ? 'recognized' : isUnc ? 'temporarily_uncertain' : kind === 'no_match' ? 'unknown' : 'detected')
                const stroke =
                  kind === 'candidate'
                    ? isGreenStyle
                      ? '#22c55e'
                      : '#ef4444'
                    : isUnc
                      ? '#f59e0b'
                      : kind === 'low_quality'
                        ? '#94a3b8'
                        : '#94a3b8'
                const strokeWidth = kind === 'candidate' || isUnc ? '0.009' : '0.0035'
                const dash =
                  identityState === 'temporarily_uncertain' || kind === 'low_quality' ? '0.015 0.012' : undefined
                const landmarks = showLandmarks && Array.isArray(face.landmarks_norm)
                  ? face.landmarks_norm
                  : showLandmarks && Array.isArray(face.landmarks)
                    ? face.landmarks
                    : []

                return (
                  <g key={`face-${idx}`} data-face-kind={kind} data-identity-state={identityState}>
                    <rect
                      x={x1}
                      y={y1}
                      width={w}
                      height={h}
                      fill="none"
                      stroke={stroke}
                      strokeWidth={strokeWidth}
                      strokeDasharray={dash}
                    />
                    {landmarks.map((pt, lidx) => {
                      const normPt = normalizePointNorm(pt)
                      if (!normPt) return null
                      return (
                        <circle
                          key={`lm-${idx}-${lidx}`}
                          cx={normPt[0]}
                          cy={normPt[1]}
                          r="0.0055"
                          fill={kind === 'candidate' ? (isGreenStyle ? '#34d399' : '#fca5a5') : '#e2e8f0'}
                        />
                      )
                    })}
                  </g>
                )
              })}
            </svg>

            {faces.map((face, idx) => {
              const bbox = normalizeBboxNorm(face.bbox_norm)
              if (!bbox) return null
              const isUnc = Boolean(
                face.kind === 'uncertain' ||
                  face.kind === 'ambiguous' ||
                  face.uncertain ||
                  face.ambiguous ||
                  face.identity_state === 'temporarily_uncertain',
              )
              const kind = face.kind === 'candidate' && isUnc ? 'uncertain' : face.kind || 'no_match'
              const isUnregistered = !isUnc && kind !== 'candidate'
              const showConfirmedRefPhoto = Boolean(
                kind === 'candidate' && !isUnc && canViewBiometric && face.person_id != null,
              )
              if (isUnregistered && !showNoMatchLabel) return null
              const tag = formatMachineMatchTag({
                kind,
                label: face.label,
                score: face.score,
                showNames,
                showScore,
                showNoMatchLabel,
                uncertainShowsName,
                showCaseTypeTag,
                caseType: face.case_type,
              })
              const showLabelPill = Boolean(tag.visible && tag.text)
              if (!showLabelPill && !showConfirmedRefPhoto) return null
              const rawBottomPct = Number(bbox[3] || 0) * 100
              const rawTopPct = Number(bbox[1] || 0) * 100
              const startLeft = Math.min(76, Math.max(1, Number(bbox[0] || 0) * 100))
              const startTop = rawBottomPct <= 90 ? rawBottomPct : Math.max(2, rawTopPct - 8)
              const estWidthPct = showLabelPill
                ? Math.min(52, Math.max(18, tag.text.length * 1.9 + (showConfirmedRefPhoto ? 6 : 0)))
                : 8
              const scaledPlaced = avoidLabelOverlaps(
                placedPct.map((r) => ({
                  left: r.left * 10,
                  top: r.top * 10,
                  width: r.width * 10,
                  height: r.height * 10,
                })),
                { left: startLeft * 10, top: startTop * 10, width: estWidthPct * 10, height: 70 },
                1000,
                1000,
              )
              const placed = { left: scaledPlaced.left / 10, top: scaledPlaced.top / 10 }
              placedPct.push({ left: placed.left, top: placed.top, width: estWidthPct, height: 7 })
              const pillClass =
                kind === 'candidate'
                  ? isGreenStyle
                    ? 'bg-[#16a34a] text-white font-bold'
                    : 'bg-[#ef4444] text-white font-bold'
                  : isUnc
                    ? 'bg-[#f59e0b] text-slate-950 font-bold'
                    : 'bg-slate-800/85 text-slate-200 border border-slate-400/60'
              if (!showLabelPill) {
                return (
                  <div
                    key={`face-ref-only-${idx}`}
                    style={{ left: `${placed.left}%`, top: `${placed.top}%` }}
                    className="pointer-events-none absolute shadow"
                  >
                    <PersonRefThumb
                      personId={face.person_id}
                      canView={canViewBiometric}
                      sizePx={22}
                      alt={face.label ? `Reference: ${face.label}` : 'Enrolled reference photograph'}
                    />
                  </div>
                )
              }
              return (
                <div
                  key={`face-lbl-${idx}`}
                  data-testid={kind === 'candidate' ? 'candidate-overlay-label' : `face-label-${kind}`}
                  title={tag.fullText || tag.text}
                  style={{ left: `${placed.left}%`, top: `${placed.top}%`, minWidth: '80px' }}
                  className={`pointer-events-auto absolute inline-flex items-center gap-1.5 max-w-[300px] truncate px-2 py-0.5 font-sans shadow whitespace-nowrap ${labelSizeClass} ${pillClass}`}
                >
                  {showConfirmedRefPhoto && (
                    <PersonRefThumb
                      personId={face.person_id}
                      canView={canViewBiometric}
                      sizePx={22}
                      alt={face.label ? `Reference: ${face.label}` : 'Enrolled reference photograph'}
                    />
                  )}
                  <span className="truncate">{tag.text}</span>
                </div>
              )
            })}
          </>
        )}
      </div>

      {showDisclaimer && (isOperationalMode ? anyNameVisible || showNames : anyNameVisible) && (
        <div
          data-testid="live-names-disclaimer"
          className="absolute bottom-8 left-2 rounded bg-slate-950/70 px-2 py-0.5 text-[10px] text-slate-200"
        >
          {LIVE_NAMES_DISCLAIMER}
        </div>
      )}

      <div className="absolute bottom-2 left-2 rounded bg-slate-900/85 px-2.5 py-0.5 text-[11px] font-mono text-slate-100">
        {frame.camera_code} • seq #{frame.seq}
        {Number(previewFps) > 0 ? ` • ${Number(previewFps).toFixed(1)} fps` : ''}
        {analysis?.lag_ms != null && (useSmooth || showOverlay) ? ` • lag ${analysis.lag_ms}ms` : ''} • {frame.width}x{frame.height}{' '}
        • {formatDateTime(frame.captured_at)}
        {!frame.timestamp_known ? ' (unknown clock)' : ''}
      </div>
    </div>
  )
}
