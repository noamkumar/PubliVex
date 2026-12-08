import { useContext } from 'react'
import { AuthContext } from '../context/authContextObject'
import { usePersonRefPhotoUrl } from '../utils/personRefPhotoCache'

/**
 * Displays the enrolled person's actual reference thumbnail fetched via
 * GET /api/persons/{personId}/thumbnail cleanly gated by `biometric_view`.
 */
export function PersonRefThumb({
  personId,
  canView = true,
  sizePx = 22,
  alt = 'Enrolled reference photograph',
  className = '',
}) {
  const authCtx = useContext(AuthContext)
  const hasBiometricPerm = authCtx?.hasPermission ? authCtx.hasPermission('biometric_view') : true
  const numericId = personId != null ? Number(personId) : 0
  const allowed = Boolean(canView && hasBiometricPerm && Number.isFinite(numericId) && numericId > 0)
  const src = usePersonRefPhotoUrl(allowed ? numericId : null, allowed)

  if (!allowed || !src) {
    return null
  }

  const px = Math.max(16, Math.min(40, Math.round(Number(sizePx) || 22)))
  return (
    <img
      src={src}
      alt={alt}
      data-testid="face-ref-photo"
      data-person-id={String(numericId)}
      style={{ width: `${px}px`, height: `${px}px` }}
      className={`shrink-0 rounded-sm object-cover border border-white/80 bg-slate-900 ${className}`}
    />
  )
}
