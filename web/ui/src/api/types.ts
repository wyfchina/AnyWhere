export type CompareMode = 'union' | 'intersection'
export type CompareScope = 'all' | 'interplant' | 'shopfloor' | 'lastmile'
export type CompareViewStyle = 'auto' | 'matrix' | 'pareto'
export type CurrencyUnit = 'USD' | 'CNY'
/** 一级导航（Phase 1 收口为 6 页）：决策总览 / 数据工坊 / 路网与 GFA / NO / DES / 治理。 */
export type NavSection = 'overview' | 'studio' | 'network' | 'sop' | 'des' | 'governance'

/** 决策总览内部子页签：原「财务 P&L 与对账」「库存、运输与碳排」两个一级页面并入此处；4.4 增加「高管决策闭环」。 */
export type OverviewTab = 'summary' | 'financials' | 'operations' | 'executive'

/** AI 治理前提质询给出的验证入口；后端仍可能返回已下线的 shopfloor，前端需做映射。 */
export type SuggestedNavTarget = 'des' | 'sop' | 'network' | 'studio' | 'shopfloor'

export interface ProjectItem {
  project_id: string
  description: string
  case_dir: string
  horizon_start: string | null
  horizon_weeks: number
  timezone: string
  currency: string
  alx_export_currency: string
  cny_per_usd: number
  scenario_count: number
  run_count: number
  site_count: number
}

export interface ExampleProjectItem {
  example_id: string
  project_id: string
  description: string
  horizon_weeks: number
  currency: string
  scenario_count: number
  site_count: number
  sku_count: number
  has_demo_runs: boolean
  demo_runs_count: number
  already_loaded: boolean
}

export type ProjectTemplateId =
  | 'blank'
  | 'distribution_only'
  | 'single_factory_multi_dc'
  | 'multi_factory_bom'

export interface ProjectTemplateItem {
  template_id: ProjectTemplateId
  name: string
  badge: string
  description: string
  has_manufacturing: boolean
  recommended_for: string
  preview_counts: {
    sites: number
    factories: number
    dcs: number
    customers: number
    skus: number
  }
}

export interface CreateProjectPayload {
  project_id: string
  template_id: ProjectTemplateId
  description: string
  horizon_start?: string
  horizon_weeks: number
  currency: 'CNY' | 'USD'
  alx_export_currency: 'USD' | 'CNY'
  cny_per_usd: number
  default_country?: string
}

export interface ExcelSheetReport {
  table_name: string
  label_zh: string
  required: boolean
  present: boolean
  row_count: number
  status: 'OK' | 'EMPTY' | 'ERROR'
  errors: string[]
}

export interface ExcelImportResponse {
  valid: boolean
  saved: boolean
  dry_run: boolean
  total_errors: number
  project_id: string
  scenarios: string[]
  case_dir?: string
  summary: {
    project_id: string
    description: string
    horizon_start: string
    horizon_weeks: number
    currency: string
    alx_export_currency: string
    cny_per_usd: number
    default_country: string
    baseline_scenario_id: string
    sites_count: number
    factories_count: number
    dcs_count: number
    customers_count: number
    products_count: number
    orders_count: number
  }
  sheet_reports: ExcelSheetReport[]
  cross_table_errors: string[]
}

export interface ScenarioRunRef {
  run_id: string
  backend: string
  scope: string
  native_currency: string
  status: string
  converged: boolean
  capabilities: string[]
  created_at: string | null
}

export interface ScenarioNode {
  scenario_id: string
  scenario_name: string
  description: string
  parent_scenario_id: string | null
  period_demand_multipliers: Record<string, number>
  path_co2_per_unit: Record<string, number>
  runs: ScenarioRunRef[]
}

export interface RunSnapshotSummary {
  run_id: string
  project_id: string
  scenario_id: string
  backend: string
  scope: string
  native_currency: string
  status: string
  converged: boolean
  capabilities: string[]
  parsed_files_count: number
  created_at: string | null
}

export interface ReplicationPoint {
  day_no: number
  best: number
  mean: number
  worst: number
}

export interface RunDetail extends Omit<RunSnapshotSummary, 'parsed_files_count'> {
  seed: number
  iter_no: number
  source_dir: string
  summary: {
    pnl?: Record<string, number>
    cost_breakdown_cny?: Record<string, number>
    total_cost?: number
    total_cost_cny?: number
    pnl_balanced?: boolean
    line_stats?: Record<string, Record<string, number | string>>
    changeover_matrix_stats?: Array<{
      from_sku: string
      to_sku: string
      line_id: string
      hours: number
      cost: number
    }>
    replication_bands?: Record<string, ReplicationPoint[]>
    service_level_summary?: Record<string, number>
    inventory_summary?: Record<string, number>
    lead_time_summary?: Record<string, number>
    fulfillment_summary?: Record<string, number>
    shipments_summary?: Record<string, unknown>
    orders_summary?: Record<string, number>
    safety_stock_summary?: Record<string, number>
    bullwhip_summary?: Record<string, number>
    recovery_summary?: Record<string, number>
    events_triggered_count?: number
    co2_total?: number
    parsed_files?: string[]
    capabilities?: string[]
    native_currency?: string
  }
}

export interface CompareCell {
  value: number | null
  status: 'AVAILABLE' | 'NOT_EXPORTED'
  delta: number | null
  delta_pct: number | null
}

export interface CompareRow {
  metric_key: string
  label: string
  group: 'financial' | 'interplant' | 'shopfloor' | 'lastmile' | 'risk'
  unit: string
  better: 'lower' | 'higher' | 'neutral'
  available_runs: number
  cells: Record<string, CompareCell>
}

export interface CompareRunMeta {
  run_id: string
  scenario_id: string
  backend: string
  scope: string
  native_currency: string
  capabilities: string[]
  exported_metrics_count: number
  total_registry_count: number
  flat_metrics: Record<string, number | null>
}

export interface CompareResponse {
  benchmark_run_id: string
  mode: CompareMode
  scope: CompareScope
  currency: CurrencyUnit
  cny_per_usd: number
  runs: CompareRunMeta[]
  rows: CompareRow[]
  pareto_frontier: {
    cost_vs_service: string[]
    changeover_vs_output: string[]
  }
}

export interface ReconcileEnginesResponse {
  project_id: string
  fast_run_id: string
  fast_backend?: string
  alx_run_id: string
  currency: string
  cny_per_usd: number
  items: Array<{
    metric: string
    fast_loop: number | null
    alx_slow: number | null
    delta: number | null
    delta_pct?: number | null
  }>
  attributions: string[]
}

export interface AsyncJob {
  job_id: string
  job_type: string
  project_id: string
  scenario_id: string
  status: 'QUEUED' | 'RUNNING' | 'COMPLETED' | 'FAILED'
  progress_pct: number
  message: string
  result: Record<string, unknown>
  error_text: string | null
  created_at: string | null
  updated_at: string | null
}

export interface GisSite {
  site_id: string
  site_name: string
  site_type: string
  latitude: number
  longitude: number
  city: string
  region: string
  dock_gates_count: number | null
  disrupted: boolean
}

