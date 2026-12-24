import { AlertTriangle, CheckCircle2, ChevronDown, ChevronUp, RefreshCw, ShieldAlert, ShieldCheck, XCircle } from 'lucide-react'
import { useMemo, useState } from 'react'
import type { InputValidationReport, RunGateStatus, ValidationIssue } from '../../api/types'
import { formatIssue } from './studioUtils'

interface StudioValidationBarProps {
  editMode: boolean
  dirtyRowCount: number
  totalRows: number
  /** 工程库已改、案例 CSV 未回写（持久化口径） */
  locallyEdited: boolean
  /** Slice C2：CSV 回写失败待同步（持久化状态，跨进程/交接可见） */
  csvSyncPending: boolean
  csvSyncError: string | null
  /** Slice C2：累计失败次数与最近一次尝试时间 */
  csvSyncAttempts: number
  csvSyncLastAttemptAt: string | null
  /** 有本地草稿改动时重试 = 保存并回写；否则从工程库重新回写 */
  hasDraftChanges: boolean
  retrying: boolean
  canRetry: boolean
  report: InputValidationReport | null
  currentTable: string
  viewMode: 'business' | 'engineering'
  /** 业务视角下用于替换规范列名 / 表名的中文名映射（工程视角直出规范名） */
  fieldLabels: Record<string, string>
  tableLabels: Record<string, string>
  onJumpToIssue: (issue: ValidationIssue) => void
  onRetryCsvSync: () => void
  /** P3.3：运行前输入硬门禁状态（null = 尚未取得） */
  runGate: RunGateStatus | null
  /** P3.3：正在提交「确认输入版本」 */
  confirming: boolean
  onConfirmInputs: () => void
}

const SEVERITY_ORDER = ['ERROR', 'WARNING', 'INFO'] as const

const SEVERITY_LABEL: Record<string, { label: string; cls: string }> = {
  ERROR: { label: '错误', cls: 'text-[var(--danger)]' },
  WARNING: { label: '警告', cls: 'text-[var(--warning)]' },
  INFO: { label: '提示', cls: 'text-[var(--text-muted)]' },
}

/** P3.3：门禁未通过时的中文状态（按阻断原因）。 */
const GATE_REASON_LABEL: Record<string, string> = {
  NOT_CONFIRMED: '尚未确认输入版本',
  DATA_CHANGED: '数据已修改，需重新确认',
  VALIDATION_ERROR: '存在校验错误，无法确认',
  CSV_SYNC_PENDING: 'CSV 待同步，无法确认',
}

