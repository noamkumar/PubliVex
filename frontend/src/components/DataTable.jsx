import { useState } from 'react'
import { EmptyState } from './EmptyState'

export function DataTable({
  columns,
  data = [],
  keyField = 'id',
  onRowClick = null,
  getRowClassName = null,
  emptyTitle = 'No records found',
  emptyDescription = 'No demo records match the current filters.',
  virtualizeThreshold = 40,
}) {
  const [visibleLimit, setVisibleLimit] = useState(virtualizeThreshold)

  if (!data || data.length === 0) {
    return <EmptyState title={emptyTitle} description={emptyDescription} />
  }

  const isWindowed = data.length > virtualizeThreshold
  const rowsToRender = isWindowed ? data.slice(0, visibleLimit) : data
  const remainingCount = Math.max(0, data.length - rowsToRender.length)

  return (
    <div
      onScroll={(e) => {
        if (!isWindowed || remainingCount <= 0) return
        const el = e.currentTarget
        if (el.scrollTop + el.clientHeight >= el.scrollHeight - 120) {
          setVisibleLimit((prev) => Math.min(data.length, prev + virtualizeThreshold))
        }
      }}
      className={`overflow-x-auto rounded-xl border border-slate-200 bg-white shadow-sm ${
        isWindowed ? 'max-h-[72vh] overflow-y-auto' : ''
      }`}
    >
      <table className="min-w-full divide-y divide-slate-200 text-left text-sm">
        <thead className="bg-slate-50 text-xs font-semibold uppercase tracking-wider text-slate-600 sticky top-0 z-10">
          <tr>
            {columns.map((col) => (
              <th key={col.key} scope="col" className={`px-4 py-3 ${col.headerClassName || ''}`}>
                {col.header}
              </th>
            ))}
          </tr>
        </thead>
        <tbody className="divide-y divide-slate-100 bg-white">
          {rowsToRender.map((row, rowIdx) => (
            <tr
              key={row[keyField] ?? rowIdx}
              onClick={onRowClick ? () => onRowClick(row) : undefined}
              className={`${
                onRowClick
                  ? 'cursor-pointer hover:bg-sky-50/50 transition-colors'
                  : 'hover:bg-slate-50/70 transition-colors'
              } ${typeof getRowClassName === 'function' ? getRowClassName(row) || '' : ''}`}
            >
              {columns.map((col) => (
                <td key={col.key} className={`px-4 py-3 align-middle text-slate-700 ${col.className || ''}`}>
                  {col.render ? col.render(row) : row[col.key]}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
      {remainingCount > 0 && (
        <div className="border-t border-slate-200 bg-slate-50 px-4 py-2 text-center">
          <button
            type="button"
            onClick={() => setVisibleLimit((prev) => Math.min(data.length, prev + virtualizeThreshold))}
            className="text-xs font-medium text-sky-700 hover:underline"
          >
            Show {Math.min(virtualizeThreshold, remainingCount)} more rows ({remainingCount} remaining)
          </button>
        </div>
      )}
    </div>
  )
}