export interface GisArc {
  origin_site_id: string
  dest_site_id: string
  origin_coord: [number, number]
  dest_coord: [number, number]
  transport_mode: string
  distance_km: number
  transit_hours: number
  road_distance_km?: number | null
  road_transit_hours?: number | null
  route_coords?: [number, number][] | null
  route_status?: 'available' | 'unavailable' | 'not_requested'
  route_error?: string | null
  shipped_qty: number
  has_stockout: boolean
  disrupted: boolean
}

export interface GisServiceArea {
  hours: number
  straight_radius_km: number
  road_radius_km: number
  customers_covered: number
  customers_total: number
  customer_coverage_pct: number
  demand_coverage_pct: number
}

export interface GisNetworkResponse {
  project_id: string
  scenario_id: string
  bbox: {
    min_lat: number
    max_lat: number
    min_lon: number
    max_lon: number
  }
  sites: GisSite[]
  arcs: GisArc[]
  hubs: Array<{
    site_id: string
    site_name: string
    site_type: string
    latitude: number
    longitude: number
  }>
  service_areas: GisServiceArea[]
  routing_backend?: string
  service_area_routing?: 'road' | 'approximate' | 'approximate_fallback'
  route_geometry_summary?: { available: number; unavailable: number }
  params: {
    speed_kmh: number
    circuity_factor: number
  }
}

export type RoutingBackendName = 'auto' | 'graphhopper' | 'osrm' | 'haversine'

export interface RoutingProviderStatus {
  id: string
  label_zh: string
  available: boolean
  base_url: string | null
  profiles: string[]
  reason: string
}

export interface RoutingStatusResponse {
  active_provider: string
  providers: RoutingProviderStatus[]
  cache_entries: number
  cache_db_path: string | null
}

export interface OdLaneComparisonRow {
  lane_id: string
  origin_site_id: string
  dest_site_id: string
  transport_mode: string
  old_distance_km: number
  new_distance_km: number
  delta_km: number
  delta_pct: number
  old_transit_hours: number
  new_transit_hours: number
}

export interface OdMatrixResponse {
  project_id: string
  scenario_id: string
  routing_provider: string
  profile: string
  cache_hits: number
  cache_misses: number
  lanes_evaluated: number
  applied: boolean
  write_back_csv: boolean
  rows: OdLaneComparisonRow[]
}

export interface GfaFacility {
  facility_id: string
  label_zh: string
  source_type: string
  is_existing: boolean
  latitude: number
  longitude: number
  nearest_hub_zh: string
  nearest_hub_km: number
  customers_served: number
  demand_qty: number
  demand_share_pct: number
  annual_tons: number
  avg_distance_km: number
  annual_transport_cost_cny: number
}

export interface GfaAssignment {
  facility_id: string
  facility_label: string
  facility_coord: [number, number]
  customer_id: string
  customer_name: string
  customer_coord: [number, number]
  annual_qty: number
  annual_tons: number
  distance_km: number
  transit_hours: number
  annual_transport_cost_cny: number
  route_coords?: [number, number][] | null
}

export interface GfaSummary {
  mode: string
  facilities_count: number
  new_facilities_count: number
  existing_facilities_kept: number
  total_annual_demand_qty: number
  total_annual_tons: number
  weighted_avg_distance_km: number
  weighted_avg_transit_hours: number
  annual_transport_cost_cny: number
  annual_facility_cost_cny: number
  total_annual_cost_cny: number
  coverage_8h_pct: number
  candidate_pool_size: number
  solver_name: string
  routing_provider: string
}

export interface GfaSweepPoint {
  k: number
  annual_transport_cost_cny: number
  annual_facility_cost_cny: number
  total_annual_cost_cny: number
  weighted_avg_distance_km: number
  coverage_8h_pct: number
  recommended: boolean
}

export interface GfaResponse {
  project_id: string
  scenario_id: string
  result: {
    mode: string
    solver_name: string
    solver_status: string
    routing_provider: string
    elapsed_seconds: number
    facilities: GfaFacility[]
    assignments: GfaAssignment[]
    service_coverage: Array<{
      hours: number
      customers_covered: number
      customers_total: number
      customer_coverage_pct: number
      demand_coverage_pct: number
    }>
    summary: GfaSummary
    notes: string[]
  }
  k_sweep: GfaSweepPoint[]
}

export interface TimeseriesPoint {
  day_no: number
  object_id: string
  value: number
}

export interface TimeseriesResponse {
  run_ids: string[]
  metrics_available: string[]
  series_by_run: Record<string, Record<string, TimeseriesPoint[]>>
  replication_bands_by_run: Record<string, Record<string, ReplicationPoint[]>>
}

export interface ShopfloorRunData {
  run_id: string
  scenario_id: string
  backend: string
  line_stats: Record<
    string,
    {
      factory?: string
      orders?: number
      completed_qty?: number
      backlog_hours?: number
      processing_hours?: number
      busy_hours?: number
      idle_hours?: number
      changeover_hours?: number
      downtime_hours?: number
      changeover_cost?: number
      utilization?: number
    }
  >
  changeover_matrix_stats: Array<{
    from_sku: string
    to_sku: string
    line_id: string
    hours: number
    cost: number
  }>
  delay_reason_counts: Record<string, number>
  capacity_timeline: Array<{
    factory_id: string
    period_id: string
    line_id: string
    nominal_cap_hours: number
    changeover_loss_hours: number
    downtime_loss_hours: number
    effective_cap_ratio: number
  }>
  changeover_total_hours: number
  total_produced_qty: number
  backlog_orders_count: number
  max_backlog_hours: number
}

export interface ShopfloorComparisonResponse {
  runs: ShopfloorRunData[]
}

export interface OperationsResponse {
  run_id: string
  scenario_id: string
  backend: string
  load_factor_bins: Record<string, number>
  transport_modes: Record<string, { trips: number; ship_qty: number }>
  dock_wait_by_dc: Array<{
    dc_id: string
    deliveries: number
    avg_wait_minutes: number
    max_wait_minutes: number
  }>
  missed_cutoff_count: number
  co2_total_kg: number | null
  lastmile_distance_km: number | null
  milk_runs: Array<{
    source: string
    destinations: string
    vehicle_type: string
    duration_hours: number
    distance_km: number
  }>
  lead_time_summary: Record<string, number> | null
  fulfillment_summary: Record<string, number> | null
  safety_stock_summary: Record<string, number> | null
}

export interface OrderTraceItem {
  trace_id: string
  customer_id: string
  sku_id: string
  order_qty: number
  order_created_at: string
  customer_due_at: string
  delivered_at: string | null
  assigned_dc_id: string
  assigned_factory_id: string
  linked_wo_id: string
  linked_flow_id: string
  linked_route_id: string
  on_time_flag: boolean
  root_cause_tag: string
}

export interface TraceListResponse {
  run_id: string
  total: number
  root_cause_counts: Record<string, number>
  items: OrderTraceItem[]
}

export interface TraceChainStage {
  stage: 'customer_delivery' | 'lastmile_dock' | 'interplant_dc' | 'shopfloor_execution'
  title: string
  status: 'OK' | 'WARNING' | 'ERROR' | 'DELAYED'
  detail: Record<string, unknown>
}

export interface TraceChainResponse {
  run_id: string
  trace_id: string
  root_cause_tag: string
  chain: TraceChainStage[]
}

