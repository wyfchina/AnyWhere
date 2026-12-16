import type {
  AsyncJob,
  ClusterPreviewResponse,
  CompareMode,
  CompareResponse,
  CompareScope,
  CurrencyUnit,
  EtlCheckResponse,
  EvaluateCountermeasuresResponse,
  GisNetworkResponse,
  OperationsResponse,
  OperationalSnapshot,
  ProjectItem,
  ReconcileEnginesResponse,
  RollingForecastResponse,
  RunDetail,
  RunSnapshotSummary,
  ScenarioNode,
  ShopfloorComparisonResponse,
  SimioRunResultResponse,
  SimioRunsListResponse,
  SopCalibrateResponse,
  SopErpCheckResponse,
  SopExportAlxResponse,
  SopExportErpReviewResponse,
  SopGranularity,
  SopMetaResponse,
  SopPlanResponse,
  SopPlanVsActualResponse,
  SopPreviousPlanBaseline,
  SopReconcileAlxNoResponse,
  SopStrategyPreset,
  StageSimioRunResponse,
  TablePreviewResponse,
  TimeseriesResponse,
  TraceChainResponse,
  TraceListResponse,
  TwinAlert,
} from './types'

async function requestJson<T>(url: string, init?: RequestInit): Promise<T> {
  const resp = await fetch(url, init)
  if (!resp.ok) {
    let detail = `${resp.status} ${resp.statusText}`
    try {
      const errBody = (await resp.json()) as { detail?: string }
      if (errBody.detail) detail = errBody.detail
    } catch {
      // ignore non-json error bodies
    }
    throw new Error(detail)
  }
  return (await resp.json()) as T
}

export const apiClient = {
  listProjects: () => requestJson<{ projects: ProjectItem[] }>('/api/projects'),

  syncWorkspace: () =>
    requestJson<{ synced_projects: unknown[]; runs_imported: number }>('/api/projects/sync', {
      method: 'POST',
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

  triggerFastLoop: (payload: {
    project_id: string
    scenario_id: string
    max_iters?: number
    seed?: number
    info_delay_weeks?: number
  }) =>
    requestJson<AsyncJob>('/api/runs/fast-loop', {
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
  }) => {
    const q = new URLSearchParams({
      project_id: params.projectId,
      scenario_id: params.scenarioId,
      speed_kmh: String(params.speedKmh ?? 55),
      circuity_factor: String(params.circuityFactor ?? 1.25),
    })
    if (params.runId) q.set('run_id', params.runId)
    return requestJson<GisNetworkResponse>(`/api/analytics/gis?${q.toString()}`)
  },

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

  // 阶段 5：Simio L2 双通道联调
  listSimioRuns: () => requestJson<SimioRunsListResponse>('/api/simio/runs'),

  stageSimioRun: (payload: {
    project_id: string
    scenario_id: string
    run_id?: string
    source_run_id?: string | null
    mode: 'plan' | 'sim' | 'experiment'
    routing_mode: 'product' | 'order'
  }) =>
    requestJson<StageSimioRunResponse>('/api/simio/runs/stage', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    }),

  getSimioTablePage: (runId: string, tableName: string, offset = 0, limit = 100) =>
    requestJson<Array<Record<string, unknown>>>(
      `/api/simio/runs/${encodeURIComponent(runId)}/tables/${encodeURIComponent(tableName)}?offset=${offset}&limit=${limit}`,
    ),

  runSimioMcp: (payload: {
    project_id: string
    scenario_id: string
    run_id?: string
    source_run_id?: string | null
    endpoint_url: string
    mode: 'plan' | 'sim' | 'experiment'
    routing_mode: 'product' | 'order'
    expected_contract_version: string
    expected_model_name?: string | null
    max_orders?: number | null
    compare_l1: boolean
    persist: boolean
  }) =>
    requestJson<SimioRunResultResponse>('/api/simio/runs/run-mcp', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    }),

  finalizeSimioRun: (runId: string, compareL1 = true) =>
    requestJson<SimioRunResultResponse>(
      `/api/simio/runs/${encodeURIComponent(runId)}/finalize`,
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ compare_l1: compareL1 }),
      },
    ),

  // 阶段 6：运营级数字孪生
  runTwinRollingForecast: (payload: {
    project_id: string
    scenario_id: string
    snapshot: OperationalSnapshot
    previous_alerts?: TwinAlert[]
    max_iters?: number
    seed?: number
    persist?: boolean
  }) =>
    requestJson<RollingForecastResponse>('/api/twin/rolling-forecast', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    }),

  evaluateTwinCountermeasures: (payload: {
    project_id: string
    scenario_id: string
    snapshot: OperationalSnapshot
    alert_type?: string | null
    alert_index?: number
    max_iters?: number
    seed?: number
  }) =>
    requestJson<EvaluateCountermeasuresResponse>('/api/twin/countermeasures/evaluate', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    }),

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
  }) =>
    requestJson<SopPlanResponse>('/api/sop/plan', {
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
}
