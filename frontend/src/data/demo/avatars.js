function toBase64DataUri(svg) {
  return `data:image/svg+xml;utf8,${encodeURIComponent(svg)}`
}

export function createPlaceholderAvatar(initials, bgHex = '#1e293b', accentHex = '#38bdf8', label = 'DEMO') {
  const safeInitials = String(initials || 'PV').slice(0, 3).toUpperCase()
  const svg = `<svg xmlns="http://www.w3.org/2000/svg" width="160" height="160" viewBox="0 0 160 160">
    <rect width="160" height="160" rx="16" fill="${bgHex}" />
    <circle cx="80" cy="60" r="28" fill="${accentHex}" fill-opacity="0.22" stroke="${accentHex}" stroke-width="3" />
    <path d="M36 138c6-24 23-36 44-36s38 12 44 36" fill="${accentHex}" fill-opacity="0.18" stroke="${accentHex}" stroke-width="3" stroke-linecap="round" />
    <text x="80" y="68" text-anchor="middle" font-family="sans-serif" font-size="22" font-weight="700" fill="#f8fafc">${safeInitials}</text>
    <rect x="8" y="132" width="144" height="20" rx="6" fill="#0f172a" fill-opacity="0.85" />
    <text x="80" y="146" text-anchor="middle" font-family="monospace" font-size="10" font-weight="700" fill="#fbbf24">${label} PLACEHOLDER</text>
  </svg>`
  return toBase64DataUri(svg)
}

export function createEvidencePlaceholder(cameraId, refId, accentHex = '#f59e0b') {
  const svg = `<svg xmlns="http://www.w3.org/2000/svg" width="240" height="150" viewBox="0 0 240 150">
    <rect width="240" height="150" rx="8" fill="#0f172a" />
    <rect x="10" y="10" width="220" height="130" rx="4" fill="#1e293b" stroke="#334155" stroke-width="1.5" />
    <rect x="82" y="28" width="76" height="84" rx="6" fill="none" stroke="${accentHex}" stroke-width="2.5" stroke-dasharray="6 4" />
    <circle cx="120" cy="56" r="14" fill="#475569" />
    <path d="M96 102c4-14 13-22 24-22s20 8 24 22" fill="#475569" />
    <text x="18" y="26" font-family="monospace" font-size="10" fill="#94a3b8">${cameraId}</text>
    <text x="222" y="26" text-anchor="end" font-family="monospace" font-size="10" fill="#fbbf24">DEMO FRAME</text>
    <text x="120" y="130" text-anchor="middle" font-family="monospace" font-size="10" fill="#e2e8f0">Ref: ${refId} (Placeholder)</text>
  </svg>`
  return toBase64DataUri(svg)
}