export type ValidationSeverity = 'ERROR' | 'WARNING' | 'INFO'

/** P3.1 统一校验报告的单条问题（与 engine/validation_service.ValidationIssue 对应）。 */
export interface ValidationIssue {
  table: string
  row_id: string | null
  field: string | null
  severity: ValidationSeverity
  code: string
  message: string
  hint: string
  /** 提交顺序的 0 基行号；表级问题为 null */
  row_index: number | null
}

/** P3.1 统一校验报告（与 engine/validation_service.InputValidationReport.to_dict 对应）。 */
export interface InputValidationReport {
  issues: ValidationIssue[]
  counts: Record<string, number>
  blocking: boolean
}

/** P3.3 运行前输入硬门禁的判定原因（与 engine/run_gate.py 常量对应）。 */
export type RunGateReasonCode =
  | 'OK'
  | 'VALIDATION_ERROR'
  | 'CSV_SYNC_PENDING'
  | 'NOT_CONFIRMED'
  | 'DATA_CHANGED'

/** P3.3 运行前输入硬门禁判定结果（与 engine/run_gate.RunGateDecision.to_dict 对应）。 */
export interface RunGateStatus {
  project_id: string
  scenario_id: string
  passed: boolean
  reason_code: RunGateReasonCode
  status_code: number
  message: string
  data_hash: string
  confirmed_data_hash: string | null
  confirmed_at: string | null
  error_count: number
  warning_count: number
  csv_sync_pending_tables: string[]
  report: InputValidationReport
}

export interface TableColumnConstraints {
  ge: number | null
  gt: number | null
  le: number | null
  lt: number | null
  pattern: string | null
  pattern_hint: string
  item_table: string | null
}

export interface TableColumnSchema {
  name: string
  type: 'int' | 'float' | 'string'
  nullable: boolean
  // ---- P3.1 规范字段模型元数据（未纳入首期的表缺省，in_registry=false）----
  display_name?: string
  dtype?: string
  required?: boolean
  unit?: string | null
  enum?: string[] | null
  key?: boolean
  references?: string | null
  editable?: boolean
  description?: string
  severity?: ValidationSeverity
  // 声明式校验器标识（如 iana_timezone）；规则定义在规范字段模型，执行在统一校验服务
  validator?: string | null
  default?: unknown
  has_default?: boolean
  constraints?: TableColumnConstraints
  in_registry?: boolean
}

export interface TableRuleMeta {
  code: string
  message: string
  hint: string
  severity: ValidationSeverity
}

export interface TableCrossFieldRule extends TableRuleMeta {
  left: string
  right: string
}

export interface TableConditionalRule extends TableRuleMeta {
  when_field: string
  when_equals: unknown
  then_field: string
  then_gt: number | null
  then_ge: number | null
}

/** 表级元数据（键、跨字段规则、条件规则、来源）。 */
export interface TableMeta {
  name: string
  display_name: string
  entity: string
  kind: string
  key_fields: string[]
  description: string
  source: string
  cross_field_rules: TableCrossFieldRule[]
  conditional_rules: TableConditionalRule[]
}

export interface TablePreviewResponse {
  project_id: string
  scenario_id: string
  table_name: string
  columns: string[]
  column_schema?: TableColumnSchema[]
  /** 首期已批准表返回规范字段模型表级元数据；未纳入首期的表为 null */
  table_meta?: TableMeta | null
  /** 外键候选值（字段名 -> 候选编码列表） */
  reference_options?: Record<string, string[]>
  /** P3.2 Slice B：外键候选项（字段名 -> {value,label,badge}），与 reference_options 同键 */
  reference_items?: Record<string, ReferenceItem[]>
  locally_edited?: boolean
  csv_file?: string
  /** Slice C2：按持久化状态如实返回（有行即待同步） */
  csv_sync_pending?: boolean
  csv_sync_error?: string | null
  csv_sync_attempts?: number
  csv_sync_last_attempt_at?: string | null
  total_rows: number
  offset: number
  limit: number
  rows: Array<Record<string, unknown>>
}

/** P3.2 Slice B：外键候选项，展示为「业务名 · 编码 [角色]」。 */
export interface ReferenceItem {
  value: string
  label: string
  badge: string | null
}

/** P3.2 Slice A：tables-summary 单表汇总。 */
export interface TableSummaryItem {
  table_name: string
  row_count: number
  in_registry: boolean
  db_editable: boolean
  locally_edited: boolean
  /** Slice C2：按持久化状态如实返回（跨进程/交接不丢失） */
  csv_sync_pending: boolean
  /** Slice C2：最近一次回写失败原因 */
  csv_sync_error: string | null
  /** Slice C2：累计失败次数（重试仍失败时递增） */
  csv_sync_attempts: number
  /** Slice C2：最近一次尝试时间（ISO 字符串） */
  csv_sync_last_attempt_at: string | null
  csv_file: string | null
}

/** P3.2 Slice A：工程拓扑特征。 */
export interface ScenarioTopology {
  has_factories: boolean
  has_production_lines: boolean
  is_pure_distribution: boolean
  workdays_per_week: number
}

export interface TablesSummaryResponse {
  project_id: string
  scenario_id: string
  topology: ScenarioTopology
  tables: TableSummaryItem[]
}

export interface UpdateTableResponse {
  valid: boolean
  saved: boolean
  dry_run: boolean
  errors: string[]
  /** WARNING 文本列表（不阻断，但必须展示留痕） */
  warnings?: string[]
  /** 结构化统一校验报告（单元格级定位） */
  report?: InputValidationReport | null
  row_count: number
  locally_edited?: boolean
  written_csv_path?: string | null
  /** P3.1.2 / Slice C2：工程库已保存、CSV 回写失败待同步（按持久化状态如实返回） */
  csv_sync_pending?: boolean
  /** P3.1.2 / Slice C2：CSV 回写失败原因 */
  csv_sync_error?: string | null
}

/** P3.2 Slice C2：从工程库当前数据重新回写案例 CSV（不改动工程库业务数据）。 */
export interface ResyncTableResponse extends UpdateTableResponse {
  table_name: string
}

export interface EtlCheckResponse {
  project_id: string
  scenario_id: string
  passed: boolean
  error_count: number
  errors: string[]
  table_counts: Record<string, number>
}

export interface ClusterPreviewResponse {
  project_id: string
  scenario_id: string
  fidelity: {
    raw_finished_skus: number
    rep_finished_skus: number
    raw_customers: number
    rep_customers: number
    total_demand_qty_error_pct: number
    total_demand_value_error_pct: number
    weighted_ton_km_error_pct: number
    service_area_max_diff_pct: number
    cross_bom_mix_rate: number
    passed: boolean
    warnings: string[]
  }
  sku_clusters_count: number
  customer_clusters_count: number
  sku_map_sample: Array<Record<string, unknown>>
  customer_map_sample: Array<Record<string, unknown>>
}

export interface CalibrationMetricError {
  metric_name: string
  scope: string
  n_points: number
  actual_mean: number
  sim_mean: number
  wape: number
  mape: number
  bias: number
}

