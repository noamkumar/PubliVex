import { ShieldAlert } from 'lucide-react'

export function PrototypeNotice({ calibration = null, compact = false, reviewPolicy = 'required' }) {
  const isCalibrated = Boolean(calibration?.calibrated)
  const genuineCount = Number(calibration?.genuine_comparisons ?? 0)
  const impostorCount = Number(calibration?.impostor_comparisons ?? 0)
  const suffix =
    reviewPolicy === 'off'
      ? 'Detections are machine matches from enrolled faces.'
      : 'Every candidate needs human review.'
  const noticeText = isCalibrated
    ? `Matching calibrated on ${genuineCount} genuine / ${impostorCount} impostor comparisons - provisional. ${suffix}`
    : `Prototype - matching has not been validated on a real evaluation set. ${suffix}`

  return (
    <div
      role="region"
      aria-label="Prototype calibration notice"
      data-testid="prototype-notice-banner"
      className={`border-b border-amber-200 bg-amber-50 text-amber-950 ${compact ? 'rounded-lg border px-3 py-2 text-xs' : 'px-4 py-2 text-xs sm:text-sm'}`}
    >
      <div className="mx-auto flex max-w-7xl items-center gap-2">
        <ShieldAlert className="h-4 w-4 shrink-0 text-amber-700" />
        <span className="font-medium">{noticeText}</span>
      </div>
    </div>
  )
}
