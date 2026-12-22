import { ChevronDown, ChevronRight, PanelLeftClose, PanelLeftOpen } from 'lucide-react'
import { useEffect, useMemo, useState } from 'react'
import type { TableSummaryItem, TablesSummaryResponse } from '../../api/types'
import {
  CAPABILITY_META,
  STUDIO_NAV_GROUPS,
  capabilityOf,
  type StudioNavGroup,
} from './studioNav'

interface StudioObjectTreeProps {
  summary: TablesSummaryResponse | undefined
  isLoading: boolean
  selectedTable: string
  onSelectTable: (tableName: string) => void
  viewMode: 'business' | 'engineering'
  /** 当前存在未保存草稿的表（用于「未保存」点） */
  dirtyTableName?: string | null
}

/** 左侧 6 组业务对象树：行数、4 级能力点、待回写/未保存点、纯分销自动折叠第 4 组。 */
export function StudioObjectTree({
  summary,
  isLoading,
  selectedTable,
  onSelectTable,
  viewMode,
  dirtyTableName,
}: StudioObjectTreeProps) {
  const [collapsed, setCollapsed] = useState(false)
  const [expanded, setExpanded] = useState<Record<string, boolean>>({})

  const entries = useMemo(() => {
    const map = new Map<string, TableSummaryItem>()
    for (const item of summary?.tables ?? []) map.set(item.table_name, item)
    return map
  }, [summary])

  const isPureDistribution = summary?.topology.is_pure_distribution ?? false

  // 纯分销工程默认折叠第 4 组「供应与制造」，制造工程自动展开
  useEffect(() => {
    setExpanded((prev) => {
      const next: Record<string, boolean> = {}
      for (const group of STUDIO_NAV_GROUPS) {
        next[group.id] = group.collapseWhenPureDistribution ? !isPureDistribution : true
      }
      return { ...prev, ...next }
    })
  }, [isPureDistribution])

  if (collapsed) {
    return (
      <aside className="flex w-9 shrink-0 flex-col items-center gap-2 border-r border-[var(--border-subtle)] bg-[var(--bg-surface)] py-2">
        <button
          type="button"
          onClick={() => setCollapsed(false)}
          title="展开业务对象树"
          className="rounded p-1 text-[var(--text-muted)] hover:bg-[var(--bg-surface-muted)] hover:text-[var(--text-primary)]"
        >
          <PanelLeftOpen className="h-4 w-4" />
        </button>
        <span className="text-[10px] text-[var(--text-muted)] [writing-mode:vertical-rl]">业务对象</span>
      </aside>
    )
  }

  const renderCount = (entry: TableSummaryItem | undefined) => {
    if (!entry) return <span className="text-[10px] text-[var(--text-muted)]">规划</span>
    if (!entry.db_editable) return <span className="text-[10px] text-[var(--text-muted)]">未入库</span>
    return <span className="num text-[10px] text-[var(--text-muted)]">{entry.row_count}</span>
  }

  const renderGroup = (group: StudioNavGroup) => {
    const isOpen = expanded[group.id] ?? true
    return (
      <div key={group.id} className="space-y-0.5">
        <button
          type="button"
          onClick={() => setExpanded((prev) => ({ ...prev, [group.id]: !isOpen }))}
          className="flex w-full items-center gap-1 rounded px-1.5 py-1 text-left text-[11px] font-semibold text-[var(--text-secondary)] hover:bg-[var(--bg-surface-muted)]"
        >
          {isOpen ? <ChevronDown className="h-3 w-3" /> : <ChevronRight className="h-3 w-3" />}
          <span className="truncate">{group.title}</span>
          {group.collapseWhenPureDistribution && isPureDistribution && (
            <span className="ml-auto text-[10px] font-normal text-[var(--text-muted)]">纯分销折叠</span>
          )}
        </button>
        {isOpen &&
          group.items.map((item) => {
            const entry = entries.get(item.tableName)
            const capability = capabilityOf(entry)
            const meta = CAPABILITY_META[capability]
            const active = selectedTable === item.tableName
            return (
              <div key={item.id} className="space-y-0.5">
                <button
                  type="button"
                  onClick={() => onSelectTable(item.tableName)}
                  title={`${item.label}｜${meta.short}：${meta.desc}`}
                  className={`flex w-full items-center justify-between gap-1 rounded-md px-2 py-1.5 text-left text-[12px] transition-colors ${
                    active
                      ? 'bg-[var(--accent-primary-soft)] font-medium text-[var(--accent-primary)]'
                      : 'text-[var(--text-secondary)] hover:bg-[var(--bg-surface-muted)] hover:text-[var(--text-primary)]'
                  }`}
                >
                  <span className="flex min-w-0 flex-col">
                    <span className="truncate">{item.label}</span>
                    {viewMode === 'engineering' && (
                      <span className="mono truncate text-[10px] text-[var(--text-muted)]">
                        {item.tableName}
                      </span>
                    )}
                  </span>
                  <span className="flex shrink-0 items-center gap-1">
                    {dirtyTableName === item.tableName && (
                      <span
                        title="有未保存草稿"
                        className="h-1.5 w-1.5 rounded-full bg-[var(--accent-primary)]"
                      />
                    )}
                    {entry?.csv_sync_pending ? (
                      <span
                        title={`CSV 回写失败待同步（第 ${entry.csv_sync_attempts} 次）${
                          entry.csv_sync_error ? `：${entry.csv_sync_error}` : ''
                        }`}
                        className="rounded bg-[var(--danger-soft)] px-1 text-[9px] font-medium text-[var(--danger)]"
                      >
                        回写失败
                      </span>
                    ) : entry?.locally_edited ? (
                      <span
                        title="工程库已改、案例 CSV 未回写"
                        className="rounded bg-[var(--warning-soft)] px-1 text-[9px] font-medium text-[var(--warning)]"
                      >
                        待回写
                      </span>
                    ) : null}
                    <span title={meta.short}>{meta.dot}</span>
                    {renderCount(entry)}
                  </span>
                </button>
                {item.legacyTables?.map((legacy) => {
                  const legacyEntry = entries.get(legacy.tableName)
                  const legacyMeta = CAPABILITY_META[capabilityOf(legacyEntry)]
                  return (
                    <button
                      key={legacy.tableName}
                      type="button"
                      onClick={() => onSelectTable(legacy.tableName)}
                      title={`${legacy.note}｜${legacyMeta.short}`}
                      className={`flex w-full items-center justify-between gap-1 rounded-md py-1 pl-5 pr-2 text-left text-[11px] text-[var(--text-muted)] transition-colors hover:bg-[var(--bg-surface-muted)] ${
                        selectedTable === legacy.tableName
                          ? 'bg-[var(--accent-primary-soft)] text-[var(--accent-primary)]'
                          : ''
                      }`}
                    >
                      <span className="truncate">
                        {legacy.note}
                        {viewMode === 'engineering' && (
                          <span className="mono ml-1 text-[10px]">{legacy.tableName}</span>
                        )}
                      </span>
                      <span className="flex shrink-0 items-center gap-1">
                        <span>{legacyMeta.dot}</span>
                        {renderCount(legacyEntry)}
                      </span>
                    </button>
                  )
                })}
                {item.plannedNotes?.map((planned) => (
                  <div
                    key={planned.tableName}
                    title={`${CAPABILITY_META.planned.desc}（${planned.tableName}）`}
                    className="flex items-center justify-between gap-1 rounded-md border border-dashed border-[var(--border-subtle)] px-2 py-1 pl-5 text-[11px] text-[var(--text-muted)]"
                  >
                    <span className="truncate">{planned.label}</span>
                    <span className="flex shrink-0 items-center gap-1">
                      <span>{CAPABILITY_META.planned.dot}</span>
                      <span className="text-[10px]">规划</span>
                    </span>
                  </div>
                ))}
              </div>
            )
          })}
      </div>
    )
  }

  return (
    <aside className="flex w-[210px] shrink-0 flex-col border-r border-[var(--border-subtle)] bg-[var(--bg-surface)]">
      <div className="flex items-center justify-between border-b border-[var(--border-subtle)] px-2 py-2">
        <div className="min-w-0">
          <div className="truncate text-[12px] font-semibold">业务对象</div>
          <div className="truncate text-[10px] text-[var(--text-muted)]">
            {isLoading
              ? '读取汇总中...'
              : summary
                ? `${summary.tables.filter((t) => t.db_editable).length} 张库表 · ${
                    summary.topology.is_pure_distribution ? '纯分销' : '制造'
                  } · ${summary.topology.workdays_per_week} 天/周`
                : '未选择工程或情景'}
          </div>
        </div>
        <button
          type="button"
          onClick={() => setCollapsed(true)}
          title="收起业务对象树"
          className="rounded p-1 text-[var(--text-muted)] hover:bg-[var(--bg-surface-muted)] hover:text-[var(--text-primary)]"
        >
          <PanelLeftClose className="h-4 w-4" />
        </button>
      </div>
      <div className="flex-1 space-y-2 overflow-y-auto p-1.5">{STUDIO_NAV_GROUPS.map(renderGroup)}</div>
      <div className="border-t border-[var(--border-subtle)] px-2 py-1.5 text-[10px] leading-relaxed text-[var(--text-muted)]">
        <span title={CAPABILITY_META.registry.desc}>🟢 规范覆盖</span> ·{' '}
        <span title={CAPABILITY_META.registered_pending.desc}>🔵 规范已登记 · 待入库接入</span> ·{' '}
        <span title={CAPABILITY_META.compat.desc}>⚪ 兼容编辑</span> ·{' '}
        <span title={CAPABILITY_META.planned.desc}>▫️ 规划扩展</span>
      </div>
    </aside>
  )
}
