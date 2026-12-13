import { useEffect, useRef, useState } from 'react'
import {
  AlertTriangle,
  CheckCircle2,
  Cpu,
  ShieldCheck,
  Upload,
  UserPlus,
  XCircle,
} from 'lucide-react'
import { FormField } from '../components/FormField'
import { StatusBadge } from '../components/StatusBadge'
import { useAuth } from '../hooks/useAuth'
import { useToast } from '../hooks/useToast'
import { analyzePhoto, registerPerson } from '../services/api'
import { formatDateTime } from '../utils/formatters'
import { validateFaceFile, validateFaceRegistrationForm } from '../utils/validators'

const INITIAL_FORM = {
  case_ref: '',
  display_name: '',
  case_type: 'missing_child',
  notes: '',
  authorization_confirmed: false,
  photoFile: null,
  previewUrl: '',
}

function getCheckIcon(status) {
  if (status === 'pass') return <CheckCircle2 className="h-4 w-4 text-emerald-600 shrink-0" />
  if (status === 'warn') return <AlertTriangle className="h-4 w-4 text-amber-600 shrink-0" />
  return <XCircle className="h-4 w-4 text-red-600 shrink-0" />
}

export function FaceRegistrationPage() {
  const { hasPermission, reviewPolicy } = useAuth()
  const canEnroll = typeof hasPermission === 'function' ? hasPermission('enroll') : true
  const reviewOff = reviewPolicy === 'off'
  const { addToast } = useToast()

  const [form, setForm] = useState(INITIAL_FORM)
  const [touched, setTouched] = useState({})
  const [serverFieldErrors, setServerFieldErrors] = useState({})
  const [serverBannerError, setServerBannerError] = useState('')

  const [analyzing, setAnalyzing] = useState(false)
  const [analysis, setAnalysis] = useState(null)
  const [warningsAcknowledged, setWarningsAcknowledged] = useState(false)

  const [submitting, setSubmitting] = useState(false)
  const [lastSaved, setLastSaved] = useState(null)

  const previewUrlRef = useRef('')

  useEffect(() => {
    previewUrlRef.current = form.previewUrl
  }, [form.previewUrl])

  useEffect(() => {
    return () => {
      if (previewUrlRef.current && previewUrlRef.current.startsWith('blob:')) {
        URL.revokeObjectURL(previewUrlRef.current)
      }
    }
  }, [])

  const clientErrors = validateFaceRegistrationForm(form)
  const combinedErrors = { ...clientErrors }
  for (const [key, val] of Object.entries(serverFieldErrors)) {
    if (val) combinedErrors[key] = val
  }

  const handleFileChange = (e) => {
    const file = e.target.files?.[0] || null
    e.target.value = ''
    setTouched((prev) => ({ ...prev, photoFile: true }))
    setServerFieldErrors((prev) => ({ ...prev, photo: '', photoFile: '' }))
    setServerBannerError('')
    // Changing or re-picking the file invalidates prior feature extraction
    setAnalysis(null)
    setWarningsAcknowledged(false)

    if (form.previewUrl && form.previewUrl.startsWith('blob:')) {
      URL.revokeObjectURL(form.previewUrl)
    }

    if (!file || validateFaceFile(file)) {
      setForm((prev) => ({ ...prev, photoFile: file, previewUrl: '' }))
      return
    }
    const nextUrl = URL.createObjectURL(file)
    setForm((prev) => ({ ...prev, photoFile: file, previewUrl: nextUrl }))
  }

  const handleAnalyzePhoto = async () => {
    if (!form.photoFile || clientErrors.photoFile) return
    setAnalyzing(true)
    setServerBannerError('')
    setServerFieldErrors((prev) => ({ ...prev, photo: '' }))
    setAnalysis(null)
    setWarningsAcknowledged(false)
    try {
      const res = await analyzePhoto(form.photoFile)
      setAnalysis(res)
      if (res.can_enroll) {
        addToast('Face detected and features extracted cleanly.', 'success')
      } else {
        addToast('Photo did not pass mandatory quality checks.', 'error')
      }
    } catch (err) {
      setServerBannerError(err?.message || 'Unable to analyze reference photo.')
      addToast(err?.message || 'Face analysis failed.', 'error')
    } finally {
      setAnalyzing(false)
    }
  }

  const hasWarnings = Boolean(analysis?.warnings?.length)
  const canSubmit =
    Boolean(analysis?.can_enroll) &&
    Object.keys(clientErrors).length === 0 &&
    (!hasWarnings || warningsAcknowledged) &&
    !submitting &&
    !analyzing

  const handleSubmit = async (e) => {
    e.preventDefault()
    setTouched({
      photoFile: true,
      case_ref: true,
      display_name: true,
      case_type: true,
      notes: true,
      authorization_confirmed: true,
    })
    if (!canSubmit) return

    setSubmitting(true)
    setServerBannerError('')
    setServerFieldErrors({})
    try {
      const res = await registerPerson({
        photo: form.photoFile,
        case_ref: form.case_ref.trim(),
        display_name: form.display_name.trim(),
        case_type: form.case_type,
        notes: form.notes.trim(),
        authorization_confirmed: form.authorization_confirmed,
        acknowledge_warnings: warningsAcknowledged,
      })

      if (form.previewUrl && form.previewUrl.startsWith('blob:')) {
        URL.revokeObjectURL(form.previewUrl)
      }
      setLastSaved(res.person)
      setForm(INITIAL_FORM)
      setTouched({})
      setAnalysis(null)
      setWarningsAcknowledged(false)
      addToast(`Enrolled profile ${res.person.case_ref}.`, 'success')
    } catch (err) {
      const msg = err?.message || 'Failed to save person profile.'
      if (err?.code === 'DUPLICATE_CASE_REF') {
        setServerFieldErrors({ case_ref: msg })
      } else if (err?.fields && Object.keys(err.fields).length > 0) {
        setServerFieldErrors(err.fields)
      }
      setServerBannerError(msg)
      addToast(msg, 'error')
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <div className="space-y-6 max-w-5xl">
      {/* Privacy Notice */}
      <div className="rounded-xl border border-sky-200 bg-sky-50 p-4 text-xs sm:text-sm text-sky-950 flex items-start gap-3">
        <ShieldCheck className="h-5 w-5 text-sky-700 shrink-0 mt-0.5" />
        <div className="space-y-1">
          <h2 className="font-semibold text-sky-950">Biometric Data & Privacy Notice</h2>
          <p className="text-sky-900">
            Selected photos stay strictly in browser memory (object URLs, never written to localStorage/sessionStorage)
            until submitted. On enrollment, reference images and facial embeddings are sensitive biometric data stored
            encrypted at rest;{' '}
            {reviewOff
              ? 'similarity scores are machine match signals only.'
              : 'similarity scores are candidate signals only and require human review.'}
          </p>
        </div>
      </div>

      {!canEnroll && (
        <div role="alert" className="rounded-xl border border-amber-300 bg-amber-50 p-4 text-xs sm:text-sm font-medium text-amber-950">
          Your account does not have the <code className="font-mono">enroll</code> permission required to analyze or
          enrol reference photos.
        </div>
      )}

      {serverBannerError && (
        <div role="alert" className="rounded-xl border border-red-200 bg-red-50 p-4 text-xs sm:text-sm text-red-800">
          {serverBannerError}
        </div>
      )}

      <div className="grid grid-cols-1 gap-6 lg:grid-cols-3">
        {/* Main Registration Form */}
        <form
          onSubmit={handleSubmit}
          noValidate
          className="lg:col-span-2 rounded-xl border border-slate-200 bg-white p-5 shadow-sm space-y-5"
        >
          <div className="flex items-center justify-between border-b border-slate-100 pb-3">
            <h3 className="text-base font-semibold text-slate-900 flex items-center gap-2">
              <UserPlus className="h-4 w-4 text-sky-600" />
              Enrol Reference Profile
            </h3>
          </div>

          <FormField
            id="face-photo"
            label="Reference Photo (JPG or PNG, max 5 MB)"
            required
            error={touched.photoFile || serverFieldErrors.photo ? combinedErrors.photoFile || serverFieldErrors.photo : ''}
            helpText="Upload 1 clear photo (frontal, 3/4, or usable side view) to create the profile. Additional angles remain optional via Registered Faces."
          >
            <div className="mb-2 rounded-lg border border-slate-200 bg-slate-50 px-3 py-2 text-[11px] text-slate-700">
              Single-photo registration supported: one usable frontal, 3/4, or side-angle photo is sufficient. You can
              add optional angles later without overwriting a high-quality frontal primary reference.
            </div>
            <div className="flex flex-wrap items-center gap-3">
              <label
                htmlFor="face-photo"
                className="inline-flex cursor-pointer items-center gap-2 rounded-lg border border-slate-300 bg-slate-50 px-3.5 py-2 text-sm font-medium text-slate-800 hover:bg-slate-100"
              >
                <Upload className="h-4 w-4 text-sky-600" />
                <span>{form.photoFile ? form.photoFile.name : 'Choose reference photo...'}</span>
              </label>
              <input
                id="face-photo"
                type="file"
                accept="image/jpeg,image/png,.jpg,.jpeg,.png"
                onChange={handleFileChange}
                className="sr-only"
              />

              <button
                type="button"
                onClick={handleAnalyzePhoto}
                disabled={!canEnroll || !form.photoFile || Boolean(clientErrors.photoFile) || analyzing}
                className="inline-flex items-center gap-1.5 rounded-lg border border-sky-600 bg-sky-50 px-3.5 py-2 text-xs font-semibold text-sky-800 hover:bg-sky-100 disabled:cursor-not-allowed disabled:opacity-50"
              >
                <Cpu className="h-4 w-4" />
                {analyzing ? 'Analyzing photo...' : 'Check photo and extract features'}
              </button>
            </div>
          </FormField>

          <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
            <FormField
              id="face-ref-id"
              label="Person Reference ID"
              required
              error={touched.case_ref || serverFieldErrors.case_ref ? combinedErrors.case_ref : ''}
              helpText="Immutable case reference ID (e.g. CASE-2026-001)"
            >
              <input
                id="face-ref-id"
                type="text"
                value={form.case_ref}
                onChange={(e) => {
                  setTouched((prev) => ({ ...prev, case_ref: true }))
                  setServerFieldErrors((prev) => ({ ...prev, case_ref: '' }))
                  setForm((prev) => ({ ...prev, case_ref: e.target.value }))
                }}
                onBlur={() => setTouched((prev) => ({ ...prev, case_ref: true }))}
                placeholder="CASE-2026-001"
                className="rounded-lg border border-slate-300 px-3 py-2 text-sm font-mono focus:border-sky-500 focus:outline-none"
              />
            </FormField>

            <FormField
              id="face-name"
              label="Name or Authorized Case Identifier"
              required
              error={touched.display_name ? combinedErrors.display_name : ''}
            >
              <input
                id="face-name"
                type="text"
                value={form.display_name}
                onChange={(e) => {
                  setTouched((prev) => ({ ...prev, display_name: true }))
                  setForm((prev) => ({ ...prev, display_name: e.target.value }))
                }}
                onBlur={() => setTouched((prev) => ({ ...prev, display_name: true }))}
                placeholder="e.g. Case Alpha or full name"
                className="rounded-lg border border-slate-300 px-3 py-2 text-sm focus:border-sky-500 focus:outline-none"
              />
            </FormField>

            <FormField id="face-case-type" label="Case Type" required error={touched.case_type ? combinedErrors.case_type : ''}>
              <select
                id="face-case-type"
                value={form.case_type}
                onChange={(e) => setForm((prev) => ({ ...prev, case_type: e.target.value }))}
                className="rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm focus:border-sky-500 focus:outline-none"
              >
                <option value="missing_child">Missing Child</option>
                <option value="criminal">Criminal</option>
                <option value="other">Other</option>
              </select>
            </FormField>
          </div>

          <FormField id="face-notes" label="Case Notes (optional)" error={combinedErrors.notes}>
            <textarea
              id="face-notes"
              rows={3}
              maxLength={1000}
              value={form.notes}
              onChange={(e) => setForm((prev) => ({ ...prev, notes: e.target.value }))}
              placeholder="Location details, physical clothing context, authorizing incident reference..."
              className="rounded-lg border border-slate-300 px-3 py-2 text-sm focus:border-sky-500 focus:outline-none"
            />
          </FormField>

          <div className="rounded-lg border border-slate-200 bg-slate-50 p-3 space-y-2">
            <label className="flex items-start gap-2.5 text-sm text-slate-800 cursor-pointer">
              <input
                id="face-authorized"
                type="checkbox"
                checked={form.authorization_confirmed}
                onChange={(e) => {
                  setTouched((prev) => ({ ...prev, authorization_confirmed: true }))
                  setForm((prev) => ({ ...prev, authorization_confirmed: e.target.checked }))
                }}
                className="mt-0.5 h-4 w-4 rounded border-slate-300 text-sky-600 focus:ring-sky-500"
              />
              <span className="font-medium">I am authorized to enrol this person</span>
            </label>
            {touched.authorization_confirmed && combinedErrors.authorization_confirmed && (
              <p role="alert" className="text-xs font-medium text-red-600">
                {combinedErrors.authorization_confirmed}
              </p>
            )}

            {hasWarnings && (
              <label className="flex items-start gap-2.5 text-sm text-amber-950 cursor-pointer pt-2 border-t border-amber-200">
                <input
                  id="face-ack-warnings"
                  type="checkbox"
                  checked={warningsAcknowledged}
                  onChange={(e) => setWarningsAcknowledged(e.target.checked)}
                  className="mt-0.5 h-4 w-4 rounded border-amber-400 text-amber-600 focus:ring-amber-500"
                />
                <span className="font-medium">
                  {reviewOff ? 'I acknowledged the warnings' : 'I reviewed the warnings'} ({analysis.warnings.length})
                </span>
              </label>
            )}
          </div>

          <div className="flex flex-wrap items-center justify-end gap-3 pt-2 border-t border-slate-100">
            <button
              type="submit"
              disabled={!canEnroll || !canSubmit}
              className="rounded-lg bg-sky-600 px-5 py-2 text-sm font-semibold text-white hover:bg-sky-700 transition-colors disabled:cursor-not-allowed disabled:opacity-50"
            >
              {submitting ? 'Encrypting & Enrolling...' : 'Save profile'}
            </button>
          </div>
        </form>

        {/* Preview, Detection Overlay & Quality Panel */}
        <aside className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm space-y-4 h-fit">
          <h3 className="text-sm font-semibold text-slate-900 border-b border-slate-100 pb-2">
            Photo Inspection & Alignment
          </h3>

          <div className="relative overflow-hidden rounded-lg border border-slate-200 bg-slate-950 min-h-[160px] flex items-center justify-center">
            {form.previewUrl ? (
              <div className="relative w-full">
                <img
                  src={form.previewUrl}
                  alt="Selected reference preview"
                  className="block w-full h-auto max-h-64 object-contain mx-auto"
                />
                {analysis?.primary_face?.bbox_norm && (
                  <svg
                    data-testid="face-bbox-overlay"
                    viewBox="0 0 1 1"
                    preserveAspectRatio="none"
                    className="pointer-events-none absolute inset-0 h-full w-full"
                  >
                    <rect
                      x={analysis.primary_face.bbox_norm.x}
                      y={analysis.primary_face.bbox_norm.y}
                      width={analysis.primary_face.bbox_norm.w}
                      height={analysis.primary_face.bbox_norm.h}
                      fill="none"
                      stroke="#10b981"
                      strokeWidth="0.012"
                    />
                    {(analysis.primary_face.landmarks_norm || []).map((pt, idx) => (
                      <circle key={idx} cx={pt.x} cy={pt.y} r="0.012" fill="#38bdf8" />
                    ))}
                  </svg>
                )}
              </div>
            ) : (
              <p className="text-xs text-slate-400 px-4 text-center py-8">
                Select a JPEG or PNG photo and click &ldquo;Check photo and extract features&rdquo;.
              </p>
            )}
          </div>

          {analysis && (
            <div className="space-y-3 text-xs">
              <div className="flex items-center justify-between">
                <span className="text-slate-600">Faces found</span>
                <span className="font-mono font-bold text-slate-900">{analysis.faces_found}</span>
              </div>

              {analysis.aligned_preview && (
                <div className="flex items-center gap-3 rounded-lg border border-slate-200 bg-slate-50 p-2.5">
                  <img
                    src={analysis.aligned_preview}
                    alt="Aligned 112x112 crop"
                    className="h-14 w-14 rounded border border-slate-300 bg-black shrink-0"
                  />
                  <div className="min-w-0 space-y-0.5">
                    <p className="font-semibold text-slate-900">Aligned 112×112 Crop</p>
                    <p className="font-mono text-[11px] text-slate-600 truncate">
                      {analysis.engine?.model_name}
                    </p>
                    <p className="font-mono text-[11px] text-slate-500 truncate">
                      {analysis.engine?.model_version}
                    </p>
                  </div>
                </div>
              )}

              {analysis.embedding?.extracted && (
                <div className="rounded-lg border border-emerald-200 bg-emerald-50 px-3 py-2 font-semibold text-emerald-900">
                  Features extracted: {analysis.embedding.dimension}-D vector (not displayed)
                </div>
              )}

              {analysis.quality_summary && (
                <div
                  data-testid="enrollment-quality-summary"
                  className="rounded-lg border border-slate-200 bg-slate-50 p-3 space-y-2 text-[11px]"
                >
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span
                      className={`inline-flex items-center rounded-full px-2 py-0.5 font-bold uppercase tracking-wide ${
                        analysis.quality_summary.quality_tier === 'high'
                          ? 'bg-emerald-100 text-emerald-900 border border-emerald-300'
                          : analysis.quality_summary.quality_tier === 'medium'
                            ? 'bg-amber-100 text-amber-950 border border-amber-300'
                            : 'bg-red-100 text-red-900 border border-red-300'
                      }`}
                    >
                      {analysis.quality_summary.quality_tier === 'high'
                        ? 'High quality'
                        : analysis.quality_summary.quality_tier === 'medium'
                          ? 'Medium quality (provisional)'
                          : 'Low quality (blocked)'}
                    </span>
                    <span className="font-mono text-slate-700">
                      Role: {analysis.quality_summary.recommended_role || 'primary'}
                    </span>
                  </div>
                  <dl className="grid grid-cols-2 gap-x-3 gap-y-1 text-slate-700">
                    <div>
                      <dt className="inline text-slate-500">Face detected:</dt>{' '}
                      <dd className="inline font-semibold">{analysis.faces_found > 0 ? 'Yes' : 'No'}</dd>
                    </div>
                    <div>
                      <dt className="inline text-slate-500">Orientation:</dt>{' '}
                      <dd className="inline font-semibold">
                        {analysis.quality_summary.pose?.pose_label || 'Frontal'} (yaw{' '}
                        {analysis.quality_summary.pose?.yaw_ratio ?? '—'})
                      </dd>
                    </div>
                    <div>
                      <dt className="inline text-slate-500">Face size:</dt>{' '}
                      <dd className="inline font-mono font-semibold">
                        {analysis.quality_summary.face_px ?? '—'} px
                      </dd>
                    </div>
                    <div>
                      <dt className="inline text-slate-500">Sharpness:</dt>{' '}
                      <dd className="inline font-mono font-semibold">
                        {analysis.quality_summary.sharpness_laplacian ?? '—'}
                      </dd>
                    </div>
                    <div>
                      <dt className="inline text-slate-500">Confidence:</dt>{' '}
                      <dd className="inline font-mono font-semibold">
                        {analysis.quality_summary.det_score ?? '—'}
                      </dd>
                    </div>
                  </dl>
                  {analysis.quality_summary.explanation && (
                    <p className="text-slate-700 leading-snug">{analysis.quality_summary.explanation}</p>
                  )}
                </div>
              )}

              {analysis.hard_failures?.length > 0 && (
                <div role="alert" className="rounded-lg border border-red-200 bg-red-50 p-2.5 space-y-1 text-red-800">
                  {analysis.hard_failures.map((hf, idx) => (
                    <p key={idx} className="font-medium">
                      {hf.code}: {hf.message}
                    </p>
                  ))}
                </div>
              )}

              <ul className="divide-y divide-slate-100 rounded-lg border border-slate-200">
                {(analysis.checks || []).map((chk, idx) => (
                  <li key={`${chk.id}-${idx}`} className="px-2.5 py-2 flex items-start gap-2">
                    {getCheckIcon(chk.status)}
                    <div className="min-w-0 flex-1">
                      <p className="font-medium text-slate-800">{chk.message}</p>
                      <p className="font-mono text-[10px] text-slate-500">
                        measured={JSON.stringify(chk.measured)} • threshold={JSON.stringify(chk.threshold)}
                      </p>
                    </div>
                  </li>
                ))}
              </ul>
            </div>
          )}

          {lastSaved && (
            <div className="rounded-xl border border-emerald-200 bg-emerald-50 p-4 space-y-2 text-xs">
              <div className="flex items-center justify-between gap-2">
                <span className="font-semibold text-emerald-950">Enrolled: {lastSaved.case_ref}</span>
                <StatusBadge status="enrolled" label="Enrolled" />
              </div>
              <p className="text-emerald-900">Name: {lastSaved.display_name}</p>
              {lastSaved.model && (
                <p className="font-mono text-[11px] text-emerald-900">
                  {lastSaved.model.name} ({lastSaved.model.version}) • {lastSaved.model.dimension}-D
                </p>
              )}
              <p className="text-emerald-800">Enrolled: {formatDateTime(lastSaved.enrolled_at)}</p>
            </div>
          )}
        </aside>
      </div>
    </div>
  )
}
