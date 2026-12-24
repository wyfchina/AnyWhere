import { X } from 'lucide-react'
import type { ComponentType } from 'react'
import { CAPABILITY_META, type StudioCapability } from './studioNav'
import {
  BomInspector,
  GenericRowInspector,
  InventoryInspector,
  LaneInspector,
  LineShiftInspector,
  OrderInspector,
  ProductInspector,
  ShiftTierInspector,
  SiteInspector,
  type InspectorProps,
} from './StudioTableInspectors'

interface StudioInspectorDrawerProps extends InspectorProps {
  open: boolean
  title: string
  subtitle?: string
  capability: StudioCapability
  onClose: () => void
}

/** 表 -> 条件抽屉实现映射（未单独实现的表走通用行详情）。 */
const INSPECTORS: Record<string, ComponentType<InspectorProps>> = {
  sites: SiteInspector,
  transport_lanes: LaneInspector,
  inventory_policies: InventoryInspector,
  bom: BomInspector,
  products: ProductInspector,
  demand_orders: OrderInspector,
  production_lines: LineShiftInspector,
  production_shift_tiers: ShiftTierInspector,
}

/** 右侧条件抽屉：按表滑出，按需展示字段、换算、跨表关联与前置警示。 */
export function StudioInspectorDrawer({
  open,
  title,
  subtitle,
  capability,
  onClose,
  ...inspectorProps
}: StudioInspectorDrawerProps) {
  if (!open) return null
  const Inspector = INSPECTORS[inspectorProps.tableName] ?? GenericRowInspector
  const meta = CAPABILITY_META[capability]

  return (
    <aside className="flex w-[360px] shrink-0 flex-col border-l border-[var(--border-subtle)] bg-[var(--bg-surface)]">
      <div className="flex items-start justify-between gap-2 border-b border-[var(--border-subtle)] px-3 py-2">
        <div className="min-w-0">
          <div className="truncate text-[12px] font-semibold">{title}</div>
          <div className="truncate text-[10px] text-[var(--text-muted)]">
            <span title={meta.desc}>{meta.dot}</span> {meta.short}
            {subtitle ? ` · ${subtitle}` : ''}
          </div>
        </div>
        <button
          type="button"
          onClick={onClose}
          title="关闭抽屉"
          className="rounded p-1 text-[var(--text-muted)] hover:bg-[var(--bg-surface-muted)] hover:text-[var(--text-primary)]"
        >
          <X className="h-4 w-4" />
        </button>
      </div>
      <div className="flex-1 space-y-2 overflow-y-auto p-3">
        {inspectorProps.row ? (
          <Inspector {...inspectorProps} />
        ) : (
          <div className="text-[11px] text-[var(--text-muted)]">在网格中选中一行后显示条件抽屉</div>
        )}
        {inspectorProps.viewMode === 'engineering' && inspectorProps.tableMeta && (
          <div className="mono border-t border-[var(--border-subtle)] pt-2 text-[10px] text-[var(--text-muted)]">
            规则来源：{inspectorProps.tableMeta.source}｜主键{' '}
            {inspectorProps.tableMeta.key_fields.join(' + ')}
          </div>
        )}
      </div>
      {!inspectorProps.editable && (
        <div className="border-t border-[var(--border-subtle)] px-3 py-1.5 text-[10px] text-[var(--text-muted)]">
          当前为只读态：进入编辑后可在此修改字段。
        </div>
      )}
    </aside>
  )
}
