import { useEffect, useState } from 'react'
import { Loader2, Users, X } from 'lucide-react'
import { getCameraOperators, getUsers, updateCameraOperators } from '../services/api'

export function MobileOperatorsDialog({ camera, onClose, onSaved }) {
  const [users, setUsers] = useState([])
  const [selectedIds, setSelectedIds] = useState(new Set())
  const [loading, setLoading] = useState(true)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')

  useEffect(() => {
    let cancelled = false
    async function load() {
      setLoading(true)
      setError('')
      try {
        const [allUsers, current] = await Promise.all([getUsers(), getCameraOperators(camera.id)])
        if (cancelled) return
        setUsers(allUsers || [])
        setSelectedIds(new Set((current?.operators || []).map((o) => o.user_id)))
      } catch (err) {
        if (!cancelled) {
          setError(err?.message || 'Failed to load operator assignments.')
        }
      } finally {
        if (!cancelled) setLoading(false)
      }
    }
    load()
    return () => {
      cancelled = true
    }
  }, [camera.id])

  const toggleUser = (userId) => {
    setSelectedIds((prev) => {
      const next = new Set(prev)
      if (next.has(userId)) {
        next.delete(userId)
      } else {
        next.add(userId)
      }
      return next
    })
  }

  const handleSave = async () => {
    setSaving(true)
    setError('')
    try {
      const updated = await updateCameraOperators(camera.id, Array.from(selectedIds))
      onSaved(updated)
    } catch (err) {
      setError(err?.message || 'Failed to update assigned operators.')
    } finally {
      setSaving(false)
    }
  }

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-labelledby="operators-dialog-title"
      className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/50 p-4"
    >
      <div className="w-full max-w-md rounded-xl border border-slate-200 bg-white shadow-xl">
        <div className="flex items-center justify-between border-b border-slate-200 px-4 py-3">
          <div className="flex items-center gap-2">
            <Users className="h-4 w-4 text-sky-600" />
            <h3 id="operators-dialog-title" className="text-sm font-semibold text-slate-900">
              Assign Operators — {camera.camera_id}
            </h3>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close operator dialog"
            className="rounded p-1 text-slate-500 hover:bg-slate-100"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        <div className="p-4 space-y-3">
          <p className="text-xs text-slate-600">
            Only selected active operators are authorized to publish live video from their phone for this camera.
            Removing an active publisher stops their live session immediately.
          </p>

          {error && (
            <div role="alert" className="rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-700">
              {error}
            </div>
          )}

          {loading ? (
            <div className="flex items-center justify-center gap-2 py-6 text-xs text-slate-500">
              <Loader2 className="h-4 w-4 animate-spin" />
              Loading users...
            </div>
          ) : (
            <ul className="max-h-60 divide-y divide-slate-100 overflow-y-auto rounded-lg border border-slate-200">
              {users.map((usr) => {
                const checked = selectedIds.has(usr.id)
                return (
                  <li key={usr.id} className="px-3 py-2.5 flex items-center justify-between gap-2 text-xs">
                    <label className="flex items-center gap-2.5 flex-1 cursor-pointer">
                      <input
                        type="checkbox"
                        checked={checked}
                        disabled={!usr.is_active || saving}
                        onChange={() => toggleUser(usr.id)}
                        className="h-4 w-4 rounded border-slate-300 text-sky-600"
                      />
                      <span className="font-semibold text-slate-900">{usr.username}</span>
                    </label>
                    <div className="flex items-center gap-1.5">
                      <span className="rounded bg-slate-100 px-2 py-0.5 text-[11px] font-medium uppercase text-slate-700">
                        {usr.role}
                      </span>
                      {!usr.is_active && (
                        <span className="rounded bg-red-50 px-2 py-0.5 text-[11px] font-medium text-red-700">
                          Inactive
                        </span>
                      )}
                    </div>
                  </li>
                )
              })}
            </ul>
          )}
        </div>

        <div className="flex justify-end gap-2 border-t border-slate-200 bg-slate-50 px-4 py-3 rounded-b-xl">
          <button
            type="button"
            onClick={onClose}
            disabled={saving}
            className="rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-100"
          >
            Cancel
          </button>
          <button
            type="button"
            onClick={handleSave}
            disabled={loading || saving}
            className="inline-flex items-center gap-1.5 rounded-lg bg-sky-600 px-3.5 py-1.5 text-xs font-semibold text-white hover:bg-sky-700 disabled:opacity-50"
          >
            {saving && <Loader2 className="h-3.5 w-3.5 animate-spin" />}
            Save Assignments
          </button>
        </div>
      </div>
    </div>
  )
}
