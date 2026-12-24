import { Copy, Trash2 } from 'lucide-react'
import { useEffect, useMemo, useRef } from 'react'
import type {
  ReferenceItem,
  TableColumnSchema,
  TableMeta,
  ValidationIssue,
} from '../../api/types'
import { ReferenceCombobox } from './ReferenceCombobox'
import { resolveVisibleColumns } from './studioNav'
import { formatIssue, boolToken, isBlockPaste, isColumnRequired } from './studioUtils'

interface StudioDataGridProps {
  tableName: string
  columns: string[]
  schema: TableColumnSchema[]
  tableMeta: TableMeta | null
  /** 当前展示行：编辑态为草稿，读态为分页数据 */
  rows: Array<Record<string, unknown>>
  /** rows[i] 对应的原始行号（筛选 / 分页时传入），缺省按位置 0..n-1 */
  rowIndices?: number[]
  /** 编辑态下用于脏标记的原始行 */
  originalRows?: Array<Record<string, unknown>>
  editMode: boolean
  viewMode: 'business' | 'engineering'
  columnMode: 'core' | 'all'
  referenceItems: Record<string, ReferenceItem[]>
  referenceOptions: Record<string, string[]>
  /** `${rowIndex}|${field}` -> 问题列表 */
  cellIssues: Map<string, ValidationIssue[]>
  /** rowIndex -> 行级问题 */
  rowIssues: Map<number, ValidationIssue[]>
  focusedCell: { rowIndex: number; field: string } | null
  selectedRowIndex: number | null
  onCellChange: (rowIndex: number, field: string, next: string) => void
  onCopyRow?: (rowIndex: number) => void
  onDeleteRow?: (rowIndex: number) => void
  onSelectRow?: (rowIndex: number) => void
  /** 单元格级多格粘贴；返回 true 表示已处理 */
  onPasteBlock?: (rowIndex: number, field: string, text: string) => boolean
}

/**
 * 操作列实际渲染宽度 = 两个图标按钮（14px 图标 + p-1 各 8px → 22px）× 2
 * + gap-1（4px）+ 单元格左右内边距 px-2（16px）= 64px。
 * 该常量同时用于冻结列的 sticky 偏移计算，必须与实际列宽一致，
 * 否则横向滚动时第 1 个冻结列会压住操作列右侧 8px（2026-12-22 探针实测并修复）。
 */
const OP_WIDTH = 64
const FROZEN_WIDTH = 150

