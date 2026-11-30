import { formatDurationMinutes } from './formatters'

const GAP_THRESHOLD_MS = 5 * 60 * 1000 // 5 minutes gap between observations

/**
 * Builds a strict chronological timeline for a person without predicting routes or next cameras.
 * Inserts explicit "Unknown" gap entries when time or facility/floor gaps occur between observations.
 */
export function buildChronologicalTimeline(events = []) {
  const sorted = [...events].sort((a, b) => new Date(a.detected_at) - new Date(b.detected_at))
  if (sorted.length === 0) return []

  const confirmedEvents = sorted.filter((ev) => ev.review_status === 'verified')
  const firstConfirmedId = confirmedEvents[0]?.id ?? null
  const lastConfirmedId = confirmedEvents[confirmedEvents.length - 1]?.id ?? null

  const items = []
  for (let i = 0; i < sorted.length; i += 1) {
    const current = sorted[i]
    if (i > 0) {
      const prev = sorted[i - 1]
      const diffMs = new Date(current.detected_at) - new Date(prev.detected_at)
      const changedFacility = prev.facility !== current.facility
      const changedFloor = prev.floor_id !== current.floor_id

      if (diffMs > GAP_THRESHOLD_MS || changedFacility || changedFloor) {
        const reasons = []
        if (diffMs > GAP_THRESHOLD_MS) {
          reasons.push(`${formatDurationMinutes(diffMs)} unmonitored interval`)
        }
        if (changedFacility) {
          reasons.push('facility transition')
        } else if (changedFloor) {
          reasons.push('floor transition')
        }
        items.push({
          type: 'gap',
          id: `gap-${prev.id}-${current.id}`,
          label: 'Unknown',
          fromTime: prev.detected_at,
          toTime: current.detected_at,
          reason: reasons.join(', '),
        })
      }
    }

    items.push({
      type: 'event',
      ...current,
      isFirstObservation: i === 0,
      isLatestObservation: i === sorted.length - 1,
      isFirstConfirmed: current.id === firstConfirmedId,
      isLastConfirmed: current.id === lastConfirmedId,
    })
  }

  return items
}
