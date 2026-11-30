import { createEvidencePlaceholder } from './avatars'
import { DEMO_CAMERAS } from './cameras'
import { DEMO_PERSONS } from './persons'

const cameraById = Object.fromEntries(DEMO_CAMERAS.map((c) => [c.camera_id, c]))
const personByRef = Object.fromEntries(DEMO_PERSONS.map((p) => [p.reference_id, p]))

function minutesAgoIso(baseMs, minutesAgo) {
  return new Date(baseMs - minutesAgo * 60 * 1000).toISOString()
}

const RAW_BLUEPRINT = [
  // DEMO-PERSON-01: Station -> gap (time & facility) -> Mall
  { ref: 'DEMO-PERSON-01', cam: 'DEMO-CAM-01', minsAgo: 185, score: 0.89, status: 'verified', reason: 'Verified uniform and backpack match in demo drill.' },
  { ref: 'DEMO-PERSON-01', cam: 'DEMO-CAM-05', minsAgo: 182, score: 0.81, status: 'verified', reason: 'Confirmed by station operator.' },
  { ref: 'DEMO-PERSON-01', cam: 'DEMO-CAM-02', minsAgo: 162, score: 0.77, status: 'pending', reason: '' },
  { ref: 'DEMO-PERSON-01', cam: 'DEMO-CAM-03', minsAgo: 95, score: 0.86, status: 'verified', reason: 'Confirmed near mall entrance.' },
  { ref: 'DEMO-PERSON-01', cam: 'DEMO-CAM-04', minsAgo: 92, score: 0.84, status: 'verified', reason: 'Confirmed on escalator.' },
  { ref: 'DEMO-PERSON-01', cam: 'DEMO-CAM-03', minsAgo: 4, score: 0.91, status: 'pending', reason: '' },

  // DEMO-PERSON-02: Mall levels + recent 15m hits
  { ref: 'DEMO-PERSON-02', cam: 'DEMO-CAM-03', minsAgo: 210, score: 0.82, status: 'verified', reason: 'Confirmed entry.' },
  { ref: 'DEMO-PERSON-02', cam: 'DEMO-CAM-04', minsAgo: 170, score: 0.74, status: 'rejected', reason: 'Wrong subject height.' },
  { ref: 'DEMO-PERSON-02', cam: 'DEMO-CAM-04', minsAgo: 135, score: 0.88, status: 'verified', reason: 'Confirmed near food court.' },
  { ref: 'DEMO-PERSON-02', cam: 'DEMO-CAM-03', minsAgo: 42, score: 0.79, status: 'pending', reason: '' },
  { ref: 'DEMO-PERSON-02', cam: 'DEMO-CAM-04', minsAgo: 9, score: 0.85, status: 'pending', reason: '' },

  // DEMO-PERSON-03: Criminal watchlist demo events
  { ref: 'DEMO-PERSON-03', cam: 'DEMO-CAM-02', minsAgo: 320, score: 0.71, status: 'rejected', reason: 'Motion blur / false positive.' },
  { ref: 'DEMO-PERSON-03', cam: 'DEMO-CAM-01', minsAgo: 260, score: 0.87, status: 'verified', reason: 'Operator confirmed match.' },
  { ref: 'DEMO-PERSON-03', cam: 'DEMO-CAM-02', minsAgo: 245, score: 0.83, status: 'verified', reason: 'Platform 4 sighting confirmed.' },
  { ref: 'DEMO-PERSON-03', cam: 'DEMO-CAM-03', minsAgo: 120, score: 0.92, status: 'verified', reason: 'Confirmed at north entrance.' },
  { ref: 'DEMO-PERSON-03', cam: 'DEMO-CAM-01', minsAgo: 12, score: 0.89, status: 'pending', reason: '' },
  { ref: 'DEMO-PERSON-03', cam: 'DEMO-CAM-02', minsAgo: 6, score: 0.94, status: 'pending', reason: '' },

  // DEMO-PERSON-04: Station focus
  { ref: 'DEMO-PERSON-04', cam: 'DEMO-CAM-01', minsAgo: 410, score: 0.76, status: 'verified', reason: 'Verified assist.' },
  { ref: 'DEMO-PERSON-04', cam: 'DEMO-CAM-05', minsAgo: 407, score: 0.80, status: 'verified', reason: 'Verified near ticket hall.' },
  { ref: 'DEMO-PERSON-04', cam: 'DEMO-CAM-02', minsAgo: 340, score: 0.68, status: 'rejected', reason: 'Occlusion by crowd.' },
  { ref: 'DEMO-PERSON-04', cam: 'DEMO-CAM-01', minsAgo: 150, score: 0.78, status: 'pending', reason: '' },
  { ref: 'DEMO-PERSON-04', cam: 'DEMO-CAM-02', minsAgo: 14, score: 0.83, status: 'pending', reason: '' },

  // DEMO-PERSON-05: Multi-site demo events
  { ref: 'DEMO-PERSON-05', cam: 'DEMO-CAM-04', minsAgo: 520, score: 0.75, status: 'rejected', reason: 'Low resolution angle.' },
  { ref: 'DEMO-PERSON-05', cam: 'DEMO-CAM-03', minsAgo: 480, score: 0.84, status: 'verified', reason: 'Verified at North Wing.' },
  { ref: 'DEMO-PERSON-05', cam: 'DEMO-CAM-01', minsAgo: 295, score: 0.88, status: 'verified', reason: 'Verified at East Gate.' },
  { ref: 'DEMO-PERSON-05', cam: 'DEMO-CAM-02', minsAgo: 291, score: 0.90, status: 'verified', reason: 'Platform footbridge confirmed.' },
  { ref: 'DEMO-PERSON-05', cam: 'DEMO-CAM-04', minsAgo: 78, score: 0.79, status: 'pending', reason: '' },
  { ref: 'DEMO-PERSON-05', cam: 'DEMO-CAM-03', minsAgo: 28, score: 0.81, status: 'pending', reason: '' },

  // DEMO-PERSON-06: Historical closed drill events + extra events to reach 34 total
  { ref: 'DEMO-PERSON-06', cam: 'DEMO-CAM-01', minsAgo: 1440, score: 0.82, status: 'verified', reason: 'Closed drill verified.' },
  { ref: 'DEMO-PERSON-06', cam: 'DEMO-CAM-02', minsAgo: 1410, score: 0.79, status: 'verified', reason: 'Closed drill verified.' },
  { ref: 'DEMO-PERSON-06', cam: 'DEMO-CAM-03', minsAgo: 1320, score: 0.63, status: 'rejected', reason: 'Lighting reflection.' },
  { ref: 'DEMO-PERSON-01', cam: 'DEMO-CAM-04', minsAgo: 620, score: 0.66, status: 'rejected', reason: 'False match in demo.' },
  { ref: 'DEMO-PERSON-02', cam: 'DEMO-CAM-01', minsAgo: 560, score: 0.72, status: 'rejected', reason: 'Partial occlusion.' },
  { ref: 'DEMO-PERSON-03', cam: 'DEMO-CAM-04', minsAgo: 55, score: 0.85, status: 'verified', reason: 'Confirmed by operator.' },
]

