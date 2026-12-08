function stripTrailingSlashes(url) {
  return String(url || '').trim().replace(/\/+$/, '')
}

function isLoopbackHostname(hostname) {
  const host = String(hostname || '')
    .trim()
    .replace(/^\[|\]$/g, '')
    .toLowerCase()
  return host === 'localhost' || host === '127.0.0.1' || host === '::1'
}

function sanitizePhoneUrl(rawUrl) {
  if (!rawUrl) return ''
  try {
    const parsed = new URL(rawUrl)
    const cleanParams = new URLSearchParams()
    const cam = parsed.searchParams.get('camera')
    if (cam) {
      cleanParams.set('camera', cam)
    }
    const qs = cleanParams.toString()
    return `${parsed.origin}${parsed.pathname}${qs ? `?${qs}` : ''}`
  } catch {
    return String(rawUrl || '')
  }
}

function formatOriginUrl(protocol, host, port, phonePath) {
  const proto = String(protocol || 'https:').endsWith(':')
    ? String(protocol || 'https:')
    : `${protocol}:`
  const portStr = String(port || '').trim()
  const isDefault = (proto === 'https:' && portStr === '443') || (proto === 'http:' && portStr === '80')
  const portPart = portStr && !isDefault ? `:${portStr}` : ''
  return `${proto}//${host}${portPart}${phonePath}`
}

/**
 * Build same-origin LAN-friendly phone URLs on the frontend without leaking backend proxy ports.
 * Precedence:
 *  1. Configured PUBLIC_FRONTEND_URL (or legacy PUBLIC_BASE_URL)
 *  2. Current browser window.location.origin when non-localhost
 *  3. Backend lan_ips combined with current browser protocol + port
 *  4. Fallback backend-enumerated URLs or current window origin
 */
export function buildPhoneLinkInfo({
  publicFrontendUrl = '',
  lanIps = [],
  cameraCode = 'DEMO-PHONE',
  currentOrigin = typeof window !== 'undefined' ? window.location.origin : '',
  currentProtocol = typeof window !== 'undefined' ? window.location.protocol : 'https:',
  currentPort = typeof window !== 'undefined' ? window.location.port : '',
  fallbackUrls = [],
} = {}) {
  const safeCode = String(cameraCode || 'DEMO-PHONE').trim() || 'DEMO-PHONE'
  const phonePath = `/mobile-camera?camera=${encodeURIComponent(safeCode)}`
  const urls = []
  const seen = new Set()

  const addEntry = (label, rawUrl) => {
    const clean = sanitizePhoneUrl(rawUrl)
    if (!clean || seen.has(clean)) return
    seen.add(clean)
    urls.push({ label, url: clean })
  }

  const trimmedPublic = stripTrailingSlashes(publicFrontendUrl)
  if (trimmedPublic) {
    addEntry('Configured Public Frontend URL', `${trimmedPublic}${phonePath}`)
  }

  let parsedCurrent = null
  if (currentOrigin) {
    try {
      parsedCurrent = new URL(currentOrigin)
    } catch {
      parsedCurrent = null
    }
  }
  const currentIsNonLocal = Boolean(parsedCurrent?.hostname && !isLoopbackHostname(parsedCurrent.hostname))
  if (currentIsNonLocal) {
    addEntry(`Current Browser Origin (${parsedCurrent.host})`, `${stripTrailingSlashes(parsedCurrent.origin)}${phonePath}`)
  }

  const validLanIps = Array.isArray(lanIps) ? lanIps.filter((ip) => ip && !isLoopbackHostname(ip)) : []
  for (const ip of validLanIps) {
    addEntry(`Host LAN (${ip})`, formatOriginUrl(currentProtocol, ip, currentPort, phonePath))
  }

  if (Array.isArray(fallbackUrls)) {
    for (const item of fallbackUrls) {
      if (item?.url) {
        addEntry(item.label || item.interface || 'Network Address', item.url)
      }
    }
  }

  if (urls.length === 0 && parsedCurrent?.origin) {
    addEntry(`Local Origin (${parsedCurrent.host})`, `${stripTrailingSlashes(parsedCurrent.origin)}${phonePath}`)
  }

  const primaryUrl = urls[0]?.url || phonePath
  let primaryParsed = null
  try {
    primaryParsed = new URL(primaryUrl)
  } catch {
    primaryParsed = null
  }
  const primaryHostname = primaryParsed?.hostname || ''
  const isHttpNonLocal = Boolean(primaryParsed && primaryParsed.protocol === 'http:' && !isLoopbackHostname(primaryHostname))
  const isLocalDevHttps = Boolean(primaryParsed && primaryParsed.protocol === 'https:' && !trimmedPublic)

  return {
    primaryUrl,
    phonePath,
    urls,
    isHttpNonLocal,
    isLocalDevHttps,
  }
}
