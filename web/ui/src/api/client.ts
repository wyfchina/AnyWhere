import type {
  AlxOutputDirItem,
  AssumptionConfirmResponse,
  AssumptionLoadResponse,
  AssumptionSaveResponse,
  AssumptionValidateResponse,
  AsyncJob,
  ClusterPreviewResponse,
  CompareMode,
  CompareResponse,
  CompareScope,
  CreateProjectPayload,
  CurrencyUnit,
  DesConfigPayload,
  DesMetaResponse,
  DesOptimizeResponse,
  DesRiskAnalysisResponse,
  DesRiskPresetsResponse,
  DesRunResponse,
  DesScenarioCompareResponse,
  DesVariationResponse,
  EtlCheckResponse,
  ExampleProjectItem,
  ExcelImportResponse,
  ExecutiveBriefResponse,
  ExecutiveReviewResponse,
  GapReportResponse,
  GfaResponse,
  GisNetworkResponse,
  GovernanceChallengeResponseItem,
  GovernanceReviewPacket,
  GovernanceReviewSummaryItem,
  GovernanceSignOffDecision,
  GovernanceSignOffRecord,
  HeadlessBatchDetailResponse,
  HeadlessBatchSubmitResponse,
  HeadlessDesSubmitResponse,
  HeadlessJobDetailResponse,
  HeadlessJobListResponse,
  HeadlessJobResultResponse,
  OdMatrixResponse,
  OperationsResponse,
  OperationalSnapshot,
  ProjectItem,
  ProjectTemplateItem,
  ReconcileEnginesResponse,
  ResyncTableResponse,
  RoutingBackendName,
  RoutingStatusResponse,
  RunDetail,
  RunGateStatus,
  RunSnapshotSummary,
  ScanAlxDirResponse,
  ScenarioNode,
  ShopfloorComparisonResponse,
  SopCalibrateResponse,
  SopDiagnoseIisResponse,
  SopErpCheckResponse,
  SopExportAlxResponse,
  SopExportErpReviewResponse,
  SopGranularity,
  SopMetaResponse,
  SopPlanResponse,
  SopPlanVsActualResponse,
  SopPreviousPlanBaseline,
  SopReconcileAlxNoResponse,
  SopSolverPreference,
  SopStrategyPreset,
  StochasticDisruptionSpec,
  TablePreviewResponse,
  TablesSummaryResponse,
  TimeseriesResponse,
  TraceChainResponse,
  TraceListResponse,
  TradeoffPresetsResponse,
  UpdateTableResponse,
} from './types'

/**
 * 接口错误：保留 HTTP 状态码与后端结构化 detail（如 P3.1 校验报告），
 * 便于前端做单元格级错误定位；`message` 仍为可直接展示的文本。
 */
export class ApiError extends Error {
  readonly status: number
  readonly detail: unknown

  constructor(message: string, status: number, detail: unknown) {
    super(message)
    this.name = 'ApiError'
    this.status = status
    this.detail = detail
  }
}

async function requestJson<T>(url: string, init?: RequestInit): Promise<T> {
  const resp = await fetch(url, init)
  if (!resp.ok) {
    let detail = `${resp.status} ${resp.statusText}`
    let rawDetail: unknown = null
    try {
      const errBody = (await resp.json()) as {
        detail?: string | { message?: string; errors?: string[]; warnings?: string[]; report?: unknown }
      }
      rawDetail = errBody.detail ?? null
      if (typeof errBody.detail === 'string') {
        detail = errBody.detail
      } else if (errBody.detail && typeof errBody.detail === 'object') {
        const msg = errBody.detail.message || detail
        const errs = Array.isArray(errBody.detail.errors) ? errBody.detail.errors.slice(0, 3) : []
        detail = errs.length > 0 ? `${msg}: ${errs.join('；')}` : msg
      }
    } catch {
      // ignore non-json error bodies
    }
    throw new ApiError(detail, resp.status, rawDetail)
  }
  return (await resp.json()) as T
}

/** Headless API 统一前缀（4.1–4.4 共用；鉴权由后端统一 Token / 回环策略处理）。 */
const HEADLESS_BASE = '/api/v1/headless'