export interface CalibrationSignoffResult {
  scenario_id: string
  total_evals: number
  baseline_loss: number
  calibrated_loss: number
  loss_reduction_pct: number
  best_multipliers: Record<string, number>
  baseline_eval: {
    overall_loss: number
    currency: string
    metric_errors: CalibrationMetricError[]
    diagnoses: string[]
  }
  calibrated_eval: {
    overall_loss: number
    currency: string
    metric_errors: CalibrationMetricError[]
    diagnoses: string[]
  }
  sensitivity_curves: Record<string, Array<{ value: number; overall_loss: number }>>
  applied_yaml_path?: string | null
  signoff_markdown?: string
}

// ============================================================
// 运营级时点快照契约（Phase 1 起数字孪生模块已下线，快照结构仅供 S&OP 月末滚动复用）
// ============================================================

export interface InventorySnapshotRecord {
  site_id: string
  sku_id: string
  on_hand_qty: number
  reserved_qty?: number
}

export interface InTransitShipmentRecord {
  shipment_id: string
  origin_site_id: string
  dest_site_id: string
  sku_id: string
  qty: number
  eta_at: string
}

export interface WipOrderRecord {
  wo_id: string
  factory_id: string
  sku_id: string
  remaining_qty: number
  completed_qty?: number
  expected_finish_at: string
  line_id?: string | null
  trace_id?: string | null
}

export interface OperationalSnapshot {
  snapshot_id: string
  as_of: string
  horizon_weeks: number
  inventory: InventorySnapshotRecord[]
  in_transit: InTransitShipmentRecord[]
  wip_orders: WipOrderRecord[]
  rolling_orders?: Array<{
    trace_id: string
    customer_id: string
    sku_id: string
    order_qty: number
    order_created_at: string
    customer_due_at: string
    is_locked?: boolean
  }>
  active_events: Array<Record<string, unknown>>
  notes?: string
}

export type SopStrategyPreset =
  | 'baseline_rigid'
  | 'prebuild_overflow'
  | 'flex_capacity'
  | 'mip_optimal'

export type SopGranularity = 'monthly_18' | 'hybrid_12w_15m'

export type SopLoadStatus = 'OK' | 'WARN' | 'CRITICAL' | 'OVERFLOW'

export type SopSolverPreference =
  | 'AUTO'
  | 'GUROBI'
  | 'HIGHS'
  | 'CBC'
  | 'SCIP'
  | 'GLOP'

export interface SopSolverOption {
  id: Exclude<SopSolverPreference, 'AUTO'>
  label_zh: string
  tier: 'commercial' | 'open_source'
  available: boolean
  supports_mip: boolean
  supports_native_iis: boolean
  version: string | null
  reason: string
}

export interface SopIisMember {
  name: string
  kind: 'CONSTRAINT' | 'VAR_LB' | 'VAR_UB'
  side: string
  category: string
  category_label_zh: string
  period_id: string
  entity_id: string
  sku_id: string
  description_zh: string
  suggested_action_zh: string
}

export interface SopIisReport {
  has_iis: boolean
  method: string
  method_label_zh: string
  solver_name: string
  elapsed_seconds: number
  member_count: number
  summary_zh: string
  root_cause_categories: string[]
  members: SopIisMember[]
  suggested_actions_zh: string[]
  notes: string[]
}

export interface SopAlxNoSource {
  label: string
  path: string
  files: string[]
}

export interface SopMetaResponse {
  project_id: string
  scenario_id: string
  horizon_months: number
  available_demand_versions: string[]
  derived_tables: string[]
  contract_counts: {
    warehouse_capacities: number
    production_shift_tiers: number
    transport_capacity_pools: number
    monthly_demand_plan: number
  }
  available_alx_no_sources: SopAlxNoSource[]
  available_solvers?: SopSolverOption[]
  default_solver?: SopSolverPreference
}

export interface SopHeatmapRecord {
  group: 'PRODUCTION' | 'WAREHOUSE' | 'TRANSPORT'
  group_label: string
  entity_id: string
  parent_id: string
  period_id: string
  utilization_ratio: number
  status_level: SopLoadStatus
  metric_detail: Record<string, number>
}

export interface SopStrategySummary {
  strategy: SopStrategyPreset | string
  strategy_label_zh: string
  demand_version: string
  granularity: SopGranularity | string
  horizon_months: number
  solver_name?: string
  solver_status: string
  solver_mip_gap?: number | null
  elapsed_seconds: number
  total_demand_qty: number
  total_delivered_qty: number
  total_shortage_qty: number
  fill_rate: number
  revenue_cny: number
  total_cost_cny: number
  gross_margin_cny: number
  gross_margin_ratio: number
  peak_working_capital_cny: number
  prod_overflow_months: number
  wh_overflow_months: number
  transport_overflow_months: number
  derived_tables?: string[]
  has_hard_conflicts?: boolean
  has_iis?: boolean
  iis_member_count?: number
  diagnostics_count?: number
  prod_churn_pct?: number
}

export interface SopPreviousPlanBaseline {
  plan_id: string
  production_qty: Record<string, number>
  trunk_shipment_qty: Record<string, number>
}

export interface SopStabilityMetrics {
  has_previous_baseline: boolean
  previous_plan_id: string | null
  frozen_months: number
  slushy_months: number
  churn_penalty_cny_per_unit: number
  firm_work_orders_count: number
  prod_churn_qty: number
  prod_churn_pct: number
  shipment_churn_qty: number
  shipment_churn_pct: number
  churn_penalty_cost_cny: number
  frozen_lock_adherence_pct: number
}

export interface SopDiagnosticItem {
  severity: 'CRITICAL' | 'WARNING'
  category: string
  period_id: string
  entity_id: string
  shortfall_value: number
  unit: string
  summary_zh: string
  suggested_actions_zh: string[]
}

export interface SopMonthlyPnlRow {
  period_id: string
  demand_qty: number
  delivered_qty: number
  shortage_qty: number
  fill_rate: number
  revenue_cny: number
  total_cost_cny: number
  gross_margin_cny: number
  working_capital_cny: number
  overflow_rent_cny?: number
  flex_mfg_cny?: number
  spot_transport_cny?: number
}

export interface SopStrategyBundle {
  summary: SopStrategySummary
  cost_breakdown_cny: Record<string, number>
  monthly_pnl: SopMonthlyPnlRow[]
  heatmap: SopHeatmapRecord[]
  stability_metrics?: SopStabilityMetrics
  diagnostics?: SopDiagnosticItem[]
  iis_report?: SopIisReport | null
  plan_baseline?: SopPreviousPlanBaseline
}

export interface SopDiagnoseIisResponse {
  project_id: string
  scenario_id: string
  strategy: SopStrategyPreset | string
  feasible: boolean
  solver_name: string
  solver_status: string
  elapsed_seconds: number
  iis_report: SopIisReport | null
  diagnostics: SopDiagnosticItem[]
  summary: SopStrategySummary
}

export interface SopPlanResponse {
  project_id: string
  scenario_id: string
  active_strategy: SopStrategyPreset | string
  comparison_table: SopStrategySummary[]
  strategies?: Record<string, SopStrategyBundle>
  active_result: SopStrategyBundle
  calibration?: SopCalibrateResponse | null
  snapshot_meta?: Record<string, unknown> | null
  periods: string[]
  summary: SopStrategySummary
}

