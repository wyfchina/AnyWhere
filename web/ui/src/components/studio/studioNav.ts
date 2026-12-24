import type { TableSummaryItem } from '../../api/types'

/** 能力分级（必须如实展示，不得混淆）。 */
export type StudioCapability = 'registry' | 'registered_pending' | 'compat' | 'planned'

export interface StudioSubTab {
  label: string
  tableName: string
  /** 规划扩展：未登记规范字段且未入库，仅只读提示，不建假表单 */
  planned?: boolean
}

export interface StudioNavItem {
  id: string
  label: string
  /** 点击后默认选中的底层表 */
  tableName: string
  subTabs?: StudioSubTab[]
  /** 折叠保留的旧格式兼容表 */
  legacyTables?: Array<{ tableName: string; note: string }>
  /** 规划扩展提示（虚线展示，不可进入编辑） */
  plannedNotes?: Array<{ tableName: string; label: string }>
}

export interface StudioNavGroup {
  id: string
  title: string
  items: StudioNavItem[]
  /** 纯分销工程默认折叠 */
  collapseWhenPureDistribution?: boolean
}

/** 6 组 13 项业务对象导航（业务名用于业务视角，底层表名仅在工程视角展示）。 */
export const STUDIO_NAV_GROUPS: StudioNavGroup[] = [
  {
    id: 'network',
    title: '1. 网络与地理',
    items: [
      { id: 'sites', label: '站点与设施', tableName: 'sites' },
      { id: 'transport_lanes', label: '运输通道与运价', tableName: 'transport_lanes' },
    ],
  },
  {
    id: 'product_demand',
    title: '2. 产品与需求',
    items: [
      { id: 'products', label: '产品与包装计量', tableName: 'products' },
      {
        id: 'demand_orders',
        label: '客户订单与需求',
        tableName: 'demand_orders',
        subTabs: [
          { label: '客户订单事件（可编辑）', tableName: 'demand_orders' },
          { label: '18月滚动预测（只读/规划）', tableName: 'monthly_demand_plan', planned: true },
        ],
      },
    ],
  },
  {
    id: 'inventory_sourcing',
    title: '3. 库存与寻源',
    items: [
      { id: 'inventory_policies', label: '库存补货策略', tableName: 'inventory_policies' },
      {
        id: 'distribution_edges',
        label: '供货与分拨路由',
        tableName: 'distribution_edges',
        legacyTables: [{ tableName: 'sourcing_rules', note: '旧格式兼容' }],
      },
    ],
  },
  {
    id: 'supply_manufacturing',
    title: '4. 供应与制造',
    collapseWhenPureDistribution: true,
    items: [
      { id: 'bom', label: 'BOM 物料清单', tableName: 'bom' },
      {
        id: 'supply_edges',
        label: '供应能力与报价',
        tableName: 'supply_edges',
        legacyTables: [{ tableName: 'supplier_catalog', note: '旧格式兼容' }],
      },
      {
        id: 'production',
        label: '产线、加工与换型',
        tableName: 'production_lines',
        subTabs: [
          { label: '产线资源', tableName: 'production_lines' },
          { label: '制造资质边', tableName: 'manufacturing_edges' },
          { label: 'SKU×SKU 换型矩阵', tableName: 'changeover_matrix' },
          { label: '产线班次阶梯与有效产能', tableName: 'production_shift_tiers' },
        ],
      },
    ],
  },
  {
    id: 'cost_capacity',
    title: '5. 成本与运力',
    items: [
      {
        id: 'facility_expenses',
        label: '场地费用与库容',
        tableName: 'facility_expenses',
        plannedNotes: [{ tableName: 'warehouse_capacities', label: '库容（规划扩展）' }],
      },
      {
        id: 'fleets',
        label: '车队与运力池',
        tableName: 'fleets',
        plannedNotes: [{ tableName: 'transport_capacity_pools', label: '运力池（规划扩展）' }],
      },
    ],
  },
  {
    id: 'scenario_events',
    title: '6. 情景与扰动',
    items: [
      { id: 'scenario_overlay', label: '情景参数配置', tableName: 'scenario_overlay' },
      { id: 'events', label: '风险与断供事件', tableName: 'events' },
    ],
  },
]

export const CAPABILITY_META: Record<
  StudioCapability,
  { dot: string; short: string; desc: string }
> = {
  registry: {
    dot: '🟢',
    short: '规范覆盖',
    desc: '已纳入规范字段模型并接通工程库读写，具备单元格级错误定位与阻断',
  },
  registered_pending: {
    dot: '🔵',
    short: '规范已登记 · 待入库接入',
    desc: '已在 engine/schema_registry.py 登记规范字段与规则，但尚未建库表；本轮只读展示',
  },
  compat: {
    dot: '⚪',
    short: '兼容编辑',
    desc: '沿用既有兼容校验与在线读写，列为二批迁入规范字段模型',
  },
  planned: {
    dot: '▫️',
    short: '规划扩展',
    desc: '尚未登记规范字段且未入库，仅作只读预览与排期提示',
  },
}