export const apiClient = {
  listProjects: () => requestJson<{ projects: ProjectItem[] }>('/api/projects'),

  syncWorkspace: () =>
    requestJson<{ synced_projects: unknown[]; runs_imported: number }>('/api/projects/sync', {
      method: 'POST',
    }),

  listExamples: () => requestJson<{ examples: ExampleProjectItem[] }>('/api/projects/examples'),

  listProjectTemplates: () =>
    requestJson<{ templates: ProjectTemplateItem[] }>('/api/projects/templates'),

  getMasterExcelTemplateUrl: (
    templateId: 'blank' | 'distribution_only' | 'single_factory_multi_dc' | 'multi_factory_bom' = 'distribution_only',
    includeSampleRows = true,
  ) =>
    `/api/projects/excel-template?template_id=${encodeURIComponent(templateId)}&include_sample_rows=${
      includeSampleRows ? 'true' : 'false'
    }`,

  getScenarioMasterExcelExportUrl: (projectId: string, scenarioId: string) =>
    `/api/projects/${encodeURIComponent(projectId)}/scenarios/${encodeURIComponent(scenarioId)}/export-master-excel`,

  importProjectExcel: async (
    file: File,
    opts: { projectId?: string; description?: string; dryRun: boolean },
  ): Promise<ExcelImportResponse> => {
    const form = new FormData()
    form.append('file', file)
    if (opts.projectId && opts.projectId.trim()) {
      form.append('project_id', opts.projectId.trim())
    }
    if (opts.description && opts.description.trim()) {
      form.append('description', opts.description.trim())
    }
    form.append('dry_run', opts.dryRun ? 'true' : 'false')
    return requestJson<ExcelImportResponse>('/api/projects/import-excel', {
      method: 'POST',
      body: form,
    })
  },

  createProject: (payload: CreateProjectPayload) =>
    requestJson<{
      project_id: string
      template_id: string
      case_dir: string
      scenarios: string[]
      runs_imported: number
    }>('/api/projects', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    }),

  loadExample: (exampleId: string, includeDemoRuns = true) =>
    requestJson<{
      example_id: string
      project_id: string
      scenarios: string[]
      runs_imported: number
    }>(`/api/projects/examples/${encodeURIComponent(exampleId)}/load`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ include_demo_runs: includeDemoRuns }),
    }),

  deleteProject: (projectId: string, deleteFiles = false) =>
    requestJson<{
      project_id: string
      deleted_scenarios: number
      deleted_runs: number
      deleted_reviews: number
      files_deleted?: boolean
    }>(`/api/projects/${encodeURIComponent(projectId)}?delete_files=${deleteFiles ? 'true' : 'false'}`, {
      method: 'DELETE',
    }),

  listScenarios: (projectId: string) =>
    requestJson<{ project_id: string; scenarios: ScenarioNode[] }>(
      `/api/projects/${encodeURIComponent(projectId)}/scenarios`,
    ),

  deriveScenario: (
    projectId: string,
    payload: {
      scenario_id: string
      description: string
      parent_scenario_id: string | null
      period_demand_multipliers?: Record<string, number>
      inventory_multipliers?: Array<{
        safety_stock_multiplier: number
        target_max_multiplier: number
        initial_on_hand_multiplier: number
      }>
      changeover_time_multiplier?: number
    },
  ) =>
    requestJson<{ project_id: string; scenario_id: string; scenario_name: string }>(
      `/api/projects/${encodeURIComponent(projectId)}/scenarios/derive`,
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      },
    ),

  listRuns: (projectId?: string) => {
    const qs = projectId ? `?project_id=${encodeURIComponent(projectId)}` : ''
    return requestJson<{ runs: RunSnapshotSummary[] }>(`/api/runs${qs}`)
  },

  getRunDetail: (runId: string) =>
    requestJson<RunDetail>(`/api/runs/${encodeURIComponent(runId)}`),

  compareRuns: (payload: {
    run_ids: string[]
    benchmark_run_id?: string | null
    mode: CompareMode
    scope: CompareScope
    currency: CurrencyUnit
    cny_per_usd?: number
  }) =>
    requestJson<CompareResponse>('/api/runs/compare', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    }),

  triggerMonteCarlo: (payload: {
    project_id: string
    scenario_id: string
    n_replications?: number
    demand_cv?: number
  }) =>
    requestJson<AsyncJob>('/api/runs/monte-carlo', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    }),

  importAlxResults: async (projectId: string, scenarioId: string, files: File[]) => {
    const fd = new FormData()
    for (const f of files) {
      fd.append('files', f)
    }
    return requestJson<{ run_id: string; parsed_files: string[]; capabilities: string[] }>(
      `/api/projects/${encodeURIComponent(projectId)}/scenarios/${encodeURIComponent(scenarioId)}/import-alx-results`,
      { method: 'POST', body: fd },
    )
  },

  listAlxOutputDirs: (projectId: string) =>
    requestJson<{ project_id: string; default_root: string; directories: AlxOutputDirItem[] }>(
      `/api/projects/${encodeURIComponent(projectId)}/alx-output-dirs`,
    ),

  scanAlxDir: (
    projectId: string,
    scenarioId: string,
    payload: { dir_path?: string; scan_all_subdirs?: boolean },
  ) =>
    requestJson<ScanAlxDirResponse>(
      `/api/projects/${encodeURIComponent(projectId)}/scenarios/${encodeURIComponent(scenarioId)}/scan-alx-dir`,
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      },
    ),

  reconcileEngines: (projectId: string, fastRunId: string, alxRunId: string) =>
    requestJson<ReconcileEnginesResponse>(
      `/api/analytics/reconcile-engines?project_id=${encodeURIComponent(projectId)}&fast_run_id=${encodeURIComponent(fastRunId)}&alx_run_id=${encodeURIComponent(alxRunId)}`,
    ),

  listJobs: (projectId?: string) => {
    const qs = projectId ? `?project_id=${encodeURIComponent(projectId)}` : ''
    return requestJson<{ jobs: AsyncJob[] }>(`/api/jobs${qs}`)
  },

  getGisNetwork: (params: {
    projectId: string
    scenarioId: string
    runId?: string | null
    speedKmh?: number
    circuityFactor?: number
    routingMode?: RoutingBackendName
    includePolylines?: boolean
  }) => {
    const q = new URLSearchParams({
      project_id: params.projectId,
      scenario_id: params.scenarioId,
      speed_kmh: String(params.speedKmh ?? 55),
      circuity_factor: String(params.circuityFactor ?? 1.25),
    })
    if (params.runId) q.set('run_id', params.runId)
    if (params.routingMode) q.set('routing_mode', params.routingMode)
    if (params.includePolylines) q.set('include_polylines', 'true')
    return requestJson<GisNetworkResponse>(`/api/analytics/gis?${q.toString()}`)
  },

  getRoutingStatus: (params?: { graphhopperUrl?: string; osrmUrl?: string }) => {
    const q = new URLSearchParams()
    if (params?.graphhopperUrl) q.set('graphhopper_url', params.graphhopperUrl)
    if (params?.osrmUrl) q.set('osrm_url', params.osrmUrl)
    const qs = q.toString()
    return requestJson<RoutingStatusResponse>(`/api/routing/status${qs ? `?${qs}` : ''}`)
  },

  computeOdMatrix: (payload: {
    project_id: string
    scenario_id: string
    routing_mode?: RoutingBackendName
    profile?: 'truck' | 'car' | 'van'
    graphhopper_url?: string
    osrm_url?: string
    apply_to_scenario?: boolean
    write_back_csv?: boolean
  }) =>
    requestJson<OdMatrixResponse>('/api/routing/od-matrix', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    }),

  runGfa: (payload: {
    project_id: string
    scenario_id: string
    mode?: 'fixed_k' | 'service_radius'
    k_facilities?: number
    max_service_hours?: number
    min_demand_coverage_pct?: number
    include_existing_dcs?: boolean
    new_facilities_count?: number | null
    transport_rate_cny_per_ton_km?: number
    fixed_facility_cost_cny_per_year?: number
    profile?: 'truck' | 'car' | 'van'
    routing_mode?: RoutingBackendName
    solver_preference?: SopSolverPreference
    run_k_sweep?: boolean
    k_min?: number
    k_max?: number
    include_route_polylines?: boolean
    graphhopper_url?: string
    osrm_url?: string
  }) =>
    requestJson<GfaResponse>('/api/routing/gfa', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    }),

  getTimeseries: (runIds: string[], metricName?: string) => {
    const q = new URLSearchParams({ run_ids: runIds.join(',') })
    if (metricName) q.set('metric_name', metricName)
    return requestJson<TimeseriesResponse>(`/api/analytics/timeseries?${q.toString()}`)
  },

  getShopfloor: (runIds: string[]) =>
    requestJson<ShopfloorComparisonResponse>(
      `/api/analytics/shopfloor?run_ids=${encodeURIComponent(runIds.join(','))}`,
    ),

  getOperations: (runId: string) =>
    requestJson<OperationsResponse>(
      `/api/analytics/operations?run_id=${encodeURIComponent(runId)}`,
    ),

  listTraces: (params: {
    runId: string
    rootCause?: string
    q?: string
    offset?: number
    limit?: number
  }) => {
    const qs = new URLSearchParams({
      run_id: params.runId,
      offset: String(params.offset ?? 0),
      limit: String(params.limit ?? 30),
    })
    if (params.rootCause && params.rootCause !== 'ALL') qs.set('root_cause', params.rootCause)
    if (params.q?.trim()) qs.set('q', params.q.trim())
    return requestJson<TraceListResponse>(`/api/analytics/traces?${qs.toString()}`)
  },

  getTraceChain: (runId: string, traceId: string) =>
    requestJson<TraceChainResponse>(
      `/api/analytics/traces/${encodeURIComponent(runId)}/${encodeURIComponent(traceId)}`,
    ),

  getTablesSummary: (projectId: string, scenarioId: string) =>
    requestJson<TablesSummaryResponse>(
      `/api/projects/${encodeURIComponent(projectId)}/scenarios/${encodeURIComponent(scenarioId)}/tables-summary`,
    ),

  getTablePreview: (
    projectId: string,
    scenarioId: string,
    tableName: string,
    offset = 0,
    limit = 50,
  ) =>
    requestJson<TablePreviewResponse>(
      `/api/projects/${encodeURIComponent(projectId)}/scenarios/${encodeURIComponent(scenarioId)}/tables/${encodeURIComponent(tableName)}?offset=${offset}&limit=${limit}`,
    ),

  updateTable: (
    projectId: string,
    scenarioId: string,
    tableName: string,
    payload: {
      rows: Array<Record<string, unknown>>
      dry_run?: boolean
      write_back_csv?: boolean
    },
  ) =>
    requestJson<UpdateTableResponse>(
      `/api/projects/${encodeURIComponent(projectId)}/scenarios/${encodeURIComponent(scenarioId)}/tables/${encodeURIComponent(tableName)}`,
      {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      },
    ),

  /** Slice C2：从工程库当前数据重新回写案例 CSV（不改库内数据），用于交接恢复。 */
  resyncTableCsv: (projectId: string, scenarioId: string, tableName: string) =>
    requestJson<ResyncTableResponse>(
      `/api/projects/${encodeURIComponent(projectId)}/scenarios/${encodeURIComponent(scenarioId)}/tables/${encodeURIComponent(tableName)}/csv-resync`,
      { method: 'POST' },
    ),

  /** P3.3：查询运行前输入硬门禁状态（恒 200，供界面渲染门禁状态条；无任何绕过参数）。 */
  getRunGate: (projectId: string, scenarioId: string) =>
    requestJson<RunGateStatus>(
      `/api/projects/${encodeURIComponent(projectId)}/scenarios/${encodeURIComponent(scenarioId)}/run-gate`,
    ),

  /**
   * P3.3：确认当前输入数据版本。存在任一 ERROR（422）或 CSV 待同步（409）时服务端拒绝确认，
   * 前端抛出 ApiError（detail 即门禁判定，含单元格级校验报告）。
   */
  confirmScenarioInputs: (projectId: string, scenarioId: string) =>
    requestJson<RunGateStatus>(
      `/api/projects/${encodeURIComponent(projectId)}/scenarios/${encodeURIComponent(scenarioId)}/confirm`,
      { method: 'POST' },
    ),

  runEtlCheck: (projectId: string, scenarioId: string) =>
    requestJson<EtlCheckResponse>('/api/studio/etl-check', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ project_id: projectId, scenario_id: scenarioId }),
    }),

  runClusterPreview: (payload: {
    project_id: string
    scenario_id: string
    target_skus: number
    target_customers: number
    geo_mode: 'weighted_kmeans' | 'grid'
    bom_affinity_mode: 'none' | 'signature' | 'warn_only'
  }) =>
    requestJson<ClusterPreviewResponse>('/api/studio/cluster-preview', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    }),

  triggerCalibration: (payload: {
    project_id: string
    scenario_id: string
    actuals_dir: string
    max_rounds: number
    max_evals: number
    apply_yaml: boolean
  }) =>
    requestJson<AsyncJob>('/api/studio/calibrate', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    }),

  triggerCalibrationUpload: async (payload: {
    project_id: string
    scenario_id: string
    max_rounds: number
    max_evals: number
    apply_yaml: boolean
    periodActualsFile: File
    costActualsFile?: File | null
  }) => {
    const fd = new FormData()
    fd.append('project_id', payload.project_id)
    fd.append('scenario_id', payload.scenario_id)
    fd.append('max_rounds', String(payload.max_rounds))
    fd.append('max_evals', String(payload.max_evals))
    fd.append('apply_yaml', String(payload.apply_yaml))
    fd.append('period_actuals', payload.periodActualsFile)
    if (payload.costActualsFile) {
      fd.append('cost_actuals', payload.costActualsFile)
    }
    return requestJson<AsyncJob>('/api/studio/calibrate-upload', {
      method: 'POST',
      body: fd,
    })
  },

  downloadReport: async (payload: {
    run_ids: string[]
    benchmark_run_id: string | null
    mode: CompareMode
    scope: CompareScope
    currency: CurrencyUnit
    fmt: 'html' | 'xlsx'
  }) => {
    const resp = await fetch('/api/reports/export', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    })
    if (!resp.ok) throw new Error(`导出失败: ${resp.status}`)
    const blob = await resp.blob()
    const url = URL.createObjectURL(blob)
    if (payload.fmt === 'html') {
      window.open(url, '_blank', 'noopener,noreferrer')
    } else {
      const a = document.createElement('a')
      a.href = url
      a.download = `anylo_comparison_${Date.now()}.xlsx`
      a.click()
    }
    setTimeout(() => URL.revokeObjectURL(url), 10000)
  },

  // 18 个月月度 S&OP 双模工作台
  getSopMeta: (params: { project_id: string; scenario_id?: string; horizon_months?: number }) => {
    const search = new URLSearchParams({ project_id: params.project_id })
    if (params.scenario_id) search.set('scenario_id', params.scenario_id)
    if (params.horizon_months) search.set('horizon_months', String(params.horizon_months))
    return requestJson<SopMetaResponse>(`/api/sop/meta?${search.toString()}`)
  },

  runSopPlan: (payload: {
    project_id: string
    scenario_id: string
    horizon_months?: number
    granularity?: SopGranularity
    demand_version?: string
    strategy?: SopStrategyPreset
    compare_all?: boolean
    calibrated_line_ratios?: Record<string, number>
    run_calibration?: boolean
    snapshot?: OperationalSnapshot | null
    frozen_months?: number
    slushy_months?: number
    churn_penalty_cny_per_unit?: number
    previous_plan_baseline?: SopPreviousPlanBaseline | null
    solver_preference?: SopSolverPreference
    mip_gap?: number
    strict_hard_constraints?: boolean
    require_full_demand_fulfillment?: boolean
  }) =>
    requestJson<SopPlanResponse>('/api/sop/plan', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    }),

  diagnoseSopIis: (payload: {
    project_id: string
    scenario_id: string
    horizon_months?: number
    granularity?: SopGranularity
    demand_version?: string
    strategy?: SopStrategyPreset
    solver_preference?: SopSolverPreference
    require_full_demand_fulfillment?: boolean
    calibrated_line_ratios?: Record<string, number>
    frozen_months?: number
    previous_plan_baseline?: SopPreviousPlanBaseline | null
  }) =>
    requestJson<SopDiagnoseIisResponse>('/api/sop/diagnose-iis', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    }),

  runSopCalibrate: (payload: {
    project_id: string
    scenario_id: string
    horizon_months?: number
    demand_version?: string
    target_month_id?: string | null
    seed?: number
  }) =>
    requestJson<SopCalibrateResponse>('/api/sop/calibrate', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    }),

  exportSopAlx: (payload: {
    project_id: string
    scenario_id: string
    export_type: 'NO' | 'GFA'
    horizon_months?: number
    demand_version?: string
    include_existing_dcs?: boolean
    calibrated_line_ratios?: Record<string, number>
  }) =>
    requestJson<SopExportAlxResponse>('/api/sop/export-alx', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    }),

  reconcileSopAlxNo: (payload: {
    project_id: string
    scenario_id: string
    no_path?: string
    iteration?: number
    horizon_months?: number
    demand_version?: string
    mode_b_strategy?: SopStrategyPreset
  }) =>
    requestJson<SopReconcileAlxNoResponse>('/api/sop/reconcile-alx-no', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    }),

  runSopErpCheck: (payload: {
    project_id: string
    scenario_id: string
    horizon_months?: number
    demand_version?: string
  }) =>
    requestJson<SopErpCheckResponse>('/api/sop/erp-check', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    }),

  exportSopErpReview: (payload: {
    project_id: string
    scenario_id: string
    horizon_months?: number
    granularity?: SopGranularity
    demand_version?: string
    strategy?: SopStrategyPreset
    calibrated_line_ratios?: Record<string, number>
    frozen_months?: number
    slushy_months?: number
    churn_penalty_cny_per_unit?: number
    previous_plan_baseline?: SopPreviousPlanBaseline | null
  }) =>
    requestJson<SopExportErpReviewResponse>('/api/sop/export-erp-review', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    }),

  runSopPlanVsActual: (payload: {
    project_id: string
    scenario_id: string
    horizon_months?: number
    granularity?: SopGranularity
    demand_version?: string
    strategy?: SopStrategyPreset
    calibrated_line_ratios?: Record<string, number>
    frozen_months?: number
    slushy_months?: number
    churn_penalty_cny_per_unit?: number
    previous_plan_baseline?: SopPreviousPlanBaseline | null
    simulate_actuals?: boolean
  }) =>
    requestJson<SopPlanVsActualResponse>('/api/sop/plan-vs-actual', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    }),

  getDesMeta: () => requestJson<DesMetaResponse>('/api/des/meta'),

  runDes: (payload: {
    project_id: string
    scenario_id: string
    config: DesConfigPayload
    persist_to_db?: boolean
  }) =>
    requestJson<DesRunResponse>('/api/des/run', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    }),

  optimizeDes: (payload: {
    project_id: string
    scenario_id: string
    opt_config: {
      target_otif: number
      scope: 'global_dc' | 'per_dc'
      max_evals: number
      replications_per_eval: number
      confirm_replications: number
      min_multiplier: number
      max_multiplier: number
      sla_penalty_weight?: number
      base_des_config: DesConfigPayload
    }
    persist_best_run?: boolean
    apply_to_scenario?: boolean
    write_back_csv?: boolean
  }) =>
    requestJson<DesOptimizeResponse>('/api/des/optimize', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    }),

  runDesVariation: (payload: {
    project_id: string
    scenario_id: string
    axes: Array<{ param_name: string; values: Array<string | number> }>
    replications_per_point: number
    base_config: DesConfigPayload
  }) =>
    requestJson<DesVariationResponse>('/api/des/variation', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    }),

  getDesRiskPresets: (projectId: string, scenarioId: string) =>
    requestJson<DesRiskPresetsResponse>(
      `/api/des/risk-presets?project_id=${encodeURIComponent(projectId)}&scenario_id=${encodeURIComponent(scenarioId)}`,
    ),

  runDesRiskAnalysis: (payload: {
    project_id: string
    scenario_id: string
    n_replications: number
    disruptions: StochasticDisruptionSpec[]
    include_scenario_events?: boolean
    base_config: DesConfigPayload
    persist_to_db?: boolean
  }) =>
    requestJson<DesRiskAnalysisResponse>('/api/des/risk-analysis', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    }),

  compareDesScenarios: (payload: {
    project_id: string
    scenario_ids: string[]
    config: DesConfigPayload
    persist_to_db?: boolean
  }) =>
    requestJson<DesScenarioCompareResponse>('/api/des/compare-scenarios', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    }),

  runGovernanceReview: (payload: {
    project_id: string
    scenario_id: string
    run_id: string
    benchmark_run_id?: string | null
    thresholds?: {
      min_otif?: number
      max_single_source_cost_share?: number
    }
  }) =>
    requestJson<GovernanceReviewPacket>('/api/governance/review', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    }),

  listGovernanceReviews: (projectId?: string, runId?: string) => {
    const qs = new URLSearchParams()
    if (projectId) qs.set('project_id', projectId)
    if (runId) qs.set('run_id', runId)
    return requestJson<{ reviews: GovernanceReviewSummaryItem[] }>(
      `/api/governance/reviews?${qs.toString()}`,
    )
  },

  getGovernanceReview: (reviewId: string) =>
    requestJson<GovernanceReviewPacket>(`/api/governance/reviews/${encodeURIComponent(reviewId)}`),

  submitGovernanceSignOff: (
    reviewId: string,
    payload: {
      decision: GovernanceSignOffDecision
      decider_name: string
      decider_role: string
      rationale: string
      accepted_risk_statement: string
      responses: GovernanceChallengeResponseItem[]
    },
  ) =>
    requestJson<{ signoff: GovernanceSignOffRecord; review: GovernanceReviewPacket }>(
      `/api/governance/reviews/${encodeURIComponent(reviewId)}/signoff`,
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      },
    ),

  // -------------------------------------------------------------------------
  // Phase 4 / 4.4：高管决策闭环（严格复用 4.1–4.3 既有 /api/v1/headless/* 端点；
  // 前端不重写任何校验 / 缺口计算 / 门禁判定，判定一律取后端返回）
  // -------------------------------------------------------------------------

  /** 无状态沙盘校验假设集载荷（后端统一 registry 校验 + 版本哈希；不写库）。 */
  headlessValidateAssumptions: (payload: Record<string, unknown>) =>
    requestJson<AssumptionValidateResponse>(`${HEADLESS_BASE}/assumptions/validate`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    }),

  /** 整集覆盖写入假设集（只写 4.1-2 新增独立表）。 */
  headlessSaveAssumptionSet: (assumptionSetId: string, payload: Record<string, unknown>) =>
    requestJson<AssumptionSaveResponse>(
      `${HEADLESS_BASE}/assumptions/${encodeURIComponent(assumptionSetId)}`,
      {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      },
    ),

  /** 读取已保存假设集五表 + 当前版本哈希与门禁判定（不写库）。 */
  headlessLoadAssumptionSet: (assumptionSetId: string, scope: { project_id: string; scenario_id: string }) => {
    const qs = new URLSearchParams({ project_id: scope.project_id, scenario_id: scope.scenario_id })
    return requestJson<AssumptionLoadResponse>(
      `${HEADLESS_BASE}/assumptions/${encodeURIComponent(assumptionSetId)}?${qs.toString()}`,
    )
  },

  /** 确认假设集当前版本（存在 ERROR 时后端 422 拒绝，不写确认记录）。 */
  headlessConfirmAssumptionSet: (
    assumptionSetId: string,
    scope: { project_id: string; scenario_id: string },
  ) =>
    requestJson<AssumptionConfirmResponse>(
      `${HEADLESS_BASE}/assumptions/${encodeURIComponent(assumptionSetId)}/confirm`,
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(scope),
      },
    ),

  /** 三向经营权衡预设（不给 params 只返回描述与必填槽位）。 */
  headlessTradeoffPresets: (params?: Record<string, number>) =>
    requestJson<TradeoffPresetsResponse>(`${HEADLESS_BASE}/assumptions/tradeoff-presets`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(params ? { params } : {}),
    }),

  /** 发起 NO 批跑（有状态：需工程输入版本已确认；传 assumption_set_id 时过假设集确认门禁）。 */
  headlessSubmitBatch: (payload: Record<string, unknown>) =>
    requestJson<HeadlessBatchSubmitResponse>(`${HEADLESS_BASE}/batches`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    }),

  headlessGetBatch: (batchId: string) =>
    requestJson<HeadlessBatchDetailResponse>(
      `${HEADLESS_BASE}/batches/${encodeURIComponent(batchId)}`,
    ),

  headlessListJobs: (params?: { status?: string; batch_id?: string }) => {
    const qs = new URLSearchParams()
    if (params?.status) qs.set('status', params.status)
    if (params?.batch_id) qs.set('batch_id', params.batch_id)
    const suffix = qs.toString()
    return requestJson<HeadlessJobListResponse>(
      `${HEADLESS_BASE}/jobs${suffix ? `?${suffix}` : ''}`,
    )
  },

  headlessGetJob: (jobId: string) =>
    requestJson<HeadlessJobDetailResponse>(`${HEADLESS_BASE}/jobs/${encodeURIComponent(jobId)}`),

  headlessGetJobResult: (jobId: string) =>
    requestJson<HeadlessJobResultResponse>(`${HEADLESS_BASE}/jobs/${encodeURIComponent(jobId)}/result`),

  /** NO → DES 一键压测（异步 202 + job_id）。 */
  headlessSubmitDesFromNo: (payload: Record<string, unknown>) =>
    requestJson<HeadlessDesSubmitResponse>(`${HEADLESS_BASE}/des/from-no`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    }),

  /** 无状态沙盘 AOP 缺口评估（方案 = 已解 NO job，可选附带 DES job）。 */
  headlessEvaluateGapFromJobs: (payload: Record<string, unknown>) =>
    requestJson<GapReportResponse>(`${HEADLESS_BASE}/assumptions/evaluate-gap-from-jobs`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    }),

  /** 有状态正式 AOP 缺口评估（强制假设集确认门禁）。 */
  headlessEvaluateGapFromJobsStateful: (
    assumptionSetId: string,
    payload: Record<string, unknown>,
  ) =>
    requestJson<GapReportResponse>(
      `${HEADLESS_BASE}/assumptions/${encodeURIComponent(assumptionSetId)}/evaluate-gap-from-jobs`,
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      },
    ),

  /** 无状态沙盘分权式 AI 质询（强制草稿态）。 */
  headlessExecutiveReview: (payload: Record<string, unknown>) =>
    requestJson<ExecutiveReviewResponse>(`${HEADLESS_BASE}/governance/executive-review`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    }),

  /** 有状态正式分权式 AI 质询（过假设集确认门禁 + job 闭环证据）。 */
  headlessExecutiveReviewStateful: (assumptionSetId: string, payload: Record<string, unknown>) =>
    requestJson<ExecutiveReviewResponse>(
      `${HEADLESS_BASE}/assumptions/${encodeURIComponent(assumptionSetId)}/executive-review`,
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      },
    ),

  /** 无状态沙盘高管决策简报（fmt=json|html|xlsx，强制草稿态）。 */
  headlessExecutiveBrief: (payload: Record<string, unknown>) =>
    requestJson<ExecutiveBriefResponse>(`${HEADLESS_BASE}/briefs/executive`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    }),

  /** 有状态正式高管决策简报（过假设集确认门禁 + job 闭环）。 */
  headlessExecutiveBriefStateful: (assumptionSetId: string, payload: Record<string, unknown>) =>
    requestJson<ExecutiveBriefResponse>(
      `${HEADLESS_BASE}/assumptions/${encodeURIComponent(assumptionSetId)}/briefs/executive`,
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      },
    ),

  /** 已导出简报文件下载（4.4 新增只读下载端点；只允许 exports/briefs 下的简报文件名白名单）。 */
  headlessBriefDownloadUrl: (fileName: string) =>
    `${HEADLESS_BASE}/briefs/download?file=${encodeURIComponent(fileName)}`,
}
