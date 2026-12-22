import type { TableSummaryItem } from '../../api/types'
import { CAPABILITY_META, type StudioCapability } from './studioNav'

interface StudioPendingPanelProps {
  tableName: string
  label: string
  capability: StudioCapability
  entry?: TableSummaryItem
  viewMode: 'business' | 'engineering'
}

/** 未入库 / 规划扩展实体的只读状态说明面板（不建假表单、不接收编辑）。 */
export function StudioPendingPanel({
  tableName,
  label,
  capability,
  entry,
  viewMode,
}: StudioPendingPanelProps) {
  const meta = CAPABILITY_META[capability]
  const isRegisteredPending = capability === 'registered_pending'

  return (
    <div className="flex min-h-[240px] flex-col items-start justify-center gap-2 px-6 py-8">
      <div className="flex items-center gap-2">
        <span className="text-base">{meta.dot}</span>
        <span className="text-[13px] font-semibold">{label}</span>
        {viewMode === 'engineering' && (
          <span className="mono text-[11px] text-[var(--text-muted)]">{tableName}</span>
        )}
      </div>
      <div className="max-w-xl text-[12px] leading-relaxed text-[var(--text-secondary)]">
        {isRegisteredPending ? (
          viewMode === 'business' ? (
            <>
              该对象的规范字段与规则<b>已登记</b>，但本轮尚未建立库表，因此此处<b>只读展示状态</b>
              ，不接收编辑；库表接入排在后续批次。
            </>
          ) : (
            <>
              规范字段与规则已在 <span className="mono">engine/schema_registry.py</span> 登记，但本轮
              Slice A + B <b>全程零 DDL</b>，尚未建立库表，因此此处<b>只读展示状态</b>，不接收编辑。
              库表接入属 Slice C（Q8-A）范围。
            </>
          )
        ) : (
          <>
            该对象尚未登记规范字段且未入库，仅作<b>只读预览与排期提示</b>；本轮不建假表单、不接收编辑。
          </>
        )}
      </div>
      <div className="text-[11px] text-[var(--text-muted)]">
        能力分级：{meta.short}
        {viewMode === 'engineering' ? ` — ${meta.desc}` : ''}
      </div>
      {entry && viewMode === 'business' && (
        <div className="text-[11px] text-[var(--text-muted)]">
          状态：{isRegisteredPending ? '规范已登记 · 待入库接入' : '规划扩展 · 未入库'}｜本轮只读
        </div>
      )}
      {entry && viewMode === 'engineering' && (
        <div className="text-[11px] text-[var(--text-muted)]">
          汇总接口状态：in_registry={String(entry.in_registry)}｜db_editable=
          {String(entry.db_editable)}｜row_count={entry.row_count}
          {entry.csv_file ? `｜csv_file=${entry.csv_file}` : ''}
        </div>
      )}
    </div>
  )
}
