import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import QRCode from 'qrcode'
import {
  AlertTriangle,
  Check,
  Copy,
  Loader2,
  QrCode,
  Rocket,
  Smartphone,
} from 'lucide-react'
import { startDemoQuickPhone } from '../services/api'
import { StatusBadge } from './StatusBadge'
import { buildPhoneLinkInfo } from '../utils/mobileUrl'

export function QuickStartPanel({
  demoStatus = null,
  enrolledCount = 0,
  canOperate = true,
  onQuickSourceReady = null,
  onRefreshDashboard = null,
}) {
  const [phoneBusy, setPhoneBusy] = useState(false)
  const [phoneError, setPhoneError] = useState('')
  const [phoneResult, setPhoneResult] = useState(null)
  const [qrEntry, setQrEntry] = useState({ url: '', dataUrl: '' })
  const [copiedUrl, setCopiedUrl] = useState('')

  const quickPhoneCam = demoStatus?.quick_phone_camera || null
  const quickPhoneProc = demoStatus?.quick_phone_processing || quickPhoneCam?.processing || null

  const rawPhoneUrls = phoneResult?.urls || demoStatus?.phone_urls || []
  const phoneLinkInfo = buildPhoneLinkInfo({
    publicFrontendUrl: phoneResult?.public_frontend_url ?? demoStatus?.public_frontend_url ?? '',
    lanIps: phoneResult?.lan_ips || demoStatus?.lan_ips || [],
    cameraCode: phoneResult?.camera_code || demoStatus?.camera_code || 'DEMO-PHONE',
    fallbackUrls: rawPhoneUrls,
  })
  const effectivePhoneUrls = phoneLinkInfo.urls
  const effectiveQrUrl = phoneLinkInfo.primaryUrl || phoneResult?.qr_url || demoStatus?.phone_qr_url || ''
  const effectiveHttpsNote =
    phoneLinkInfo.isHttpNonLocal
      ? 'Mobile browsers require HTTPS (or a local TLS certificate) for phone camera access on LAN IPs. Open this page via HTTPS on your LAN port or configure PUBLIC_FRONTEND_URL.'
      : phoneResult?.https_note ?? demoStatus?.https_note ?? null
  const effectiveEnrolledCount = Number(demoStatus?.enrolled_person_count ?? enrolledCount ?? 0)
  const qrDataUrl = effectiveQrUrl && qrEntry.url === effectiveQrUrl ? qrEntry.dataUrl : ''

  useEffect(() => {
    if (!effectiveQrUrl) {
      return undefined
    }
    let cancelled = false
    QRCode.toDataURL(effectiveQrUrl, { width: 176, margin: 1 })
      .then((url) => {
        if (!cancelled) setQrEntry({ url: effectiveQrUrl, dataUrl: url })
      })
      .catch(() => {
        if (!cancelled) setQrEntry({ url: effectiveQrUrl, dataUrl: '' })
      })
    return () => {
      cancelled = true
    }
  }, [effectiveQrUrl])

  const handlePreparePhone = async () => {
    setPhoneError('')
    setPhoneBusy(true)
    try {
      const res = await startDemoQuickPhone()
      setPhoneResult(res)
      onQuickSourceReady?.(res?.camera_code || 'DEMO-PHONE')
      await onRefreshDashboard?.()
    } catch (err) {
      setPhoneError(err?.message || 'Unable to start mobile demo channel.')
    } finally {
      setPhoneBusy(false)
    }
  }

  const handleCopyUrl = async (urlStr) => {
    try {
      await navigator.clipboard.writeText(urlStr)
      setCopiedUrl(urlStr)
      window.setTimeout(() => setCopiedUrl(''), 1800)
    } catch {
      // Ignore clipboard permission failures cleanly
    }
  }

  return (
    <section
      data-testid="quick-start-card"
      className="rounded-xl border border-sky-200 bg-gradient-to-br from-sky-50/80 via-white to-white p-4 shadow-sm space-y-4"
    >
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-start gap-2.5">
          <div className="rounded-lg bg-sky-600 p-2 text-white shrink-0">
            <Rocket className="h-4 w-4" />
          </div>
          <div>
            <h2 className="text-base font-semibold text-slate-900">Quick Start Phone Camera</h2>
            <p className="text-xs text-slate-600">
              Stream live frames from your phone camera over LAN WebRTC into a Live View panel (or use the Offline video option directly inside any Live panel below).
            </p>
          </div>
        </div>
      </div>

      {effectiveEnrolledCount === 0 && (
        <div
          data-testid="quick-start-no-enrolled-warning"
          className="rounded-lg border border-amber-300 bg-amber-50 px-3 py-2 text-xs text-amber-950 flex flex-wrap items-center justify-between gap-2"
        >
          <span className="flex items-center gap-1.5 font-medium">
            <AlertTriangle className="h-4 w-4 text-amber-700 shrink-0" />
            No enrolled faces yet — boxes will appear as unmatched until you register a person.
          </span>
          <Link to="/register" className="font-semibold text-sky-700 hover:underline">
            Register a face
          </Link>
        </div>
      )}

      {!canOperate && (
        <p className="text-xs text-slate-600">
          Your account has restricted camera access; ask an administrator to start Quick Start phone streaming.
        </p>
      )}

      <div className="rounded-xl border border-slate-200 bg-white p-4 space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <p className="text-sm font-semibold text-slate-900 flex items-center gap-1.5">
              <QrCode className="h-4 w-4 text-sky-600" />
              Live Phone Camera (DEMO-PHONE)
            </p>
            <p className="text-xs text-slate-600">
              Put DEMO-PHONE in waiting state, open the QR URL on your phone, sign in with a staff account, and tap Start Streaming.
            </p>
          </div>
          <button
            type="button"
            disabled={!canOperate || phoneBusy}
            onClick={handlePreparePhone}
            data-testid="quick-phone-btn"
            className="inline-flex items-center gap-1.5 rounded-lg bg-sky-600 px-3.5 py-1.5 text-xs font-semibold text-white hover:bg-sky-700 disabled:opacity-50"
          >
            {phoneBusy ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Smartphone className="h-3.5 w-3.5" />}
            {quickPhoneProc?.state === 'waiting_for_source' || quickPhoneProc?.state === 'running'
              ? 'Refresh Phone Link'
              : 'Prepare Phone Camera'}
          </button>
        </div>

        {phoneError && (
          <div role="alert" className="rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-800">
            {phoneError}
          </div>
        )}

        {quickPhoneCam && (
          <div className="flex flex-wrap items-center gap-2 text-xs">
            <span className="font-mono font-bold text-slate-900">DEMO-PHONE</span>
            <StatusBadge status={quickPhoneProc?.state || quickPhoneCam.status} />
            <span className="text-slate-600">
              {quickPhoneProc?.state === 'waiting_for_source'
                ? 'Waiting for phone to open link and tap Start Streaming...'
                : quickPhoneProc?.state === 'running'
                  ? 'Streaming & analysing live frames'
                  : 'Configured'}
            </span>
          </div>
        )}

        {effectiveQrUrl && (
          <div className="grid grid-cols-1 gap-4 sm:grid-cols-[auto_1fr] items-start pt-1 border-t border-slate-100">
            <div className="rounded-lg border border-slate-200 bg-slate-50 p-2 text-center">
              {qrDataUrl ? (
                <img
                  src={qrDataUrl}
                  alt="QR code for mobile camera stream page"
                  data-testid="quick-phone-qr"
                  className="h-36 w-36 object-contain mx-auto"
                />
              ) : (
                <div className="h-36 w-36 flex items-center justify-center text-xs text-slate-500">
                  Generating QR...
                </div>
              )}
              <p className="mt-1 text-[10px] text-slate-500">Scan on same Wi-Fi LAN</p>
            </div>

            <div className="space-y-2 text-xs min-w-0">
              <p className="font-semibold text-slate-800">Phone URLs (requires staff login on phone):</p>
              <div className="space-y-1.5">
                {effectivePhoneUrls.map((item) => (
                  <div
                    key={item.url}
                    className="flex items-center justify-between gap-2 rounded-lg border border-slate-200 bg-slate-50 px-2.5 py-1.5"
                  >
                    <div className="min-w-0">
                      <p className="text-[11px] font-semibold text-slate-700">{item.label}</p>
                      <p className="font-mono text-[11px] text-sky-800 truncate">{item.url}</p>
                    </div>
                    <button
                      type="button"
                      onClick={() => handleCopyUrl(item.url)}
                      className="inline-flex items-center gap-1 rounded border border-slate-300 bg-white px-2 py-1 text-[11px] font-medium text-slate-700 hover:bg-slate-100 shrink-0"
                    >
                      {copiedUrl === item.url ? <Check className="h-3 w-3 text-emerald-600" /> : <Copy className="h-3 w-3" />}
                      {copiedUrl === item.url ? 'Copied' : 'Copy'}
                    </button>
                  </div>
                ))}
              </div>
              {effectiveHttpsNote && (
                <p className="rounded-lg border border-amber-200 bg-amber-50 px-2.5 py-1.5 text-[11px] text-amber-950">
                  {effectiveHttpsNote}
                </p>
              )}
              {!effectiveHttpsNote && phoneLinkInfo.isLocalDevHttps && (
                <p className="rounded-lg border border-sky-200 bg-sky-50 px-2.5 py-1.5 text-[11px] text-sky-900">
                  If opening on your phone for the first time with a local HTTPS dev certificate, accept the browser certificate prompt before signing in.
                </p>
              )}
            </div>
          </div>
        )}
      </div>
    </section>
  )
}
