import { Check, Search, Star, X } from 'lucide-react'
import { useMemo, useState } from 'react'
import type { RunSnapshotSummary } from '../api/types'
import { useWorkspaceStore } from '../store/workspaceStore'

interface RunBasketDrawerProps {
  runs: RunSnapshotSummary[]
}

export function RunBasketDrawer({ runs }: RunBasketDrawerProps) {
  const {
    basketOpen,
    setBasketOpen,
    selectedRunIds,
    setSelectedRunIds,
    toggleRunInBasket,
    benchmarkRunId,
    setBenchmarkRunId,
  } = useWorkspaceStore()

  const [query, setQuery] = useState('')
  const [backendFilter, setBackendFilter] = useState<string>('ALL')

  const backends = useMemo(() => {
    const set = new Set(runs.map((r) => r.backend))
    return ['ALL', ...Array.from(set)]
  }, [runs])

  const filteredRuns = useMemo(() => {
    const q = query.trim().toLowerCase()
    return runs.filter((r) => {
      if (backendFilter !== 'ALL' && r.backend !== backendFilter) return false
      if (!q) return true
      return (
        r.scenario_id.toLowerCase().includes(q) ||
        r.run_id.toLowerCase().includes(q) ||
        r.backend.toLowerCase().includes(q)
      )
    })
  }, [runs, query, backendFilter])

  if (!basketOpen) return null

  return (
    <div className="fixed inset-0 z-50 flex justify-end bg-black/35 backdrop-blur-[1px]">
      <div
        className="flex h-full w-full max-w-lg flex-col border-l border-[var(--border-subtle)] bg-[var(--bg-surface)]"
        style={{ boxShadow: 'var(--shadow-drawer)' }}
      >
        <div className="flex items-center justify-between border-b border-[var(--border-subtle)] px-5 py-4">
          <div>
            <h2 className="text-base font-semibold">多方案对比篮与基准锚点</h2>
            <p className="mt-0.5 text-xs text-[var(--text-muted)]">
              支持任意数量异构运行入篮；星标为全部 Δ% 的计算基准
            </p>
          </div>
          <button
            type="button"
            onClick={() => setBasketOpen(false)}
            className="rounded-md p-1.5 text-[var(--text-muted)] hover:bg-[var(--bg-surface-muted)]"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        {/* 搜索与引擎筛选 */}
        <div className="space-y-3 border-b border-[var(--border-subtle)] px-5 py-3.5">
          <div className="relative">
            <Search className="pointer-events-none absolute top-2.5 left-3 h-3.5 w-3.5 text-[var(--text-muted)]" />
            <input
              type="text"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="搜索情景 ID、Run ID 或引擎..."
              className="h-8 w-full rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] pr-3 pl-8 text-xs outline-none focus:border-[var(--accent-primary)]"
            />
          </div>

          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex flex-wrap gap-1">
              {backends.map((b) => (
                <button
                  key={b}
                  type="button"
                  onClick={() => setBackendFilter(b)}
                  className={`rounded-md px-2.5 py-1 text-[11px] font-medium ${
                    backendFilter === b
                      ? 'bg-[var(--accent-primary-soft)] text-[var(--accent-primary)]'
                      : 'bg-[var(--bg-surface-muted)] text-[var(--text-secondary)] hover:text-[var(--text-primary)]'
                  }`}
                >
                  {b === 'ALL' ? '全部引擎' : b}
                </button>
              ))}
            </div>

            <div className="flex gap-2 text-xs">
              <button
                type="button"
                onClick={() => setSelectedRunIds(filteredRuns.map((r) => r.run_id))}
                className="text-[var(--accent-primary)] hover:underline"
              >
                全选当前 ({filteredRuns.length})
              </button>
              <button
                type="button"
                onClick={() => {
                  const first = benchmarkRunId ?? runs[0]?.run_id
                  if (first) setSelectedRunIds([first])
                }}
                className="text-[var(--text-muted)] hover:underline"
              >
                仅留基准
              </button>
            </div>
          </div>
        </div>

        {/* 运行列表 */}
        <div className="flex-1 space-y-2 overflow-y-auto p-4">
          {filteredRuns.map((r) => {
            const selected = selectedRunIds.includes(r.run_id)
            const isBench = benchmarkRunId === r.run_id
            return (
              <div
                key={r.run_id}
                className={`rounded-lg border p-3 transition-colors ${
                  selected
                    ? 'border-[var(--accent-primary)] bg-[var(--accent-primary-soft)]'
                    : 'border-[var(--border-subtle)] bg-[var(--bg-surface)]'
                }`}
              >
                <div className="flex items-start justify-between gap-2">
                  <button
                    type="button"
                    onClick={() => toggleRunInBasket(r.run_id)}
                    className="flex min-w-0 flex-1 items-start gap-2.5 text-left"
                  >
                    <span
                      className={`mt-0.5 flex h-4 w-4 shrink-0 items-center justify-center rounded border ${
                        selected
                          ? 'border-[var(--accent-primary)] bg-[var(--accent-primary)] text-white'
                          : 'border-[var(--border-strong)] bg-[var(--bg-surface)]'
                      }`}
                    >
                      {selected && <Check className="h-3 w-3" />}
                    </span>
                    <div className="min-w-0">
                      <div className="truncate text-sm font-medium">{r.scenario_id}</div>
                      <div className="mono mt-0.5 truncate text-[11px] text-[var(--text-muted)]">
                        {r.run_id}
                      </div>
                    </div>
                  </button>

                  <button
                    type="button"
                    onClick={() => setBenchmarkRunId(r.run_id)}
                    title={isBench ? '当前基准' : '设为基准（Δ% 分母）'}
                    className={`inline-flex shrink-0 items-center gap-1 rounded-md px-2 py-1 text-[11px] font-medium ${
                      isBench
                        ? 'bg-[var(--accent-primary)] text-white'
                        : 'border border-[var(--border-subtle)] bg-[var(--bg-surface)] text-[var(--text-secondary)] hover:border-[var(--accent-primary)]'
                    }`}
                  >
                    <Star className="h-3 w-3" />
                    {isBench ? '基准' : '设为基准'}
                  </button>
                </div>

                <div className="mt-2.5 flex flex-wrap items-center gap-1.5 text-[11px]">
                  <span className="mono rounded bg-[var(--bg-surface-muted)] px-1.5 py-0.5 font-medium text-[var(--text-secondary)]">
                    {r.backend}
                  </span>
                  <span className="rounded bg-[var(--bg-surface-muted)] px-1.5 py-0.5 text-[var(--text-muted)]">
                    域: {r.scope}
                  </span>
                  <span className="num rounded bg-[var(--bg-surface-muted)] px-1.5 py-0.5 text-[var(--text-secondary)]">
                    能力覆盖 {r.capabilities.length} 项
                  </span>
                  {r.parsed_files_count > 0 && (
                    <span className="num rounded bg-[var(--bg-surface-muted)] px-1.5 py-0.5 text-[var(--text-muted)]">
                      {r.parsed_files_count} 张导出表
                    </span>
                  )}
                </div>
              </div>
            )
          })}
        </div>
      </div>
    </div>
  )
}
