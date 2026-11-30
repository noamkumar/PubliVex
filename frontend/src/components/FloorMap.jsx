import { DemoBadge } from './DemoBadge'

export function FloorMap({
  floorPlans = [],
  selectedFloorId = '',
  onSelectFloor,
  cameras = [],
  events = [],
}) {
  const activePlan = floorPlans.find((fp) => fp.id === selectedFloorId) || floorPlans[0] || null
  const floorCameras = activePlan ? cameras.filter((c) => c.floor_id === activePlan.id) : []

  const confirmedEvents = events.filter((e) => e.review_status === 'verified').sort(
    (a, b) => new Date(a.detected_at) - new Date(b.detected_at),
  )
  const firstConfirmedCam = confirmedEvents[0]?.camera_id ?? null
  const lastConfirmedCam = confirmedEvents[confirmedEvents.length - 1]?.camera_id ?? null
  const detectedCameraIds = new Set(events.map((e) => e.camera_id))

  return (
    <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h3 className="text-sm font-semibold text-slate-900">Floor Plan Camera Positions (Demo Schematic)</h3>
          <p className="text-xs text-slate-500">
            Markers show admin-defined demo camera positions only. No route paths or predictions are drawn.
          </p>
        </div>
        <DemoBadge />
      </div>

      {/* Floor Switcher */}
      <div className="flex flex-wrap gap-2" role="tablist" aria-label="Floor plan selector">
        {floorPlans.map((fp) => {
          const active = activePlan?.id === fp.id
          return (
            <button
              key={fp.id}
              type="button"
              role="tab"
              aria-selected={active}
              onClick={() => onSelectFloor(fp.id)}
              className={`rounded-lg border px-3 py-1.5 text-xs font-semibold transition-colors ${
                active
                  ? 'border-sky-600 bg-sky-600 text-white'
                  : 'border-slate-300 bg-slate-50 text-slate-700 hover:bg-slate-100'
              }`}
            >
              {fp.name}
            </button>
          )
        })}
      </div>

      {activePlan && (
        <div className="rounded-lg border border-slate-200 bg-slate-50 p-3">
          <svg
            viewBox="0 0 600 300"
            role="img"
            aria-label={`SVG floor schematic for ${activePlan.name}`}
            className="w-full h-auto max-h-[320px] rounded border border-slate-200 bg-white"
          >
            {/* Subtle architectural grid */}
            <defs>
              <pattern id="gridPattern" width="30" height="30" patternUnits="userSpaceOnUse">
                <path d="M 30 0 L 0 0 0 30" fill="none" stroke="#f1f5f9" strokeWidth="1" />
              </pattern>
            </defs>
            <rect width="600" height="300" fill="url(#gridPattern)" />

            {/* Facility zones */}
            {activePlan.zones.map((zone) => {
              const zx = (zone.x / 100) * 600
              const zy = (zone.y / 100) * 300
              const zw = (zone.w / 100) * 600
              const zh = (zone.h / 100) * 300
              return (
                <g key={zone.id}>
                  <rect
                    x={zx}
                    y={zy}
                    width={zw}
                    height={zh}
                    rx="6"
                    fill="#f8fafc"
                    stroke="#cbd5e1"
                    strokeWidth="1.5"
                    strokeDasharray="4 3"
                  />
                  <text x={zx + 8} y={zy + 18} fontSize="11" fontWeight="600" fill="#475569">
                    {zone.label}
                  </text>
                </g>
              )
            })}

            {/* Camera markers at admin-defined demo coordinates (no route lines) */}
            {floorCameras.map((cam) => {
              const cx = ((cam.floor_x ?? 50) / 100) * 600
              const cy = ((cam.floor_y ?? 50) / 100) * 300
              const hasDetection = detectedCameraIds.has(cam.camera_id)
              const isFirst = cam.camera_id === firstConfirmedCam
              const isLast = cam.camera_id === lastConfirmedCam
              const fill = isLast ? '#0284c7' : isFirst ? '#059669' : hasDetection ? '#d97706' : '#64748b'

              return (
                <g key={cam.camera_id}>
                  {hasDetection && (
                    <circle cx={cx} cy={cy} r="18" fill={fill} fillOpacity="0.18" stroke={fill} strokeWidth="1.5" />
                  )}
                  <circle cx={cx} cy={cy} r="9" fill={fill} stroke="#ffffff" strokeWidth="2" />
                  <rect x={cx - 32} y={cy + 12} width="64" height="17" rx="4" fill="#0f172a" fillOpacity="0.88" />
                  <text x={cx} y={cy + 24} textAnchor="middle" fontSize="10" fontWeight="700" fill="#ffffff">
                    {cam.camera_id}
                  </text>
                </g>
              )
            })}
          </svg>

          {/* Legend */}
          <div className="mt-2.5 flex flex-wrap items-center gap-4 text-xs text-slate-600">
            <span className="inline-flex items-center gap-1.5">
              <span className="h-3 w-3 rounded-full bg-emerald-600" /> First Confirmed Camera
            </span>
            <span className="inline-flex items-center gap-1.5">
              <span className="h-3 w-3 rounded-full bg-sky-600" /> Last Confirmed Camera
            </span>
            <span className="inline-flex items-center gap-1.5">
              <span className="h-3 w-3 rounded-full bg-amber-600" /> Other Observed Camera
            </span>
            <span className="inline-flex items-center gap-1.5">
              <span className="h-3 w-3 rounded-full bg-slate-500" /> Floor Camera (No Event)
            </span>
          </div>
        </div>
      )}
    </div>
  )
}