/** 由汇总接口如实派生能力分级（不前端硬编码覆盖）。 */
export function capabilityOf(entry: TableSummaryItem | undefined): StudioCapability {
  if (!entry) return 'planned'
  if (entry.in_registry && entry.db_editable) return 'registry'
  if (entry.in_registry && !entry.db_editable) return 'registered_pending'
  return 'compat'
}

/** 精简核心列（默认 7–9 列）；未登记的表回退为前 8 列，全部字段仍可切换查看。 */
const CORE_COLUMNS: Record<string, string[]> = {
  sites: [
    'site_id',
    'site_name',
    'site_type',
    'city',
    'region',
    'timezone',
    'dock_gates_count',
  ],
  products: [
    'sku_id',
    'sku_name',
    'product_family',
    'base_unit',
    'unit_weight_kg',
    'unit_volume_m3',
    'units_per_pallet',
    'unit_value',
  ],
  transport_lanes: [
    'lane_id',
    'origin_site_id',
    'dest_site_id',
    'transport_mode',
    'vehicle_type',
    'rate_type',
    'distance_km',
    'transit_hours',
  ],
  inventory_policies: [
    'facility_id',
    'sku_id',
    'initial_on_hand',
    'safety_stock_s',
    'target_max_S',
    'annual_holding_rate',
    'stockout_penalty_cny_per_unit',
  ],
  demand_orders: [
    'trace_id',
    'customer_id',
    'sku_id',
    'order_qty',
    'order_created_at',
    'customer_due_at',
  ],
  // Q8-A 独立库表：主键（产线 + 期间）+ 班次/工时 + 有效产能系数 + 委外开关
  production_shift_tiers: [
    'line_id',
    'period_id',
    'season_code',
    'base_shifts',
    'max_shifts',
    'hours_per_shift_month',
    'calibrated_effective_cap_ratio',
    'calibration_source',
    'subcontract_allowed',
  ],
}

export function pickCoreColumns(tableName: string, columns: string[]): string[] {
  const curated = CORE_COLUMNS[tableName]
  if (curated) {
    const available = new Set(columns)
    const picked = curated.filter((col) => available.has(col))
    if (picked.length >= 3) return picked
  }
  return columns.slice(0, 8)
}

/** 左冻结的数据列（操作列之外）；未登记的表回退为前 2 列。 */
const FROZEN_COLUMNS: Record<string, string[]> = {
  sites: ['site_id', 'site_name'],
  products: ['sku_id', 'sku_name'],
  transport_lanes: ['lane_id', 'origin_site_id', 'dest_site_id'],
  inventory_policies: ['facility_id', 'sku_id'],
  demand_orders: ['trace_id', 'customer_id'],
  bom: ['finished_sku_id'],
  supply_edges: ['supplier_id', 'factory_id', 'raw_sku_id'],
  manufacturing_edges: ['factory_id', 'line_id', 'sku_id'],
  distribution_edges: ['origin_site_id', 'dest_site_id', 'sku_id'],
  production_lines: ['line_id', 'line_name'],
  changeover_matrix: ['from_sku_id', 'to_sku_id'],
  fleets: ['facility_id', 'vehicle_type'],
  facility_expenses: ['facility_id', 'expense_type'],
  events: ['event_id', 'name'],
  sourcing_rules: ['destination_id', 'sku_id'],
  supplier_catalog: ['supplier_id', 'raw_sku_id'],
  production_shift_tiers: ['line_id', 'period_id'],
}

export function pickFrozenColumns(tableName: string, columns: string[]): string[] {
  const configured = FROZEN_COLUMNS[tableName]
  if (configured) {
    const available = new Set(columns)
    const picked = configured.filter((col) => available.has(col))
    if (picked.length > 0) return picked
  }
  return columns.slice(0, 2)
}

/**
 * 解析当前可见列：精简核心列 / 全部字段，并把左冻结列排在最前。
 * 页面与网格共用同一口径（粘贴块按可见列顺序写入）。
 */
export function resolveVisibleColumns(
  tableName: string,
  columns: string[],
  columnMode: 'core' | 'all',
): { visible: string[]; frozen: string[] } {
  const frozen = pickFrozenColumns(tableName, columns)
  const base = columnMode === 'core' ? pickCoreColumns(tableName, columns) : columns
  const baseSet = new Set(base)
  const frozenVisible = frozen.filter((col) => baseSet.has(col))
  const rest = base.filter((col) => !frozenVisible.includes(col))
  return { visible: [...frozenVisible, ...rest], frozen }
}

/** 找到导航项（含子页签）所属的业务名，用于面包屑与抽屉标题。 */
export function findNavItem(tableName: string): { group: StudioNavGroup; item: StudioNavItem } | null {
  for (const group of STUDIO_NAV_GROUPS) {
    for (const item of group.items) {
      if (item.tableName === tableName) return { group, item }
      if (item.subTabs?.some((tab) => tab.tableName === tableName)) return { group, item }
      if (item.legacyTables?.some((legacy) => legacy.tableName === tableName)) return { group, item }
    }
  }
  return null
}
