import { useMutation, useQuery } from '@tanstack/react-query'
import type { EChartsOption } from 'echarts'
import {
  Activity,
  AlertTriangle,
  BarChart3,
  CheckCircle2,
  ClipboardCheck,
  Compass,
  Download,
  Factory,
  FileSpreadsheet,
  GitCompareArrows,
  Layers,
  Lock,
  RefreshCw,
  Search,
  ShieldCheck,
  Truck,
  Warehouse,
} from 'lucide-react'
import { useEffect, useMemo, useState } from 'react'
import { apiClient } from '../api/client'
import type {
  ProjectItem,
  ScenarioNode,
  SopCalibrateResponse,
  SopDiagnoseIisResponse,
  SopErpCheckResponse,
  SopGranularity,
  SopHeatmapRecord,
  SopLoadStatus,
  SopPlanResponse,
  SopPlanVsActualResponse,
  SopPreviousPlanBaseline,
  SopReconcileAlxNoResponse,
  SopSolverPreference,
  SopStrategyBundle,
  SopStrategyPreset,
  SopStrategySummary,
} from '../api/types'
import { EChartBox } from '../components/EChartBox'
import { KpiCard } from '../components/KpiCard'
import { RunGateBar } from '../components/RunGateBar'
import { useWorkspaceStore } from '../store/workspaceStore'

interface SopWorkbenchPageProps {
  project: ProjectItem | undefined
  scenarios: ScenarioNode[]
}

type HeatmapPerspective = SopStrategyPreset | 'mode_a_alx_no'
type GroupFilter = 'ALL' | 'PRODUCTION' | 'WAREHOUSE' | 'TRANSPORT'

const STATUS_CELL_STYLE: Record<SopLoadStatus, string> = {
  OK: 'bg-emerald-500/12 text-emerald-700 dark:bg-emerald-500/15 dark:text-emerald-300 border-emerald-500/20',
  WARN: 'bg-amber-500/15 text-amber-700 dark:bg-amber-500/20 dark:text-amber-300 border-amber-500/30',
  CRITICAL:
    'bg-orange-500/20 text-orange-700 dark:bg-orange-500/25 dark:text-orange-300 border-orange-500/40',
  OVERFLOW:
    'bg-rose-500/20 text-rose-700 dark:bg-rose-500/25 dark:text-rose-300 border-rose-500/45 font-semibold',
}

const STATUS_BADGE_LABEL: Record<SopLoadStatus, string> = {
  OK: '安全 (<80%)',
  WARN: '预警 (80~95%)',
  CRITICAL: '紧绷 (95~100%)',
  OVERFLOW: '超载/外租/加班 (>100%)',
}

const GROUP_ICONS: Record<SopHeatmapRecord['group'], typeof Factory> = {
  PRODUCTION: Factory,
  WAREHOUSE: Warehouse,
  TRANSPORT: Truck,
}

const DETAIL_FIELD_LABELS: Record<string, string> = {
  base_cap_hours: '基础工时 (h)',
  used_hours: '实际排产工时 (h)',
  extra_shifts: '增开班次',
  overtime_hours: '加班工时 (h)',
  subcontract_qty: '外协产量 (件)',
  produced_qty: '实际产出 (件)',
  max_throughput_qty: '最大产能参考 (件)',
  production_cost_cny: '生产成本 (元)',
  penalty_cny: '惩罚/超限成本 (元)',
  own_capacity_pallets: '自有仓容 (托)',
  peak_stored_pallets: '峰值占容 (托)',
  stored_pallets: '在库占容 (托)',
  overflow_rent_pallets: '外租溢出托位 (托)',
  overflow_penalty_cny: '溢出租金成本 (元)',
  inbound_utilization: '入库吞吐利用率',
  outbound_utilization: '出库吞吐利用率',
  contract_cap_pallets: '长协运力池 (托)',
  contract_used_pallets: '长协已用 (托)',
  spot_used_pallets: '临采/现货补齐 (托)',
}

function formatQty(val: number | null | undefined): string {
  if (val === null || val === undefined || Number.isNaN(val)) return '—'
  return val.toLocaleString('zh-CN', { maximumFractionDigits: 0 })
}

function formatCny(val: number | null | undefined): string {
  if (val === null || val === undefined || Number.isNaN(val)) return '—'
  return `¥${val.toLocaleString('zh-CN', { maximumFractionDigits: 0 })}`
}

function formatCnyWan(val: number | null | undefined): string {
  if (val === null || val === undefined || Number.isNaN(val)) return '—'
  if (Math.abs(val) >= 10_000) {
    return `¥${(val / 10_000).toLocaleString('zh-CN', { maximumFractionDigits: 1 })} 万`
  }
  return formatCny(val)
}

function formatPct(val: number | null | undefined, digits = 1): string {
  if (val === null || val === undefined || Number.isNaN(val)) return '—'
  const pct = val <= 1.5 && val >= -1.5 ? val * 100 : val
  return `${pct.toFixed(digits)}%`
}

function formatDetailValue(key: string, val: number | null | undefined): string {
  if (val === null || val === undefined || Number.isNaN(val)) return '—'
  if (key.includes('utilization')) {
    return `${(val * 100).toFixed(1)}%`
  }
  if (key.includes('_cny')) {
    return formatCny(val)
  }
  return val.toLocaleString('zh-CN', { maximumFractionDigits: 1 })
}