export interface SopCalibrateResponse {
  project_id: string
  scenario_id: string
  target_month_id: string
  shopfloor_calibration: {
    adapter_level: string
    orders_count: number
    total_changeover_hours: number
    line_ratios: Array<{
      line_id: string
      before_ratio: number
      after_ratio: number
      delta: number
    }>
  }
  lastmile_calibration: {
    total_routes: number
    avg_load_factor: number
    avg_gate_wait_minutes: number
    dc_metrics: Array<{
      dc_id: string
      calibrated_load_factor: number
      avg_gate_wait_minutes: number
      outbound_gate_factor: number
      outbound_cap_before: number
      outbound_cap_after: number
    }>
  }
  sop_impact: {
    before_total_cost_cny: number
    after_total_cost_cny: number
    cost_delta_cny: number
    before_fill_rate: number
    after_fill_rate: number
    before_prod_overflow_months: number
    after_prod_overflow_months: number
    before_transport_overflow_months: number
    after_transport_overflow_months: number
  }
  calibrated_line_ratios: Record<string, number>
}

export interface SopExportAlxResponse {
  project_id: string
  scenario_id: string
  export_type: 'NO' | 'GFA'
  file_name: string
  file_path: string
  download_url: string
}

export interface SopReconcileAlxNoResponse {
  project_id: string
  scenario_id: string
  mode_a: {
    summary: Record<string, unknown>
    cost_breakdown_cny: Record<string, number>
    monthly_pnl: Array<Record<string, unknown>>
    heatmap: SopHeatmapRecord[]
  }
  reconciliation: {
    mode_a_summary: Record<string, unknown>
    mode_b_summary: Record<string, unknown>
    headline_diffs: {
      demand_qty_diff: number
      fill_rate_diff: number
      revenue_diff_cny: number
      revenue_diff_pct: number
      variable_cost_diff_cny: number
      variable_cost_diff_pct: number
      total_cost_diff_cny: number
      total_cost_diff_pct: number
      other_fixed_cost_note?: string
    }
    cost_comparison: Array<{
      item: string
      mode_a_cny: number
      mode_b_cny: number
      delta_cny: number
    }>
    monthly_comparison: Array<{
      period_id: string
      mode_a_revenue_cny: number
      mode_b_revenue_cny: number
      mode_a_fill_rate: number
      mode_b_fill_rate: number
      mode_a_var_cost_cny: number
      mode_b_var_cost_cny: number
    }>
  }
}

export interface SopErpGateViolation {
  severity: 'HARD_BLOCK' | 'WARN'
  rule_id: string
  table_name: string
  row_key: string
  message_zh: string
  suggested_fix_zh: string
}

export interface SopErpCheckResponse {
  project_id: string
  scenario_id: string
  report: {
    passed: boolean
    hard_block_count: number
    warn_count: number
    summary_zh: string
    violations: SopErpGateViolation[]
  }
}

export interface SopExportErpReviewResponse {
  project_id: string
  scenario_id: string
  file_name: string
  file_path: string
  download_url: string
  files: Record<string, string>
}

export interface SopPlanVsActualResponse {
  project_id: string
  scenario_id: string
  simulated: boolean
  report: {
    case_id: string
    scenario_id: string
    strategy: string
    evaluated_periods: string[]
    headline_kpis: {
      demand_wape_pct: number
      demand_bias_pct: number
      production_attainment_pct: number
      freight_variance_cny: number
      freight_variance_pct: number
    }
    monthly_variance: Array<{
      period_id: string
      demand_plan_qty: number
      demand_actual_qty: number
      demand_bias_pct: number
      delivered_plan_qty: number
      delivered_actual_qty: number
      prod_plan_qty: number
      prod_actual_qty: number
      prod_attainment_pct: number
      freight_plan_cny: number
      freight_actual_cny: number
      freight_variance_cny: number
      ending_inv_actual_qty: number | null
    }>
    line_variance: Array<{
      period_id: string
      line_id: string
      planned_qty: number
      actual_qty: number
      variance_qty: number
      attainment_pct: number
    }>
    attribution_notes_zh: string[]
    next_cycle_calibration_hints: {
      suggested_calibrated_line_ratios?: Record<string, number>
      recommended_demand_adjustment_factor?: number
    }
  }
}

export interface DesPolicyOption {
  id: string
  label: string
  desc: string
}

export interface DesConfigPayload {
  replenishment_policy: 'ss' | 'rq' | 'dos'
  review_period_days: number
  dos_target_days: number
  dos_rop_days: number
  sourcing_policy: 'priority' | 'cheapest' | 'closest' | 'split_ratio'
  facility_cost_basis?: 'running_peak' | 'daily_on_hand'
  production_policy: 'fifo' | 'edd' | 'min_changeover'
  production_batch_size: number
  consolidation_policy: 'immediate' | 'ftl_lanes_only' | 'ftl_min_load'
  min_load_factor: number
  max_consolidation_wait_hours: number
  allow_split_orders: boolean
  backorder_mode: 'backorder_with_timeout' | 'lost_sales' | 'unlimited_backorder'
  backorder_grace_hours: number
  n_replications: number
  base_seed: number
  demand_cv: number
  lead_time_cv: number
  enable_disruptions: boolean
  parallel_mode: 'auto' | 'serial' | 'process'
  max_workers: number
}

export interface DesVariationParamMeta {
  param_name: string
  label: string
  unit: string
  kind: 'float' | 'int' | 'enum'
  default_min?: number
  default_max?: number
  default_steps?: number
  options?: Array<{ value: string; label: string }>
}

export interface DesMetaResponse {
  replenishment_policies: DesPolicyOption[]
  sourcing_policies: DesPolicyOption[]
  production_policies: DesPolicyOption[]
  consolidation_policies: DesPolicyOption[]
  backorder_modes: DesPolicyOption[]
  variation_params?: DesVariationParamMeta[]
  default_config: DesConfigPayload
}

export interface DesConservationAudit {
  passed: boolean
  max_abs_error: number
  min_on_hand: number
  checked_pairs: number
  violations: string[]
}

export interface DesBandPoint {
  day_no: number
  best: number
  mean: number
  worst: number
  p10: number
  p50: number
  p90: number
}

export interface DesRunResponse {
  run_id: string
  persisted: boolean
  project_id: string
  scenario_id: string
  backend: string
  n_replications: number
  elapsed_seconds: number
  orders_per_second: number
  pnl: Record<string, number>
  total_cost: number
  pnl_balanced: boolean
  service_level_summary: Record<string, number>
  inventory_summary: Record<string, number>
  safety_stock_summary: Record<string, number>
  lead_time_summary: Record<string, number>
  fulfillment_summary: Record<string, number>
  shipments_summary: Record<string, unknown>
  orders_summary: Record<string, unknown>
  bullwhip_summary: Record<string, number>
  recovery_summary: Record<string, number>
  line_stats: Record<string, Record<string, number | string>>
  changeover_total_hours?: number
  co2_total: number
  events_triggered_count: number
  replication_bands: Record<string, DesBandPoint[]>
  conservation_audit: DesConservationAudit
  replications_summary: Array<Record<string, number>>
}

