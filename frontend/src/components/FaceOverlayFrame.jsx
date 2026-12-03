import { LIVE_NAMES_DISCLAIMER } from './FaceOverlay'
import { formatMachineMatchTag, normalizeBboxNorm, normalizePointNorm } from '../utils/faceOverlayGeometry'
import { formatDateTime } from '../utils/formatters'

/**
 * Renders a normalized ingested video frame alongside strictly seq-synchronized
 * face bounding boxes and optional landmarks using Phase 10B machine-match tags.
 */
export function FaceOverlayFrame({
  frame,
  analysis = null,
  greyed = false,
  alt = '',
  testId = undefined,
  liveOverlay = null,
  showDisclaimer = true,
}) {
  if (!frame?.dataUrl) return null

  const showOverlay = Boolean(analysis && Number(analysis.seq) === Number(frame.seq))
  const faces = showOverlay && Array.isArray(analysis.faces) ? analysis.faces : []

  const showNames = liveOverlay?.show_names ?? true
  const showScore = liveOverlay?.show_score ?? true
  const showNoMatchLabel = liveOverlay?.show_no_match_label ?? true
  const showLandmarks = liveOverlay?.show_landmarks ?? false

  const anyNameVisible =
    showOverlay &&
    showNames &&
    faces.some((f) => f?.kind === 'candidate' && typeof f.label === 'string' && f.label.trim().length > 0)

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
              data-seq={frame.seq}
              className="pointer-events-none absolute inset-0 h-full w-full"
            >
              {faces.map((face, idx) => {
                const [x1, y1, x2, y2] = normalizeBboxNorm(face.bbox_norm) || [0, 0, 0, 0]
                const w = Math.max(0, x2 - x1)
                const h = Math.max(0, y2 - y1)
                const kind = face.kind || 'no_match'
                const stroke =
                  kind === 'candidate'
                    ? '#34d399'
                    : kind === 'low_quality'
                      ? '#94a3b8'
                      : '#cbd5e1'
                const strokeWidth = kind === 'candidate' ? '0.008' : '0.005'
                const dash = kind === 'low_quality' ? '0.015 0.012' : undefined
                const landmarks = showLandmarks && Array.isArray(face.landmarks_norm)
                  ? face.landmarks_norm
                  : showLandmarks && Array.isArray(face.landmarks)
                    ? face.landmarks
                    : []

                return (
                  <g key={`face-${idx}`} data-face-kind={kind}>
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
                          fill={kind === 'candidate' ? '#34d399' : '#e2e8f0'}
                        />
                      )
                    })}
                  </g>
                )
              })}
            </svg>

            {faces.map((face, idx) => {
              const kind = face.kind || 'no_match'
              const tag = formatMachineMatchTag({
                kind,
                label: face.label,
                score: face.score,
                showNames,
                showScore,
                showNoMatchLabel,
              })
              if (!tag.visible || !tag.text) return null
              const bbox = normalizeBboxNorm(face.bbox_norm) || [0, 0, 0, 0]
              const leftPct = Math.min(78, Math.max(1, Number(bbox[0] || 0) * 100))
              const rawTopPct = Number(bbox[1] || 0) * 100
              const topPct = rawTopPct >= 9 ? rawTopPct - 7 : Math.min(90, rawTopPct + 2)
              const pillClass =
                kind === 'candidate'
                  ? 'bg-emerald-950/90 text-emerald-100 border border-emerald-400/70'
                  : kind === 'low_quality'
                    ? 'bg-slate-800/85 text-slate-200 border border-slate-500/60'
                    : 'bg-slate-800/85 text-slate-100 border border-slate-400/60'
              return (
                <div
                  key={`face-lbl-${idx}`}
                  data-testid={kind === 'candidate' ? 'candidate-overlay-label' : `face-label-${kind}`}
                  style={{ left: `${leftPct}%`, top: `${topPct}%` }}
                  className={`pointer-events-none absolute max-w-[280px] truncate rounded px-1.5 py-0.5 text-[10px] font-medium shadow whitespace-nowrap ${pillClass}`}
                >
                  {tag.text}
                </div>
              )
            })}
          </>
        )}
      </div>

      {showDisclaimer && anyNameVisible && (
        <div
          data-testid="live-names-disclaimer"
          className="absolute bottom-8 left-2 right-2 rounded bg-amber-950/85 border border-amber-400/60 px-2.5 py-1 text-[10px] font-medium text-amber-100"
        >
          {LIVE_NAMES_DISCLAIMER}
        </div>
      )}

      <div className="absolute bottom-2 left-2 rounded bg-slate-900/85 px-2.5 py-0.5 text-[11px] font-mono text-slate-100">
        {frame.camera_code} • seq #{frame.seq}
        {showOverlay && analysis.lag_ms != null ? ` • lag ${analysis.lag_ms}ms` : ''} • {frame.width}x{frame.height}{' '}
        • {formatDateTime(frame.captured_at)}
        {!frame.timestamp_known ? ' (unknown clock)' : ''}
      </div>
    </div>
  )
}
