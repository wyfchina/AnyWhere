import { ArrowDownRight, ArrowUpRight, Minus } from 'lucide-react'

interface KpiCardProps {
  label: string
  value: number | null | undefined
  unit?: string
  deltaPct?: number | null
  better?: 'lower' | 'higher' | 'neutral'
  subtitle?: string
  formatMode?: 'number' | 'percent' | 'currency'
}

export function formatMetricValue(
  val: number | null | undefined,
  formatMode: 'number' | 'percent' | 'currency' = 'number',
  unit?: string,
): string {
  if (val === null || val === undefined || Number.isNaN(val)) return '未导出'
  if (formatMode === 'percent' || unit === 'ratio') {
    const pct = val <= 1.5 ? val * 100 : val
    return `${pct.toFixed(1)}%`
  }
  if (Math.abs(val) >= 1_000_000) {
    return `${(val / 1_000_000).toFixed(2)}M`
  }
  if (Math.abs(val) >= 10_000) {
    return val.toLocaleString('zh-CN', { maximumFractionDigits: 0 })
  }
  if (Number.isInteger(val)) {
    return val.toLocaleString('zh-CN')
  }
  return val.toLocaleString('zh-CN', { maximumFractionDigits: 2 })
}

export function KpiCard({
  label,
  value,
  unit,
  deltaPct,
  better = 'neutral',
  subtitle,
  formatMode = 'number',
}: KpiCardProps) {
  const isMissing = value === null || value === undefined
  const formatted = formatMetricValue(value, formatMode, unit)

  let deltaColor = 'text-[var(--text-muted)] bg-[var(--bg-surface-muted)]'
  if (deltaPct !== null && deltaPct !== undefined && Math.abs(deltaPct) > 0.01) {
    const improved =
      (better === 'higher' && deltaPct > 0) || (better === 'lower' && deltaPct < 0)
    const worsened =
      (better === 'higher' && deltaPct < 0) || (better === 'lower' && deltaPct > 0)
    if (improved) {
      deltaColor = 'text-[var(--positive)] bg-[var(--positive-soft)]'
    } else if (worsened) {
      deltaColor = 'text-[var(--danger)] bg-[var(--danger-soft)]'
    }
  }

  return (
    <div className="surface-card flex flex-col justify-between p-4 transition-colors hover:border-[var(--border-strong)]">
      <div className="flex items-start justify-between gap-2">
        <span className="text-xs font-medium tracking-wide text-[var(--text-secondary)]">
          {label}
        </span>
        {unit && unit !== 'ratio' && (
          <span className="mono rounded bg-[var(--bg-surface-muted)] px-1.5 py-0.5 text-[10px] font-medium text-[var(--text-muted)]">
            {unit}
          </span>
        )}
      </div>

      <div className="mt-2 flex flex-wrap items-baseline justify-between gap-x-2 gap-y-1">
        <span
          className={`num text-xl font-semibold tracking-tight ${
            isMissing ? 'text-[var(--text-muted)] text-sm font-normal' : 'text-[var(--text-primary)]'
          }`}
        >
          {formatted}
        </span>

        {deltaPct !== null && deltaPct !== undefined && (
          <span
            className={`num inline-flex shrink-0 items-center gap-0.5 rounded-full px-1.5 py-0.5 text-[11px] font-medium ${deltaColor}`}
          >
            {deltaPct > 0.01 ? (
              <ArrowUpRight className="h-3 w-3" />
            ) : deltaPct < -0.01 ? (
              <ArrowDownRight className="h-3 w-3" />
            ) : (
              <Minus className="h-3 w-3" />
            )}
            {deltaPct > 0 ? `+${deltaPct.toFixed(1)}%` : `${deltaPct.toFixed(1)}%`}
          </span>
        )}
      </div>

      {subtitle && (
        <div className="mt-2 truncate text-[11px] text-[var(--text-muted)]" title={subtitle}>
          {subtitle}
        </div>
      )}
    </div>
  )
}
