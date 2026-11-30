import { useState } from 'react'
import { Building2, FolderPlus, Pencil, Plus, Power, Trash2 } from 'lucide-react'
import { ConfirmModal } from './ConfirmModal'
import { FormField } from './FormField'
import { StatusBadge } from './StatusBadge'
import { useToast } from '../hooks/useToast'
import { deleteLocation, saveFacility, saveLocation } from '../services/api'

function LocationTreeBranch({ node, depth, onAddChild, onRename, onToggleActive, onRequestDelete }) {
  const indentPx = depth * 18

  return (
    <div className="space-y-1">
      <div
        style={{ marginLeft: `${indentPx}px` }}
        className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-slate-200 bg-slate-50/70 px-3 py-2 text-xs"
      >
        <div className="flex flex-wrap items-center gap-2 min-w-0">
          <span className="font-semibold text-slate-900">{node.name}</span>
          <span className="rounded bg-slate-200 px-1.5 py-0.5 text-[10px] font-semibold uppercase text-slate-700">
            {node.location_type}
          </span>
          <StatusBadge status={node.is_active ? 'active' : 'inactive'} />
        </div>

        <div className="flex flex-wrap items-center gap-1">
          {depth < 4 && (
            <button
              type="button"
              onClick={() => onAddChild(node)}
              className="inline-flex items-center gap-1 rounded border border-slate-300 bg-white px-2 py-0.5 text-[11px] font-medium text-slate-700 hover:bg-slate-100"
            >
              <FolderPlus className="h-3 w-3" />
              Add child
            </button>
          )}
          <button
            type="button"
            onClick={() => onRename(node)}
            className="inline-flex items-center gap-1 rounded border border-slate-300 bg-white px-2 py-0.5 text-[11px] font-medium text-slate-700 hover:bg-slate-100"
          >
            <Pencil className="h-3 w-3" />
            Rename
          </button>
          <button
            type="button"
            onClick={() => onToggleActive(node)}
            className="inline-flex items-center gap-1 rounded border border-slate-300 bg-white px-2 py-0.5 text-[11px] font-medium text-slate-700 hover:bg-slate-100"
          >
            <Power className="h-3 w-3" />
            {node.is_active ? 'Deactivate' : 'Reactivate'}
          </button>
          <button
            type="button"
            onClick={() => onRequestDelete(node)}
            className="inline-flex items-center gap-1 rounded border border-red-200 bg-red-50 px-2 py-0.5 text-[11px] font-medium text-red-700 hover:bg-red-100"
          >
            <Trash2 className="h-3 w-3" />
            Delete
          </button>
        </div>
      </div>

      {node.children?.map((child) => (
        <LocationTreeBranch
          key={child.id}
          node={child}
          depth={depth + 1}
          onAddChild={onAddChild}
          onRename={onRename}
          onToggleActive={onToggleActive}
          onRequestDelete={onRequestDelete}
        />
      ))}
    </div>
  )
}

