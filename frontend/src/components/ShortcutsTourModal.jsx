import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { CheckCircle2, Keyboard, Play, Sparkles, Upload, UserPlus, Video, X } from 'lucide-react'

const SHORTCUTS = [
  { keys: '1 - 4', label: 'Select live panel 1 through 4' },
  { keys: 'F', label: 'Enlarge or restore the selected live panel' },
  { keys: 'Space', label: 'Play / pause video or start / stop selected panel' },
  { keys: '?', label: 'Open this Keyboard Shortcuts & Guided Tour dialog' },
  { keys: 'Esc', label: 'Close dialogs, lightbox, or enlarged panel view' },
]

export function ShortcutsTourModal({
  open,
  onClose,
  enrolledCount = 0,
  canEnroll = true,
  onPreparePhoneDemo = null,
  onFocusOfflineDrop = null,
}) {
  const [step, setStep] = useState(0)

  useEffect(() => {
    if (!open) return undefined
    const handleKey = (ev) => {
      if (ev.key === 'Escape') onClose?.()
    }
    window.addEventListener('keydown', handleKey)
    return () => window.removeEventListener('keydown', handleKey)
  }, [open, onClose])

  if (!open) return null

  const steps = [
    {
      title: '1. Enroll a Reference Face',
      description:
        enrolledCount > 0
          ? `${enrolledCount} enrolled face profile${enrolledCount === 1 ? '' : 's'} active. You can add additional angles anytime.`
          : 'Start by uploading a clear photo in Face Registration so live analysis has reference targets.',
      icon: UserPlus,
      done: enrolledCount > 0,
      cta: canEnroll ? (
        <Link
          to="/register"
          onClick={onClose}
          className="inline-flex items-center gap-1.5 rounded-lg bg-sky-600 px-3 py-1.5 text-xs font-semibold text-white hover:bg-sky-700"
        >
          <UserPlus className="h-3.5 w-3.5" />
          Open Face Registration
        </Link>
      ) : null,
    },
    {
      title: '2. Connect Phone Camera or Drop an Offline Video',
      description:
        'Drag and drop an MP4/MOV/AVI/MKV clip directly onto any Live Panel, or launch the LAN Quick Phone stream.',
      icon: Video,
      done: false,
      cta: (
        <div className="flex flex-wrap gap-2">
          {onFocusOfflineDrop && (
            <button
              type="button"
              onClick={() => {
                onFocusOfflineDrop()
                onClose?.()
              }}
              className="inline-flex items-center gap-1.5 rounded-lg border border-sky-300 bg-sky-50 px-3 py-1.5 text-xs font-semibold text-sky-900 hover:bg-sky-100"
            >
              <Upload className="h-3.5 w-3.5" />
              Switch Panel 1 to Offline Video
            </button>
          )}
          {onPreparePhoneDemo && (
            <button
              type="button"
              onClick={() => {
                onPreparePhoneDemo()
                setStep(2)
              }}
              className="inline-flex items-center gap-1.5 rounded-lg bg-emerald-600 px-3 py-1.5 text-xs font-semibold text-white hover:bg-emerald-700"
            >
              <Play className="h-3.5 w-3.5" />
              Prepare Quick Phone
            </button>
          )}
        </div>
      ),
    },
    {
      title: '3. Watch Live Boxes, Timeline & Lightbox Snapshots',
      description:
        'Detected faces show green match frames or amber borderline cues. Click any snapshot to open the high-res lightbox without drawn boxes, or switch to Tracking / Reports for live streaming updates.',
      icon: Sparkles,
      done: false,
      cta: (
        <div className="flex flex-wrap gap-2">
          <Link
            to="/tracking"
            onClick={onClose}
            className="inline-flex items-center gap-1.5 rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-xs font-semibold text-slate-800 hover:bg-slate-50"
          >
            Open Live Tracking
          </Link>
          <Link
            to="/settings"
            onClick={onClose}
            className="inline-flex items-center gap-1.5 rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-xs font-semibold text-slate-800 hover:bg-slate-50"
          >
            Live Display Settings
          </Link>
        </div>
      ),
    },
  ]

  const currentStep = steps[step] || steps[0]

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-label="Interactive Quick Tour and Keyboard Shortcuts"
      data-testid="shortcuts-tour-modal"
      className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/70 p-4"
    >
      <div className="w-full max-w-2xl rounded-xl border border-slate-200 bg-white p-5 shadow-2xl space-y-5 max-h-[90vh] overflow-y-auto">
        <div className="flex items-center justify-between border-b border-slate-100 pb-3">
          <div className="flex items-center gap-2">
            <Sparkles className="h-4 w-4 text-sky-500" />
            <h2 className="text-base font-bold text-slate-900">Guided &ldquo;Try It&rdquo; Tour &amp; Shortcuts</h2>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close help modal"
            className="rounded p-1 text-slate-400 hover:bg-slate-100 hover:text-slate-700"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        {/* Guided Tour Section */}
        <div className="space-y-3">
          <div className="flex items-center justify-between">
            <p className="text-xs font-semibold uppercase tracking-wide text-slate-500">Interactive Workflow Tour</p>
            <div className="flex items-center gap-1.5">
              {steps.map((s, idx) => (
                <button
                  key={s.title}
                  type="button"
                  onClick={() => setStep(idx)}
                  aria-label={`Tour step ${idx + 1}`}
                  className={`rounded-full px-2.5 py-0.5 text-[11px] font-semibold ${
                    step === idx
                      ? 'bg-sky-600 text-white'
                      : 'border border-slate-300 bg-slate-50 text-slate-600 hover:bg-slate-100'
                  }`}
                >
                  Step {idx + 1}
                </button>
              ))}
            </div>
          </div>

          <div className="rounded-xl border border-sky-200 bg-sky-50/80 p-4 space-y-3">
            <div className="flex items-start justify-between gap-2">
              <div className="flex items-start gap-2.5">
                <currentStep.icon className="h-5 w-5 text-sky-600 shrink-0 mt-0.5" />
                <div>
                  <h3 className="text-sm font-bold text-slate-900">{currentStep.title}</h3>
                  <p className="mt-1 text-xs text-slate-600 leading-relaxed">{currentStep.description}</p>
                </div>
              </div>
              {currentStep.done && (
                <span className="inline-flex items-center gap-1 rounded-full bg-emerald-600 px-2 py-0.5 text-[10px] font-bold text-white shrink-0">
                  <CheckCircle2 className="h-3 w-3" />
                  Ready
                </span>
              )}
            </div>
            <div className="flex flex-wrap items-center justify-between gap-2 pt-1">
              <div>{currentStep.cta}</div>
              <div className="flex items-center gap-1.5">
                {step > 0 && (
                  <button
                    type="button"
                    onClick={() => setStep((s) => Math.max(0, s - 1))}
                    className="rounded border border-slate-300 bg-white px-2.5 py-1 text-xs font-medium text-slate-700 hover:bg-slate-100"
                  >
                    Back
                  </button>
                )}
                {step < steps.length - 1 ? (
                  <button
                    type="button"
                    onClick={() => setStep((s) => Math.min(steps.length - 1, s + 1))}
                    className="rounded bg-slate-900 px-3 py-1 text-xs font-semibold text-white hover:bg-slate-800"
                  >
                    Next step
                  </button>
                ) : (
                  <button
                    type="button"
                    onClick={onClose}
                    className="rounded bg-emerald-600 px-3 py-1 text-xs font-semibold text-white hover:bg-emerald-700"
                  >
                    Done
                  </button>
                )}
              </div>
            </div>
          </div>
        </div>

        {/* Keyboard Shortcuts Section */}
        <div className="space-y-2">
          <div className="flex items-center gap-1.5">
            <Keyboard className="h-4 w-4 text-slate-500" />
            <p className="text-xs font-semibold uppercase tracking-wide text-slate-500">Dashboard Keyboard Shortcuts</p>
          </div>
          <div className="divide-y divide-slate-100 rounded-xl border border-slate-200 bg-slate-50 text-xs">
            {SHORTCUTS.map((sc) => (
              <div key={sc.keys} className="flex items-center justify-between gap-3 px-3.5 py-2">
                <span className="text-slate-700">{sc.label}</span>
                <kbd className="rounded border border-slate-300 bg-white px-2 py-0.5 font-mono text-[11px] font-semibold text-slate-800 shadow-2xs">
                  {sc.keys}
                </kbd>
              </div>
            ))}
          </div>
        </div>
      </div>
    </div>
  )
}
