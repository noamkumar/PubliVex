export function FormField({ id, label, required = false, error = '', helpText = '', children, className = '' }) {
  return (
    <div className={`flex flex-col gap-1.5 ${className}`}>
      {label && (
        <label htmlFor={id} className="text-xs sm:text-sm font-medium text-slate-700 flex items-center gap-1">
          <span>{label}</span>
          {required && <span className="text-red-600" aria-hidden="true">*</span>}
        </label>
      )}
      {children}
      {helpText && !error && <p className="text-xs text-slate-500">{helpText}</p>}
      {error && (
        <p role="alert" className="text-xs font-medium text-red-600">
          {error}
        </p>
      )}
    </div>
  )
}
