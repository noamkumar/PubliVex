import { formatDateTime } from '../utils/formatters'

/**
 * Renders a normalized ingested video frame alongside strictly seq-synchronized
 * Phase 6 face bounding boxes and 5 facial landmarks.
 * Wrap `<img>` and `<svg>` inside the same shrink-wrapped inline-flex container so
 * `bbox_norm` and `landmarks_norm` [0..1] align pixel-for-pixel at any aspect ratio.
 */
export function FaceOverlayFrame({
  frame,
  analysis = null,
  greyed = false,
  alt = '',
  testId = undefined,
}) {
  if (!frame?.dataUrl) return null

  const showOverlay = Boolean(analysis && Number(analysis.seq) === Number(frame.seq))
  const faces = showOverlay && Array.isArray(analysis.faces) ? analysis.faces : []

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
                const bbox = Array.isArray(face.bbox_norm) ? face.bbox_norm : [0, 0, 0, 0]
                const [x1, y1, x2, y2] = bbox
                const w = Math.max(0, x2 - x1)
                const h = Math.max(0, y2 - y1)
                const kind = face.kind || 'face'
                const stroke =
                  kind === 'candidate'
                    ? '#f59e0b'
                    : kind === 'low_quality'
                      ? '#94a3b8'
                      : '#38bdf8'
                const strokeWidth = kind === 'candidate' ? '0.008' : '0.005'
                const dash = kind === 'low_quality' ? '0.015 0.012' : undefined
                const landmarks = Array.isArray(face.landmarks_norm) ? face.landmarks_norm : []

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
                    {landmarks.map((pt, lidx) => (
                      <circle
                        key={`lm-${idx}-${lidx}`}
                        cx={pt[0]}
                        cy={pt[1]}
                        r="0.0055"
                        fill={kind === 'candidate' ? '#fbbf24' : '#e2e8f0'}
                      />
                    ))}
                  </g>
                )
              })}
            </svg>

            {faces
              .filter((face) => face.kind === 'candidate')
              .map((face, idx) => {
                const bbox = Array.isArray(face.bbox_norm) ? face.bbox_norm : [0, 0, 0, 0]
                const leftPct = Math.min(82, Math.max(1, Number(bbox[0] || 0) * 100))
                const topPct = Math.max(1, Number(bbox[1] || 0) * 100 - 7)
                return (
                  <div
                    key={`cand-label-${idx}`}
                    data-testid="candidate-overlay-label"
                    style={{ left: `${leftPct}%`, top: `${topPct}%` }}
                    className="pointer-events-none absolute rounded bg-amber-500/95 px-1.5 py-0.5 text-[10px] font-bold text-slate-950 shadow whitespace-nowrap"
                  >
                    Candidate - needs review • {face.case_ref || 'CASE'} • similarity{' '}
                    {Number(face.score || 0).toFixed(2)}
                    {face.local_track_id !== null && face.local_track_id !== undefined
                      ? ` • Track #${face.local_track_id} (local)`
                      : ''}
                  </div>
                )
              })}
          </>
        )}
      </div>

      <div className="absolute bottom-2 left-2 rounded bg-slate-900/85 px-2.5 py-0.5 text-[11px] font-mono text-slate-100">
        {frame.camera_code} • seq #{frame.seq}
        {showOverlay && analysis.lag_ms != null ? ` • lag ${analysis.lag_ms}ms` : ''} • {frame.width}x{frame.height}{' '}
        • {formatDateTime(frame.captured_at)}
        {!frame.timestamp_known ? ' (unknown clock)' : ''}
      </div>
    </div>
  )
}