export function createInitialDemoDetections(anchorMs = Date.now()) {
  const accentMap = {
    verified: '#10b981',
    rejected: '#ef4444',
    pending: '#f59e0b',
  }

  return RAW_BLUEPRINT.map((item, idx) => {
    const cam = cameraById[item.cam]
    const person = personByRef[item.ref]
    const detectedAt = minutesAgoIso(anchorMs, item.minsAgo)
    return {
      id: `DET-${1001 + idx}`,
      person_id: person.id,
      person_reference_id: person.reference_id,
      person_name: person.name,
      case_type: person.case_type,
      camera_id: cam.camera_id,
      camera_name: cam.camera_name,
      facility_type: cam.facility_type,
      facility: cam.facility,
      building: cam.building,
      floor: cam.floor,
      floor_id: cam.floor_id,
      zone: cam.zone,
      platform_number: cam.platform_number,
      detected_at: detectedAt,
      demo_score: item.score,
      review_status: item.status,
      review_reason: item.reason,
      reviewed_by: item.status === 'pending' ? null : 'operator',
      reviewed_at: item.status === 'pending' ? null : detectedAt,
      evidence_image: createEvidencePlaceholder(cam.camera_id, person.reference_id, accentMap[item.status]),
    }
  }).sort((a, b) => new Date(b.detected_at) - new Date(a.detected_at))
}