export interface DesOptimizeHistoryItem {
  eval_no: number
  params: Record<string, number>
  total_cost_cny: number
  otif: number
  carrying_cost_cny: number
  stockout_penalty_cny: number
  avg_inventory: number
  feasible: boolean
  objective: number
  is_best: boolean
}

export interface DesRecommendedPolicyRow {
  facility_id: string
  sku_id: string
  initial_on_hand: number
  old_s: number
  new_s: number
  old_S: number
  new_S: number
  delta_s_pct: number
  annual_holding_rate: number
  stockout_penalty_cny_per_unit: number
}

export interface DesOptimizeResponse {
  project_id: string
  scenario_id: string
  best_run_id: string
  persisted: boolean
  applied_to_scenario: boolean
  applied_rows: number
  elapsed_seconds: number
  dimension_names: string[]
  best_params: Record<string, number>
  baseline_summary: DesOptimizeHistoryItem
  best_summary: {
    total_cost_cny: number
    profit_cny: number
    otif: number
    product_service_level: number
    carrying_cost_cny: number
    stockout_penalty_cny: number
    avg_inventory: number
    feasible: boolean
    cost_delta_pct: number
  }
  best_pnl: Record<string, number>
  best_replication_bands: Record<string, DesBandPoint[]>
  conservation_audit: DesConservationAudit
  history: DesOptimizeHistoryItem[]
  recommended_policies: DesRecommendedPolicyRow[]
}

export interface AlxOutputDirItem {
  path: string
  rel_path: string
  folder_name: string
  xlsx_count: number
  latest_mtime: string
  suggested_scenario_id: string
}

export interface ScanAlxDirResponse {
  project_id: string
  scenario_id: string
  run_id: string
  parsed_files: string[]
  capabilities: string[]
  total_cost: number
  imported_count: number
  imported_runs: Array<{
    run_id: string
    scenario_id: string
    folder_name: string
    parsed_files: string[]
    capabilities: string[]
    total_cost: number
  }>
}

export interface DesVariationPoint {
  point_no: number
  label: string
  params: Record<string, string | number>
  revenue_cny: number
  total_cost_cny: number
  profit_cny: number
  carrying_cost_cny: number
  transport_cost_cny: number
  otif: number
  otif_p10: number
  otif_p90: number
  product_service_level: number
  avg_inventory: number
  total_network_inv: number
  dropped_qty: number
  changeover_hours: number
  mean_lead_time_days: number
  conserved: boolean
}

export interface DesVariationResponse {
  project_id: string
  scenario_id: string
  axes: Array<{
    param_name: string
    label: string
    unit: string
    kind: string
    values: Array<string | number>
  }>
  n_points: number
  replications_per_point: number
  elapsed_seconds: number
  points: DesVariationPoint[]
  best_profit_point: DesVariationPoint
  best_otif_point: DesVariationPoint
  lowest_cost_point: DesVariationPoint
  all_conserved: boolean
}

export interface StochasticDisruptionSpec {
  spec_id: string
  name: string
  event_type: 'FacilityStateChange' | 'PathStateChange' | 'DemandCoefficient'
  target_id: string
  trigger_probability: number
  onset_min_day: number
  onset_max_day: number
  duration_min_days: number
  duration_mode_days: number
  duration_max_days: number
  demand_multiplier: number
}

export interface DesRiskPresetsResponse {
  project_id: string
  scenario_id: string
  horizon_days: number
  targets: {
    factories: Array<{ id: string; name: string }>
    dcs: Array<{ id: string; name: string }>
    suppliers: Array<{ id: string; name: string }>
    lanes: Array<{ id: string; name: string }>
  }
  default_disruptions: StochasticDisruptionSpec[]
}

export interface DesRiskAnalysisResponse {
  project_id: string
  scenario_id: string
  run_id: string
  persisted: boolean
  n_replications: number
  elapsed_seconds: number
  baseline_summary: {
    revenue_cny: number
    total_cost_cny: number
    profit_cny: number
    otif: number
    avg_inventory: number
  }
  shock_summary: {
    revenue_cny: number
    total_cost_cny: number
    profit_cny: number
    otif: number
    otif_p10: number
    avg_inventory: number
    dropped_qty: number
  }
  risk_kpis: {
    trigger_count: number
    trigger_rate: number
    mean_profit_loss_cny: number
    profit_at_risk_p90_cny: number
    profit_at_risk_p95_cny: number
    max_profit_loss_cny: number
    mean_otif_drop: number
    worst_otif: number
    mean_ttr_days: number
    p90_ttr_days: number
    max_ttr_days: number
    mean_tts_days: number
    min_tts_days: number
    resilience_score: number
  }
  ttr_histogram: Array<{ bucket: string; count: number; share_pct: number }>
  profit_loss_histogram: Array<{ bucket: string; count: number; share_pct: number }>
  target_vulnerability: Array<{
    target: string
    hit_count: number
    hit_rate: number
    mean_profit_loss_cny: number
    max_profit_loss_cny: number
    mean_ttr_days: number
    mean_otif_drop: number
  }>
  shock_bands: Record<string, DesBandPoint[]>
  baseline_otif_curve: Array<{ day_no: number; mean: number }>
  baseline_profit_curve: Array<{ day_no: number; mean: number }>
  replication_records: Array<{
    replication: number
    seed: number
    triggered: boolean
    events_count: number
    targets: string[]
    disruption_duration_days: number
    ttr_days: number
    tts_days: number
    baseline_profit_cny: number
    shock_profit_cny: number
    profit_loss_cny: number
    baseline_otif: number
    shock_otif: number
    otif_drop: number
    dropped_qty: number
  }>
  conservation_audit: DesConservationAudit
}

export interface DesScenarioCompareRow {
  scenario_id: string
  label: string
  is_baseline: boolean
  revenue_cny: number
  total_cost_cny: number
  profit_cny: number
  cost_delta_cny: number
  cost_delta_pct: number
  profit_delta_cny: number
  otif: number
  otif_p10: number
  otif_delta: number
  avg_inventory: number
  inv_delta: number
  total_network_inv: number
  carrying_cost_cny: number
  transport_cost_cny: number
  facility_cost_cny: number
  changeover_hours: number
  dropped_qty: number
  mean_lead_time_days: number
  conserved: boolean
  elapsed_seconds: number
}

export interface DesScenarioCompareResponse {
  project_id: string
  baseline_scenario_id: string
  n_replications: number
  elapsed_seconds: number
  rows: DesScenarioCompareRow[]
  bands_by_scenario: Record<string, Record<string, DesBandPoint[]>>
  all_conserved: boolean
  run_ids: Record<string, string>
}

export type GovernanceGateStatus =
  | 'CLEAR'
  | 'CHALLENGE_REQUIRED'
  | 'RELEASED_WITH_SIGN_OFF'
  | 'RETURNED_FOR_REVISION'

export type GovernanceSignOffDecision =
  | 'APPROVE_WITH_RISK'
  | 'RETURN_FOR_REVISION'
  | 'REQUEST_STRESS_TEST'

export interface GovernanceRoleIsolationAudit {
  role_id: string
  role_title: string
  objective: string
  allowed_fields: string[]
  blocked_fields: string[]
  slice_sha256: string
  slice_bytes: number
  snapshot_preview: Record<string, unknown>
}

