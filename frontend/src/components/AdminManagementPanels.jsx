import { useCallback, useEffect, useMemo, useState } from 'react'
import {
  CheckCircle2,
  FileText,
  KeyRound,
  LockOpen,
  Plus,
  RefreshCw,
  ShieldAlert,
  ShieldCheck,
  Unlock,
  UserPlus,
  Users,
  XCircle,
} from 'lucide-react'
import { DataTable } from './DataTable'
import { ErrorState } from './ErrorState'
import { FormField } from './FormField'
import { LoadingSpinner } from './LoadingSpinner'
import { StatusBadge } from './StatusBadge'
import { useToast } from '../hooks/useToast'
import {
  createAuthorizationRecord,
  createUser,
  getAdminAuditLogs,
  getAdminSessions,
  getAuthorizationRecords,
  getCameras,
  getFacilities,
  getSecurityCheck,
  getUsers,
  resetUserPassword,
  revokeAuthorizationRecord,
  revokeUserSessions,
  runSecurityCheck,
  unlockUser,
  updateUser,
} from '../services/api'
import { formatDateTime } from '../utils/formatters'

const PERMISSION_OPTIONS = [
  { id: 'biometric_view', label: 'Biometric View (photos & crops)' },
  { id: 'enroll', label: 'Enroll / Re-enroll Persons' },
  { id: 'review', label: 'Human Review (Verify / Reject)' },
  { id: 'processing_control', label: 'Processing Control (Start / Stop)' },
]