export function SopWorkbenchPage({ project, scenarios }: SopWorkbenchPageProps) {
  const theme = useWorkspaceStore((s) => s.theme)
  const pushToast = useWorkspaceStore((s) => s.pushToast)

  const [selectedScenarioId, setSelectedScenarioId] = useState<string>('')
  const [demandVersion, setDemandVersion] = useState<string>('CONSENSUS')
  const [granularity, setGranularity] = useState<SopGranularity>('monthly_18')
  const [horizonMonths, setHorizonMonths] = useState<number>(18)
  const [activeStrategy, setActiveStrategy] = useState<SopStrategyPreset>('mip_optimal')
  const [heatmapPerspective, setHeatmapPerspective] =
    useState<HeatmapPerspective>('mip_optimal')
  const [groupFilter, setGroupFilter] = useState<GroupFilter>('ALL')
  const [selectedNoPath, setSelectedNoPath] = useState<string>('')
  const [calibratedLineRatios, setCalibratedLineRatios] = useState<Record<string, number>>({})
  const [applyCalibration, setApplyCalibration] = useState<boolean>(false)
  const [frozenMonths, setFrozenMonths] = useState<number>(1)
  const [churnPenalty, setChurnPenalty] = useState<number>(25)
  const [solverPreference, setSolverPreference] = useState<SopSolverPreference>('AUTO')
  const [lockedBaseline, setLockedBaseline] = useState<SopPreviousPlanBaseline | null>(null)
  const [selectedCell, setSelectedCell] = useState<SopHeatmapRecord | null>(null)

  const effectiveScenarioId = useMemo(() => {
    if (selectedScenarioId && scenarios.some((s) => s.scenario_id === selectedScenarioId)) {
      return selectedScenarioId
    }
    return scenarios[0]?.scenario_id ?? ''
  }, [selectedScenarioId, scenarios])

  const metaQuery = useQuery({
    queryKey: ['sop-meta', project?.project_id, effectiveScenarioId, horizonMonths],
    enabled: Boolean(project && effectiveScenarioId),
    queryFn: () =>
      apiClient.getSopMeta({
        project_id: project!.project_id,
        scenario_id: effectiveScenarioId,
        horizon_months: horizonMonths,
      }),
  })

  // P3.3 运行前输入硬门禁：未通过时禁用全部求解 / 标定 / 对账 / 复盘入口（服务端仍会二次硬阻断）
  const runGateQuery = useQuery({
    queryKey: ['run-gate', project?.project_id, effectiveScenarioId],
    enabled: Boolean(project && effectiveScenarioId),
    queryFn: () => apiClient.getRunGate(project!.project_id, effectiveScenarioId),
  })
  const gatePassed = runGateQuery.data?.passed === true

  const availableDemandVersions = useMemo(
    () => metaQuery.data?.available_demand_versions ?? ['CONSENSUS'],
    [metaQuery.data],
  )

  const effectiveDemandVersion = useMemo(() => {
    if (availableDemandVersions.includes(demandVersion)) {
      return demandVersion
    }
    return availableDemandVersions[0] ?? 'CONSENSUS'
  }, [availableDemandVersions, demandVersion])

  const availableNoSources = useMemo(
    () => metaQuery.data?.available_alx_no_sources ?? [],
    [metaQuery.data],
  )

  const effectiveNoPath = useMemo(() => {
    if (selectedNoPath && availableNoSources.some((s) => s.path === selectedNoPath)) {
      return selectedNoPath
    }
    return availableNoSources[0]?.path ?? ''
  }, [availableNoSources, selectedNoPath])

  const effectiveCalibratedRatios = useMemo(
    () => (applyCalibration ? calibratedLineRatios : undefined),
    [applyCalibration, calibratedLineRatios],
  )

  const planQuery = useQuery<SopPlanResponse>({
    queryKey: [
      'sop-plan',
      project?.project_id,
      effectiveScenarioId,
      horizonMonths,
      granularity,
      effectiveDemandVersion,
      effectiveCalibratedRatios ? JSON.stringify(effectiveCalibratedRatios) : 'raw',
      lockedBaseline ? `${lockedBaseline.plan_id}_${frozenMonths}_${churnPenalty}` : 'unlocked',
      solverPreference,
    ],
    enabled: Boolean(project && effectiveScenarioId && gatePassed),
    queryFn: () =>
      apiClient.runSopPlan({
        project_id: project!.project_id,
        scenario_id: effectiveScenarioId,
        horizon_months: horizonMonths,
        granularity,
        demand_version: effectiveDemandVersion,
        strategy: 'mip_optimal',
        compare_all: true,
        calibrated_line_ratios: effectiveCalibratedRatios,
        solver_preference: solverPreference,
        frozen_months: lockedBaseline ? frozenMonths : 0,
        slushy_months: lockedBaseline ? 2 : 0,
        churn_penalty_cny_per_unit: lockedBaseline ? churnPenalty : 0,
        previous_plan_baseline: lockedBaseline,
      }),
  })

  const calibrateMutation = useMutation<SopCalibrateResponse, Error>({
    mutationFn: () =>
      apiClient.runSopCalibrate({
        project_id: project!.project_id,
        scenario_id: effectiveScenarioId,
        horizon_months: horizonMonths,
        demand_version: effectiveDemandVersion,
        seed: 42,
      }),
    onSuccess: (res) => {
      setCalibratedLineRatios(res.calibrated_line_ratios)
      setApplyCalibration(true)
      pushToast(
        'success',
        `已完成代表周物理标定（换型 ${res.shopfloor_calibration.total_changeover_hours.toFixed(1)}h，平均排队 ${res.lastmile_calibration.avg_gate_wait_minutes.toFixed(1)} 分钟），并已回灌 S&OP`,
      )
    },
    onError: (err) => pushToast('error', `代表周标定失败：${err.message}`),
  })

  const exportMutation = useMutation({
    mutationFn: (exportType: 'NO' | 'GFA') =>
      apiClient.exportSopAlx({
        project_id: project!.project_id,
        scenario_id: effectiveScenarioId,
        export_type: exportType,
        horizon_months: horizonMonths,
        demand_version: effectiveDemandVersion,
        include_existing_dcs: true,
        calibrated_line_ratios: effectiveCalibratedRatios,
      }),
    onSuccess: (res) => {
      pushToast('success', `已生成 ${res.export_type} 工作簿：${res.file_name}`)
      window.open(res.download_url, '_blank', 'noopener')
    },
    onError: (err) => pushToast('error', `导出 ALX 工作簿失败：${err.message}`),
  })

  const reconcileMutation = useMutation<SopReconcileAlxNoResponse, Error>({
    mutationFn: () =>
      apiClient.reconcileSopAlxNo({
        project_id: project!.project_id,
        scenario_id: effectiveScenarioId,
        no_path: effectiveNoPath || undefined,
        iteration: 1,
        horizon_months: horizonMonths,
        demand_version: effectiveDemandVersion,
        mode_b_strategy: activeStrategy,
      }),
    onSuccess: (res) => {
      const revDiff = res.reconciliation.headline_diffs.revenue_diff_pct
      pushToast(
        'success',
        `已完成 Mode A (ALX NO) vs Mode B (${activeStrategy}) 实跑对账，营收偏差 ${revDiff.toFixed(2)}%`,
      )
    },
    onError: (err) => pushToast('error', `ALX NO 对账失败：${err.message}`),
  })

  const erpCheckMutation = useMutation<SopErpCheckResponse, Error>({
    mutationFn: () =>
      apiClient.runSopErpCheck({
        project_id: project!.project_id,
        scenario_id: effectiveScenarioId,
        horizon_months: horizonMonths,
        demand_version: effectiveDemandVersion,
      }),
    onSuccess: (res) => {
      pushToast(
        res.report.passed ? 'success' : 'error',
        `ERP 门禁自检完成：${res.report.summary_zh}`,
      )
    },
    onError: (err) => pushToast('error', `ERP 门禁校验失败：${err.message}`),
  })

  const exportErpReviewMutation = useMutation({
    mutationFn: () =>
      apiClient.exportSopErpReview({
        project_id: project!.project_id,
        scenario_id: effectiveScenarioId,
        horizon_months: horizonMonths,
        granularity,
        demand_version: effectiveDemandVersion,
        strategy: activeStrategy,
        calibrated_line_ratios: effectiveCalibratedRatios,
        frozen_months: lockedBaseline ? frozenMonths : 0,
        slushy_months: lockedBaseline ? 2 : 0,
        churn_penalty_cny_per_unit: lockedBaseline ? churnPenalty : 0,
        previous_plan_baseline: lockedBaseline,
      }),
    onSuccess: (res) => {
      pushToast('success', `已生成 ERP 人工复核工作簿：${res.file_name}`)
      window.open(res.download_url, '_blank', 'noopener')
    },
    onError: (err) => pushToast('error', `导出 ERP 复核包失败：${err.message}`),
  })

  const planVsActualMutation = useMutation<SopPlanVsActualResponse, Error>({
    mutationFn: () =>
      apiClient.runSopPlanVsActual({
        project_id: project!.project_id,
        scenario_id: effectiveScenarioId,
        horizon_months: horizonMonths,
        granularity,
        demand_version: effectiveDemandVersion,
        strategy: activeStrategy,
        calibrated_line_ratios: effectiveCalibratedRatios,
        frozen_months: lockedBaseline ? frozenMonths : 0,
        slushy_months: lockedBaseline ? 2 : 0,
        churn_penalty_cny_per_unit: lockedBaseline ? churnPenalty : 0,
        previous_plan_baseline: lockedBaseline,
        simulate_actuals: true,
      }),
    onSuccess: (res) => {
      pushToast(
        'success',
        `已完成 ${res.report.evaluated_periods.length} 个月 Plan vs Actual 偏差复盘（产线达产率 ${res.report.headline_kpis.production_attainment_pct.toFixed(1)}%）`,
      )
    },
    onError: (err) => pushToast('error', `Plan vs Actual 复盘失败：${err.message}`),
  })

  const diagnoseIisMutation = useMutation<SopDiagnoseIisResponse, Error>({
    mutationFn: () =>
      apiClient.diagnoseSopIis({
        project_id: project!.project_id,
        scenario_id: effectiveScenarioId,
        horizon_months: horizonMonths,
        granularity,
        demand_version: effectiveDemandVersion,
        strategy: activeStrategy,
        solver_preference: solverPreference,
        require_full_demand_fulfillment: true,
        calibrated_line_ratios: effectiveCalibratedRatios,
        frozen_months: lockedBaseline ? frozenMonths : 0,
        previous_plan_baseline: lockedBaseline,
      }),
    onSuccess: (res) => {
      if (res.feasible) {
        pushToast('success', `严格硬约束校验通过（${res.solver_name} · 无硬冲突）`)
      } else {
        pushToast(
          'error',
          `定位到不可行硬冲突（${res.iis_report?.method_label_zh ?? res.solver_name} · ${res.iis_report?.member_count ?? 0} 条冲突核成员）`,
        )
      }
    },
    onError: (err) => pushToast('error', `IIS 冲突溯源失败：${err.message}`),
  })

  const planData = planQuery.data
  const strategiesMap = planData?.strategies
  const activeBundle: SopStrategyBundle | undefined = useMemo(() => {
    if (!planData) return undefined
    if (strategiesMap && strategiesMap[activeStrategy]) {
      return strategiesMap[activeStrategy]
    }
    return planData.active_result
  }, [planData, strategiesMap, activeStrategy])

  const activeSummary: SopStrategySummary | undefined = activeBundle?.summary ?? planData?.summary

  const strategyAvgWcMap = useMemo(() => {
    const out: Record<string, number> = {}
    if (strategiesMap) {
      for (const [key, bundle] of Object.entries(strategiesMap)) {
        const rows = bundle.monthly_pnl ?? []
        const sumWc = rows.reduce((acc, r) => acc + (r.working_capital_cny ?? 0), 0)
        out[key] = rows.length > 0 ? sumWc / rows.length : (bundle.summary?.peak_working_capital_cny ?? 0)
      }
    }
    return out
  }, [strategiesMap])

  const activeAvgWorkingCapital = useMemo<number | null>(() => {
    const rows = activeBundle?.monthly_pnl ?? []
    if (rows.length > 0) {
      const sumWc = rows.reduce((acc, r) => acc + (r.working_capital_cny ?? 0), 0)
      return sumWc / rows.length
    }
    return activeSummary?.peak_working_capital_cny ?? null
  }, [activeBundle, activeSummary])

  const activeTotalOverflowMonths = useMemo<number | null>(() => {
    if (!activeSummary) return null
    return (
      (activeSummary.prod_overflow_months ?? 0) +
      (activeSummary.wh_overflow_months ?? 0) +
      (activeSummary.transport_overflow_months ?? 0)
    )
  }, [activeSummary])

  // 热力图数据源（Mode B 任一策略 或 Mode A ALX NO 实跑）
  const heatmapSourceRecords = useMemo<SopHeatmapRecord[]>(() => {
    if (heatmapPerspective === 'mode_a_alx_no' && reconcileMutation.data?.mode_a.heatmap) {
      return reconcileMutation.data.mode_a.heatmap
    }
    if (strategiesMap && strategiesMap[heatmapPerspective]) {
      return strategiesMap[heatmapPerspective].heatmap
    }
    return activeBundle?.heatmap ?? []
  }, [heatmapPerspective, reconcileMutation.data, strategiesMap, activeBundle])

  const heatmapPeriods = useMemo<string[]>(() => {
    const seen = new Set<string>()
    const ordered: string[] = []
    for (const rec of heatmapSourceRecords) {
      if (!seen.has(rec.period_id)) {
        seen.add(rec.period_id)
        ordered.push(rec.period_id)
      }
    }
    return ordered.length > 0 ? ordered : (planData?.periods ?? [])
  }, [heatmapSourceRecords, planData])

  const heatmapRows = useMemo(() => {
    const filtered =
      groupFilter === 'ALL'
        ? heatmapSourceRecords
        : heatmapSourceRecords.filter((r) => r.group === groupFilter)

    const rowMap = new Map<
      string,
      {
        key: string
        group: SopHeatmapRecord['group']
        group_label: string
        entity_id: string
        parent_id: string
        cells: Map<string, SopHeatmapRecord>
      }
    >()

    for (const rec of filtered) {
      const rowKey = `${rec.group}::${rec.entity_id}`
      let entry = rowMap.get(rowKey)
      if (!entry) {
        entry = {
          key: rowKey,
          group: rec.group,
          group_label: rec.group_label,
          entity_id: rec.entity_id,
          parent_id: rec.parent_id,
          cells: new Map(),
        }
        rowMap.set(rowKey, entry)
      }
      entry.cells.set(rec.period_id, rec)
    }

    const groupOrder: Record<SopHeatmapRecord['group'], number> = {
      PRODUCTION: 0,
      WAREHOUSE: 1,
      TRANSPORT: 2,
    }
    return Array.from(rowMap.values()).sort((a, b) => {
      const gDiff = groupOrder[a.group] - groupOrder[b.group]
      if (gDiff !== 0) return gDiff
      return a.entity_id.localeCompare(b.entity_id)
    })
  }, [heatmapSourceRecords, groupFilter])

  // 默认高亮首个异常单元格（若无异常则选首行首月）
  useEffect(() => {
    if (heatmapSourceRecords.length === 0) {
      setSelectedCell(null)
      return
    }
    const firstRisk =
      heatmapSourceRecords.find((r) => r.status_level === 'OVERFLOW') ??
      heatmapSourceRecords.find((r) => r.status_level === 'CRITICAL') ??
      heatmapSourceRecords[0]
    setSelectedCell(firstRisk)
  }, [heatmapSourceRecords])

  // 18 个月月度 P&L 与营运资金走势图
  const monthlyChartOption = useMemo<EChartsOption>(() => {
    const rows = activeBundle?.monthly_pnl ?? []
    const isDark = theme === 'dark'
    const gridColor = isDark ? '#334155' : '#e2e8f0'
    const textColor = isDark ? '#cbd5e1' : '#475569'

    const periods = rows.map((r) => r.period_id)
    const revWan = rows.map((r) => Number(((r.revenue_cny ?? 0) / 10_000).toFixed(1)))
    const costWan = rows.map((r) => Number(((r.total_cost_cny ?? 0) / 10_000).toFixed(1)))
    const profitWan = rows.map((r) => Number(((r.gross_margin_cny ?? 0) / 10_000).toFixed(1)))
    const wcWan = rows.map((r) => Number(((r.working_capital_cny ?? 0) / 10_000).toFixed(1)))

    return {
      tooltip: {
        trigger: 'axis',
        axisPointer: { type: 'cross' },
      },
      legend: {
        top: 2,
        textStyle: { color: textColor, fontSize: 11 },
      },
      grid: { top: 52, right: 58, bottom: 26, left: 54 },
      xAxis: {
        type: 'category',
        data: periods,
        axisLabel: { color: textColor, fontSize: 11 },
        axisLine: { lineStyle: { color: gridColor } },
      },
      yAxis: [
        {
          type: 'value',
          name: '营收/成本/毛利 (万元)',
          nameTextStyle: { color: textColor, fontSize: 11 },
          axisLabel: { color: textColor, fontSize: 11 },
          splitLine: { lineStyle: { color: gridColor, type: 'dashed' } },
        },
        {
          type: 'value',
          name: '营运资金 (万元)',
          nameTextStyle: { color: textColor, fontSize: 11 },
          axisLabel: { color: textColor, fontSize: 11 },
          splitLine: { show: false },
        },
      ],
      series: [
        {
          name: '月度营收',
          type: 'bar',
          data: revWan,
          itemStyle: { color: '#2563eb', borderRadius: [3, 3, 0, 0] },
          barMaxWidth: 16,
        },
        {
          name: '总成本',
          type: 'bar',
          data: costWan,
          itemStyle: { color: '#f59e0b', borderRadius: [3, 3, 0, 0] },
          barMaxWidth: 16,
        },
        {
          name: '月度毛利',
          type: 'line',
          data: profitWan,
          smooth: true,
          symbolSize: 5,
          lineStyle: { width: 2, color: '#10b981' },
          itemStyle: { color: '#10b981' },
        },
        {
          name: '库存营运资金',
          type: 'line',
          yAxisIndex: 1,
          data: wcWan,
          smooth: true,
          symbolSize: 5,
          lineStyle: { width: 2, type: 'dashed', color: '#8b5cf6' },
          itemStyle: { color: '#8b5cf6' },
        },
      ],
    }
  }, [activeBundle, theme])

  // Mode A vs Mode B 18 月营收与可变成本对账曲线
  const reconcileChartOption = useMemo<EChartsOption>(() => {
    const monthly = reconcileMutation.data?.reconciliation.monthly_comparison ?? []
    const isDark = theme === 'dark'
    const gridColor = isDark ? '#334155' : '#e2e8f0'
    const textColor = isDark ? '#cbd5e1' : '#475569'

    return {
      tooltip: { trigger: 'axis' },
      legend: { top: 2, textStyle: { color: textColor, fontSize: 11 } },
      grid: { top: 68, right: 24, bottom: 26, left: 54 },
      xAxis: {
        type: 'category',
        data: monthly.map((m) => m.period_id),
        axisLabel: { color: textColor, fontSize: 11 },
        axisLine: { lineStyle: { color: gridColor } },
      },
      yAxis: {
        type: 'value',
        name: '金额 (万元)',
        nameTextStyle: { color: textColor, fontSize: 11 },
        axisLabel: { color: textColor, fontSize: 11 },
        splitLine: { lineStyle: { color: gridColor, type: 'dashed' } },
      },
      series: [
        {
          name: 'Mode A 营收 (ALX NO)',
          type: 'line',
          data: monthly.map((m) => Number((m.mode_a_revenue_cny / 10_000).toFixed(1))),
          smooth: true,
          lineStyle: { width: 2.5, color: '#0284c7' },
          itemStyle: { color: '#0284c7' },
        },
        {
          name: 'Mode B 营收 (OR-Tools)',
          type: 'line',
          data: monthly.map((m) => Number((m.mode_b_revenue_cny / 10_000).toFixed(1))),
          smooth: true,
          lineStyle: { width: 2, type: 'dashed', color: '#22c55e' },
          itemStyle: { color: '#22c55e' },
        },
        {
          name: 'Mode A 可变成本',
          type: 'bar',
          data: monthly.map((m) => Number((m.mode_a_var_cost_cny / 10_000).toFixed(1))),
          itemStyle: { color: '#64748b', borderRadius: [2, 2, 0, 0] },
          barMaxWidth: 14,
        },
        {
          name: 'Mode B 可变成本',
          type: 'bar',
          data: monthly.map((m) => Number((m.mode_b_var_cost_cny / 10_000).toFixed(1))),
          itemStyle: { color: '#f59e0b', borderRadius: [2, 2, 0, 0] },
          barMaxWidth: 14,
        },
      ],
    }
  }, [reconcileMutation.data, theme])

  if (!project) {
    return (
      <div className="surface-card p-6 text-sm text-[var(--text-secondary)]">
        请先在左侧选择业务案例项目后再进入 18 个月月度 S&OP 匹配工作台。
      </div>
    )
  }

  return (
    <div className="space-y-5">
      {/* 顶部控制条与双模操作区 */}
      <section className="surface-card p-5 space-y-4">
        <RunGateBar gate={runGateQuery.data ?? null} loading={runGateQuery.isFetching} />
        <div className="flex flex-wrap items-start justify-between gap-4">
          <div className="space-y-1">
            <div className="flex items-center gap-2">
              <span className="inline-flex h-7 w-7 items-center justify-center rounded-md bg-[var(--accent-primary-soft)] text-[var(--accent-primary)]">
                <Compass className="h-4 w-4" />
              </span>
              <h2 className="text-base font-semibold text-[var(--text-primary)]">
                18 个月月度 S&OP 资源匹配与双模决策台
              </h2>
              {applyCalibration && (
                <span className="inline-flex items-center gap-1 rounded-full bg-[var(--positive-soft)] px-2.5 py-0.5 text-[11px] font-medium text-[var(--positive)]">
                  <CheckCircle2 className="h-3 w-3" />
                  已启用代表周标定系数
                </span>
              )}
            </div>
            <p className="text-xs text-[var(--text-secondary)]">
              模式 B（Gurobi / OR-Tools MIP）秒级对比 4 种跨期匹配策略与需求版本；模式 A 导出 60 表 ALX NO / 33 表 GFA 并回读实跑结果做逐月对账。
            </p>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              onClick={async () => {
                const res = await planQuery.refetch()
                if (res.data) {
                  pushToast(
                    'success',
                    `已完成 ${res.data.comparison_table.length} 组策略求解（${effectiveDemandVersion}）`,
                  )
                }
              }}
              disabled={planQuery.isFetching || !effectiveScenarioId || !gatePassed}
              className="inline-flex items-center gap-1.5 rounded-lg bg-[var(--accent-primary)] px-3.5 py-2 text-xs font-medium text-white shadow-sm hover:opacity-95 disabled:opacity-60 cursor-pointer"
            >
              <RefreshCw className={`h-3.5 w-3.5 ${planQuery.isFetching ? 'animate-spin' : ''}`} />
              {planQuery.isFetching ? '求解对比中…' : '秒算 4 策略对比'}
            </button>

            <button
              type="button"
              onClick={() => calibrateMutation.mutate()}
              disabled={calibrateMutation.isPending || !effectiveScenarioId || !gatePassed}
              className="inline-flex items-center gap-1.5 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface-muted)] px-3 py-2 text-xs font-medium text-[var(--text-primary)] hover:border-[var(--accent-primary)] disabled:opacity-60 cursor-pointer"
            >
              <Activity className="h-3.5 w-3.5 text-[var(--accent-primary)]" />
              {calibrateMutation.isPending ? '标定中…' : '代表周物理标定'}
            </button>

            <button
              type="button"
              onClick={() => exportMutation.mutate('NO')}
              disabled={exportMutation.isPending || !effectiveScenarioId}
              className="inline-flex items-center gap-1.5 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-3 py-2 text-xs font-medium text-[var(--text-primary)] hover:bg-[var(--bg-surface-muted)] disabled:opacity-60 cursor-pointer"
            >
              <Download className="h-3.5 w-3.5" />
              导出 ALX NO (60表)
            </button>

            <button
              type="button"
              onClick={() => exportMutation.mutate('GFA')}
              disabled={exportMutation.isPending || !effectiveScenarioId}
              className="inline-flex items-center gap-1.5 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-3 py-2 text-xs font-medium text-[var(--text-primary)] hover:bg-[var(--bg-surface-muted)] disabled:opacity-60 cursor-pointer"
            >
              <Download className="h-3.5 w-3.5" />
              导出 GFA (33表)
            </button>

            <button
              type="button"
              onClick={() => reconcileMutation.mutate()}
              disabled={reconcileMutation.isPending || !effectiveNoPath || !gatePassed}
              title={effectiveNoPath ? `数据源：${effectiveNoPath}` : '当前案例下未检测到 ALX NO 实跑目录'}
              className="inline-flex items-center gap-1.5 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-3 py-2 text-xs font-medium text-[var(--text-primary)] hover:border-[var(--accent-primary)] disabled:opacity-50 cursor-pointer"
            >
              <GitCompareArrows className="h-3.5 w-3.5 text-[var(--accent-primary)]" />
              {reconcileMutation.isPending ? '解析对账中…' : '载入 ALX NO 实跑对账'}
            </button>

            <button
              type="button"
              onClick={() => {
                if (lockedBaseline) {
                  setLockedBaseline(null)
                  pushToast('info', '已解锁上期基线，恢复全自由视野求解')
                } else if (activeBundle?.plan_baseline) {
                  setLockedBaseline(activeBundle.plan_baseline)
                  pushToast(
                    'success',
                    `已锁定当前方案为上期基线（前 ${frozenMonths} 月冻结 + 防抖惩罚 ¥${churnPenalty}/件）`,
                  )
                }
              }}
              disabled={!activeBundle?.plan_baseline && !lockedBaseline}
              className={`inline-flex items-center gap-1.5 rounded-lg border px-3 py-2 text-xs font-medium cursor-pointer disabled:opacity-50 ${
                lockedBaseline
                  ? 'border-[var(--accent-primary)] bg-[var(--accent-primary-soft)] text-[var(--accent-primary)]'
                  : 'border-[var(--border-subtle)] bg-[var(--bg-surface)] text-[var(--text-primary)] hover:border-[var(--accent-primary)]'
              }`}
            >
              <Lock className="h-3.5 w-3.5" />
              {lockedBaseline ? '已锁定上期基线（点击解锁）' : '锁定当前为上期基线'}
            </button>

            <button
              type="button"
              onClick={() => erpCheckMutation.mutate()}
              disabled={erpCheckMutation.isPending || !effectiveScenarioId}
              className="inline-flex items-center gap-1.5 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-3 py-2 text-xs font-medium text-[var(--text-primary)] hover:border-[var(--accent-primary)] disabled:opacity-60 cursor-pointer"
            >
              <ShieldCheck className="h-3.5 w-3.5 text-[var(--positive)]" />
              {erpCheckMutation.isPending ? '门禁自检中…' : 'ERP 门禁自检'}
            </button>

            <button
              type="button"
              onClick={() => exportErpReviewMutation.mutate()}
              disabled={exportErpReviewMutation.isPending || !effectiveScenarioId || !gatePassed}
              className="inline-flex items-center gap-1.5 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-3 py-2 text-xs font-medium text-[var(--text-primary)] hover:bg-[var(--bg-surface-muted)] disabled:opacity-60 cursor-pointer"
            >
              <FileSpreadsheet className="h-3.5 w-3.5" />
              导出 ERP 复核包
            </button>

            <button
              type="button"
              onClick={() => planVsActualMutation.mutate()}
              disabled={planVsActualMutation.isPending || !effectiveScenarioId || !gatePassed}
              className="inline-flex items-center gap-1.5 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-3 py-2 text-xs font-medium text-[var(--text-primary)] hover:border-[var(--accent-primary)] disabled:opacity-60 cursor-pointer"
            >
              <ClipboardCheck className="h-3.5 w-3.5 text-[var(--accent-primary)]" />
              {planVsActualMutation.isPending ? '复盘中…' : 'Plan vs Actual 复盘'}
            </button>

            <button
              type="button"
              onClick={() => diagnoseIisMutation.mutate()}
              disabled={diagnoseIisMutation.isPending || !effectiveScenarioId || !gatePassed}
              title="按严格硬约束（不允许破线松弛与强制全额履约）检测不可行冲突核（Gurobi IIS / 开源 Farkas）"
              className="inline-flex items-center gap-1.5 rounded-lg border border-rose-500/40 bg-rose-500/10 px-3 py-2 text-xs font-medium text-rose-700 dark:text-rose-300 hover:bg-rose-500/20 disabled:opacity-60 cursor-pointer"
            >
              <Search className="h-3.5 w-3.5" />
              {diagnoseIisMutation.isPending ? 'IIS 溯源中…' : 'IIS 硬冲突溯源'}
            </button>
          </div>
        </div>

        {/* 参数控制栅格 */}
        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3 pt-2 border-t border-[var(--border-subtle)]">
          <label className="block space-y-1">
            <span className="text-[11px] font-medium text-[var(--text-muted)]">基准场景</span>
            <select
              value={effectiveScenarioId}
              onChange={(e) => setSelectedScenarioId(e.target.value)}
              className="w-full rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface-muted)] px-2.5 py-1.5 text-xs text-[var(--text-primary)]"
            >
              {scenarios.map((sc) => (
                <option key={sc.scenario_id} value={sc.scenario_id}>
                  {sc.scenario_name} ({sc.scenario_id})
                </option>
              ))}
            </select>
          </label>

          <label className="block space-y-1">
            <span className="text-[11px] font-medium text-[var(--text-muted)]">需求预测版本</span>
            <select
              value={effectiveDemandVersion}
              onChange={(e) => setDemandVersion(e.target.value)}
              className="w-full rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface-muted)] px-2.5 py-1.5 text-xs text-[var(--text-primary)]"
            >
              {availableDemandVersions.map((ver) => (
                <option key={ver} value={ver}>
                  {ver}
                </option>
              ))}
            </select>
          </label>

          <label className="block space-y-1">
            <span className="text-[11px] font-medium text-[var(--text-muted)]">时间颗粒度</span>
            <select
              value={granularity}
              onChange={(e) => setGranularity(e.target.value as SopGranularity)}
              className="w-full rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface-muted)] px-2.5 py-1.5 text-xs text-[var(--text-primary)]"
            >
              <option value="monthly_18">全期月度视图 (monthly_18)</option>
              <option value="hybrid_12w_15m">前3月周+远期月 (hybrid_12w_15m)</option>
            </select>
          </label>

          <label className="block space-y-1">
            <span className="text-[11px] font-medium text-[var(--text-muted)]">规划视野</span>
            <select
              value={horizonMonths}
              onChange={(e) => setHorizonMonths(Number(e.target.value))}
              className="w-full rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface-muted)] px-2.5 py-1.5 text-xs text-[var(--text-primary)]"
            >
              <option value={12}>12 个月 (1 年)</option>
              <option value={18}>18 个月 (1.5 年 · 默认)</option>
              <option value={24}>24 个月 (2 年)</option>
            </select>
          </label>

          <label className="block space-y-1">
            <span className="text-[11px] font-medium text-[var(--text-muted)]">ALX NO 实跑目录</span>
            <select
              value={effectiveNoPath}
              onChange={(e) => setSelectedNoPath(e.target.value)}
              disabled={availableNoSources.length === 0}
              className="w-full rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface-muted)] px-2.5 py-1.5 text-xs text-[var(--text-primary)] disabled:opacity-60"
            >
              {availableNoSources.length === 0 ? (
                <option value="">未检测到已导出 NO 实跑目录</option>
              ) : (
                availableNoSources.map((src) => (
                  <option key={src.path} value={src.path}>
                    {src.label} ({src.files.length} 文件)
                  </option>
                ))
              )}
            </select>
          </label>

          <label className="block space-y-1">
            <span className="text-[11px] font-medium text-[var(--text-muted)]">冻结期月数</span>
            <select
              value={frozenMonths}
              onChange={(e) => setFrozenMonths(Number(e.target.value))}
              className="w-full rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface-muted)] px-2.5 py-1.5 text-xs text-[var(--text-primary)]"
            >
              <option value={0}>不冻结 (0 月)</option>
              <option value={1}>冻结前 1 月 (M01)</option>
              <option value={2}>冻结前 2 月 (M01–M02)</option>
            </select>
          </label>

          <label className="block space-y-1">
            <span className="text-[11px] font-medium text-[var(--text-muted)]">防抖切换惩罚</span>
            <select
              value={churnPenalty}
              onChange={(e) => setChurnPenalty(Number(e.target.value))}
              className="w-full rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface-muted)] px-2.5 py-1.5 text-xs text-[var(--text-primary)]"
            >
              <option value={0}>关闭防抖 (¥0)</option>
              <option value={25}>标准防抖 (¥25/件)</option>
              <option value={60}>强防抖 (¥60/件)</option>
            </select>
          </label>

          <label className="block space-y-1">
            <span className="text-[11px] font-medium text-[var(--text-muted)]">求解器内核</span>
            <select
              value={solverPreference}
              onChange={(e) => setSolverPreference(e.target.value as SopSolverPreference)}
              className="w-full rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface-muted)] px-2.5 py-1.5 text-xs text-[var(--text-primary)]"
            >
              <option value="AUTO">自动优选（商业优先 · 否则 HiGHS）</option>
              {(metaQuery.data?.available_solvers ?? []).map((sv) => (
                <option key={sv.id} value={sv.id} disabled={!sv.available}>
                  {sv.label_zh}
                  {sv.available ? (sv.version ? ` [${sv.version}]` : '') : `（未就绪：${sv.reason}）`}
                </option>
              ))}
            </select>
          </label>
        </div>

        {metaQuery.data && (
          <div className="flex flex-wrap items-center gap-3 text-[11px] text-[var(--text-muted)]">
            <span>
              契约表规模：仓容 {metaQuery.data.contract_counts.warehouse_capacities} 行 · 产线班次{' '}
              {metaQuery.data.contract_counts.production_shift_tiers} 行 · 运力池{' '}
              {metaQuery.data.contract_counts.transport_capacity_pools} 行 · 月度需求{' '}
              {metaQuery.data.contract_counts.monthly_demand_plan} 行
            </span>
            {applyCalibration && (
              <button
                type="button"
                onClick={() => setApplyCalibration(false)}
                className="text-[var(--accent-primary)] hover:underline cursor-pointer"
              >
                清除标定系数恢复基线
              </button>
            )}
          </div>
        )}
      </section>

      {/* 4 个顶层决策 KPI */}
      <section className="grid grid-cols-1 sm:grid-cols-2 xl:grid-cols-4 gap-4">
        <KpiCard
          label="规划期需求满足率 (Fill Rate)"
          value={activeSummary?.fill_rate ?? null}
          formatMode="percent"
          better="higher"
          subtitle={
            activeSummary
              ? `交付 ${formatQty(activeSummary.total_delivered_qty)} / 需求 ${formatQty(activeSummary.total_demand_qty)} 件 · ${activeSummary.strategy_label_zh}`
              : '等待求解…'
          }
        />
        <KpiCard
          label="规划期总营收与毛利"
          value={activeSummary?.revenue_cny ?? null}
          unit="元"
          subtitle={
            activeSummary
              ? `毛利 ${formatCnyWan(activeSummary.gross_margin_cny)}（毛利率 ${formatPct(activeSummary.gross_margin_ratio)}）· 总成本 ${formatCnyWan(activeSummary.total_cost_cny)}`
              : '等待求解…'
          }
        />
        <KpiCard
          label="月均营运资金占用"
          value={activeAvgWorkingCapital}
          unit="元"
          better="lower"
          subtitle={
            activeSummary
              ? `库存资金峰值 ${formatCnyWan(activeSummary.peak_working_capital_cny)} · 求解 ${((activeSummary.elapsed_seconds ?? 0) * 1000).toFixed(0)} ms`
              : '等待求解…'
          }
        />
        <KpiCard
          label="资源过载风险月数"
          value={activeTotalOverflowMonths}
          unit="月"
          better="lower"
          subtitle={
            activeSummary
              ? `生产 ${activeSummary.prod_overflow_months ?? 0} 月 · 仓储 ${activeSummary.wh_overflow_months ?? 0} 月 · 运力 ${activeSummary.transport_overflow_months ?? 0} 月`
              : '等待求解…'
          }
        />
      </section>

      {/* 核心区：18 个月产-仓-运资源负荷热力图 */}
      <section className="surface-card p-5 space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <h3 className="text-sm font-semibold text-[var(--text-primary)]">
              18 个月全网产-仓-运资源负荷热力图
            </h3>
            <p className="text-xs text-[var(--text-muted)]">
              点击任意月度单元格可下钻加班/外租仓/临采运力明细；支持切换 Mode B 4 种策略与 Mode A ALX NO 实跑视角。
            </p>
          </div>

          <div className="flex flex-wrap items-center gap-1.5">
            {(planData?.comparison_table ?? []).map((item) => {
              const preset = item.strategy as SopStrategyPreset
              const active = heatmapPerspective === preset
              return (
                <button
                  key={preset}
                  type="button"
                  onClick={() => {
                    setHeatmapPerspective(preset)
                    setActiveStrategy(preset)
                  }}
                  className={`rounded-md px-2.5 py-1 text-xs font-medium transition-colors cursor-pointer ${
                    active
                      ? 'bg-[var(--accent-primary)] text-white'
                      : 'bg-[var(--bg-surface-muted)] text-[var(--text-secondary)] hover:text-[var(--text-primary)]'
                  }`}
                >
                  {item.strategy_label_zh}
                </button>
              )
            })}
            {reconcileMutation.data && (
              <button
                type="button"
                onClick={() => setHeatmapPerspective('mode_a_alx_no')}
                className={`rounded-md px-2.5 py-1 text-xs font-medium transition-colors cursor-pointer ${
                  heatmapPerspective === 'mode_a_alx_no'
                    ? 'bg-sky-600 text-white'
                    : 'bg-sky-500/10 text-sky-700 dark:text-sky-300 hover:bg-sky-500/20'
                }`}
              >
                模式 A · ALX NO 实跑
              </button>
            )}
          </div>
        </div>

        {/* 层级过滤与图例 */}
        <div className="flex flex-wrap items-center justify-between gap-3 text-xs">
          <div className="flex flex-wrap items-center gap-1.5">
            {(
              [
                ['ALL', '全部资源'],
                ['PRODUCTION', '产线产能'],
                ['WAREHOUSE', '仓库容积'],
                ['TRANSPORT', '厂际运力池'],
              ] as Array<[GroupFilter, string]>
            ).map(([gid, label]) => (
              <button
                key={gid}
                type="button"
                onClick={() => setGroupFilter(gid)}
                className={`rounded-md px-2.5 py-1 border text-xs cursor-pointer ${
                  groupFilter === gid
                    ? 'border-[var(--accent-primary)] bg-[var(--accent-primary-soft)] text-[var(--accent-primary)] font-medium'
                    : 'border-[var(--border-subtle)] text-[var(--text-secondary)] hover:text-[var(--text-primary)]'
                }`}
              >
                {label}
              </button>
            ))}
          </div>

          <div className="flex flex-wrap items-center gap-2 text-[11px]">
            {(['OK', 'WARN', 'CRITICAL', 'OVERFLOW'] as SopLoadStatus[]).map((lvl) => (
              <span
                key={lvl}
                className={`inline-flex items-center rounded border px-2 py-0.5 ${STATUS_CELL_STYLE[lvl]}`}
              >
                {STATUS_BADGE_LABEL[lvl]}
              </span>
            ))}
          </div>
        </div>

        {/* 热力矩阵 */}
        <div className="overflow-x-auto rounded-lg border border-[var(--border-subtle)]">
          <table className="w-full border-collapse text-xs">
            <thead>
              <tr className="bg-[var(--bg-surface-muted)] text-[var(--text-secondary)]">
                <th className="sticky left-0 z-10 bg-[var(--bg-surface-muted)] px-3 py-2 text-left font-medium min-w-[190px] border-b border-r border-[var(--border-subtle)]">
                  资源单元 / 归属站点
                </th>
                {heatmapPeriods.map((pid) => (
                  <th
                    key={pid}
                    className="px-2 py-2 text-center font-medium min-w-[54px] border-b border-[var(--border-subtle)] mono"
                  >
                    {pid}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {heatmapRows.length === 0 ? (
                <tr>
                  <td
                    colSpan={Math.max(2, heatmapPeriods.length + 1)}
                    className="px-4 py-8 text-center text-[var(--text-muted)]"
                  >
                    {planQuery.isFetching ? '正在生成 18 个月资源负荷热力图…' : '暂无热力图数据'}
                  </td>
                </tr>
              ) : (
                heatmapRows.map((row) => {
                  const Icon = GROUP_ICONS[row.group]
                  return (
                    <tr
                      key={row.key}
                      className="border-b border-[var(--border-subtle)] last:border-b-0 hover:bg-[var(--bg-surface-muted)]/40"
                    >
                      <td className="sticky left-0 z-10 bg-[var(--bg-surface)] px-3 py-1.5 border-r border-[var(--border-subtle)]">
                        <div className="flex items-center gap-2">
                          <Icon className="h-3.5 w-3.5 shrink-0 text-[var(--text-muted)]" />
                          <div className="min-w-0">
                            <div className="truncate font-medium text-[var(--text-primary)] mono">
                              {row.entity_id}
                            </div>
                            <div className="truncate text-[10px] text-[var(--text-muted)]">
                              {row.group_label}
                              {row.parent_id && row.parent_id !== row.entity_id
                                ? ` · ${row.parent_id}`
                                : ''}
                            </div>
                          </div>
                        </div>
                      </td>
                      {heatmapPeriods.map((pid) => {
                        const cell = row.cells.get(pid)
                        if (!cell) {
                          return (
                            <td key={pid} className="px-1 py-1 text-center text-[var(--text-muted)]">
                              —
                            </td>
                          )
                        }
                        const isSelected =
                          selectedCell?.entity_id === cell.entity_id &&
                          selectedCell?.period_id === cell.period_id &&
                          selectedCell?.group === cell.group
                        return (
                          <td key={pid} className="p-1 text-center">
                            <button
                              type="button"
                              onClick={() => setSelectedCell(cell)}
                              className={`w-full rounded border px-1 py-1 text-[11px] num transition-transform cursor-pointer ${
                                STATUS_CELL_STYLE[cell.status_level]
                              } ${isSelected ? 'ring-2 ring-[var(--accent-primary)] scale-[1.03]' : ''}`}
                            >
                              {(cell.utilization_ratio * 100).toFixed(0)}%
                            </button>
                          </td>
                        )
                      })}
                    </tr>
                  )
                })
              )}
            </tbody>
          </table>
        </div>

        {/* 选中单元格下钻明细条 */}
        {selectedCell && (
          <div className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface-muted)] p-3.5 flex flex-wrap items-center justify-between gap-4">
            <div className="space-y-0.5">
              <div className="flex items-center gap-2 text-xs font-semibold text-[var(--text-primary)]">
                <span>{selectedCell.group_label}</span>
                <span className="mono">{selectedCell.entity_id}</span>
                {selectedCell.parent_id && selectedCell.parent_id !== selectedCell.entity_id && (
                  <span className="text-[var(--text-muted)]">({selectedCell.parent_id})</span>
                )}
                <span className="mono rounded bg-[var(--bg-surface)] px-1.5 py-0.5 border border-[var(--border-subtle)]">
                  {selectedCell.period_id}
                </span>
                <span
                  className={`rounded border px-2 py-0.5 text-[11px] ${STATUS_CELL_STYLE[selectedCell.status_level]}`}
                >
                  负荷 {(selectedCell.utilization_ratio * 100).toFixed(1)}% · {selectedCell.status_level}
                </span>
              </div>
            </div>
            <div className="flex flex-wrap items-center gap-4 text-xs">
              {Object.entries(selectedCell.metric_detail).map(([k, v]) => (
                <div key={k} className="space-y-0.5">
                  <div className="text-[10px] text-[var(--text-muted)]">
                    {DETAIL_FIELD_LABELS[k] ?? k}
                  </div>
                  <div className="font-medium num text-[var(--text-primary)]">
                    {formatDetailValue(k, v)}
                  </div>
                </div>
              ))}
            </div>
          </div>
        )}
      </section>

      {/* 4 策略横向对比表 + 18 月度 P&L 与营运资金走势图 */}
      <section className="grid grid-cols-1 xl:grid-cols-12 gap-5">
        <div className="xl:col-span-7 surface-card p-5 space-y-3">
          <div className="flex items-center justify-between">
            <div className="flex items-center gap-2">
              <Layers className="h-4 w-4 text-[var(--accent-primary)]" />
              <h3 className="text-sm font-semibold text-[var(--text-primary)]">
                4 策略财务与资源匹配对比（点击切换当前视图）
              </h3>
            </div>
            <span className="text-[11px] text-[var(--text-muted)]">
              需求版本：{effectiveDemandVersion} · {horizonMonths} 月
            </span>
          </div>

          <div className="overflow-x-auto">
            <table className="w-full text-xs">
              <thead>
                <tr className="border-b border-[var(--border-subtle)] text-[var(--text-muted)]">
                  <th className="py-2 pr-2 text-left font-medium">策略方案</th>
                  <th className="py-2 px-2 text-right font-medium">满足率</th>
                  <th className="py-2 px-2 text-right font-medium">总营收</th>
                  <th className="py-2 px-2 text-right font-medium">总成本</th>
                  <th className="py-2 px-2 text-right font-medium">毛利 / 率</th>
                  <th className="py-2 px-2 text-right font-medium">月均营运资金</th>
                  <th className="py-2 px-2 text-right font-medium">过载(产/仓/运)</th>
                  <th className="py-2 pl-2 text-right font-medium">耗时</th>
                </tr>
              </thead>
              <tbody>
                {(planData?.comparison_table ?? []).map((row) => {
                  const preset = row.strategy as SopStrategyPreset
                  const isActive = activeStrategy === preset
                  const totalOv =
                    (row.prod_overflow_months ?? 0) +
                    (row.wh_overflow_months ?? 0) +
                    (row.transport_overflow_months ?? 0)
                  const rowAvgWc = strategyAvgWcMap[preset] ?? row.peak_working_capital_cny
                  return (
                    <tr
                      key={row.strategy}
                      onClick={() => {
                        setActiveStrategy(preset)
                        setHeatmapPerspective(preset)
                      }}
                      className={`border-b border-[var(--border-subtle)] last:border-b-0 cursor-pointer transition-colors ${
                        isActive
                          ? 'bg-[var(--accent-primary-soft)]/50 font-medium'
                          : 'hover:bg-[var(--bg-surface-muted)]/60'
                      }`}
                    >
                      <td className="py-2.5 pr-2 text-[var(--text-primary)]">
                        <div>{row.strategy_label_zh}</div>
                        <div className="text-[10px] text-[var(--text-muted)] mono">
                          {row.strategy} · {row.solver_name ?? 'MIP'} · {row.solver_status}
                        </div>
                      </td>
                      <td className="py-2.5 px-2 text-right num text-[var(--text-primary)]">
                        {formatPct(row.fill_rate)}
                      </td>
                      <td className="py-2.5 px-2 text-right num text-[var(--text-primary)]">
                        {formatCnyWan(row.revenue_cny)}
                      </td>
                      <td className="py-2.5 px-2 text-right num text-[var(--text-secondary)]">
                        {formatCnyWan(row.total_cost_cny)}
                      </td>
                      <td className="py-2.5 px-2 text-right num text-[var(--positive)]">
                        {formatCnyWan(row.gross_margin_cny)} ({formatPct(row.gross_margin_ratio)})
                      </td>
                      <td className="py-2.5 px-2 text-right num text-[var(--text-secondary)]">
                        {formatCnyWan(rowAvgWc)}
                      </td>
                      <td className="py-2.5 px-2 text-right num">
                        <span
                          className={
                            totalOv > 0 ? 'text-[var(--warning)]' : 'text-[var(--positive)]'
                          }
                        >
                          {row.prod_overflow_months ?? 0} / {row.wh_overflow_months ?? 0} /{' '}
                          {row.transport_overflow_months ?? 0}
                        </span>
                      </td>
                      <td className="py-2.5 pl-2 text-right num text-[var(--text-muted)]">
                        {((row.elapsed_seconds ?? 0) * 1000).toFixed(0)} ms
                      </td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
        </div>

        <div className="xl:col-span-5 surface-card p-5 space-y-2">
          <div className="flex items-center justify-between">
            <div className="flex items-center gap-2">
              <BarChart3 className="h-4 w-4 text-[var(--accent-primary)]" />
              <h3 className="text-sm font-semibold text-[var(--text-primary)]">
                月度 P&L 与营运资金走势（{activeSummary?.strategy_label_zh ?? '当前策略'}）
              </h3>
            </div>
          </div>
          <EChartBox option={monthlyChartOption} height={310} />
        </div>
      </section>

      {/* 代表周物理标定闭环面板（触发后展示） */}
      {calibrateMutation.data && (
        <section className="surface-card p-5 space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div className="space-y-0.5">
              <h3 className="text-sm font-semibold text-[var(--text-primary)]">
                代表周物理标定结果（目标窗口：{calibrateMutation.data.target_month_id}）
              </h3>
              <p className="text-xs text-[var(--text-muted)]">
                将代表周车间换型损失（{calibrateMutation.data.shopfloor_calibration.adapter_level} · 工单{' '}
                {calibrateMutation.data.shopfloor_calibration.orders_count} 笔 · 换型{' '}
                {calibrateMutation.data.shopfloor_calibration.total_changeover_hours.toFixed(1)} h）与末端配送装车率/月台排队时长回灌 18 个月 S&OP 模型。
              </p>
            </div>
            <button
              type="button"
              onClick={() => {
                setApplyCalibration((v) => !v)
              }}
              className="rounded-lg border border-[var(--accent-primary)] px-3 py-1.5 text-xs font-medium text-[var(--accent-primary)] hover:bg-[var(--accent-primary-soft)] cursor-pointer"
            >
              {applyCalibration ? '当前已应用至 S&OP（点击切换回原始口径）' : '应用标定系数重算 S&OP'}
            </button>
          </div>

          <div className="grid grid-cols-1 lg:grid-cols-3 gap-4">
            {/* 车间有效工时折扣 */}
            <div className="rounded-lg border border-[var(--border-subtle)] p-3.5 space-y-2">
              <div className="text-xs font-semibold text-[var(--text-primary)]">
                1. 产线有效产能折扣系数
              </div>
              <table className="w-full text-xs">
                <thead>
                  <tr className="border-b border-[var(--border-subtle)] text-[var(--text-muted)]">
                    <th className="py-1.5 text-left font-medium">产线</th>
                    <th className="py-1.5 text-right font-medium">标定前</th>
                    <th className="py-1.5 text-right font-medium">标定后</th>
                    <th className="py-1.5 text-right font-medium">变化</th>
                  </tr>
                </thead>
                <tbody>
                  {calibrateMutation.data.shopfloor_calibration.line_ratios.map((ln) => (
                    <tr key={ln.line_id} className="border-b border-[var(--border-subtle)] last:border-b-0">
                      <td className="py-1.5 mono text-[var(--text-primary)]">{ln.line_id}</td>
                      <td className="py-1.5 text-right num text-[var(--text-muted)]">
                        {(ln.before_ratio * 100).toFixed(1)}%
                      </td>
                      <td className="py-1.5 text-right num font-medium text-[var(--text-primary)]">
                        {(ln.after_ratio * 100).toFixed(1)}%
                      </td>
                      <td className="py-1.5 text-right num text-[var(--warning)]">
                        {(ln.delta * 100).toFixed(1)}%
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>

            {/* 末端 VRP 装车率与月台吞吐修正 */}
            <div className="rounded-lg border border-[var(--border-subtle)] p-3.5 space-y-2">
              <div className="text-xs font-semibold text-[var(--text-primary)]">
                2. 末端装车率与月台排队修正（路线 {calibrateMutation.data.lastmile_calibration.total_routes} 条）
              </div>
              <table className="w-full text-xs">
                <thead>
                  <tr className="border-b border-[var(--border-subtle)] text-[var(--text-muted)]">
                    <th className="py-1.5 text-left font-medium">DC 站点</th>
                    <th className="py-1.5 text-right font-medium">实测装车率</th>
                    <th className="py-1.5 text-right font-medium">排队(分)</th>
                    <th className="py-1.5 text-right font-medium">出库吞吐修正</th>
                  </tr>
                </thead>
                <tbody>
                  {calibrateMutation.data.lastmile_calibration.dc_metrics.map((dc) => (
                    <tr key={dc.dc_id} className="border-b border-[var(--border-subtle)] last:border-b-0">
                      <td className="py-1.5 mono text-[var(--text-primary)]">{dc.dc_id}</td>
                      <td className="py-1.5 text-right num text-[var(--text-primary)]">
                        {(dc.calibrated_load_factor * 100).toFixed(1)}%
                      </td>
                      <td className="py-1.5 text-right num text-[var(--text-secondary)]">
                        {dc.avg_gate_wait_minutes.toFixed(1)}
                      </td>
                      <td className="py-1.5 text-right num text-[var(--text-secondary)]">
                        {dc.outbound_cap_before.toFixed(0)} → {dc.outbound_cap_after.toFixed(0)}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>

            {/* 对 18 月 S&OP 影响传导 */}
            <div className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface-muted)] p-3.5 space-y-2.5">
              <div className="text-xs font-semibold text-[var(--text-primary)]">
                3. 对 18 个月 S&OP 的定量传导影响
              </div>
              <div className="space-y-2 text-xs">
                <div className="flex justify-between">
                  <span className="text-[var(--text-muted)]">18 月总成本变化</span>
                  <span className="num font-medium text-[var(--text-primary)]">
                    {formatCnyWan(calibrateMutation.data.sop_impact.before_total_cost_cny)} →{' '}
                    {formatCnyWan(calibrateMutation.data.sop_impact.after_total_cost_cny)}（
                    {calibrateMutation.data.sop_impact.cost_delta_cny >= 0 ? '+' : ''}
                    {formatCnyWan(calibrateMutation.data.sop_impact.cost_delta_cny)}）
                  </span>
                </div>
                <div className="flex justify-between">
                  <span className="text-[var(--text-muted)]">满足率变化</span>
                  <span className="num text-[var(--text-primary)]">
                    {formatPct(calibrateMutation.data.sop_impact.before_fill_rate)} →{' '}
                    {formatPct(calibrateMutation.data.sop_impact.after_fill_rate)}
                  </span>
                </div>
                <div className="flex justify-between">
                  <span className="text-[var(--text-muted)]">生产过载月数</span>
                  <span className="num text-[var(--text-primary)]">
                    {calibrateMutation.data.sop_impact.before_prod_overflow_months} 月 →{' '}
                    {calibrateMutation.data.sop_impact.after_prod_overflow_months} 月
                  </span>
                </div>
                <div className="flex justify-between">
                  <span className="text-[var(--text-muted)]">运力溢出月数</span>
                  <span className="num text-[var(--text-primary)]">
                    {calibrateMutation.data.sop_impact.before_transport_overflow_months} 月 →{' '}
                    {calibrateMutation.data.sop_impact.after_transport_overflow_months} 月
                  </span>
                </div>
              </div>
            </div>
          </div>
        </section>
      )}

      {/* Mode A (ALX NO 实跑) vs Mode B (MIP) 跨引擎对账面板 */}
      {reconcileMutation.data && (
        <section className="surface-card p-5 space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div className="space-y-0.5">
              <h3 className="text-sm font-semibold text-[var(--text-primary)]">
                Mode A (ALX NO 实跑) vs Mode B (自研 MIP) 跨引擎对账
              </h3>
              <p className="text-xs text-[var(--text-muted)]">
                {reconcileMutation.data.reconciliation.headline_diffs.other_fixed_cost_note ??
                  '对比两套求解器在 18 个月全期营收、满足率及各类可变成本口径上的偏差。'}
              </p>
            </div>
            <div className="flex flex-wrap items-center gap-2 text-xs">
              <span className="rounded-md bg-[var(--bg-surface-muted)] px-2.5 py-1 num">
                满足率差值：
                {reconcileMutation.data.reconciliation.headline_diffs.fill_rate_diff.toFixed(4)}
              </span>
              <span className="rounded-md bg-[var(--bg-surface-muted)] px-2.5 py-1 num">
                营收偏差：
                {reconcileMutation.data.reconciliation.headline_diffs.revenue_diff_pct.toFixed(2)}%
              </span>
              <span className="rounded-md bg-[var(--bg-surface-muted)] px-2.5 py-1 num">
                可变成本偏差：
                {reconcileMutation.data.reconciliation.headline_diffs.variable_cost_diff_pct.toFixed(
                  2,
                )}
                %
              </span>
              <span className="rounded-md bg-[var(--bg-surface-muted)] px-2.5 py-1 num">
                总成本偏差：
                {reconcileMutation.data.reconciliation.headline_diffs.total_cost_diff_pct.toFixed(2)}
                %
              </span>
            </div>
          </div>

          <div className="grid grid-cols-1 lg:grid-cols-12 gap-5">
            <div className="lg:col-span-5 overflow-x-auto">
              <table className="w-full text-xs">
                <thead>
                  <tr className="border-b border-[var(--border-subtle)] text-[var(--text-muted)]">
                    <th className="py-2 text-left font-medium">成本与营收分项</th>
                    <th className="py-2 text-right font-medium">Mode A (ALX NO)</th>
                    <th className="py-2 text-right font-medium">Mode B (MIP)</th>
                    <th className="py-2 text-right font-medium">差异 (B - A)</th>
                  </tr>
                </thead>
                <tbody>
                  {reconcileMutation.data.reconciliation.cost_comparison.map((row) => (
                    <tr
                      key={row.item}
                      className="border-b border-[var(--border-subtle)] last:border-b-0"
                    >
                      <td className="py-2 text-[var(--text-primary)]">{row.item}</td>
                      <td className="py-2 text-right num text-[var(--text-primary)]">
                        {formatCnyWan(row.mode_a_cny)}
                      </td>
                      <td className="py-2 text-right num text-[var(--text-secondary)]">
                        {formatCnyWan(row.mode_b_cny)}
                      </td>
                      <td
                        className={`py-2 text-right num ${
                          Math.abs(row.delta_cny) < 10_000
                            ? 'text-[var(--positive)]'
                            : 'text-[var(--warning)]'
                        }`}
                      >
                        {row.delta_cny >= 0 ? '+' : ''}
                        {formatCnyWan(row.delta_cny)}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>

            <div className="lg:col-span-7">
              <EChartBox option={reconcileChartOption} height={260} />
            </div>
          </div>
        </section>
      )}

      {/* 阶段 S4 + IIS：滚动冻结稳定性、不可行冲突核中文溯源与 ERP 门禁体检 */}
      {(lockedBaseline ||
        (activeBundle?.diagnostics && activeBundle.diagnostics.length > 0) ||
        activeBundle?.iis_report?.has_iis ||
        diagnoseIisMutation.data ||
        erpCheckMutation.data) && (
        <section className="surface-card p-5 space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div className="flex items-center gap-2">
              <AlertTriangle className="h-4 w-4 text-[var(--warning)]" />
              <h3 className="text-sm font-semibold text-[var(--text-primary)]">
                战术滚动稳定性、不可行冲突核 (IIS) 溯源与 ERP 门禁结果
              </h3>
            </div>
            {activeBundle?.stability_metrics?.has_previous_baseline && (
              <div className="flex flex-wrap items-center gap-2 text-xs">
                <span className="rounded-md bg-[var(--positive-soft)] px-2.5 py-1 text-[var(--positive)] num">
                  冻结期遵循率：{activeBundle.stability_metrics.frozen_lock_adherence_pct.toFixed(1)}%
                </span>
                <span className="rounded-md bg-[var(--bg-surface-muted)] px-2.5 py-1 num">
                  生产改排率：{activeBundle.stability_metrics.prod_churn_pct.toFixed(1)}%（
                  {formatQty(activeBundle.stability_metrics.prod_churn_qty)} 件）
                </span>
                <span className="rounded-md bg-[var(--bg-surface-muted)] px-2.5 py-1 num">
                  调拨改配率：{activeBundle.stability_metrics.shipment_churn_pct.toFixed(1)}%
                </span>
              </div>
            )}
          </div>

          {erpCheckMutation.data && (
            <div
              className={`rounded-lg border p-3 text-xs ${
                erpCheckMutation.data.report.passed
                  ? 'border-emerald-500/30 bg-emerald-500/10 text-[var(--text-primary)]'
                  : 'border-rose-500/40 bg-rose-500/10 text-[var(--text-primary)]'
              }`}
            >
              <div className="font-medium">
                ERP 门禁自检：{erpCheckMutation.data.report.summary_zh}（HARD_BLOCK{' '}
                {erpCheckMutation.data.report.hard_block_count} / WARN{' '}
                {erpCheckMutation.data.report.warn_count}）
              </div>
            </div>
          )}

          {activeBundle?.diagnostics && activeBundle.diagnostics.length > 0 && (
            <div className="space-y-2">
              {activeBundle.diagnostics.map((d, idx) => (
                <div
                  key={`${d.category}_${d.period_id}_${idx}`}
                  className={`rounded-lg border px-3.5 py-2.5 text-xs ${
                    d.severity === 'CRITICAL'
                      ? 'border-rose-500/40 bg-rose-500/10'
                      : 'border-amber-500/30 bg-amber-500/10'
                  }`}
                >
                  <div className="font-medium text-[var(--text-primary)]">
                    [{d.severity}] {d.summary_zh}
                  </div>
                  {d.suggested_actions_zh.length > 0 && (
                    <div className="mt-1 text-[11px] text-[var(--text-secondary)]">
                      建议：{d.suggested_actions_zh.join(' ')}
                    </div>
                  )}
                </div>
              ))}
            </div>
          )}

          {(() => {
            const activeIis = activeBundle?.iis_report?.has_iis
              ? activeBundle.iis_report
              : diagnoseIisMutation.data?.iis_report
            const iisProbe = diagnoseIisMutation.data
            if (!activeIis?.has_iis && !iisProbe) return null
            if (iisProbe?.feasible && !activeIis?.has_iis) {
              return (
                <div className="rounded-lg border border-emerald-500/30 bg-emerald-500/10 p-3.5 text-xs text-[var(--text-primary)]">
                  <div className="font-semibold">
                    IIS 严格硬约束核验通过 · 策略 {iisProbe.strategy}（{iisProbe.solver_name}）存在可行解
                  </div>
                  <div className="mt-1 text-[11px] text-[var(--text-secondary)]">
                    已开启「禁止产线/仓容破线松弛 + 强制 100% 需求履约」，所有硬约束均自洽（耗时{' '}
                    {(iisProbe.elapsed_seconds * 1000).toFixed(0)} ms）。
                  </div>
                </div>
              )
            }
            if (!activeIis?.has_iis) return null
            return (
              <div className="rounded-lg border border-rose-500/40 bg-rose-500/8 p-4 space-y-3 text-xs">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="font-semibold text-rose-700 dark:text-rose-300">
                    极小不可行冲突核 (IIS) 中文溯源报告
                    {iisProbe ? ` · 策略 ${iisProbe.strategy}` : ''}
                  </div>
                  <div className="flex flex-wrap items-center gap-2 text-[11px]">
                    <span className="rounded bg-rose-500/15 px-2 py-0.5 text-rose-700 dark:text-rose-300 font-medium">
                      {activeIis.method_label_zh}
                    </span>
                    <span className="rounded bg-[var(--bg-surface)] border border-[var(--border-subtle)] px-2 py-0.5 mono">
                      {activeIis.solver_name}
                    </span>
                    <span className="rounded bg-[var(--bg-surface)] border border-[var(--border-subtle)] px-2 py-0.5 num">
                      {activeIis.member_count} 项冲突成员 · {(activeIis.elapsed_seconds * 1000).toFixed(0)} ms
                    </span>
                  </div>
                </div>

                <p className="text-[var(--text-primary)] leading-relaxed">{activeIis.summary_zh}</p>

                {activeIis.members.length > 0 && (
                  <div className="overflow-x-auto rounded-md border border-[var(--border-subtle)] bg-[var(--bg-surface)]">
                    <table className="w-full text-xs">
                      <thead>
                        <tr className="border-b border-[var(--border-subtle)] bg-[var(--bg-surface-muted)] text-[var(--text-muted)]">
                          <th className="py-2 px-2.5 text-left font-medium">冲突类别</th>
                          <th className="py-2 px-2.5 text-left font-medium">期间</th>
                          <th className="py-2 px-2.5 text-left font-medium">涉及对象</th>
                          <th className="py-2 px-2.5 text-left font-medium">业务约束说明</th>
                          <th className="py-2 px-2.5 text-left font-medium">调整建议</th>
                        </tr>
                      </thead>
                      <tbody>
                        {activeIis.members.map((m, idx) => (
                          <tr
                            key={`${m.name}_${m.kind}_${idx}`}
                            className="border-b border-[var(--border-subtle)] last:border-b-0"
                          >
                            <td className="py-2 px-2.5 whitespace-nowrap font-medium text-rose-700 dark:text-rose-300">
                              {m.category_label_zh}
                            </td>
                            <td className="py-2 px-2.5 mono whitespace-nowrap">{m.period_id}</td>
                            <td className="py-2 px-2.5 mono whitespace-nowrap">
                              {m.entity_id || m.name}
                              {m.sku_id ? ` · ${m.sku_id}` : ''}
                            </td>
                            <td className="py-2 px-2.5 text-[var(--text-primary)]">{m.description_zh}</td>
                            <td className="py-2 px-2.5 text-[var(--text-secondary)]">
                              {m.suggested_action_zh}
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}

                {activeIis.suggested_actions_zh.length > 0 && (
                  <div className="rounded-md bg-[var(--bg-surface)]/80 border border-[var(--border-subtle)] p-2.5 text-[11px] text-[var(--text-secondary)]">
                    <span className="font-semibold text-[var(--text-primary)]">优先解耦动作：</span>
                    {activeIis.suggested_actions_zh.join(' ')}
                  </div>
                )}
              </div>
            )
          })()}
        </section>
      )}

      {/* 阶段 S4：月度 Plan vs Actual 滚动偏差复盘 */}
      {planVsActualMutation.data && (
        <section className="surface-card p-5 space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div className="space-y-0.5">
              <h3 className="text-sm font-semibold text-[var(--text-primary)]">
                月度 Plan vs Actual 滚动偏差复盘
                {planVsActualMutation.data.simulated ? '（示例实绩演练模式）' : ''}
              </h3>
              <p className="text-xs text-[var(--text-muted)]">
                评估期：{planVsActualMutation.data.report.evaluated_periods.join(' · ')}
              </p>
            </div>
            <div className="flex flex-wrap items-center gap-2 text-xs">
              <span className="rounded-md bg-[var(--bg-surface-muted)] px-2.5 py-1 num">
                预测误差 (WAPE)：
                {planVsActualMutation.data.report.headline_kpis.demand_wape_pct.toFixed(1)}%
              </span>
              <span className="rounded-md bg-[var(--bg-surface-muted)] px-2.5 py-1 num">
                产线达产率：
                {planVsActualMutation.data.report.headline_kpis.production_attainment_pct.toFixed(1)}%
              </span>
              <span className="rounded-md bg-[var(--bg-surface-muted)] px-2.5 py-1 num">
                运费偏差：
                {planVsActualMutation.data.report.headline_kpis.freight_variance_cny >= 0 ? '+' : ''}
                {formatCnyWan(planVsActualMutation.data.report.headline_kpis.freight_variance_cny)}（
                {planVsActualMutation.data.report.headline_kpis.freight_variance_pct >= 0 ? '+' : ''}
                {planVsActualMutation.data.report.headline_kpis.freight_variance_pct.toFixed(1)}%）
              </span>
              {Object.keys(
                planVsActualMutation.data.report.next_cycle_calibration_hints
                  .suggested_calibrated_line_ratios ?? {},
              ).length > 0 && (
                <button
                  type="button"
                  onClick={() => {
                    const ratios =
                      planVsActualMutation.data?.report.next_cycle_calibration_hints
                        .suggested_calibrated_line_ratios ?? {}
                    setCalibratedLineRatios(ratios)
                    setApplyCalibration(true)
                    pushToast('success', '已采纳 Plan vs Actual 建议的产线有效工时折损系数并重算')
                  }}
                  className="rounded-md border border-[var(--accent-primary)] px-2.5 py-1 text-xs font-medium text-[var(--accent-primary)] hover:bg-[var(--accent-primary-soft)] cursor-pointer"
                >
                  应用下月产线校准建议
                </button>
              )}
            </div>
          </div>

          <div className="grid grid-cols-1 lg:grid-cols-12 gap-5">
            <div className="lg:col-span-7 overflow-x-auto">
              <table className="w-full text-xs">
                <thead>
                  <tr className="border-b border-[var(--border-subtle)] text-[var(--text-muted)]">
                    <th className="py-2 text-left font-medium">月份</th>
                    <th className="py-2 text-right font-medium">需求(计划/实绩)</th>
                    <th className="py-2 text-right font-medium">偏差</th>
                    <th className="py-2 text-right font-medium">产线产出(计划/实绩)</th>
                    <th className="py-2 text-right font-medium">达产率</th>
                    <th className="py-2 text-right font-medium">运费偏差</th>
                  </tr>
                </thead>
                <tbody>
                  {planVsActualMutation.data.report.monthly_variance.map((row) => (
                    <tr
                      key={row.period_id}
                      className="border-b border-[var(--border-subtle)] last:border-b-0"
                    >
                      <td className="py-2 mono text-[var(--text-primary)]">{row.period_id}</td>
                      <td className="py-2 text-right num text-[var(--text-primary)]">
                        {formatQty(row.demand_plan_qty)} / {formatQty(row.demand_actual_qty)}
                      </td>
                      <td className="py-2 text-right num text-[var(--text-secondary)]">
                        {row.demand_bias_pct >= 0 ? '+' : ''}
                        {row.demand_bias_pct.toFixed(1)}%
                      </td>
                      <td className="py-2 text-right num text-[var(--text-primary)]">
                        {formatQty(row.prod_plan_qty)} / {formatQty(row.prod_actual_qty)}
                      </td>
                      <td className="py-2 text-right num text-[var(--positive)]">
                        {row.prod_attainment_pct.toFixed(1)}%
                      </td>
                      <td className="py-2 text-right num text-[var(--warning)]">
                        {row.freight_variance_cny >= 0 ? '+' : ''}
                        {formatCnyWan(row.freight_variance_cny)}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>

            <div className="lg:col-span-5 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface-muted)] p-3.5 space-y-2 text-xs">
              <div className="font-semibold text-[var(--text-primary)]">自动偏差归因与校准提示</div>
              <ul className="space-y-1.5 text-[var(--text-secondary)] list-disc pl-4">
                {planVsActualMutation.data.report.attribution_notes_zh.map((note, idx) => (
                  <li key={idx}>{note}</li>
                ))}
              </ul>
            </div>
          </div>
        </section>
      )}
    </div>
  )
}