export interface GovernanceKnowledgeInsight {
  insight_id: string
  title: string
  domain_tag: string
  mechanism_explanation: string
  candidate_levers: string[]
  applicable_evidence: string
}

export interface GovernanceAnomalyFinding {
  anomaly_id: string
  title: string
  severity: 'CRITICAL' | 'HIGH' | 'MEDIUM' | 'LOW'
  impact_summary: string
  verified_facts: string[]
  hypotheses_to_verify: string[]
  recommended_action: string
  technical_detail?: string
  evidence_refs?: Array<{
    evidence_id: string
    source_field: string
    observed_value: unknown
    interpretation: string
  }>
  signal_assessment?: 'DIRECT_RULE_MATCH' | 'NO_RULE_MATCH'
  causal_status?: 'NOT_ESTABLISHED'
  uncertainty_note?: string
}

export interface GovernanceEvidenceReference {
  evidence_id: string
  source_field: string
  observed_value: unknown
  interpretation: string
}

export interface GovernanceComplianceCheckItem {
  rule_id: string
  rule_name: string
  status: 'PASS' | 'WARN' | 'CHALLENGE'
  when_triggered: string
  system_action: string
  field_guidance: string
  observed_value_text: string
  threshold_text: string
  mandatory_challenge: boolean
  technical_detail?: string
}

export interface GovernancePremiseChallenge {
  challenge_id: string
  title: string
  severity: 'CRITICAL' | 'HIGH' | 'MEDIUM'
  implicit_assumption: string
  falsification_evidence: string
  failure_consequence: string
  suggested_experiment: string
  suggested_nav_target: SuggestedNavTarget
  question_for_owner: string
  mandatory_challenge: boolean
  technical_detail?: string
}

export interface GovernanceMandatoryChallengeItem {
  challenge_id: string
  source_role: 'compliance_auditor' | 'premise_falsifier'
  source_label: string
  severity: string
  title: string
  summary: string
  question: string
  suggested_action: string
}

export interface GovernanceChallengeResponseItem {
  challenge_id: string
  stance: 'ACCEPT_RISK' | 'MITIGATE_BEFORE_EXEC' | 'DISAGREE_WITH_EVIDENCE'
  response_text: string
}

export interface GovernanceSignOffRecord {
  signoff_id: string
  review_id: string
  decision: GovernanceSignOffDecision
  decision_label: string
  decider_name: string
  decider_role: string
  rationale: string
  accepted_risk_statement: string
  responses: GovernanceChallengeResponseItem[]
  created_at: string
}

export interface GovernanceReviewPacket {
  review_id: string
  project_id: string
  scenario_id: string
  run_id: string
  benchmark_run_id: string | null
  backend: string
  created_at: string
  governance_engine_version?: string
  explanation_mode?: 'READ_ONLY_RULE_EXPLANATION'
  thresholds: {
    min_otif: number
    max_single_source_cost_share: number
    max_line_utilization: number
    min_ftl_load_factor: number
    min_net_margin_ratio: number
  }
  gate_summary: {
    gate_status: GovernanceGateStatus
    gate_label: string
    mandatory_count: number
    warn_count: number
    anomaly_count: number
    blocking_reason: string
    non_veto_statement: string
    released_by?: string | null
    released_at?: string | null
  }
  isolation_audits: GovernanceRoleIsolationAudit[]
  anomalies: GovernanceAnomalyFinding[]
  compliance_checks: GovernanceComplianceCheckItem[]
  premise_challenges: GovernancePremiseChallenge[]
  knowledge_insights: GovernanceKnowledgeInsight[]
  mandatory_challenges: GovernanceMandatoryChallengeItem[]
  signoffs: GovernanceSignOffRecord[]
}

export interface GovernanceReviewSummaryItem {
  review_id: string
  project_id: string
  scenario_id: string
  run_id: string
  benchmark_run_id: string | null
  gate_status: GovernanceGateStatus
  gate_label: string
  mandatory_challenges_count: number
  anomaly_count: number
  signoffs_count: number
  created_at: string | null
}

// ---------------------------------------------------------------------------
// Phase 4 / 4.4：高管决策闭环（严格复用 /api/v1/headless/*；前端只呈现，不重算任何口径）
// ---------------------------------------------------------------------------

export type AssumptionType = 'RAW_MATERIAL_PRICE' | 'DEMAND_CHANGE' | 'TARIFF_RATE'
export type AssumptionScope = 'GLOBAL' | 'BY_RAW_SKU' | 'BY_PERIOD'
export type SiteInclusionType = 'INCLUDE' | 'CONSIDER' | 'EXCLUDE'
export type ObjectiveMode = 'MIN_COST' | 'MAX_PROFIT'
export type AopMetric = 'revenue_cny' | 'gross_profit_cny' | 'working_capital_cny' | 'otif_ratio'
export type AssumptionSetStatus = 'DRAFT' | 'ACTIVE' | 'ARCHIVED'

export interface AssumptionSetHeaderRow {
  project_id: string
  scenario_id: string
  assumption_set_id: string
  name: string
  description?: string | null
  version?: number | null
  status?: AssumptionSetStatus | null
}

export interface AssumptionRow {
  assumption_set_id: string
  assumption_type: AssumptionType
  scope: AssumptionScope
  target_id: string
  multiplier: number
  note?: string | null
  source?: string | null
}

export interface AssumptionSiteStateRow {
  assumption_set_id: string
  site_id: string
  inclusion_type: SiteInclusionType
  initially_open?: boolean | null
  note?: string | null
  source?: string | null
}

export interface AssumptionRunParamRow {
  assumption_set_id: string
  wacc_annual_rate?: number | null
  objective_mode?: ObjectiveMode | null
  note?: string | null
  source?: string | null
}

export interface AopTargetRow {
  assumption_set_id: string
  metric: AopMetric
  target_value: number
  period?: string | null
  note?: string | null
}

/** 台账五表（头 / 明细 / AOP 目标 / 站点取舍 / 运行口径参数），与后端 registry 一一对应。 */
export interface AssumptionFrames {
  assumption_set: AssumptionSetHeaderRow[]
  assumptions: AssumptionRow[]
  aop_targets: AopTargetRow[]
  site_states: AssumptionSiteStateRow[]
  run_params: AssumptionRunParamRow[]
}

export interface HeadlessValidationIssue {
  table: string
  row_id: string | null
  field: string | null
  severity: string
  code: string
  message: string
  hint: string
  row_index: number | null
}

export interface HeadlessValidationReport {
  issues: HeadlessValidationIssue[]
  counts: Record<string, number>
  blocking: boolean
  error_messages?: string[]
  warning_messages?: string[]
}

/** 假设集确认门禁判定（判定全部来自后端，前端只做呈现）。 */
export interface AssumptionGateDecision {
  project_id: string
  scenario_id: string
  assumption_set_id: string
  passed: boolean
  reason_code: string
  status_code: number
  message: string
  version_hash: string
  confirmed_version_hash: string | null
  confirmed_at: string | null
  error_count: number
  warning_count: number
  assumption_set_confirmed: boolean
  report: HeadlessValidationReport
}