export function UsersManagementPanel({ onReload }) {
  const { addToast } = useToast()
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [users, setUsers] = useState([])
  const [sessions, setSessions] = useState([])
  const [cameras, setCameras] = useState([])
  const [facilities, setFacilities] = useState([])
  const [tempResetDialog, setTempResetDialog] = useState(null)

  const [createOpen, setCreateOpen] = useState(false)
  const [editingUser, setEditingUser] = useState(null)
  const [busy, setBusy] = useState(false)

  const [form, setForm] = useState({
    username: '',
    display_name: '',
    role: 'operator',
    password: '',
    camera_scope: 'all',
    camera_ids: [],
    permissions: ['biometric_view', 'enroll', 'review', 'processing_control'],
    is_active: true,
  })

  const refreshData = useCallback(async (showSpinner = false) => {
    if (showSpinner) setLoading(true)
    setError('')
    try {
      const [uList, sList, cList, fList] = await Promise.all([
        getUsers(),
        getAdminSessions().catch(() => []),
        getCameras().catch(() => []),
        getFacilities().catch(() => []),
      ])
      setUsers(Array.isArray(uList) ? uList : [])
      setSessions(Array.isArray(sList) ? sList : [])
      setCameras(Array.isArray(cList) ? cList : [])
      setFacilities(Array.isArray(fList) ? fList : [])
    } catch (err) {
      setError(err?.message || 'Failed to load staff users.')
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    let active = true
    Promise.all([
      getUsers(),
      getAdminSessions().catch(() => []),
      getCameras().catch(() => []),
      getFacilities().catch(() => []),
    ])
      .then(([uList, sList, cList, fList]) => {
        if (!active) return
        setUsers(Array.isArray(uList) ? uList : [])
        setSessions(Array.isArray(sList) ? sList : [])
        setCameras(Array.isArray(cList) ? cList : [])
        setFacilities(Array.isArray(fList) ? fList : [])
      })
      .catch((err) => {
        if (active) setError(err?.message || 'Failed to load staff users.')
      })
      .finally(() => {
        if (active) setLoading(false)
      })
    return () => {
      active = false
    }
  }, [])

  const loadData = refreshData

  const camerasByFacility = useMemo(() => {
    const facMap = new Map((facilities || []).map((f) => [f.id, f.name]))
    const grouped = {}
    for (const c of cameras || []) {
      const fname = c.facility_name || facMap.get(c.facility_id) || 'Other'
      if (!grouped[fname]) grouped[fname] = []
      grouped[fname].push(c)
    }
    return Object.entries(grouped)
  }, [cameras, facilities])

  const openCreate = () => {
    setEditingUser(null)
    setForm({
      username: '',
      display_name: '',
      role: 'operator',
      password: '',
      camera_scope: 'all',
      camera_ids: [],
      permissions: ['biometric_view', 'enroll', 'review', 'processing_control'],
      is_active: true,
    })
    setCreateOpen(true)
  }

  const openEdit = (usr) => {
    setEditingUser(usr)
    setForm({
      username: usr.username,
      display_name: usr.display_name || '',
      role: usr.role || 'operator',
      password: '',
      camera_scope: usr.camera_scope || 'all',
      camera_ids: Array.isArray(usr.camera_ids) ? usr.camera_ids : [],
      permissions: Array.isArray(usr.permissions) ? usr.permissions : [],
      is_active: Boolean(usr.is_active),
    })
    setCreateOpen(true)
  }

  const toggleItem = (key, val) => {
    setForm((prev) => {
      const cur = prev[key] || []
      const exists = cur.includes(val)
      return { ...prev, [key]: exists ? cur.filter((x) => x !== val) : [...cur, val] }
    })
  }

  const handleSaveUser = async (e) => {
    e.preventDefault()
    setBusy(true)
    try {
      if (editingUser) {
        await updateUser(editingUser.id, {
          display_name: form.display_name,
          role: form.role,
          is_active: form.is_active,
          camera_scope: form.role === 'admin' ? 'all' : form.camera_scope,
          camera_ids: form.role === 'operator' && form.camera_scope === 'restricted' ? form.camera_ids : [],
          permissions: form.role === 'operator' ? form.permissions : [],
        })
        addToast(`Updated user ${editingUser.username}`, 'success')
      } else {
        const res = await createUser({
          username: form.username.trim(),
          display_name: form.display_name.trim(),
          role: form.role,
          password: form.password || null,
          camera_scope: form.role === 'admin' ? 'all' : form.camera_scope,
          camera_ids: form.role === 'operator' && form.camera_scope === 'restricted' ? form.camera_ids : [],
          permissions: form.role === 'operator' ? form.permissions : [],
        })
        addToast(`Created user ${res?.user?.username || form.username}`, 'success')
        if (res?.temporary_password) {
          setTempResetDialog({
            username: res.user?.username || form.username,
            temporary_password: res.temporary_password,
            title: 'User Created — Temporary Password',
          })
        }
      }
      setCreateOpen(false)
      await loadData()
      if (onReload) onReload()
    } catch (err) {
      addToast(err?.message || 'Failed saving user.', 'error')
    } finally {
      setBusy(false)
    }
  }

  const handleResetPassword = async (usr) => {
    setBusy(true)
    try {
      const res = await resetUserPassword(usr.id)
      setTempResetDialog({
        username: res.username,
        temporary_password: res.temporary_password,
        title: 'Password Reset — One-Time Temporary Password',
      })
      await loadData()
    } catch (err) {
      addToast(err?.message || 'Failed resetting password.', 'error')
    } finally {
      setBusy(false)
    }
  }

  const handleRevokeSessions = async (usr) => {
    setBusy(true)
    try {
      const res = await revokeUserSessions(usr.id)
      addToast(`Revoked ${res?.revoked_count ?? 0} session(s) for ${usr.username}`, 'info')
      await loadData()
    } catch (err) {
      addToast(err?.message || 'Failed revoking sessions.', 'error')
    } finally {
      setBusy(false)
    }
  }

  const handleUnlock = async (usr) => {
    setBusy(true)
    try {
      await unlockUser(usr.id)
      addToast(`Unlocked ${usr.username}`, 'success')
      await loadData()
    } catch (err) {
      addToast(err?.message || 'Failed unlocking user.', 'error')
    } finally {
      setBusy(false)
    }
  }

  if (loading && users.length === 0) return <LoadingSpinner label="Loading user management..." />
  if (error) return <ErrorState message={error} onRetry={loadData} />

  const columns = [
    {
      key: 'username',
      header: 'Account',
      render: (r) => (
        <div>
          <span className="font-mono font-semibold text-slate-900">{r.username}</span>
          {r.display_name && <p className="text-[11px] text-slate-500">{r.display_name}</p>}
        </div>
      ),
    },
    {
      key: 'role',
      header: 'Role & Scope',
      render: (r) => (
        <div className="text-xs space-y-0.5">
          <span className="uppercase font-bold text-slate-800">{r.role}</span>
          <p className="text-[11px] text-slate-500">
            Scope: {r.camera_scope}
            {r.camera_scope === 'restricted' ? ` (${(r.camera_ids || []).length} cams)` : ''}
          </p>
        </div>
      ),
    },
    {
      key: 'permissions',
      header: 'Permissions',
      render: (r) => (
        <div className="flex flex-wrap gap-1 max-w-xs">
          {(r.permissions || []).map((p) => (
            <span
              key={p}
              className="rounded border border-slate-200 bg-slate-50 px-1.5 py-0.5 font-mono text-[10px] text-slate-700"
            >
              {p}
            </span>
          ))}
        </div>
      ),
    },
    {
      key: 'status',
      header: 'State & Sessions',
      render: (r) => (
        <div className="space-y-1 text-[11px]">
          <StatusBadge status={r.is_active ? 'active' : 'inactive'} />
          <p className="text-slate-500">Sessions: {r.active_session_count ?? 0}</p>
          {r.is_locked_out && <span className="text-red-700 font-semibold">Locked Out</span>}
          {r.must_change_password && <span className="text-amber-700 font-medium block">Must change pw</span>}
        </div>
      ),
    },
    {
      key: 'actions',
      header: 'Actions',
      render: (r) => (
        <div className="flex flex-wrap gap-1.5">
          <button
            type="button"
            disabled={busy}
            onClick={() => openEdit(r)}
            className="rounded border border-slate-300 bg-white px-2 py-1 text-[11px] font-medium text-slate-700 hover:bg-slate-50"
          >
            Edit
          </button>
          <button
            type="button"
            disabled={busy}
            onClick={() => handleResetPassword(r)}
            className="inline-flex items-center gap-1 rounded border border-amber-300 bg-amber-50 px-2 py-1 text-[11px] font-medium text-amber-900 hover:bg-amber-100"
          >
            <KeyRound className="h-3 w-3" /> Reset Pw
          </button>
          <button
            type="button"
            disabled={busy}
            onClick={() => handleRevokeSessions(r)}
            className="rounded border border-red-200 bg-red-50 px-2 py-1 text-[11px] font-medium text-red-700 hover:bg-red-100"
          >
            Revoke Sessions
          </button>
          {r.is_locked_out && (
            <button
              type="button"
              disabled={busy}
              onClick={() => handleUnlock(r)}
              className="inline-flex items-center gap-1 rounded border border-emerald-300 bg-emerald-50 px-2 py-1 text-[11px] font-medium text-emerald-800 hover:bg-emerald-100"
            >
              <Unlock className="h-3 w-3" /> Unlock
            </button>
          )}
        </div>
      ),
    },
  ]

  return (
    <div className="space-y-5" data-testid="users-management-panel">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h2 className="text-base font-semibold text-slate-900 flex items-center gap-2">
            <Users className="h-4 w-4 text-sky-600" />
            Staff Accounts, Permissions &amp; Camera Scope
          </h2>
          <p className="text-xs text-slate-500">
            Changes to roles, permissions, camera scope, or active state immediately revoke existing user sessions.
          </p>
        </div>
        <button
          type="button"
          onClick={openCreate}
          className="inline-flex items-center gap-1.5 rounded-lg bg-sky-600 px-3.5 py-2 text-xs font-semibold text-white hover:bg-sky-700"
        >
          <UserPlus className="h-4 w-4" /> New User
        </button>
      </div>

      <DataTable columns={columns} data={users} keyField="id" emptyTitle="No users found" emptyDescription="Seeded accounts will appear here." />

      {/* Active Sessions */}
      <div className="rounded-xl border border-slate-200 bg-white p-4 space-y-2">
        <h3 className="text-sm font-semibold text-slate-800">Recent Authentication Sessions</h3>
        {sessions.length === 0 ? (
          <p className="text-xs text-slate-500">No session history recorded yet.</p>
        ) : (
          <div className="overflow-x-auto">
            <table className="min-w-full divide-y divide-slate-200 text-xs">
              <thead className="bg-slate-50 text-left text-slate-600">
                <tr>
                  <th className="px-3 py-2">Session</th>
                  <th className="px-3 py-2">User</th>
                  <th className="px-3 py-2">Last Seen</th>
                  <th className="px-3 py-2">Expires</th>
                  <th className="px-3 py-2">Status</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {sessions.slice(0, 20).map((s) => (
                  <tr key={`${s.user_id}-${s.created_at}-${s.session_id}`}>
                    <td className="px-3 py-1.5 font-mono text-slate-700">{s.session_id}</td>
                    <td className="px-3 py-1.5 font-mono text-slate-900">{s.username} ({s.role})</td>
                    <td className="px-3 py-1.5 text-slate-600">{formatDateTime(s.last_seen_at)}</td>
                    <td className="px-3 py-1.5 text-slate-600">{formatDateTime(s.expires_at)}</td>
                    <td className="px-3 py-1.5">
                      {s.is_active ? (
                        <span className="text-emerald-700 font-semibold">Active</span>
                      ) : (
                        <span className="text-slate-500">Revoked ({s.revoke_reason || 'inactive'})</span>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>

      {/* Create / Edit Modal */}
      {createOpen && (
        <div role="dialog" aria-modal="true" className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/50 p-4">
          <form onSubmit={handleSaveUser} className="w-full max-w-xl rounded-xl bg-white p-5 shadow-xl space-y-4 max-h-[90vh] overflow-y-auto">
            <h3 className="text-base font-bold text-slate-900">
              {editingUser ? `Edit User: ${editingUser.username}` : 'Create Staff User'}
            </h3>
            {!editingUser && (
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                <FormField id="u-username" label="Username" required>
                  <input
                    id="u-username"
                    type="text"
                    required
                    value={form.username}
                    onChange={(e) => setForm((p) => ({ ...p, username: e.target.value }))}
                    className="w-full rounded-lg border border-slate-300 px-3 py-1.5 text-sm"
                  />
                </FormField>
                <FormField id="u-password" label="Initial Password (leave empty for temp)">
                  <input
                    id="u-password"
                    type="password"
                    value={form.password}
                    onChange={(e) => setForm((p) => ({ ...p, password: e.target.value }))}
                    placeholder="Auto-generate temp password"
                    className="w-full rounded-lg border border-slate-300 px-3 py-1.5 text-sm"
                  />
                </FormField>
              </div>
            )}
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
              <FormField id="u-display" label="Display Name">
                <input
                  id="u-display"
                  type="text"
                  value={form.display_name}
                  onChange={(e) => setForm((p) => ({ ...p, display_name: e.target.value }))}
                  className="w-full rounded-lg border border-slate-300 px-3 py-1.5 text-sm"
                />
              </FormField>
              <FormField id="u-role" label="Role">
                <select
                  id="u-role"
                  value={form.role}
                  onChange={(e) => setForm((p) => ({ ...p, role: e.target.value }))}
                  className="w-full rounded-lg border border-slate-300 px-3 py-1.5 text-sm"
                >
                  <option value="operator">operator</option>
                  <option value="admin">admin</option>
                </select>
              </FormField>
            </div>

            {editingUser && (
              <label className="inline-flex items-center gap-2 text-xs font-medium text-slate-700">
                <input
                  type="checkbox"
                  checked={form.is_active}
                  onChange={(e) => setForm((p) => ({ ...p, is_active: e.target.checked }))}
                />
                Account Active
              </label>
            )}

            {form.role === 'operator' && (
              <>
                <div className="space-y-1.5 border-t border-slate-100 pt-3">
                  <p className="text-xs font-semibold text-slate-800">Operator Permissions</p>
                  <div className="grid grid-cols-1 sm:grid-cols-2 gap-1.5 text-xs">
                    {PERMISSION_OPTIONS.map((opt) => (
                      <label key={opt.id} className="inline-flex items-center gap-2 text-slate-700">
                        <input
                          type="checkbox"
                          checked={form.permissions.includes(opt.id)}
                          onChange={() => toggleItem('permissions', opt.id)}
                        />
                        {opt.label}
                      </label>
                    ))}
                  </div>
                </div>

                <div className="space-y-2 border-t border-slate-100 pt-3">
                  <p className="text-xs font-semibold text-slate-800">Camera Scope</p>
                  <div className="flex gap-4 text-xs">
                    <label className="inline-flex items-center gap-1.5">
                      <input
                        type="radio"
                        name="cam_scope"
                        checked={form.camera_scope === 'all'}
                        onChange={() => setForm((p) => ({ ...p, camera_scope: 'all' }))}
                      />
                      All cameras
                    </label>
                    <label className="inline-flex items-center gap-1.5">
                      <input
                        type="radio"
                        name="cam_scope"
                        checked={form.camera_scope === 'restricted'}
                        onChange={() => setForm((p) => ({ ...p, camera_scope: 'restricted' }))}
                      />
                      Restricted to selected cameras
                    </label>
                  </div>

                  {form.camera_scope === 'restricted' && (
                    <div className="max-h-44 overflow-y-auto rounded-lg border border-slate-200 p-2.5 space-y-2 text-xs">
                      {camerasByFacility.map(([facName, cams]) => (
                        <div key={facName} className="space-y-1">
                          <p className="font-semibold text-slate-700">{facName}</p>
                          <div className="grid grid-cols-1 sm:grid-cols-2 gap-1 pl-2">
                            {cams.map((c) => (
                              <label key={c.id} className="inline-flex items-center gap-1.5">
                                <input
                                  type="checkbox"
                                  checked={form.camera_ids.includes(c.id)}
                                  onChange={() => toggleItem('camera_ids', c.id)}
                                />
                                <span className="font-mono">{c.camera_id}</span> — {c.name}
                              </label>
                            ))}
                          </div>
                        </div>
                      ))}
                    </div>
                  )}
                </div>
              </>
            )}

            <div className="flex justify-end gap-2 border-t border-slate-100 pt-3">
              <button
                type="button"
                onClick={() => setCreateOpen(false)}
                className="rounded-lg border border-slate-300 px-3 py-1.5 text-xs font-semibold text-slate-700"
              >
                Cancel
              </button>
              <button
                type="submit"
                disabled={busy}
                className="rounded-lg bg-sky-600 px-4 py-1.5 text-xs font-semibold text-white hover:bg-sky-700 disabled:opacity-50"
              >
                {busy ? 'Saving...' : 'Save User'}
              </button>
            </div>
          </form>
        </div>
      )}

      {/* One-time temporary password display */}
      {tempResetDialog && (
        <div role="dialog" aria-modal="true" className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/50 p-4">
          <div className="w-full max-w-md rounded-xl bg-white p-5 shadow-xl space-y-3">
            <h3 className="text-base font-bold text-slate-900">{tempResetDialog.title}</h3>
            <p className="text-xs text-slate-600">
              Share this one-time password securely with <strong>{tempResetDialog.username}</strong>. It cannot be
              retrieved again once closed; they will be forced to change it on next login.
            </p>
            <div
              data-testid="one-time-temp-password"
              className="rounded-lg border border-amber-300 bg-amber-50 px-3 py-2.5 font-mono text-sm font-bold text-slate-900 select-all"
            >
              {tempResetDialog.temporary_password}
            </div>
            <div className="flex justify-end">
              <button
                type="button"
                onClick={() => setTempResetDialog(null)}
                className="rounded-lg bg-sky-600 px-4 py-1.5 text-xs font-semibold text-white"
              >
                Done
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  )
}

export function AuthorizationRecordsPanel() {
  const { addToast } = useToast()
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [recordsData, setRecordsData] = useState({ deployment_mode: 'demo', expiring_soon_count: 0, items: [] })
  const [facilities, setFacilities] = useState([])
  const [busy, setBusy] = useState(false)
  const [form, setForm] = useState(() => ({
    facility_id: '',
    purpose: '',
    legal_basis_ref: '',
    authorizing_organization: '',
    valid_from: new Date().toISOString().slice(0, 19) + 'Z',
    valid_until: new Date(Date.now() + 90 * 86400 * 1000).toISOString().slice(0, 19) + 'Z',
    note: '',
  }))

  const loadData = useCallback(async () => {
    setLoading(true)
    setError('')
    try {
      const [recRes, facList] = await Promise.all([getAuthorizationRecords(), getFacilities().catch(() => [])])
      setRecordsData(recRes || { deployment_mode: 'demo', expiring_soon_count: 0, items: [] })
      const fItems = Array.isArray(facList) ? facList : []
      setFacilities(fItems)
      setForm((p) => (p.facility_id || fItems.length === 0 ? p : { ...p, facility_id: String(fItems[0].id) }))
    } catch (err) {
      setError(err?.message || 'Failed to load authorization records.')
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    let active = true
    Promise.all([getAuthorizationRecords(), getFacilities().catch(() => [])])
      .then(([recRes, facList]) => {
        if (!active) return
        setRecordsData(recRes || { deployment_mode: 'demo', expiring_soon_count: 0, items: [] })
        const fItems = Array.isArray(facList) ? facList : []
        setFacilities(fItems)
        setForm((p) => (p.facility_id || fItems.length === 0 ? p : { ...p, facility_id: String(fItems[0].id) }))
      })
      .catch((err) => {
        if (active) setError(err?.message || 'Failed to load authorization records.')
      })
      .finally(() => {
        if (active) setLoading(false)
      })
    return () => {
      active = false
    }
  }, [])

  const handleCreate = async (e) => {
    e.preventDefault()
    setBusy(true)
    try {
      await createAuthorizationRecord({
        facility_id: Number(form.facility_id),
        purpose: form.purpose,
        legal_basis_ref: form.legal_basis_ref,
        authorizing_organization: form.authorizing_organization,
        valid_from: form.valid_from,
        valid_until: form.valid_until,
        note: form.note || null,
      })
      addToast('Authorization record registered.', 'success')
      setForm((p) => ({ ...p, purpose: '', legal_basis_ref: '', authorizing_organization: '', note: '' }))
      await loadData()
    } catch (err) {
      addToast(err?.message || 'Failed creating authorization record.', 'error')
    } finally {
      setBusy(false)
    }
  }

  const handleRevoke = async (rec) => {
    setBusy(true)
    try {
      const res = await revokeAuthorizationRecord(rec.id, 'Revoked via admin console')
      const stopped = (res?.stopped_camera_ids || []).length
      addToast(
        stopped > 0
          ? `Authorization revoked; stopped ${stopped} active processing camera(s).`
          : 'Authorization record revoked.',
        'info',
      )
      await loadData()
    } catch (err) {
      addToast(err?.message || 'Failed revoking authorization.', 'error')
    } finally {
      setBusy(false)
    }
  }

  if (loading && recordsData.items.length === 0) return <LoadingSpinner label="Loading authorization records..." />
  if (error) return <ErrorState message={error} onRetry={loadData} />

  return (
    <div className="space-y-5" data-testid="authorization-records-panel">
      <div className="rounded-xl border border-slate-200 bg-white p-5 space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 className="text-base font-semibold text-slate-900 flex items-center gap-2">
            <ShieldCheck className="h-4 w-4 text-sky-600" />
            Facility Legal Authorization Records ({recordsData.deployment_mode?.toUpperCase()})
          </h2>
          {recordsData.expiring_soon_count > 0 && (
            <span className="rounded-full border border-amber-300 bg-amber-50 px-3 py-0.5 text-xs font-semibold text-amber-900">
              {recordsData.expiring_soon_count} authorization(s) expiring within 7 days
            </span>
          )}
        </div>

        <form onSubmit={handleCreate} className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-3 border-t border-slate-100 pt-3">
          <FormField id="authz-fac" label="Facility" required>
            <select
              id="authz-fac"
              value={form.facility_id}
              onChange={(e) => setForm((p) => ({ ...p, facility_id: e.target.value }))}
              className="w-full rounded-lg border border-slate-300 px-3 py-1.5 text-sm"
            >
              {facilities.map((f) => (
                <option key={f.id} value={String(f.id)}>
                  {f.name}
                </option>
              ))}
            </select>
          </FormField>
          <FormField id="authz-ref" label="Legal Basis Ref" required>
            <input
              id="authz-ref"
              type="text"
              required
              value={form.legal_basis_ref}
              onChange={(e) => setForm((p) => ({ ...p, legal_basis_ref: e.target.value }))}
              placeholder="CASE-AUTH-2026-01"
              className="w-full rounded-lg border border-slate-300 px-3 py-1.5 text-sm"
            />
          </FormField>
          <FormField id="authz-org" label="Authorizing Organization" required>
            <input
              id="authz-org"
              type="text"
              required
              value={form.authorizing_organization}
              onChange={(e) => setForm((p) => ({ ...p, authorizing_organization: e.target.value }))}
              placeholder="Public Oversight Board"
              className="w-full rounded-lg border border-slate-300 px-3 py-1.5 text-sm"
            />
          </FormField>
          <FormField id="authz-purpose" label="Purpose (min 5 chars)" required>
            <input
              id="authz-purpose"
              type="text"
              required
              value={form.purpose}
              onChange={(e) => setForm((p) => ({ ...p, purpose: e.target.value }))}
              className="w-full rounded-lg border border-slate-300 px-3 py-1.5 text-sm"
            />
          </FormField>
          <FormField id="authz-from" label="Valid From (UTC ISO)" required>
            <input
              id="authz-from"
              type="text"
              required
              value={form.valid_from}
              onChange={(e) => setForm((p) => ({ ...p, valid_from: e.target.value }))}
              className="w-full rounded-lg border border-slate-300 px-3 py-1.5 text-xs font-mono"
            />
          </FormField>
          <FormField id="authz-until" label="Valid Until (UTC ISO, <=365d)" required>
            <input
              id="authz-until"
              type="text"
              required
              value={form.valid_until}
              onChange={(e) => setForm((p) => ({ ...p, valid_until: e.target.value }))}
              className="w-full rounded-lg border border-slate-300 px-3 py-1.5 text-xs font-mono"
            />
          </FormField>
          <div className="sm:col-span-2 lg:col-span-3 flex justify-end">
            <button
              type="submit"
              disabled={busy || !form.facility_id}
              className="inline-flex items-center gap-1.5 rounded-lg bg-sky-600 px-4 py-1.5 text-xs font-semibold text-white hover:bg-sky-700 disabled:opacity-50"
            >
              <Plus className="h-3.5 w-3.5" /> Add Authorization Record
            </button>
          </div>
        </form>
      </div>

      <div className="rounded-xl border border-slate-200 bg-white p-4 space-y-2">
        {recordsData.items.length === 0 ? (
          <p className="text-xs text-slate-500">No facility authorization records registered yet.</p>
        ) : (
          <div className="overflow-x-auto">
            <table className="min-w-full divide-y divide-slate-200 text-xs">
              <thead className="bg-slate-50 text-left text-slate-600">
                <tr>
                  <th className="px-3 py-2">Facility</th>
                  <th className="px-3 py-2">Reference &amp; Org</th>
                  <th className="px-3 py-2">Validity (UTC)</th>
                  <th className="px-3 py-2">State</th>
                  <th className="px-3 py-2">Action</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {recordsData.items.map((r) => (
                  <tr key={r.id}>
                    <td className="px-3 py-2 font-medium text-slate-900">{r.facility_name || `#${r.facility_id}`}</td>
                    <td className="px-3 py-2">
                      <span className="font-mono font-semibold">{r.legal_basis_ref}</span>
                      <p className="text-[11px] text-slate-500">{r.authorizing_organization}</p>
                    </td>
                    <td className="px-3 py-2 font-mono text-[11px] text-slate-700">
                      {r.valid_from} &rarr; {r.valid_until}
                    </td>
                    <td className="px-3 py-2">
                      <StatusBadge status={r.effective_state} />
                      {r.expiring_soon && (
                        <span className="ml-1 text-[10px] font-semibold text-amber-700">Expiring soon</span>
                      )}
                    </td>
                    <td className="px-3 py-2">
                      {r.status === 'active' && (
                        <button
                          type="button"
                          disabled={busy}
                          onClick={() => handleRevoke(r)}
                          className="rounded border border-red-300 bg-red-50 px-2.5 py-1 text-[11px] font-semibold text-red-700 hover:bg-red-100"
                        >
                          Revoke
                        </button>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </div>
  )
}

export function AuditLogViewerPanel() {
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [resData, setResData] = useState({ items: [], total: 0, page: 1, page_size: 25 })
  const [filters, setFilters] = useState({ q: '', action: 'all', entity_type: 'all', page: 1 })

  const loadData = useCallback(async () => {
    setLoading(true)
    setError('')
    try {
      const tz = Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC'
      const res = await getAdminAuditLogs({
        q: filters.q,
        action: filters.action,
        entity_type: filters.entity_type,
        tz,
        page: filters.page,
        page_size: 25,
      })
      setResData(res || { items: [], total: 0, page: 1, page_size: 25 })
    } catch (err) {
      setError(err?.message || 'Failed loading audit logs.')
    } finally {
      setLoading(false)
    }
  }, [filters])

  useEffect(() => {
    let active = true
    const tz = Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC'
    getAdminAuditLogs({
      q: filters.q,
      action: filters.action,
      entity_type: filters.entity_type,
      tz,
      page: filters.page,
      page_size: 25,
    })
      .then((res) => {
        if (active) setResData(res || { items: [], total: 0, page: 1, page_size: 25 })
      })
      .catch((err) => {
        if (active) setError(err?.message || 'Failed loading audit logs.')
      })
      .finally(() => {
        if (active) setLoading(false)
      })
    return () => {
      active = false
    }
  }, [filters])

  if (loading && resData.items.length === 0) return <LoadingSpinner label="Loading audit log..." />
  if (error) return <ErrorState message={error} onRetry={loadData} />

  const totalPages = Math.max(1, Math.ceil((resData.total || 0) / (resData.page_size || 25)))

  return (
    <div className="space-y-4" data-testid="audit-log-viewer-panel">
      <div className="rounded-xl border border-slate-200 bg-white p-4 space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 className="text-base font-semibold text-slate-900 flex items-center gap-2">
            <FileText className="h-4 w-4 text-sky-600" />
            Admin Audit Log ({resData.total})
          </h2>
          <button
            type="button"
            onClick={loadData}
            className="inline-flex items-center gap-1 rounded-lg border border-slate-300 px-3 py-1 text-xs font-medium text-slate-700 hover:bg-slate-50"
          >
            <RefreshCw className="h-3.5 w-3.5" /> Refresh
          </button>
        </div>

        <div className="grid grid-cols-1 sm:grid-cols-3 gap-3 text-xs">
          <input
            type="text"
            placeholder="Filter by action or entity ID..."
            value={filters.q}
            onChange={(e) => setFilters((p) => ({ ...p, q: e.target.value, page: 1 }))}
            className="rounded-lg border border-slate-300 px-3 py-1.5"
          />
          <select
            value={filters.action}
            onChange={(e) => setFilters((p) => ({ ...p, action: e.target.value, page: 1 }))}
            className="rounded-lg border border-slate-300 px-3 py-1.5"
          >
            <option value="all">All Actions</option>
            {(resData.available_actions || []).map((act) => (
              <option key={act} value={act}>
                {act}
              </option>
            ))}
          </select>
          <select
            value={filters.entity_type}
            onChange={(e) => setFilters((p) => ({ ...p, entity_type: e.target.value, page: 1 }))}
            className="rounded-lg border border-slate-300 px-3 py-1.5"
          >
            <option value="all">All Entity Types</option>
            {(resData.available_entity_types || []).map((et) => (
              <option key={et} value={et}>
                {et}
              </option>
            ))}
          </select>
        </div>

        <div className="overflow-x-auto">
          <table className="min-w-full divide-y divide-slate-200 text-xs">
            <thead className="bg-slate-50 text-left text-slate-600">
              <tr>
                <th className="px-3 py-2">Timestamp</th>
                <th className="px-3 py-2">Actor</th>
                <th className="px-3 py-2">Action</th>
                <th className="px-3 py-2">Entity</th>
                <th className="px-3 py-2">Details (Sanitized)</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {resData.items.map((item) => (
                <tr key={item.id}>
                  <td className="px-3 py-2 font-mono text-[11px] text-slate-600">
                    {item.event_time_local || item.event_time_utc}
                  </td>
                  <td className="px-3 py-2 font-mono text-slate-800">{item.username || 'system'}</td>
                  <td className="px-3 py-2 font-mono font-semibold text-slate-900">{item.action}</td>
                  <td className="px-3 py-2 font-mono text-slate-700">
                    {item.entity_type}
                    {item.entity_id ? `:${item.entity_id}` : ''}
                  </td>
                  <td className="px-3 py-2 font-mono text-[11px] text-slate-600 max-w-md truncate">
                    {item.details ? JSON.stringify(item.details) : '—'}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>

        {totalPages > 1 && (
          <div className="flex items-center justify-between text-xs text-slate-600 pt-2">
            <span>
              Page {filters.page} of {totalPages}
            </span>
            <div className="flex gap-2">
              <button
                type="button"
                disabled={filters.page <= 1}
                onClick={() => setFilters((p) => ({ ...p, page: Math.max(1, p.page - 1) }))}
                className="rounded border border-slate-300 px-2.5 py-1 disabled:opacity-40"
              >
                Prev
              </button>
              <button
                type="button"
                disabled={filters.page >= totalPages}
                onClick={() => setFilters((p) => ({ ...p, page: Math.min(totalPages, p.page + 1) }))}
                className="rounded border border-slate-300 px-2.5 py-1 disabled:opacity-40"
              >
                Next
              </button>
            </div>
          </div>
        )}
      </div>
    </div>
  )
}

export function SecurityStatusPanel() {
  const { addToast } = useToast()
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [report, setReport] = useState(null)
  const [running, setRunning] = useState(false)

  const loadData = useCallback(async () => {
    setLoading(true)
    setError('')
    try {
      const res = await getSecurityCheck()
      setReport(res)
    } catch (err) {
      setError(err?.message || 'Failed loading security status.')
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    let active = true
    getSecurityCheck()
      .then((res) => {
        if (active) setReport(res)
      })
      .catch((err) => {
        if (active) setError(err?.message || 'Failed loading security status.')
      })
      .finally(() => {
        if (active) setLoading(false)
      })
    return () => {
      active = false
    }
  }, [])

  const handleRecheck = async () => {
    setRunning(true)
    try {
      const res = await runSecurityCheck()
      setReport(res)
      addToast(`Security check completed: ${res?.overall_status}`, 'info')
    } catch (err) {
      addToast(err?.message || 'Security check failed.', 'error')
    } finally {
      setRunning(false)
    }
  }

  if (loading && !report) return <LoadingSpinner label="Running host & configuration security check..." />
  if (error) return <ErrorState message={error} onRetry={loadData} />

  const statusBadge = (status) => {
    if (status === 'PASS') return <CheckCircle2 className="h-4 w-4 text-emerald-600 shrink-0" />
    if (status === 'WARN') return <ShieldAlert className="h-4 w-4 text-amber-600 shrink-0" />
    return <XCircle className="h-4 w-4 text-red-600 shrink-0" />
  }

  return (
    <div className="rounded-xl border border-slate-200 bg-white p-5 space-y-4" data-testid="security-status-panel">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h2 className="text-base font-semibold text-slate-900 flex items-center gap-2">
            <LockOpen className="h-4 w-4 text-sky-600" />
            Host &amp; Configuration Security Check
          </h2>
          <p className="text-xs text-slate-500">
            Overall: <strong>{report?.overall_status}</strong> • Mode: {report?.deployment_mode} • Pass{' '}
            {report?.summary?.pass ?? 0} / Warn {report?.summary?.warn ?? 0} / Fail {report?.summary?.fail ?? 0}
          </p>
        </div>
        <button
          type="button"
          disabled={running}
          onClick={handleRecheck}
          className="inline-flex items-center gap-1.5 rounded-lg bg-sky-600 px-3.5 py-1.5 text-xs font-semibold text-white hover:bg-sky-700 disabled:opacity-50"
        >
          <RefreshCw className="h-3.5 w-3.5" /> {running ? 'Checking...' : 'Run Security Check'}
        </button>
      </div>

      <div className="divide-y divide-slate-100 border border-slate-200 rounded-lg">
        {(report?.checks || []).map((chk) => (
          <div key={chk.id} className="p-3 flex items-start gap-3 text-xs">
            {statusBadge(chk.status)}
            <div className="space-y-0.5 min-w-0 flex-1">
              <div className="flex flex-wrap items-center gap-2">
                <span className="font-semibold text-slate-900">{chk.title}</span>
                <span
                  className={`rounded px-1.5 py-0.5 font-mono text-[10px] font-bold ${
                    chk.status === 'PASS'
                      ? 'bg-emerald-50 text-emerald-700'
                      : chk.status === 'WARN'
                        ? 'bg-amber-50 text-amber-800'
                        : 'bg-red-50 text-red-700'
                  }`}
                >
                  {chk.status}
                </span>
              </div>
              <p className="text-slate-700">{chk.message}</p>
              {chk.remediation && <p className="text-[11px] text-slate-500">Fix: {chk.remediation}</p>}
            </div>
          </div>
        ))}
      </div>
    </div>
  )
}
