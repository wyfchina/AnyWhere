import { ArrowRight, CheckCircle2, ShieldAlert } from 'lucide-react'
import type { RunGateStatus } from '../api/types'
import { useWorkspaceStore } from '../store/workspaceStore'

interface RunGateBarProps {
  /** 门禁判定结果；null 表示尚未取得（加载中或未选择工程 / 情景） */
  gate: RunGateStatus | null
  loading?: boolean
  className?: string
}

const REASON_TITLE: Record<string, string> = {
  OK: '输入版本已确认，可启动运行',
  VALIDATION_ERROR: '输入数据存在校验错误，运行已被阻断',
  CSV_SYNC_PENDING: '案例 CSV 待同步，运行已被阻断',
  NOT_CONFIRMED: '输入版本尚未确认，运行已被阻断',
  DATA_CHANGED: '输入数据在确认之后已被修改，运行已被阻断',
}

function formatTime(iso: string | null): string {
  if (!iso) return ''
  const date = new Date(iso)
  if (Number.isNaN(date.getTime())) return ''
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}`
}

/**
 * P3.3 运行前输入硬门禁状态条（NO/S&OP 与 DES 运行页共用）。
 * 未通过门禁时：显示中文阻断原因，并提供一键跳回数据工坊（出错单元格 / 待同步表 / 确认入口）。
 * 门禁为服务端硬阻断，界面不提供任何“强制运行 / 跳过门禁”开关。
 */
export function RunGateBar({ gate, loading, className }: RunGateBarProps) {
  const jumpToStudio = useWorkspaceStore((s) => s.jumpToStudio)
  const setActiveNav = useWorkspaceStore((s) => s.setActiveNav)
  const wrap = className ?? ''

  if (!gate) {
    return (
      <div
        className={`flex items-center gap-2 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface-muted)] px-3 py-2 text-xs text-[var(--text-muted)] ${wrap}`}
      >
        <ShieldAlert className="h-3.5 w-3.5" />
        {loading ? '正在检查运行门禁…' : '未选择工程或情景，暂无法判定运行门禁'}
      </div>
    )
  }

  if (gate.passed) {
    const at = formatTime(gate.confirmed_at)
    return (
      <div
        className={`flex flex-wrap items-center gap-2 rounded-lg border border-[var(--positive)]/40 bg-[var(--positive-soft)] px-3 py-2 text-xs text-[var(--positive)] ${wrap}`}
      >
        <CheckCircle2 className="h-3.5 w-3.5" />
        <span className="font-medium">{REASON_TITLE.OK}</span>
        {at ? <span className="text-[var(--text-muted)]">确认于 {at}</span> : null}
        {gate.warning_count > 0 ? (
          <span className="text-[var(--warning)]">· 警告 {gate.warning_count} 项（仅留痕，不阻断）</span>
        ) : null}
      </div>
    )
  }

  const errors = gate.report.issues.filter((issue) => issue.severity === 'ERROR')
  const firstError = errors[0] ?? null
  const pendingTable = gate.csv_sync_pending_tables[0] ?? null
  const title = REASON_TITLE[gate.reason_code] ?? `运行已被阻断（${gate.reason_code}）`

  let actionLabel = '前往数据工坊确认输入版本'
  let onAction = () => setActiveNav('studio')
  if (gate.reason_code === 'VALIDATION_ERROR' && firstError) {
    actionLabel = `跳回数据工坊定位出错单元格（${errors.length} 项）`
    onAction = () =>
      jumpToStudio({
        projectId: gate.project_id,
        scenarioId: gate.scenario_id,
        table: firstError.table,
        rowIndex: firstError.row_index,
        field: firstError.field,
        message: firstError.message,
        code: firstError.code,
      })
  } else if (gate.reason_code === 'CSV_SYNC_PENDING' && pendingTable) {
    actionLabel = `前往数据工坊重试回写（${gate.csv_sync_pending_tables.length} 张表）`
    onAction = () =>
      jumpToStudio({
        projectId: gate.project_id,
        scenarioId: gate.scenario_id,
        table: pendingTable,
        rowIndex: null,
        field: null,
        message: gate.message,
        code: gate.reason_code,
      })
  }

  return (
    <div
      className={`flex flex-wrap items-center gap-2 rounded-lg border border-[var(--warning)]/50 bg-[var(--warning-soft)] px-3 py-2 text-xs ${wrap}`}
    >
      <ShieldAlert className="h-3.5 w-3.5 shrink-0 text-[var(--warning)]" />
      <span className="font-medium text-[var(--text-primary)]">{title}</span>
      <span className="text-[var(--text-secondary)]">{gate.message}</span>
      <button
        type="button"
        onClick={onAction}
        className="ml-auto inline-flex items-center gap-1 rounded border border-[var(--warning)]/60 px-2 py-0.5 text-[11px] font-medium text-[var(--warning)] hover:bg-[var(--warning-soft)]"
      >
        {actionLabel}
        <ArrowRight className="h-3 w-3" />
      </button>
    </div>
  )
}
