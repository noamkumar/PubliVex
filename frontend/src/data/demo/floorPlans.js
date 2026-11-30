export const DEMO_FLOOR_PLANS = [
  {
    id: 'rail-l1',
    name: 'Central Railway Station — Concourse & Platforms',
    facility: 'Central Railway Station',
    floorLabel: 'Concourse & Platform Level (L1)',
    kind: 'railway',
    zones: [
      { id: 'z-gate', label: 'Main Gate East (Terminal A)', x: 8, y: 12, w: 32, h: 38 },
      { id: 'z-ticket', label: 'Ticket Hall North (Platform 2)', x: 43, y: 12, w: 28, h: 32 },
      { id: 'z-plat1', label: 'Platform 1 Track', x: 8, y: 56, w: 84, h: 14 },
      { id: 'z-plat4', label: 'Platform 4 & Footbridge South', x: 56, y: 74, w: 36, h: 18 },
    ],
  },
  {
    id: 'mall-l1',
    name: 'Metro Grand Mall — Ground Floor (L1)',
    facility: 'Metro Grand Mall',
    floorLabel: 'Ground Floor (L1)',
    kind: 'mall',
    zones: [
      { id: 'z-atrium', label: 'North Wing Atrium Entrance', x: 10, y: 14, w: 42, h: 52 },
      { id: 'z-retail', label: 'Central Retail Concourse', x: 56, y: 14, w: 34, h: 52 },
      { id: 'z-stairs', label: 'West Escalator Lobby', x: 10, y: 70, w: 80, h: 18 },
    ],
  },
  {
    id: 'mall-l2',
    name: 'Metro Grand Mall — Level 2 (L2)',
    facility: 'Metro Grand Mall',
    floorLabel: 'Level 2 (L2)',
    kind: 'mall',
    zones: [
      { id: 'z-bridge', label: 'Upper Atrium Mezzanine', x: 10, y: 14, w: 36, h: 66 },
      { id: 'z-food', label: 'West Corridor Food Court', x: 50, y: 14, w: 40, h: 66 },
    ],
  },
]
