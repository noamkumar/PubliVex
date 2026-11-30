export const DEMO_USERS = [
  {
    id: 'user-admin',
    username: 'admin',
    password: 'admin123',
    displayName: 'Demo Administrator',
    role: 'admin',
    active: true,
    created_at: '2026-11-20T08:00:00.000Z',
  },
  {
    id: 'user-operator',
    username: 'operator',
    password: 'operator123',
    displayName: 'Control Room Operator',
    role: 'operator',
    active: true,
    created_at: '2026-11-20T08:05:00.000Z',
  },
  {
    id: 'user-operator-2',
    username: 'shift_lead',
    password: 'shift123',
    displayName: 'Night Shift Operator (Demo)',
    role: 'operator',
    active: false,
    created_at: '2026-11-21T20:00:00.000Z',
  },
]

export const DEMO_SETTINGS = {
  detection_threshold: 0.78,
  data_retention_days: 30,
  model_status: 'No model loaded (Phase 4)',
  updated_at: '2026-11-29T08:00:00.000Z',
  updated_by: 'admin',
}

export const DEMO_AUDIT_LOGS = [
  {
    id: 'AUD-9001',
    timestamp: '2026-11-29T08:00:00.000Z',
    actor: 'admin',
    action: 'SETTINGS_UPDATED',
    target: 'System Threshold',
    details: 'Set demo detection threshold to 0.78 (score is not a probability).',
  },
  {
    id: 'AUD-9002',
    timestamp: '2026-11-29T08:15:00.000Z',
    actor: 'admin',
    action: 'CAMERA_CONFIGURED',
    target: 'DEMO-CAM-01',
    details: 'Configured Station East Concourse Gate (demo placeholder).',
  },
  {
    id: 'AUD-9003',
    timestamp: '2026-11-29T08:30:00.000Z',
    actor: 'admin',
    action: 'CAMERA_DISABLED',
    target: 'DEMO-CAM-05',
    details: 'Disabled Platform 2 Mobile Patrol Unit (demo dataset).',
  },
  {
    id: 'AUD-9004',
    timestamp: '2026-11-29T08:45:00.000Z',
    actor: 'operator',
    action: 'ALERT_VERIFIED',
    target: 'ALT-2006',
    details: 'Verified demo match DEMO-PERSON-04 at DEMO-CAM-02 after manual review.',
  },
  {
    id: 'AUD-9005',
    timestamp: '2026-11-29T09:05:00.000Z',
    actor: 'admin',
    action: 'ALERT_REJECTED',
    target: 'ALT-2007',
    details: 'Rejected demo match DEMO-PERSON-05 at DEMO-CAM-03 (outerwear mismatch).',
  },
]
