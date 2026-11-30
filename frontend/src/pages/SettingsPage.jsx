import { useCallback, useState } from 'react'
import { Cpu, Pencil, Power, Save, Shield, UserPlus, Users } from 'lucide-react'
import { ConfirmModal } from '../components/ConfirmModal'
import { DataTable } from '../components/DataTable'
import { DemoBadge } from '../components/DemoBadge'
import { ErrorState } from '../components/ErrorState'
import { FormField } from '../components/FormField'
import { LoadingSpinner } from '../components/LoadingSpinner'
import { StatusBadge } from '../components/StatusBadge'
import { useAsyncData } from '../hooks/useAsyncData'
import { useAuth } from '../hooks/useAuth'
import { useToast } from '../hooks/useToast'
import {
  getAuditLogs,
  getSettings,
  getSystemHealth,
  saveSettings,
  saveUser,
  setUserActive,
  warmupEngine,
} from '../services/api'
import { formatDateTime } from '../utils/formatters'
import { validateDemoUserForm, validateSettingsForm } from '../utils/validators'

const EMPTY_USER_FORM = {
  username: '',
  displayName: '',
  role: 'operator',
  password: '',
}

export function SettingsPage() {
  const { user: currentUser } = useAuth()
  const { addToast } = useToast()

  const fetcher = useCallback(async () => {
    const [settingsRes, auditLogs, health] = await Promise.all([getSettings(), getAuditLogs(), getSystemHealth()])
    return { ...settingsRes, auditLogs, health }
  }, [])

  const { data, loading, error, reload } = useAsyncData(fetcher)
  const [warmingEngine, setWarmingEngine] = useState(false)
  const [warmupError, setWarmupError] = useState('')

  const [policyDraft, setPolicyDraft] = useState(null)
  const [policyTouched, setPolicyTouched] = useState({})
  const [savingPolicy, setSavingPolicy] = useState(false)

  const [editingUserId, setEditingUserId] = useState(null)
  const [userForm, setUserForm] = useState(EMPTY_USER_FORM)
  const [userTouched, setUserTouched] = useState({})
  const [savingUser, setSavingUser] = useState(false)

  const [confirmUser, setConfirmUser] = useState(null)
  const [togglingUser, setTogglingUser] = useState(false)

  if (loading) return <LoadingSpinner label="Loading admin settings and audit log..." />
  if (error) return <ErrorState message={error} onRetry={reload} />

  const policyForm = policyDraft ?? {
    detection_threshold: data?.settings?.detection_threshold ?? 0.78,
    data_retention_days: data?.settings?.data_retention_days ?? 30,
  }

  const users = data?.users || []
  const auditLogs = data?.auditLogs || []

  const policyErrors = validateSettingsForm(policyForm)
  const isPolicyValid = Object.keys(policyErrors).length === 0

  const userErrors = validateDemoUserForm(userForm, users, editingUserId)
  const isUserValid = Object.keys(userErrors).length === 0

  const handleSavePolicy = async (e) => {
    e.preventDefault()
    setPolicyTouched({ detection_threshold: true, data_retention_days: true })
    if (!isPolicyValid) return

    setSavingPolicy(true)
    try {
      await saveSettings(policyForm, currentUser?.username || 'admin')
      addToast('Updated demo threshold and data-retention settings.', 'success')
      setPolicyDraft(null)
      reload()
    } catch (err) {
      addToast(err?.message || 'Failed to save settings.', 'error')
    } finally {
      setSavingPolicy(false)
    }
  }

  const handleSaveUser = async (e) => {
    e.preventDefault()
    setUserTouched({ username: true, displayName: true, role: true, password: true })
    if (!isUserValid) return

    setSavingUser(true)
    try {
      const saved = await saveUser(userForm, editingUserId, currentUser?.username || 'admin')
      addToast(`${editingUserId ? 'Updated' : 'Created'} demo user "${saved.username}".`, 'success')
      setEditingUserId(null)
      setUserForm(EMPTY_USER_FORM)
      setUserTouched({})
      await reload()
    } catch (err) {
      addToast(err?.message || 'Failed to save demo user.', 'error')
    } finally {
      setSavingUser(false)
    }
  }

  const handleConfirmUserToggle = async () => {
    if (!confirmUser) return
    setTogglingUser(true)
    try {
      const nextActive = !confirmUser.active
      await setUserActive(confirmUser.id, nextActive, currentUser?.username || 'admin')
      addToast(`${nextActive ? 'Reactivated' : 'Deactivated'} user "${confirmUser.username}".`, 'success')
      setConfirmUser(null)
      await reload()
    } catch (err) {
      addToast(err?.message || 'Failed to update user status.', 'error')
    } finally {
      setTogglingUser(false)
    }
  }

  const handleWarmupEngine = async () => {
    setWarmingEngine(true)
    setWarmupError('')
    try {
      await warmupEngine()
      addToast('Face recognition engine loaded and ready.', 'success')
      await reload()
    } catch (err) {
      const msg = err?.message || 'Failed to load face engine.'
      setWarmupError(msg)
      addToast(msg, 'error')
      await reload()
    } finally {
      setWarmingEngine(false)
    }
  }

  const faceEngine = data?.health?.face_engine || null
  const isCudaActive = Boolean(faceEngine?.providers_in_use?.includes('CUDAExecutionProvider'))

  const userColumns = [
    {
      key: 'username',
      header: 'Username',
      render: (row) => <span className="font-mono font-semibold text-slate-900">{row.username}</span>,
    },
    {
      key: 'displayName',
      header: 'Display Name',
    },
    {
      key: 'role',
      header: 'Role',
      render: (row) => <span className="uppercase text-xs font-bold text-slate-700">{row.role}</span>,
    },
    {
      key: 'active',
      header: 'Status',
      render: (row) => <StatusBadge status={row.active ? 'active' : 'inactive'} />,
    },
    {
      key: 'actions',
      header: 'Actions',
      render: (row) => (
        <div className="flex items-center gap-1.5">
          <button
            type="button"
            onClick={() => {
              setEditingUserId(row.id)
              setUserForm({
                username: row.username,
                displayName: row.displayName,
                role: row.role,
                password: '',
              })
              setUserTouched({})
            }}
            className="inline-flex items-center gap-1 rounded-md border border-slate-300 bg-white px-2.5 py-1 text-xs font-medium text-slate-700 hover:bg-slate-50"
          >
            <Pencil className="h-3.5 w-3.5" />
            Edit
          </button>
          <button
            type="button"
            onClick={() => setConfirmUser(row)}
            className="inline-flex items-center gap-1 rounded-md border border-slate-300 bg-white px-2.5 py-1 text-xs font-medium text-slate-700 hover:bg-slate-50"
          >
            <Power className="h-3.5 w-3.5" />
            {row.active ? 'Deactivate' : 'Reactivate'}
          </button>
        </div>
      ),
    },
  ]

  const auditColumns = [
    {
      key: 'timestamp',
      header: 'Timestamp',
      render: (row) => <span className="text-xs text-slate-600">{formatDateTime(row.timestamp)}</span>,
    },
    {
      key: 'actor',
      header: 'Actor',
      render: (row) => <span className="font-mono text-xs font-semibold">{row.actor}</span>,
    },
    {
      key: 'action',
      header: 'Action',
      render: (row) => <span className="rounded bg-slate-100 px-2 py-0.5 font-mono text-xs">{row.action}</span>,
    },
    {
      key: 'target',
      header: 'Target',
      render: (row) => <span className="text-xs font-medium text-slate-800">{row.target}</span>,
    },
    {
      key: 'details',
      header: 'Details',
      render: (row) => <span className="text-xs text-slate-600">{row.details}</span>,
    },
  ]

  return (
    <div className="space-y-6">
      {/* Policy & Model Status Row */}
      <div className="grid grid-cols-1 gap-6 lg:grid-cols-3">
        <form
          onSubmit={handleSavePolicy}
          noValidate
          className="lg:col-span-2 rounded-xl border border-slate-200 bg-white p-5 shadow-sm space-y-4"
        >
          <div className="flex items-center justify-between border-b border-slate-100 pb-3">
            <h2 className="text-base font-semibold text-slate-900 flex items-center gap-2">
              <Shield className="h-4 w-4 text-sky-600" />
              Detection Policy & Retention (Demo)
            </h2>
            <DemoBadge />
          </div>

          <FormField
            id="settings-threshold"
            label={`Demo Detection Threshold: ${Number(policyForm.detection_threshold).toFixed(2)}`}
            error={policyTouched.detection_threshold ? policyErrors.detection_threshold : ''}
            helpText="A score is not a probability; human review is required."
          >
            <input
              id="settings-threshold"
              type="range"
              min="0.50"
              max="0.99"
              step="0.01"
              value={policyForm.detection_threshold}
              onChange={(e) => {
                setPolicyTouched((prev) => ({ ...prev, detection_threshold: true }))
                setPolicyDraft({ ...policyForm, detection_threshold: Number(e.target.value) })
              }}
              className="w-full accent-sky-600"
            />
          </FormField>

          <FormField
            id="settings-retention"
            label="Data Retention Days"
            required
            error={policyTouched.data_retention_days ? policyErrors.data_retention_days : ''}
            helpText="Demo policy setting (1 to 3650 days)"
          >
            <input
              id="settings-retention"
              type="number"
              min={1}
              max={3650}
              value={policyForm.data_retention_days}
              onChange={(e) => {
                setPolicyTouched((prev) => ({ ...prev, data_retention_days: true }))
                setPolicyDraft({ ...policyForm, data_retention_days: Number(e.target.value) })
              }}
              className="w-44 rounded-lg border border-slate-300 px-3 py-2 text-sm focus:border-sky-500 focus:outline-none"
            />
          </FormField>

          <div className="pt-2">
            <button
              type="submit"
              disabled={!isPolicyValid || savingPolicy}
              className="inline-flex items-center gap-1.5 rounded-lg bg-sky-600 px-4 py-2 text-sm font-semibold text-white hover:bg-sky-700 disabled:opacity-50"
            >
              <Save className="h-4 w-4" />
              {savingPolicy ? 'Saving...' : 'Save Policy Settings'}
            </button>
          </div>
        </form>

        {/* Real Face Engine Model Status Card */}
        <aside className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm space-y-3 h-fit">
          <div className="flex items-center justify-between gap-2">
            <h2 className="text-sm font-semibold text-slate-900 flex items-center gap-2">
              <Cpu className="h-4 w-4 text-sky-600" />
              Face Engine Model Status
            </h2>
            <StatusBadge status={faceEngine?.state || 'not_loaded'} />
          </div>

          <dl className="space-y-1.5 text-xs border-t border-slate-100 pt-2">
            <div className="flex justify-between gap-2">
              <dt className="text-slate-500">Model</dt>
              <dd className="font-mono font-semibold text-slate-900 text-right">{faceEngine?.model_name || '—'}</dd>
            </div>
            <div className="flex justify-between gap-2">
              <dt className="text-slate-500">Version</dt>
              <dd className="font-mono text-slate-800 text-right">{faceEngine?.model_version || 'Not loaded yet'}</dd>
            </div>
            <div className="flex justify-between gap-2">
              <dt className="text-slate-500">Dimension</dt>
              <dd className="font-mono text-slate-900">
                {faceEngine?.dimension ? `${faceEngine.dimension}-D` : '—'}
              </dd>
            </div>
            <div className="flex justify-between gap-2">
              <dt className="text-slate-500">Detector</dt>
              <dd className="font-mono text-slate-800 text-right">{faceEngine?.detector || '—'}</dd>
            </div>
            <div className="flex justify-between gap-2">
              <dt className="text-slate-500">Device / Providers</dt>
              <dd className="font-mono font-semibold text-slate-900 text-right">
                {isCudaActive ? 'CUDA GPU' : 'CPU'} (
                {(faceEngine?.providers_in_use || []).join(', ') || 'CPUExecutionProvider'})
              </dd>
            </div>
          </dl>

          {(warmupError || faceEngine?.last_error) && (
            <div role="alert" className="rounded-lg border border-red-200 bg-red-50 p-2.5 text-xs text-red-800">
              {warmupError || faceEngine?.last_error}
            </div>
          )}

          <button
            type="button"
            onClick={handleWarmupEngine}
            disabled={warmingEngine}
            className="w-full rounded-lg bg-sky-600 px-3.5 py-2 text-xs font-semibold text-white hover:bg-sky-700 disabled:opacity-50"
          >
            {warmingEngine ? 'Loading model in worker...' : 'Load model now'}
          </button>

          <p className="rounded-lg border border-amber-200 bg-amber-50 p-2.5 text-[11px] text-amber-950 leading-relaxed">
            InsightFace states its pretrained models are for non-commercial research use only. Confirm current license
            terms and choose an approved/licensed model before any real deployment (see{' '}
            <code>docs/face-model-license.md</code>).
          </p>
        </aside>
      </div>

      {/* Demo Users Management */}
      <section className="space-y-4">
        <div className="flex items-center justify-between">
          <h2 className="text-base font-semibold text-slate-900 flex items-center gap-2">
            <Users className="h-4 w-4 text-sky-600" />
            Demo Users
          </h2>
          <DemoBadge />
        </div>

        <DataTable columns={userColumns} data={users} keyField="id" />

        <form onSubmit={handleSaveUser} noValidate className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm space-y-4">
          <div className="flex items-center justify-between border-b border-slate-100 pb-3">
            <h3 className="text-sm font-semibold text-slate-900 flex items-center gap-2">
              <UserPlus className="h-4 w-4 text-sky-600" />
              {editingUserId ? 'Edit Demo User' : 'Add Demo User'}
            </h3>
            {editingUserId && (
              <button
                type="button"
                onClick={() => {
                  setEditingUserId(null)
                  setUserForm(EMPTY_USER_FORM)
                  setUserTouched({})
                }}
                className="text-xs font-medium text-sky-700 hover:underline"
              >
                Cancel Edit
              </button>
            )}
          </div>

          <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-4">
            <FormField id="user-username" label="Username" required error={userTouched.username ? userErrors.username : ''}>
              <input
                id="user-username"
                type="text"
                value={userForm.username}
                onChange={(e) => setUserForm((prev) => ({ ...prev, username: e.target.value }))}
                onBlur={() => setUserTouched((prev) => ({ ...prev, username: true }))}
                placeholder="operator_2"
                className="rounded-lg border border-slate-300 px-3 py-2 text-sm focus:border-sky-500 focus:outline-none"
              />
            </FormField>

            <FormField
              id="user-display-name"
              label="Display Name"
              required
              error={userTouched.displayName ? userErrors.displayName : ''}
            >
              <input
                id="user-display-name"
                type="text"
                value={userForm.displayName}
                onChange={(e) => setUserForm((prev) => ({ ...prev, displayName: e.target.value }))}
                onBlur={() => setUserTouched((prev) => ({ ...prev, displayName: true }))}
                placeholder="Day Shift Operator"
                className="rounded-lg border border-slate-300 px-3 py-2 text-sm focus:border-sky-500 focus:outline-none"
              />
            </FormField>

            <FormField id="user-role" label="Role" required error={userTouched.role ? userErrors.role : ''}>
              <select
                id="user-role"
                value={userForm.role}
                onChange={(e) => setUserForm((prev) => ({ ...prev, role: e.target.value }))}
                className="rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm focus:border-sky-500 focus:outline-none"
              >
                <option value="operator">operator</option>
                <option value="admin">admin</option>
              </select>
            </FormField>

            <FormField
              id="user-password"
              label={editingUserId ? 'New Password (optional)' : 'Demo Password'}
              required={!editingUserId}
              error={userTouched.password ? userErrors.password : ''}
            >
              <input
                id="user-password"
                type="password"
                autoComplete="new-password"
                value={userForm.password}
                onChange={(e) => setUserForm((prev) => ({ ...prev, password: e.target.value }))}
                onBlur={() => setUserTouched((prev) => ({ ...prev, password: true }))}
                placeholder="Min 6 characters"
                className="rounded-lg border border-slate-300 px-3 py-2 text-sm focus:border-sky-500 focus:outline-none"
              />
            </FormField>
          </div>

          <button
            type="submit"
            disabled={!isUserValid || savingUser}
            className="rounded-lg bg-sky-600 px-4 py-2 text-sm font-semibold text-white hover:bg-sky-700 disabled:opacity-50"
          >
            {savingUser ? 'Saving...' : editingUserId ? 'Update Demo User' : 'Add Demo User'}
          </button>
        </form>
      </section>

      {/* Audit Log Table */}
      <section className="space-y-3">
        <div className="flex items-center justify-between">
          <div>
            <h2 className="text-base font-semibold text-slate-900">Audit Log (Demo + Session Actions)</h2>
            <p className="text-xs text-slate-500">Shows seeded demo entries plus entries recorded in this session.</p>
          </div>
          <DemoBadge />
        </div>
        <DataTable columns={auditColumns} data={auditLogs} keyField="id" />
      </section>

      <ConfirmModal
        open={Boolean(confirmUser)}
        title={confirmUser?.active ? 'Deactivate Demo User' : 'Reactivate Demo User'}
        message={
          confirmUser?.active
            ? `Deactivate demo user "${confirmUser?.username}"? They will not be able to sign in until reactivated.`
            : `Reactivate demo user "${confirmUser?.username}"?`
        }
        confirmLabel={confirmUser?.active ? 'Deactivate' : 'Reactivate'}
        variant={confirmUser?.active ? 'danger' : 'primary'}
        loading={togglingUser}
        onConfirm={handleConfirmUserToggle}
        onCancel={() => setConfirmUser(null)}
      />
    </div>
  )
}