export interface AssumptionValidateResponse {
  ok: boolean
  report: HeadlessValidationReport
  version_hash: string
  frames: AssumptionFrames
  assumption_set_confirmed: boolean
  note: string
}

export interface AssumptionSaveResponse {
  ok: boolean
  saved: Record<string, number>
  report: HeadlessValidationReport
  gate: AssumptionGateDecision
}

export interface AssumptionLoadResponse {
  frames: AssumptionFrames
  version_hash: string
  gate: AssumptionGateDecision
}

export interface AssumptionConfirmResponse {
  ok: boolean
  gate: AssumptionGateDecision
}

export interface TradeoffPreset {
  preset_id: string
  label: string
  intent: string
  config: Record<string, unknown>
  required_params: string[]
  pending_params: string[]
  materialized: boolean
}

export interface TradeoffVariant {
  variant_id: string
  label: string
  config: Record<string, unknown>
}

export interface TradeoffPresetsResponse {
  presets: TradeoffPreset[]
  variants: TradeoffVariant[]
}

export interface HeadlessJobItem {
  job_id: string
  job_type: string
  status: string
  batch_id?: string | null
  error_code?: string | null
  error_message?: string | null
  created_at?: string | null
  started_at?: string | null
  finished_at?: string | null
  artifact_dir?: string | null
}

export interface HeadlessJobListResponse {
  jobs: HeadlessJobItem[]
  count: number
}

export interface HeadlessJobDetailResponse {
  job: HeadlessJobItem
  links: Record<string, string>
}

export interface HeadlessJobResultResponse {
  job: HeadlessJobItem
  result: Record<string, unknown>
  manifest_summary: Record<string, unknown>
}

export interface HeadlessBatchSubmitResponse {
  batch_id: string
  status: string
  created?: boolean
  jobs: string[]
}

export interface HeadlessBatchItem {
  job_id: string
  sequence: number | null
  status: string
  error_code: string | null
  error_message: string | null
  started_at: string | null
  finished_at: string | null
}

export interface HeadlessBatchComparisonRow {
  job_id: string
  variant: Record<string, unknown> | null
  solve_status: string | null
  objective_total: number | null
  cost_breakdown: Record<string, number>
  service_level: number | null
  unmet_qty: number | null
  kpi_publishable: boolean | null
  kpi_gate_reason: string | null
  pareto_front: boolean
  recommended: boolean
}

export interface HeadlessBatchDetailResponse {
  batch: Record<string, unknown>
  items: HeadlessBatchItem[]
  progress: { total: number; by_status: Record<string, number>; succeeded: number }
  comparison: HeadlessBatchComparisonRow[]
  pareto: {
    axes: { minimize: string[]; maximize: string[] }
    front: string[]
    recommended_job_id: string | null
  }
}

export interface HeadlessDesSubmitResponse {
  job_id: string
  status: string
  created?: boolean
  links?: Record<string, string>
}

/** 方案规格（job 闭环）：NO 任务 + 可选 DES 压测任务。 */
export interface GapPlanSpec {
  no_job_id: string
  des_job_id?: string | null
  iteration?: number | null
  plan_id?: string | null
  label?: string | null
}

export interface GapMetricItem {
  metric: string
  label: string
  direction: string
  target: number | null
  actual: number | null
  shortfall: number | null
  shortfall_ratio: number | null
  status: string
  note: string
  /** 判定态：NOT_TARGETED 未设目标 / JUDGED 已判定 / DATA_MISSING 缺实际值 / CALIBER_GAP 口径残缺 */
  judge_state?: string
}

export interface GapWaterfallSegment {
  key: string
  label: string
  unit: string
  amount: number
  additive: boolean
  basis: string
  note: string
}

export interface GapTradeoffCard {
  plan_id: string
  label: string
  business_status: string
  metrics: GapMetricItem[]
  waterfall: GapWaterfallSegment[]
  /** 可加段合计；无任何可加段（无毛利口径）时为 null，绝不显示 ¥0 */
  waterfall_total_cny: number | null
  gross_profit_shortfall_cny: number | null
  working_capital_shortfall_cny: number | null
  otif_shortfall: number | null
  profit_delta_vs_baseline_cny: number | null
  working_capital_delta_vs_baseline_cny: number | null
  otif_p10_delta_vs_baseline: number | null
  otif_p10: number | null
  working_capital_cny: number | null
  working_capital_cost_cny: number | null
  cost_structure: Record<string, number>
  actions: string[]
  gap_publishable: boolean
  gap_gate_reason: string
  kpi_publishable: boolean | null
  kpi_gate_reason: string
  notes: string[]
  /** 已设 AOP 目标的指标数与其中已判定的指标数（口径不全时禁止宣称达标） */
  judged_target_count?: number
  total_target_count?: number
}

export interface GapReportResponse {
  target: Record<string, number | null>
  baseline_plan_id: string | null
  assumption_set_confirmed: boolean
  on_track_tolerance: number
  at_risk_tolerance: number
  cards: GapTradeoffCard[]
  notes: string[]
  plans?: Array<Record<string, unknown>>
  plan_sources?: Array<Record<string, unknown>>
  warnings?: string[]
  version_hash?: string
  gate?: AssumptionGateDecision
}

/** 4.3 分权式 AI 质询报告包（四角色隔离；仅强制质询、无商业否决权、不改写求解数值）。 */
export interface ExecutiveReviewResponse {
  review_id: string
  created_at: string
  governance_engine_version: string
  explanation_mode: string
  draft: boolean
  assumption_set_confirmed: boolean
  thresholds: {
    min_otif_p10: number
    max_ttr_p90_days: number
    max_excluded_site_ratio: number
    extreme_multiplier_deviation: number
    max_merge_conflicts: number
  }
  evidence_sha256: string
  gate_summary: {
    gate_status: string
    gate_label: string
    mandatory_count: number
    warn_count: number
    anomaly_count: number
    blocking_reason: string
    non_veto_statement: string
    released_by?: string | null
    released_at?: string | null
  }
  isolation_audits: GovernanceRoleIsolationAudit[]
  anomalies: GovernanceAnomalyFinding[]
  compliance_checks: GovernanceComplianceCheckItem[]
  premise_challenges: GovernancePremiseChallenge[]
  knowledge_insights: GovernanceKnowledgeInsight[]
  mandatory_challenges: GovernanceMandatoryChallengeItem[]
  non_veto_statement: string
  no_mutation_statement: string
  notes: string[]
  /** 有状态入口附加：假设集编码 / 版本哈希 / 门禁判定；无状态入口附加来源确认态。 */
  assumption_set_id?: string
  version_hash?: string
  gate?: AssumptionGateDecision
  source_assumption_confirmed?: boolean
}

export interface ExecutiveBriefArtifact {
  format: string
  path: string
  bytes: number
}

export interface ExecutiveBriefResponse {
  brief: Record<string, unknown>
  draft: boolean
  assumption_set_confirmed: boolean
  fmt: 'json' | 'html' | 'xlsx'
  artifacts: ExecutiveBriefArtifact[]
  html?: string
  governance_review_id?: string
  assumption_set_id?: string
  version_hash?: string
  gate?: AssumptionGateDecision
}