/** 增强主网格：左冻结列、精简/全列切换、业务/工程双视角、单元格三态提示与快捷粘贴。 */
export function StudioDataGrid({
  tableName,
  columns,
  schema,
  tableMeta,
  rows,
  rowIndices,
  originalRows,
  editMode,
  viewMode,
  columnMode,
  referenceItems,
  referenceOptions,
  cellIssues,
  rowIssues,
  focusedCell,
  selectedRowIndex,
  onCellChange,
  onCopyRow,
  onDeleteRow,
  onSelectRow,
  onPasteBlock,
}: StudioDataGridProps) {
  const containerRef = useRef<HTMLDivElement>(null)
  const schemaByName = useMemo(() => new Map(schema.map((s) => [s.name, s])), [schema])
  const labelByValue = useMemo(() => {
    const map = new Map<string, Record<string, string>>()
    for (const [field, items] of Object.entries(referenceItems)) {
      const inner = new Map<string, string>()
      for (const item of items) inner.set(item.value, item.label)
      map.set(field, Object.fromEntries(inner))
    }
    return map
  }, [referenceItems])

  const { visible: visibleColumns, frozen: frozenColumns } = useMemo(
    () => resolveVisibleColumns(tableName, columns, columnMode),
    [tableName, columns, columnMode],
  )
  const indexOfRow = (rIdx: number) => rowIndices?.[rIdx] ?? rIdx

  const frozenOffset = (col: string): number | null => {
    const idx = frozenColumns.indexOf(col)
    if (idx < 0 || !visibleColumns.includes(col)) return null
    return OP_WIDTH + idx * FROZEN_WIDTH
  }

  // 校验跳转：滚动到目标单元格并聚焦。
  // 只读态单元格没有输入框，而跳转常发生在「自动进入编辑态」之前；因此在编辑态切换时再试一次，
  // 并用 ref 记录「已聚焦到输入框」，避免后续重渲染反复抢焦点。
  const focusAppliedRef = useRef<{
    cell: { rowIndex: number; field: string }
    hasInput: boolean
  } | null>(null)
  useEffect(() => {
    if (!focusedCell) {
      focusAppliedRef.current = null
      return
    }
    const applied = focusAppliedRef.current
    if (applied && applied.cell === focusedCell && applied.hasInput) return
    const cell = containerRef.current?.querySelector<HTMLElement>(
      `[data-cell="${focusedCell.rowIndex}|${focusedCell.field}"]`,
    )
    if (!cell) return
    cell.scrollIntoView({ block: 'center', inline: 'center', behavior: 'smooth' })
    const input = cell.querySelector<HTMLElement>('input,select')
    input?.focus()
    focusAppliedRef.current = { cell: focusedCell, hasInput: Boolean(input) }
  }, [focusedCell, editMode])

  const renderHeader = (col: string) => {
    const meta = schemaByName.get(col)
    const required = isColumnRequired(meta)
    const offset = frozenOffset(col)
    const isFrozen = offset !== null
    const unitText = meta?.unit ? `（${meta.unit}）` : ''
    // 业务视角：表头主行只出中文业务名 + 单位 + 必填/主键，规范英文列名收进悬浮 tooltip（规格 §2）
    const headerTitle = [meta?.display_name, col, meta?.description].filter(Boolean).join('｜')
    const stickyStyle = isFrozen
      ? { position: 'sticky' as const, left: offset, width: FROZEN_WIDTH, minWidth: FROZEN_WIDTH, zIndex: 20 }
      : undefined
    return (
      <th
        key={col}
        style={stickyStyle}
        className={`whitespace-nowrap border-b border-[var(--border-subtle)] bg-[var(--bg-surface-muted)] px-2 py-2 text-left font-semibold text-[var(--text-secondary)] ${
          isFrozen ? 'shadow-[1px_0_0_var(--border-subtle)]' : ''
        }`}
        title={headerTitle || undefined}
      >
        <div className="flex items-center gap-1">
          <span>{viewMode === 'business' ? `${meta?.display_name ?? col}${unitText}` : col}</span>
          {required && (
            <span className="text-[var(--danger)]" title="必填字段">
              *
            </span>
          )}
          {meta?.key && (
            <span className="rounded bg-[var(--accent-primary-soft)] px-1 text-[10px] font-medium text-[var(--accent-primary)]">
              主键
            </span>
          )}
        </div>
        {viewMode === 'engineering' && (
          <div className="text-[10px] font-normal text-[var(--text-muted)]">
            {meta?.display_name ?? ''}
            {unitText}
          </div>
        )}
      </th>
    )
  }

  return (
    <div ref={containerRef} className="max-h-[540px] overflow-auto">
      <table className="w-full border-collapse text-xs">
        <thead className="sticky top-0 z-10">
          <tr>
            {editMode && (
              <th
                style={{
                  position: 'sticky',
                  left: 0,
                  width: OP_WIDTH,
                  minWidth: OP_WIDTH,
                  zIndex: 20,
                }}
                className="border-b border-[var(--border-subtle)] bg-[var(--bg-surface-muted)] px-2 py-2 text-center font-semibold text-[var(--text-secondary)]"
              >
                操作
              </th>
            )}
            {visibleColumns.map(renderHeader)}
          </tr>
        </thead>
        <tbody className="divide-y divide-[var(--border-subtle)]">
          {rows.map((row, rIdx) => {
            const origIdx = indexOfRow(rIdx)
            const orig = originalRows?.[origIdx]
            const rowLevelIssues = rowIssues.get(origIdx) ?? []
            const selected = selectedRowIndex === origIdx
            return (
              <tr
                key={origIdx}
                onClick={() => onSelectRow?.(origIdx)}
                className={`hover:bg-[var(--bg-surface-hover)] ${
                  selected ? 'bg-[var(--accent-primary-soft)]/40' : ''
                }`}
              >
                {editMode && (
                  <td
                    style={{
                      position: 'sticky',
                      left: 0,
                      width: OP_WIDTH,
                      minWidth: OP_WIDTH,
                      zIndex: 5,
                    }}
                    className="whitespace-nowrap bg-[var(--bg-surface)] px-2 py-1 text-center shadow-[1px_0_0_var(--border-subtle)]"
                  >
                    <div className="inline-flex items-center gap-1">
                      <button
                        type="button"
                        title="复制该行"
                        onClick={(e) => {
                          e.stopPropagation()
                          onCopyRow?.(origIdx)
                        }}
                        className="rounded p-1 text-[var(--text-muted)] hover:bg-[var(--bg-surface-muted)] hover:text-[var(--text-primary)]"
                      >
                        <Copy className="h-3.5 w-3.5" />
                      </button>
                      <button
                        type="button"
                        title="删除该行"
                        onClick={(e) => {
                          e.stopPropagation()
                          onDeleteRow?.(origIdx)
                        }}
                        className="rounded p-1 text-[var(--text-muted)] hover:bg-[var(--danger-soft)] hover:text-[var(--danger)]"
                      >
                        <Trash2 className="h-3.5 w-3.5" />
                      </button>
                      {rowLevelIssues.length > 0 && (
                        <span
                          title={rowLevelIssues.map(formatIssue).join('\n')}
                          className="rounded bg-[var(--danger-soft)] px-1 text-[10px] font-medium text-[var(--danger)]"
                        >
                          行问题 {rowLevelIssues.length}
                        </span>
                      )}
                    </div>
                  </td>
                )}
                {visibleColumns.map((col) => {
                  const meta = schemaByName.get(col)
                  const v = row[col]
                  const strVal = v === null || v === undefined ? '' : String(v)
                  const origStr =
                    orig && orig[col] !== null && orig[col] !== undefined ? String(orig[col]) : ''
                  const dirty = editMode && (!orig || strVal !== origStr)
                  const required = isColumnRequired(meta)
                  const issues = cellIssues.get(`${origIdx}|${col}`) ?? []
                  const hasError = issues.some((i) => i.severity === 'ERROR')
                  const hasWarning = !hasError && issues.some((i) => i.severity === 'WARNING')
                  const issueTitle = issues
                    .map((i) => `[${i.code}] ${i.message}${i.hint ? `（${i.hint}）` : ''}`)
                    .join('\n')
                  const readOnly = meta?.editable === false
                  const enumOptions = meta?.enum ?? null
                  const refItems: ReferenceItem[] | null = meta?.references
                    ? (referenceItems[col] ??
                      (referenceOptions[col] ?? []).map((code) => ({
                        value: code,
                        label: code,
                        badge: null,
                      })))
                    : null
                  const offset = frozenOffset(col)
                  const isFrozen = offset !== null
                  const focused =
                    focusedCell?.rowIndex === origIdx && focusedCell?.field === col
                  const borderCls = hasError
                    ? 'border-[var(--danger)] bg-[var(--danger-soft)]/40'
                    : hasWarning
                      ? 'border-[var(--warning)] bg-[var(--warning-soft)]/40'
                      : dirty
                        ? 'border-[var(--accent-primary)]/60 bg-[var(--accent-primary-soft)]/35'
                        : 'border-[var(--border-subtle)] bg-[var(--bg-canvas)]'
                  const cellStyle = isFrozen
                    ? {
                        position: 'sticky' as const,
                        left: offset,
                        width: FROZEN_WIDTH,
                        minWidth: FROZEN_WIDTH,
                        zIndex: 5,
                      }
                    : undefined
                  const cellTitle = issueTitle || meta?.description || undefined

                  if (!editMode) {
                    const label = labelByValue.get(col)?.[strVal]
                    const boolShown = meta?.dtype === 'bool' ? boolToken(v) : null
                    const shown =
                      viewMode !== 'business'
                        ? strVal
                        : boolShown !== null
                          ? boolShown === 'true'
                            ? '是'
                            : '否'
                          : label
                            ? `${label} (${strVal})`
                            : strVal
                    return (
                      <td
                        key={col}
                        style={cellStyle}
                        className={`max-w-[240px] truncate px-3 py-2 ${
                          typeof v === 'number' ? 'num text-right' : ''
                        } ${isFrozen ? 'bg-[var(--bg-surface)] shadow-[1px_0_0_var(--border-subtle)]' : ''} ${
                          focused ? 'ring-2 ring-[var(--accent-primary)]' : ''
                        }`}
                        title={v === null || v === undefined ? '' : String(v)}
                        data-cell={`${origIdx}|${col}`}
                      >
                        {v === null || v === undefined ? (
                          <span className="text-[var(--text-muted)]">-</span>
                        ) : (
                          shown
                        )}
                      </td>
                    )
                  }

                  return (
                    <td
                      key={col}
                      style={cellStyle}
                      className={`px-1.5 py-1 align-top ${
                        isFrozen ? 'bg-[var(--bg-surface)] shadow-[1px_0_0_var(--border-subtle)]' : ''
                      } ${focused ? 'ring-2 ring-[var(--accent-primary)]' : ''}`}
                      data-cell={`${origIdx}|${col}`}
                    >
                      {enumOptions && enumOptions.length > 0 ? (
                        <select
                          value={strVal}
                          disabled={readOnly}
                          onChange={(e) => onCellChange(origIdx, col, e.target.value)}
                          title={cellTitle}
                          className={`h-7 min-w-[100px] w-full rounded border px-2 text-xs outline-none focus:border-[var(--accent-primary)] ${borderCls}`}
                        >
                          {!required && <option value="">（空）</option>}
                          {enumOptions.map((opt) => (
                            <option key={opt} value={opt}>
                              {opt}
                            </option>
                          ))}
                          {strVal !== '' && !enumOptions.includes(strVal) && (
                            <option value={strVal}>{strVal}（不在枚举内）</option>
                          )}
                        </select>
                      ) : meta?.dtype === 'bool' ? (
                        <select
                          value={boolToken(v) ?? strVal}
                          disabled={readOnly}
                          onChange={(e) => onCellChange(origIdx, col, e.target.value)}
                          title={cellTitle}
                          className={`h-7 min-w-[100px] w-full rounded border px-2 text-xs outline-none focus:border-[var(--accent-primary)] ${borderCls}`}
                        >
                          {!required && <option value="">（空）</option>}
                          <option value="true">是</option>
                          <option value="false">否</option>
                          {strVal !== '' && boolToken(v) === null && (
                            <option value={strVal}>{strVal}（非布尔值）</option>
                          )}
                        </select>
                      ) : refItems && refItems.length > 0 ? (
                        <ReferenceCombobox
                          value={strVal}
                          items={refItems}
                          disabled={readOnly}
                          viewMode={viewMode}
                          borderClassName={borderCls}
                          title={cellTitle}
                          onChange={(next) => onCellChange(origIdx, col, next)}
                        />
                      ) : (
                        <input
                          type="text"
                          value={strVal}
                          readOnly={readOnly}
                          onChange={(e) => onCellChange(origIdx, col, e.target.value)}
                          onPaste={(e) => {
                            const text = e.clipboardData.getData('text')
                            if (!onPasteBlock || !isBlockPaste(text)) return
                            if (onPasteBlock(origIdx, col, text)) e.preventDefault()
                          }}
                          title={cellTitle}
                          className={`h-7 min-w-[100px] w-full rounded border px-2 text-xs outline-none focus:border-[var(--accent-primary)] ${borderCls} ${
                            readOnly ? 'cursor-not-allowed opacity-60' : ''
                          }`}
                        />
                      )}
                      {issues.length > 0 && (
                        <div
                          className={`mt-0.5 text-[10px] leading-tight ${
                            hasError
                              ? 'text-[var(--danger)]'
                              : hasWarning
                                ? 'text-[var(--warning)]'
                                : 'text-[var(--text-muted)]'
                          }`}
                        >
                          {viewMode === 'engineering' ? `${issues[0].code}：` : ''}
                          {issues[0].message}
                          {issues.length > 1 ? `（+${issues.length - 1}）` : ''}
                        </div>
                      )}
                    </td>
                  )
                })}
              </tr>
            )
          })}
        </tbody>
      </table>
      {tableMeta && viewMode === 'engineering' && (
        <div className="border-t border-[var(--border-subtle)] px-3 py-1.5 text-[10px] text-[var(--text-muted)]">
          规则来源：{tableMeta.source}｜主键 {tableMeta.key_fields.join(' + ')}
        </div>
      )}
    </div>
  )
}
