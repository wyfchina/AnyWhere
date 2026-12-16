export type CompareMode = 'union' | 'intersection'
export type CompareScope = 'all' | 'interplant' | 'shopfloor' | 'lastmile'
export type CompareViewStyle = 'auto' | 'matrix' | 'pareto'
export type CurrencyUnit = 'USD' | 'CNY'
export type NavSection =
  | 'overview'
  | 'sop'
  | 'financials'
  | 'network'
  | 'operations'
  | 'shopfloor'
  | 'simio'
  | 'twin'
  | 'studio'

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
  alx_run_id: string
  currency: string
  cny_per_usd: number
  items: Array<{
    metric: string
    fast_loop: number | null
    alx_slow: number | null
    delta: number | null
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
  params: {
    speed_kmh: number
    circuity_factor: number
  }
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

export interface TablePreviewResponse {
  project_id: string
  scenario_id: string
  table_name: string
  columns: string[]
  total_rows: number
  offset: number
  limit: number
  rows: Array<Record<string, unknown>>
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
// 阶段 5：Simio L2 双通道联调与对账
// ============================================================

export interface SimioStagedRunItem {
  run_id: string
  case_id: string
  scenario_id: string
  mode: 'plan' | 'sim' | 'experiment'
  routing_mode: 'product' | 'order'
  contract_version: string
  table_row_counts: Record<string, number>
  updated_at: string
  has_outputs: boolean
  output_files: string[]
  table_urls: Record<string, string>
}

export interface SimioRunsListResponse {
  runs: SimioStagedRunItem[]
}

export interface StageSimioRunResponse {
  run_id: string
  manifest: Record<string, unknown> & {
    case_id?: string
    scenario_id?: string
    mode?: string
    routing_mode?: string
    input_tables?: Record<string, number>
  }
  table_urls: Record<string, string>
}

export interface SimioL1L2Metrics {
  orders: number
  completed_qty: number
  changeover_hours: number
  avg_delay_minutes: number
  otif_ratio: number
  avg_effective_cap_ratio: number
  delay_reasons: Record<string, number>
}

export interface SimioLineCapDiff {
  line_id: string
  l1_effective_cap_ratio: number
  l2_effective_cap_ratio: number
  delta: number
}

export interface SimioL1L2Diff {
  l1: SimioL1L2Metrics
  l2: SimioL1L2Metrics
  deltas: {
    changeover_hours: number
    avg_delay_minutes: number
    otif_ratio: number
    avg_effective_cap_ratio: number
    max_line_cap_ratio_diff: number
  }
  line_diffs: SimioLineCapDiff[]
}

export interface SimioRunResultResponse {
  run_id: string
  project_id: string
  scenario_id: string
  backend: string
  mode?: string
  status?: string
  orders_count?: number
  wo_rows: number
  capacity_rows: number
  persisted?: boolean
  l1_vs_l2: SimioL1L2Diff | null
}

// ============================================================
// 阶段 6：运营级数字孪生（快照推演、分级预警、应急对策权衡）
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

export interface AlertThresholds {
  safety_stock_breach_warn_ratio?: number
  safety_stock_breach_crit_ratio?: number
  otif_warn_floor?: number
  otif_crit_floor?: number
  line_utilization_warn?: number
  line_utilization_crit?: number
  dock_wait_warn_minutes?: number
  dock_wait_crit_minutes?: number
}

export interface TwinAlert {
  alert_id: string
  fingerprint: string
  snapshot_id: string
  as_of: string
  alert_type:
    | 'SAFETY_STOCK_BREACH'
    | 'CUSTOMER_OTIF_RISK'
    | 'LINE_OVERLOAD'
    | 'DOCK_QUEUE_OVERFLOW'
    | 'SUPPLY_DISRUPTION_WINDOW'
  severity: 'INFO' | 'WARNING' | 'CRITICAL'
  lifecycle_status: 'NEW' | 'PERSISTING' | 'ESCALATED' | 'RESOLVED'
  entity_type: string
  entity_id: string
  sku_id?: string | null
  period_id?: string | null
  metric_name: string
  observed_value: number
  threshold_value: number
  estimated_financial_impact_cny: number
  recommended_actions: string[]
  summary_zh: string
}

export interface ProjectedInventoryRow {
  site_id: string
  site_type: string
  sku_id: string
  initial_effective_qty: number
  in_transit_qty: number
  projected_demand_qty: number
  projected_ending_qty: number
  safety_stock_s: number
  ss_coverage_ratio: number
  stockout_penalty_cny_per_unit: number
}

export interface LineLoadRow {
  factory_id: string
  line_id: string
  period_id: string
  nominal_cap_hours: number
  processing_hours: number
  wip_load_hours: number
  changeover_loss_hours: number
  downtime_loss_hours: number
  effective_cap_ratio: number
  utilization_proxy: number
}

export interface RollingForecastResponse {
  snapshot_id: string
  as_of: string
  horizon_weeks: number
  run_id: string
  elapsed_seconds: number
  summary: Record<string, unknown>
  projected_inventory: ProjectedInventoryRow[]
  line_load: LineLoadRow[]
  alerts: {
    summary: Record<string, unknown>
    active_alerts: TwinAlert[]
    resolved_alerts: TwinAlert[]
  }
}

export interface CountermeasureOutcome {
  action_id: string
  action_type: string
  name: string
  incremental_action_cost_cny: number
  baseline_network_cost_cny: number
  after_network_cost_cny: number
  network_cost_delta_cny: number
  otif_before: number
  otif_after: number
  otif_delta: number
  stockout_orders_before: number
  stockout_orders_after: number
  saved_stockout_orders: number
  recovered_value_cny: number
  net_benefit_cny: number
  roi_ratio: number
  remaining_critical_alerts: number
  remaining_total_alerts: number
  elapsed_seconds: number
}

export interface CountermeasureTradeoffReport {
  snapshot_id: string
  alert_id: string
  baseline_summary: Record<string, unknown>
  recommended_action_id: string | null
  total_elapsed_seconds: number
  outcomes: CountermeasureOutcome[]
}

export interface EvaluateCountermeasuresResponse {
  target_alert: TwinAlert | null
  tradeoff_report: CountermeasureTradeoffReport
}

export type SopStrategyPreset =
  | 'baseline_rigid'
  | 'prebuild_overflow'
  | 'flex_capacity'
  | 'mip_optimal'

export type SopGranularity = 'monthly_18' | 'hybrid_12w_15m'

export type SopLoadStatus = 'OK' | 'WARN' | 'CRITICAL' | 'OVERFLOW'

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
  plan_baseline?: SopPreviousPlanBaseline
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