/** 最近一次尝试时间（本地时区，MM-DD HH:mm）；非法或缺失时返回空串。 */
function formatAttemptTime(iso: string | null): string {
  if (!iso) return ''
  const date = new Date(iso)
  if (Number.isNaN(date.getTime())) return ''
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}`
}

/** 底部状态条 + 可展开分级报错面板（点击报错跨表 / 滚行 / 高亮定位单元格）。 */
export function StudioValidationBar({
  editMode,
  dirtyRowCount,
  totalRows,
  locallyEdited,
  csvSyncPending,
  csvSyncError,
  csvSyncAttempts,
  csvSyncLastAttemptAt,
  hasDraftChanges,
  retrying,
  canRetry,
  report,
  currentTable,
  viewMode,
  fieldLabels,
  tableLabels,
  onJumpToIssue,
  onRetryCsvSync,
  runGate,
  confirming,
  onConfirmInputs,
}: StudioValidationBarProps) {
  const [expanded, setExpanded] = useState(false)
  const [showTech, setShowTech] = useState(false)

  // P3.3：确认按钮的可点击条件（服务端仍会二次判定，这里只做前置提示）
  const gateBlocksConfirm =
    runGate?.reason_code === 'VALIDATION_ERROR' || runGate?.reason_code === 'CSV_SYNC_PENDING'
  const confirmDisabled = !runGate || hasDraftChanges || gateBlocksConfirm
  const confirmTitle = !runGate
    ? '门禁状态加载中'
    : hasDraftChanges
      ? '有未保存草稿：请先保存入库后再确认输入版本'
      : runGate.reason_code === 'VALIDATION_ERROR'
        ? '存在校验错误：修复出错单元格后才能确认'
        : runGate.reason_code === 'CSV_SYNC_PENDING'
          ? '案例 CSV 待同步：请先重试回写'
          : '确认当前输入数据版本；确认后任何求解 / 仿真入口才允许启动'

  // 业务视角不出规范英文列名 / 表名（规格 §2）；工程视角直出规范名与错误码
  const fieldText = (issue: ValidationIssue) => {
    if (!issue.field) return ''
    return viewMode === 'business' ? (fieldLabels[issue.field] ?? '') : issue.field
  }
  const tableText = (table: string) =>
    viewMode === 'business' ? (tableLabels[table] ?? '其他对象') : table

  const issues = report?.issues ?? []
  const counts = useMemo(() => {
    const map: Record<string, number> = { ERROR: 0, WARNING: 0, INFO: 0 }
    for (const issue of issues) map[issue.severity] = (map[issue.severity] ?? 0) + 1
    return map
  }, [issues])

  const grouped = useMemo(() => {
    const bySeverity: Record<string, ValidationIssue[]> = { ERROR: [], WARNING: [], INFO: [] }
    for (const issue of issues) (bySeverity[issue.severity] ??= []).push(issue)
    return bySeverity
  }, [issues])

  const hasIssues = issues.length > 0

  return (
    <div className="border-t border-[var(--border-subtle)] bg-[var(--bg-surface)]">
      <div className="flex flex-wrap items-center gap-3 px-3 py-2 text-[11px]">
        <span className="text-[var(--text-muted)]">
          {editMode ? `草稿 ${totalRows} 行` : `共 ${totalRows} 行`}
          {dirtyRowCount > 0 && (
            <span className="ml-1 text-[var(--accent-primary)]">· 未保存改动 {dirtyRowCount} 行</span>
          )}
        </span>

        <span className="h-3 w-px bg-[var(--border-subtle)]" />

        {csvSyncPending ? (
          <span className="flex flex-wrap items-center gap-1.5 text-[var(--warning)]">
            <AlertTriangle className="h-3.5 w-3.5" />
            工程库已保存，CSV 待同步
            {csvSyncError ? <span className="text-[var(--text-muted)]">（{csvSyncError}）</span> : null}
            {csvSyncAttempts > 0 && (
              <span className="text-[var(--text-muted)]">
                · 第 {csvSyncAttempts} 次失败
                {formatAttemptTime(csvSyncLastAttemptAt)
                  ? ` · 最近尝试 ${formatAttemptTime(csvSyncLastAttemptAt)}`
                  : ''}
              </span>
            )}
          </span>
        ) : locallyEdited ? (
          <span className="flex flex-wrap items-center gap-1.5 text-[var(--warning)]">
            <AlertTriangle className="h-3.5 w-3.5" />
            仅库内修改（待回写 CSV）
          </span>
        ) : (
          <span className="flex items-center gap-1 text-[var(--text-muted)]">
            <CheckCircle2 className="h-3.5 w-3.5 text-[var(--success)]" />
            已同步
          </span>
        )}

        {(csvSyncPending || locallyEdited) && (
          <button
            type="button"
            disabled={!canRetry || retrying}
            onClick={onRetryCsvSync}
            title={
              canRetry
                ? hasDraftChanges
                  ? '以当前草稿重新提交并回写案例 CSV'
                  : '从工程库当前数据重新回写案例 CSV（不改动工程库）'
                : '该实体未入库，无法回写 CSV'
            }
            className="inline-flex items-center gap-1 rounded border border-[var(--warning)]/50 px-2 py-0.5 text-[11px] text-[var(--warning)] hover:bg-[var(--warning-soft)] disabled:cursor-not-allowed disabled:opacity-50"
          >
            <RefreshCw className={`h-3 w-3 ${retrying ? 'animate-spin' : ''}`} />
            {retrying
              ? '重试中...'
              : hasDraftChanges
                ? '保存并回写 CSV'
                : '从工程库重试回写'}
          </button>
        )}

        <span className="ml-auto flex items-center gap-2">
          {runGate?.passed ? (
            <span className="flex items-center gap-1 text-[var(--positive)]">
              <CheckCircle2 className="h-3.5 w-3.5" />
              输入版本已确认
              {formatAttemptTime(runGate.confirmed_at)
                ? `（${formatAttemptTime(runGate.confirmed_at)}）`
                : ''}
            </span>
          ) : (
            <span className="flex items-center gap-1 text-[var(--warning)]">
              <ShieldAlert className="h-3.5 w-3.5" />
              {runGate ? (GATE_REASON_LABEL[runGate.reason_code] ?? '待确认输入版本') : '门禁状态加载中…'}
            </span>
          )}
          {runGate && !runGate.passed && (
            <button
              type="button"
              disabled={confirmDisabled || confirming}
              onClick={onConfirmInputs}
              title={confirmTitle}
              className="inline-flex items-center gap-1 rounded border border-[var(--accent-primary)]/60 px-2 py-0.5 text-[11px] font-medium text-[var(--accent-primary)] hover:bg-[var(--accent-primary-soft)] disabled:cursor-not-allowed disabled:opacity-50"
            >
              <ShieldCheck className="h-3 w-3" />
              {confirming
                ? '确认中…'
                : runGate.reason_code === 'DATA_CHANGED'
                  ? '重新确认输入版本'
                  : '确认输入版本'}
            </button>
          )}
          {hasIssues ? (
            <span className="flex items-center gap-2">
              <span className="text-[var(--danger)]">错误 {counts.ERROR}</span>
              <span className="text-[var(--warning)]">警告 {counts.WARNING}</span>
              <span className="text-[var(--text-muted)]">提示 {counts.INFO}</span>
            </span>
          ) : (
            <span className="text-[var(--text-muted)]">暂无校验结果</span>
          )}
          <button
            type="button"
            onClick={() => setExpanded((v) => !v)}
            disabled={!hasIssues}
            className="inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-[var(--text-secondary)] hover:bg-[var(--bg-surface-muted)] disabled:cursor-not-allowed disabled:opacity-40"
          >
            {expanded ? <ChevronDown className="h-3.5 w-3.5" /> : <ChevronUp className="h-3.5 w-3.5" />}
            {expanded ? '收起' : '查看'}
          </button>
        </span>
      </div>

      {expanded && hasIssues && (
        <div className="max-h-[260px] space-y-2 overflow-y-auto border-t border-[var(--border-subtle)] px-3 py-2">
          <div className="flex items-center justify-between text-[10px] text-[var(--text-muted)]">
            <span>
              {report?.blocking
                ? '存在错误：保存已被服务端阻断，未写库'
                : '警告与提示不阻断保存，但必须留痕'}
            </span>
            <button
              type="button"
              onClick={() => setShowTech((v) => !v)}
              className="underline hover:text-[var(--text-primary)]"
            >
              {showTech ? '隐藏技术细节' : '查看技术细节'}
            </button>
          </div>
          {SEVERITY_ORDER.map((severity) => {
            const list = grouped[severity] ?? []
            if (list.length === 0) return null
            const meta = SEVERITY_LABEL[severity]
            return (
              <div key={severity} className="space-y-1">
                <div className={`text-[11px] font-semibold ${meta.cls}`}>
                  {meta.label}（{list.length}）
                </div>
                {list.map((issue, idx) => (
                  <button
                    key={`${severity}-${idx}`}
                    type="button"
                    onClick={() => onJumpToIssue(issue)}
                    className="flex w-full items-start gap-1.5 rounded px-1.5 py-1 text-left text-[11px] hover:bg-[var(--bg-surface-muted)]"
                  >
                    {severity === 'ERROR' ? (
                      <XCircle className="mt-0.5 h-3.5 w-3.5 shrink-0 text-[var(--danger)]" />
                    ) : severity === 'WARNING' ? (
                      <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0 text-[var(--warning)]" />
                    ) : (
                      <span className="mt-1 h-2 w-2 shrink-0 rounded-full bg-[var(--text-muted)]" />
                    )}
                    <span className="min-w-0">
                      <span className="block break-words">{issue.message}</span>
                      {issue.hint && (
                        <span className="block text-[10px] text-[var(--text-muted)]">
                          建议：{issue.hint}
                        </span>
                      )}
                      <span className="block text-[10px] text-[var(--text-muted)]">
                        {issue.table !== currentTable ? `跨表：${tableText(issue.table)} · ` : ''}
                        {issue.row_index !== null ? `第 ${issue.row_index + 1} 行` : '表级问题'}
                        {fieldText(issue) ? ` · ${fieldText(issue)}` : ''}
                        {showTech ? ` · ${formatIssue(issue)}` : ''}
                      </span>
                    </span>
                  </button>
                ))}
              </div>
            )
          })}
        </div>
      )}
    </div>
  )
}
