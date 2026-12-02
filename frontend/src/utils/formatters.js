export function formatDateTime(isoString) {
  if (!isoString) return '—'
  const date = new Date(isoString)
  if (Number.isNaN(date.getTime())) return '—'
  return date.toLocaleString('en-GB', {
    year: 'numeric',
    month: 'short',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
    hour12: false,
  })
}

export function formatDateTimeWithTz(isoString) {
  if (!isoString) return '—'
  const date = new Date(isoString)
  if (Number.isNaN(date.getTime())) return '—'
  return date.toLocaleString('en-GB', {
    year: 'numeric',
    month: 'short',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
    hour12: false,
    timeZoneName: 'short',
  })
}

export function formatUtcIsoDisplay(isoString) {
  if (!isoString) return '—'
  const date = new Date(isoString)
  if (Number.isNaN(date.getTime())) return '—'
  return `${date.toISOString().slice(0, 19).replace('T', ' ')} UTC`
}

export function formatRelativeTime(isoString) {
  if (!isoString) return 'Never tested'
  const date = new Date(isoString)
  if (Number.isNaN(date.getTime())) return 'Never tested'
  const diffSec = Math.max(0, Math.floor((Date.now() - date.getTime()) / 1000))
  if (diffSec < 10) return 'just now'
  if (diffSec < 60) return `${diffSec}s ago`
  const diffMin = Math.floor(diffSec / 60)
  if (diffMin < 60) return `${diffMin} min ago`
  const diffHours = Math.floor(diffMin / 60)
  if (diffHours < 24) return `${diffHours}h ago`
  const diffDays = Math.floor(diffHours / 24)
  return `${diffDays}d ago`
}

export function formatShortTime(isoString) {
  if (!isoString) return '—'
  const date = new Date(isoString)
  if (Number.isNaN(date.getTime())) return '—'
  return date.toLocaleTimeString('en-GB', {
    hour: '2-digit',
    minute: '2-digit',
    hour12: false,
  })
}

export function formatBytes(bytes) {
  if (!Number.isFinite(bytes) || bytes < 0) return '0 B'
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`
}

export function formatCameraLocation(camera) {
  if (!camera) return 'Unknown location'
  if (camera.location && typeof camera.location === 'object' && camera.location.path) {
    return camera.location.path
  }
  const parts = [camera.facility, camera.building, camera.floor, camera.zone]
  if (camera.facility_type === 'railway' && camera.platform_number) {
    parts.push(`Platform ${camera.platform_number}`)
  }
  return parts.filter(Boolean).join(' • ') || 'Unknown location'
}

export function formatDurationMinutes(diffMs) {
  const mins = Math.max(1, Math.round(diffMs / 60000))
  if (mins < 60) return `${mins} min`
  const hours = Math.floor(mins / 60)
  const rem = mins % 60
  return rem > 0 ? `${hours}h ${rem}m` : `${hours}h`
}

export function csvEscape(value) {
  const str = String(value ?? '')
  if (/[",\n\r]/.test(str)) {
    return `"${str.replace(/"/g, '""')}"`
  }
  return str
}

export function buildDemoReportCsv(rows) {
  const headers = [
    'DEMO',
    'Person Reference ID',
    'Person Name',
    'Case Type',
    'Total Detections',
    'First Detection',
    'First Camera',
    'Latest Detection',
    'Latest Camera',
    'Verified Count',
    'Pending Count',
    'Rejected Count',
  ]
  const lines = [headers.map(csvEscape).join(',')]
  for (const row of rows) {
    lines.push(
      [
        'DEMO DATA - sample only',
        row.reference_id,
        row.person_name,
        row.case_type,
        row.total_detections,
        formatDateTime(row.first_detection_at),
        row.first_camera_id || '—',
        formatDateTime(row.latest_detection_at),
        row.latest_camera_id || '—',
        row.verified_count,
        row.pending_count,
        row.rejected_count,
      ]
        .map(csvEscape)
        .join(','),
    )
  }
  return lines.join('\r\n')
}

export function formatVideoClock(ptsMs) {
  if (ptsMs === null || ptsMs === undefined || Number.isNaN(Number(ptsMs))) {
    return 'time unknown'
  }
  const totalSeconds = Math.max(0, Math.floor(Number(ptsMs) / 1000))
  const mm = String(Math.floor(totalSeconds / 60)).padStart(2, '0')
  const ss = String(totalSeconds % 60).padStart(2, '0')
  return `time unknown (video ${mm}:${ss})`
}

export function formatEventTimestampDisplay(row) {
  if (row?.adjusted_event_time) {
    return {
      primary: formatDateTimeWithTz(row.adjusted_event_time),
      utcPrimary: formatUtcIsoDisplay(row.adjusted_event_time),
      secondary: row.clock_adjusted
        ? `raw ${formatDateTimeWithTz(row.event_time)} (${row.clock_offset_seconds > 0 ? '+' : ''}${row.clock_offset_seconds}s)`
        : row.timestamp_source || 'event_time',
    }
  }
  if (row?.event_time) {
    return {
      primary: formatDateTimeWithTz(row.event_time),
      utcPrimary: formatUtcIsoDisplay(row.event_time),
      secondary: row.timestamp_source || 'event_time',
    }
  }
  return {
    primary: formatVideoClock(row?.video_pts_ms_first),
    utcPrimary: 'UTC unknown',
    secondary: row?.timestamp_source || 'recording_clock_unknown',
  }
}
