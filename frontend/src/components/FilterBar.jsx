import { RotateCcw, Search } from 'lucide-react'

export function FilterBar({
  searchValue = '',
  onSearchChange = null,
  searchPlaceholder = 'Search...',
  filters = [],
  onReset = null,
  children = null,
}) {
  return (
    <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm">
      <div className="flex flex-wrap items-end gap-3">
        {onSearchChange && (
          <div className="flex-1 min-w-[200px]">
            <label htmlFor="filter-search-input" className="block text-xs font-medium text-slate-600 mb-1">
              Search
            </label>
            <div className="relative">
              <Search className="h-4 w-4 text-slate-400 absolute left-3 top-1/2 -translate-y-1/2" />
              <input
                id="filter-search-input"
                type="text"
                value={searchValue}
                onChange={(e) => onSearchChange(e.target.value)}
                placeholder={searchPlaceholder}
                className="w-full rounded-lg border border-slate-300 bg-white pl-9 pr-3 py-1.5 text-sm text-slate-900 placeholder:text-slate-400 focus:border-sky-500 focus:outline-none focus:ring-2 focus:ring-sky-500/20"
              />
            </div>
          </div>
        )}

        {filters.map((f) => (
          <div key={f.key} className="min-w-[140px]">
            <label htmlFor={`filter-${f.key}`} className="block text-xs font-medium text-slate-600 mb-1">
              {f.label}
            </label>
            {f.type === 'select' ? (
              <select
                id={`filter-${f.key}`}
                value={f.value}
                onChange={(e) => f.onChange(e.target.value)}
                className="w-full rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-sm text-slate-900 focus:border-sky-500 focus:outline-none focus:ring-2 focus:ring-sky-500/20"
              >
                {f.options.map((opt) => (
                  <option key={opt.value} value={opt.value}>
                    {opt.label}
                  </option>
                ))}
              </select>
            ) : (
              <input
                id={`filter-${f.key}`}
                type={f.type || 'text'}
                value={f.value}
                min={f.min}
                max={f.max}
                step={f.step}
                placeholder={f.placeholder}
                onChange={(e) => f.onChange(e.target.value)}
                className="w-full rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-sm text-slate-900 focus:border-sky-500 focus:outline-none focus:ring-2 focus:ring-sky-500/20"
              />
            )}
          </div>
        ))}

        {children}

        {onReset && (
          <button
            type="button"
            onClick={onReset}
            className="inline-flex items-center gap-1.5 rounded-lg border border-slate-300 bg-slate-50 px-3 py-1.5 text-sm font-medium text-slate-700 hover:bg-slate-100 transition-colors"
          >
            <RotateCcw className="h-3.5 w-3.5" />
            Reset
          </button>
        )}
      </div>
    </div>
  )
}