export function FacilitiesManager({ facilities = [], onChanged }) {
  const { addToast } = useToast()

  const [facForm, setFacForm] = useState({ name: '', facility_type: 'mall', address_label: '' })
  const [facSaving, setFacSaving] = useState(false)
  const [facError, setFacError] = useState('')

  const [locModal, setLocModal] = useState(null) // { mode: 'create'|'rename', facilityId, parentId, node? }
  const [locForm, setLocForm] = useState({ name: '', location_type: 'zone' })
  const [locError, setLocError] = useState('')
  const [locSaving, setLocSaving] = useState(false)

  const [deleteTarget, setDeleteTarget] = useState(null)
  const [deleting, setDeleting] = useState(false)

  const handleCreateFacility = async (e) => {
    e.preventDefault()
    setFacError('')
    if (facForm.name.trim().length < 2) {
      setFacError('Facility name must be at least 2 characters.')
      return
    }
    setFacSaving(true)
    try {
      const created = await saveFacility({
        name: facForm.name.trim(),
        facility_type: facForm.facility_type,
        address_label: facForm.address_label.trim() || null,
      })
      addToast(`Created facility "${created.name}".`, 'success')
      setFacForm({ name: '', facility_type: 'mall', address_label: '' })
      await onChanged()
    } catch (err) {
      setFacError(err?.message || 'Failed to create facility.')
    } finally {
      setFacSaving(false)
    }
  }

  const handleSaveLocation = async (e) => {
    e.preventDefault()
    setLocError('')
    if (!locForm.name.trim()) {
      setLocError('Location name is required.')
      return
    }
    setLocSaving(true)
    try {
      if (locModal.mode === 'rename') {
        await saveLocation(locModal.facilityId, { name: locForm.name.trim() }, locModal.node.id)
        addToast(`Renamed location to "${locForm.name.trim()}".`, 'success')
      } else {
        await saveLocation(locModal.facilityId, {
          name: locForm.name.trim(),
          location_type: locForm.location_type,
          parent_id: locModal.parentId ?? null,
        })
        addToast(`Added location "${locForm.name.trim()}".`, 'success')
      }
      setLocModal(null)
      await onChanged()
    } catch (err) {
      setLocError(err?.message || 'Unable to save location.')
    } finally {
      setLocSaving(false)
    }
  }

  const handleToggleActive = async (node) => {
    try {
      await saveLocation(node.facility_id, { is_active: !node.is_active }, node.id)
      addToast(`${node.is_active ? 'Deactivated' : 'Reactivated'} "${node.name}".`, 'success')
      await onChanged()
    } catch (err) {
      addToast(err?.message || 'Failed to update location.', 'error')
    }
  }

  const handleConfirmDelete = async () => {
    if (!deleteTarget) return
    setDeleting(true)
    try {
      await deleteLocation(deleteTarget.id)
      addToast(`Deleted location "${deleteTarget.name}".`, 'success')
      setDeleteTarget(null)
      await onChanged()
    } catch (err) {
      addToast(err?.message || 'Cannot delete location.', 'error')
      setDeleteTarget(null)
    } finally {
      setDeleting(false)
    }
  }

  return (
    <div className="space-y-6">
      <form onSubmit={handleCreateFacility} className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm space-y-4">
        <div className="flex items-center gap-2 border-b border-slate-100 pb-3">
          <Building2 className="h-5 w-5 text-sky-600" />
          <h3 className="text-base font-semibold text-slate-900">Add Facility</h3>
        </div>

        <div className="grid grid-cols-1 gap-4 sm:grid-cols-3">
          <FormField id="new-fac-name" label="Facility Name" required>
            <input
              id="new-fac-name"
              type="text"
              value={facForm.name}
              onChange={(e) => setFacForm((p) => ({ ...p, name: e.target.value }))}
              placeholder="e.g. North Terminal"
              className="rounded-lg border border-slate-300 px-3 py-2 text-sm focus:border-sky-500 focus:outline-none"
            />
          </FormField>

          <FormField id="new-fac-type" label="Facility Type" required>
            <select
              id="new-fac-type"
              value={facForm.facility_type}
              onChange={(e) => setFacForm((p) => ({ ...p, facility_type: e.target.value }))}
              className="rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm focus:border-sky-500 focus:outline-none"
            >
              <option value="railway_station">Railway Station</option>
              <option value="mall">Mall</option>
              <option value="custom">Custom</option>
            </select>
          </FormField>

          <FormField id="new-fac-addr" label="Address / Label">
            <input
              id="new-fac-addr"
              type="text"
              value={facForm.address_label}
              onChange={(e) => setFacForm((p) => ({ ...p, address_label: e.target.value }))}
              placeholder="Optional site label"
              className="rounded-lg border border-slate-300 px-3 py-2 text-sm focus:border-sky-500 focus:outline-none"
            />
          </FormField>
        </div>

        {facError && (
          <p role="alert" className="text-xs font-medium text-red-600">
            {facError}
          </p>
        )}

        <button
          type="submit"
          disabled={facSaving || facForm.name.trim().length < 2}
          className="inline-flex items-center gap-1.5 rounded-lg bg-sky-600 px-4 py-2 text-sm font-semibold text-white hover:bg-sky-700 disabled:opacity-50"
        >
          <Plus className="h-4 w-4" />
          {facSaving ? 'Creating...' : 'Add Facility'}
        </button>
      </form>

      <div className="space-y-4">
        {facilities.map((fac) => (
          <section key={fac.id} className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-100 pb-3">
              <div>
                <h3 className="text-base font-semibold text-slate-900">{fac.name}</h3>
                <p className="text-xs text-slate-500 capitalize">
                  {fac.facility_type.replace('_', ' ')}
                  {fac.address_label ? ` • ${fac.address_label}` : ''}
                </p>
              </div>
              <button
                type="button"
                onClick={() => {
                  setLocModal({ mode: 'create', facilityId: fac.id, parentId: null })
                  setLocForm({ name: '', location_type: 'building' })
                  setLocError('')
                }}
                className="inline-flex items-center gap-1.5 rounded-lg border border-sky-300 bg-sky-50 px-3 py-1.5 text-xs font-semibold text-sky-800 hover:bg-sky-100"
              >
                <Plus className="h-3.5 w-3.5" />
                Add top-level location
              </button>
            </div>

            {fac.locations.length === 0 ? (
              <p className="text-xs text-slate-500 py-2">No locations defined yet.</p>
            ) : (
              <div className="space-y-2">
                {fac.locations.map((node) => (
                  <LocationTreeBranch
                    key={node.id}
                    node={node}
                    depth={0}
                    onAddChild={(parent) => {
                      setLocModal({ mode: 'create', facilityId: fac.id, parentId: parent.id })
                      setLocForm({ name: '', location_type: 'zone' })
                      setLocError('')
                    }}
                    onRename={(target) => {
                      setLocModal({ mode: 'rename', facilityId: fac.id, node: target })
                      setLocForm({ name: target.name, location_type: target.location_type })
                      setLocError('')
                    }}
                    onToggleActive={handleToggleActive}
                    onRequestDelete={setDeleteTarget}
                  />
                ))}
              </div>
            )}
          </section>
        ))}
      </div>

      {locModal && (
        <div role="dialog" aria-modal="true" className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/50 p-4">
          <form onSubmit={handleSaveLocation} className="w-full max-w-md rounded-xl border border-slate-200 bg-white p-5 shadow-xl space-y-4">
            <h3 className="text-base font-bold text-slate-900">
              {locModal.mode === 'rename' ? `Rename "${locModal.node.name}"` : 'Add Location'}
            </h3>
            <FormField id="modal-loc-name" label="Location Name" required error={locError}>
              <input
                id="modal-loc-name"
                type="text"
                value={locForm.name}
                onChange={(e) => setLocForm((p) => ({ ...p, name: e.target.value }))}
                className="rounded-lg border border-slate-300 px-3 py-2 text-sm focus:border-sky-500 focus:outline-none"
              />
            </FormField>
            {locModal.mode === 'create' && (
              <FormField id="modal-loc-type" label="Location Type" required>
                <select
                  id="modal-loc-type"
                  value={locForm.location_type}
                  onChange={(e) => setLocForm((p) => ({ ...p, location_type: e.target.value }))}
                  className="rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm focus:border-sky-500 focus:outline-none"
                >
                  <option value="building">building</option>
                  <option value="floor">floor</option>
                  <option value="zone">zone</option>
                  <option value="platform">platform</option>
                  <option value="room">room</option>
                  <option value="area">area</option>
                </select>
              </FormField>
            )}
            <div className="flex justify-end gap-2">
              <button
                type="button"
                onClick={() => setLocModal(null)}
                className="rounded-lg border border-slate-300 px-4 py-2 text-sm font-medium text-slate-700"
              >
                Cancel
              </button>
              <button
                type="submit"
                disabled={locSaving}
                className="rounded-lg bg-sky-600 px-4 py-2 text-sm font-semibold text-white hover:bg-sky-700 disabled:opacity-50"
              >
                {locSaving ? 'Saving...' : 'Save'}
              </button>
            </div>
          </form>
        </div>
      )}

      <ConfirmModal
        open={Boolean(deleteTarget)}
        title="Delete Location"
        message={`Delete location "${deleteTarget?.name}"? Only empty locations without child locations or cameras can be deleted.`}
        confirmLabel="Delete"
        loading={deleting}
        onConfirm={handleConfirmDelete}
        onCancel={() => setDeleteTarget(null)}
      />
    </div>
  )
}
