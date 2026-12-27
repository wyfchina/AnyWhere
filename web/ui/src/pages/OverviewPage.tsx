import type { EChartsOption } from 'echarts'
import {
  Activity,
  ArrowUpDown,
  Download,
  GitBranch,
  Plus,
  Sparkles,
  Star,
  Upload,
} from 'lucide-react'
import { useMemo, useState } from 'react'
import { apiClient } from '../api/client'
import type {
  CompareResponse,
  CompareRow,
  CompareScope,
  CompareViewStyle,
  OverviewTab,
  ProjectItem,
  ScenarioNode,
} from '../api/types'
import { EChartBox } from '../components/EChartBox'
import { ExecutiveWorkspace } from '../components/executive/ExecutiveWorkspace'
import { KpiCard, formatMetricValue } from '../components/KpiCard'
import { useWorkspaceStore } from '../store/workspaceStore'
import { FinancialsPage } from './FinancialsPage'
import { OperationsCarbonPage } from './OperationsCarbonPage'

interface OverviewPageProps {
  project: ProjectItem | undefined
  scenarios: ScenarioNode[]
  comparison: CompareResponse | undefined
  isComparing: boolean
  onRefreshAll: () => void
}

const SCOPE_OPTIONS: Array<{ id: CompareScope; label: string }> = [
  { id: 'all', label: '全链路' },
  { id: 'interplant', label: '厂际与财务' },
  { id: 'shopfloor', label: '厂内车间' },
  { id: 'lastmile', label: '末端与碳排' },
]

const GROUP_LABELS: Record<CompareRow['group'], string> = {
  financial: '财务 P&L 与成本',
  interplant: '厂际网络与履约',
  shopfloor: '厂内车间与产线',
  lastmile: '末端运输与碳排',
  risk: '风险事件与牛鞭效应',
}

/** 决策总览内部子页签：原「财务 P&L 与对账」「库存、运输与碳排」两个一级页面并入此处。 */
const OVERVIEW_TABS: Array<{ id: OverviewTab; label: string }> = [
  { id: 'summary', label: '总览与方案对比' },
  { id: 'financials', label: '财务 P&L 与对账' },
  { id: 'operations', label: '库存、运输与碳排' },
  { id: 'executive', label: '高管决策闭环' },
]

export function OverviewPage({
  project,
  scenarios,
  comparison,
  isComparing,
  onRefreshAll,
}: OverviewPageProps) {
  const {
    theme,
    benchmarkRunId,
    setBenchmarkRunId,
    selectedRunIds,
    setSelectedRunIds,
    toggleRunInBasket,
    compareMode,
    setCompareMode,
    compareScope,
    setCompareScope,
    compareViewStyle,
    setCompareViewStyle,
    setDeriveModalOpen,
    setImportAlxTarget,
    overviewTab,
    setOverviewTab,
    pushToast,
  } = useWorkspaceStore()

  const [rankSortKey, setRankSortKey] = useState<'total_cost' | 'pareto_service_level' | 'changeover_hours' | 'total_produced_qty'>('total_cost')
  const [rankSortAsc, setRankSortAsc] = useState(true)

  const runs = comparison?.runs ?? []
  const effectiveStyle: 'matrix' | 'pareto' =
    compareViewStyle === 'auto' ? (runs.length > 6 ? 'pareto' : 'matrix') : compareViewStyle

  // 选择用于 KPI 摘要卡展示的目标运行（优先第一个非基准运行，否则基准本身）
  const headlineRunId =
    runs.find((r) => r.run_id !== comparison?.benchmark_run_id)?.run_id ??
    comparison?.benchmark_run_id ??
    null
  const headlineRun = runs.find((r) => r.run_id === headlineRunId)

  const rowMap = useMemo(() => {
    const m = new Map<string, CompareRow>()
    for (const r of comparison?.rows ?? []) {
      m.set(r.metric_key, r)
    }
    return m
  }, [comparison])

  const getKpiProps = (key: string, fallbackKey?: string) => {
    const row = rowMap.get(key) ?? (fallbackKey ? rowMap.get(fallbackKey) : undefined)
    if (!row || !headlineRunId) return { value: null, deltaPct: null, unit: '', better: 'neutral' as const }
    const cell = row.cells[headlineRunId]
    return {
      value: cell?.value ?? null,
      deltaPct: headlineRunId === comparison?.benchmark_run_id ? null : (cell?.delta_pct ?? null),
      unit: row.unit,
      better: row.better,
    }
  }

  // 构建 Parent -> Children 场景谱系树
  const treeNodes = useMemo(() => {
    const sidSet = new Set(scenarios.map((s) => s.scenario_id))
    const nameToSid = new Map(scenarios.map((s) => [s.scenario_name, s.scenario_id]))
    const roots: ScenarioNode[] = []
    const childrenByParent = new Map<string, ScenarioNode[]>()

    for (const sc of scenarios) {
      const resolvedParent = sc.parent_scenario_id
        ? sidSet.has(sc.parent_scenario_id)
          ? sc.parent_scenario_id
          : (nameToSid.get(sc.parent_scenario_id) ?? null)
        : null
      if (!resolvedParent || resolvedParent === sc.scenario_id) {
        roots.push(sc)
      } else {
        const list = childrenByParent.get(resolvedParent) ?? []
        list.push(sc)
        childrenByParent.set(resolvedParent, list)
      }
    }
    return { roots, childrenByParent }
  }, [scenarios])

  const [desBusyScenario, setDesBusyScenario] = useState<string | null>(null)

  const handleRunNativeDes = async (scenarioId: string) => {
    if (!project || desBusyScenario) return
    setDesBusyScenario(scenarioId)
    try {
      const res = await apiClient.runDes({
        project_id: project.project_id,
        scenario_id: scenarioId,
        config: {
          replenishment_policy: 'ss',
          review_period_days: 0,
          dos_target_days: 14,
          dos_rop_days: 7,
          sourcing_policy: 'priority',
          production_policy: 'min_changeover',
          production_batch_size: 1,
          consolidation_policy: 'ftl_lanes_only',
          min_load_factor: 0.7,
          max_consolidation_wait_hours: 24,
          allow_split_orders: true,
          backorder_mode: 'backorder_with_timeout',
          backorder_grace_hours: 72,
          n_replications: 5,
          base_seed: 42,
          demand_cv: 0.1,
          lead_time_cv: 0.08,
          enable_disruptions: true,
          parallel_mode: 'auto',
          max_workers: 4,
        },
        persist_to_db: true,
      })
      if (!selectedRunIds.includes(res.run_id)) {
        setSelectedRunIds([...selectedRunIds, res.run_id])
      }
      onRefreshAll()
      pushToast(
        'success',
        `自主 DES 完成 (${res.scenario_id})：总成本 ¥${res.total_cost.toLocaleString()}，耗时 ${res.elapsed_seconds.toFixed(2)}s`,
      )
    } catch (err) {
      pushToast('error', err instanceof Error ? err.message : '自主 DES 运行失败')
    } finally {
      setDesBusyScenario(null)
    }
  }

  // 帕累托散点图数据
  const buildParetoOption = (
    title: string,
    xKey: string,
    xLabel: string,
    yKey: string,
    yLabel: string,
    frontierIds: string[],
    isPercentY = false,
  ): EChartsOption => {
    const isDark = theme === 'dark'
    const gridColor = isDark ? '#1f2937' : '#e5e7eb'
    const frontierSet = new Set(frontierIds)

    const points = runs
      .map((r) => {
        const xv = r.flat_metrics[xKey]
        const yvRaw = r.flat_metrics[yKey]
        if (xv === null || xv === undefined || yvRaw === null || yvRaw === undefined) return null
        const yv = isPercentY && yvRaw <= 1.5 ? Number((yvRaw * 100).toFixed(2)) : yvRaw
        return {
          name: r.scenario_id,
          runId: r.run_id,
          backend: r.backend,
          value: [xv, yv] as [number, number],
          isFrontier: frontierSet.has(r.run_id),
          isBench: r.run_id === comparison?.benchmark_run_id,
        }
      })
      .filter((x): x is NonNullable<typeof x> => x !== null)

    const frontierLine = points
      .filter((p) => p.isFrontier)
      .sort((a, b) => a.value[0] - b.value[0])
      .map((p) => p.value)

    const compactTick = (val: number) => {
      if (Math.abs(val) >= 1_000_000) return `${(val / 1_000_000).toFixed(2)}M`
      if (Math.abs(val) >= 1_000) {
        const k = val / 1_000
        return Math.abs(k - Math.round(k)) < 0.05 ? `${Math.round(k)}k` : `${k.toFixed(1)}k`
      }
      if (Number.isInteger(val)) return String(val)
      return isPercentY ? `${Math.round(val)}` : val.toFixed(1)
    }

    return {
      tooltip: {
        trigger: 'item',
        formatter: (params: unknown) => {
          const p = params as { data?: { name?: string; backend?: string; value?: [number, number]; isFrontier?: boolean } }
          if (!p.data?.value) return ''
          return `<div style="font-size:12px">
            <strong>${p.data.name}</strong> (${p.data.backend})<br/>
            ${xLabel}: ${p.data.value[0].toLocaleString()}<br/>
            ${yLabel}: ${p.data.value[1].toLocaleString()}${isPercentY ? '%' : ''}<br/>
            ${p.data.isFrontier ? '<span style="color:#059669">★ 帕累托非支配前沿</span>' : ''}
          </div>`
        },
      },
      grid: { left: 60, right: 48, top: 38, bottom: 44 },
      xAxis: {
        name: xLabel,
        nameLocation: 'middle',
        nameGap: 26,
        type: 'value',
        scale: true,
        min: (val: { min: number; max: number }) => val.min - Math.max(1, (val.max - val.min) * 0.16),
        max: (val: { min: number; max: number }) => val.max + Math.max(1, (val.max - val.min) * 0.18),
        splitNumber: 4,
        axisLabel: { fontSize: 10, formatter: compactTick },
        splitLine: { lineStyle: { color: gridColor } },
      },
      yAxis: {
        name: yLabel,
        nameGap: 12,
        type: 'value',
        scale: true,
        max: (val: { min: number; max: number }) => val.max + Math.max(0.5, (val.max - val.min) * 0.14),
        splitNumber: 4,
        axisLabel: { fontSize: 10, formatter: compactTick },
        splitLine: { lineStyle: { color: gridColor } },
      },
      series: [
        ...(frontierLine.length > 1
          ? [
              {
                type: 'line' as const,
                data: frontierLine,
                lineStyle: { type: 'dashed' as const, width: 1.5, color: '#059669' },
                symbol: 'none',
                silent: true,
              },
            ]
          : []),
        {
          type: 'scatter' as const,
          symbolSize: (val: unknown, params: unknown) => {
            void val
            const p = params as { data?: { isBench?: boolean; isFrontier?: boolean } }
            return p.data?.isBench ? 15 : p.data?.isFrontier ? 13 : 10
          },
          data: points.map((p) => ({
            ...p,
            itemStyle: {
              color: p.isFrontier ? '#2563eb' : isDark ? '#64748b' : '#94a3b8',
              borderColor: p.isBench ? '#d97706' : '#ffffff',
              borderWidth: p.isBench ? 2.5 : 1,
            },
          })),
          label: {
            show: true,
            position: 'top',
            formatter: (params: unknown) => {
              const nm = String((params as { name?: string }).name ?? '')
              return nm.length > 16 ? `…${nm.slice(-14)}` : nm
            },
            fontSize: 10,
            color: isDark ? '#cbd5e1' : '#334155',
          },
          labelLayout: { hideOverlap: true },
        },
      ],
      aria: { label: { description: title } },
    }
  }

  const sortedRunsForRank = useMemo(() => {
    const arr = [...runs]
    arr.sort((a, b) => {
      const va = a.flat_metrics[rankSortKey]
      const vb = b.flat_metrics[rankSortKey]
      if (va === null || va === undefined) return 1
      if (vb === null || vb === undefined) return -1
      return rankSortAsc ? va - vb : vb - va
    })
    return arr
  }, [runs, rankSortKey, rankSortAsc])

  const kCost = getKpiProps('total_cost')
  const kProfit = getKpiProps('profit')
  const kService = getKpiProps('service_level_otif', 'service_level_product')
  const kCo = getKpiProps('changeover_hours')
  const kProd = getKpiProps('total_produced_qty')
  const kInv = getKpiProps('available_inventory_mean')

  const renderScenarioCard = (sc: ScenarioNode, isChild = false) => (
    <div
      key={sc.scenario_id}
      className={`rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-canvas)] p-3 ${
        isChild ? 'ml-5 relative before:absolute before:-left-3 before:top-4 before:h-px before:w-3 before:bg-[var(--border-strong)]' : ''
      }`}
    >
      <div className="flex items-start justify-between gap-2">
        <div className="min-w-0">
          <div className="flex items-center gap-1.5">
            <span className="truncate text-[13px] font-semibold text-[var(--text-primary)]">
              {sc.scenario_id}
            </span>
            {!isChild && (
              <span className="rounded bg-[var(--bg-surface-muted)] px-1.5 py-0.5 text-[10px] font-medium text-[var(--text-muted)]">
                Base
              </span>
            )}
          </div>
          {sc.description && (
            <p className="mt-0.5 line-clamp-2 text-[11px] text-[var(--text-muted)]">
              {sc.description}
            </p>
          )}
        </div>
      </div>

      {/* 挂载运行徽标 */}
      <div className="mt-2.5 flex flex-wrap gap-1.5">
        {sc.runs.length === 0 && (
          <span className="text-[11px] text-[var(--text-muted)]">尚未挂载运行实绩</span>
        )}
        {sc.runs.map((r) => {
          const active = selectedRunIds.includes(r.run_id)
          const isBench = benchmarkRunId === r.run_id
          return (
            <button
              key={r.run_id}
              type="button"
              onClick={() => toggleRunInBasket(r.run_id)}
              title={`点击切换是否进入对比篮 (${r.run_id})`}
              className={`inline-flex items-center gap-1 rounded-md border px-2 py-0.5 text-[11px] font-medium transition-colors ${
                active
                  ? 'border-[var(--accent-primary)] bg-[var(--accent-primary-soft)] text-[var(--accent-primary)]'
                  : 'border-[var(--border-subtle)] bg-[var(--bg-surface)] text-[var(--text-secondary)] hover:border-[var(--border-strong)]'
              }`}
            >
              {isBench && <Star className="h-2.5 w-2.5 fill-current" />}
              <span className="mono">{r.backend}</span>
              <span className="num text-[10px] opacity-80">· {r.capabilities.length}域</span>
            </button>
          )
        })}
      </div>

      {/* 操作栏 */}
      <div className="mt-2.5 flex flex-wrap items-center gap-1.5 border-t border-[var(--border-subtle)] pt-2 text-[11px]">
        <button
          type="button"
          onClick={() => handleRunNativeDes(sc.scenario_id)}
          disabled={desBusyScenario === sc.scenario_id}
          className="inline-flex items-center gap-1 rounded bg-[var(--bg-surface)] px-2 py-1 font-medium text-[var(--text-secondary)] hover:text-[var(--accent-primary)] disabled:opacity-50"
        >
          <Activity className="h-3 w-3" />
          {desBusyScenario === sc.scenario_id ? 'DES中...' : '自主DES'}
        </button>
        {project && (
          <>
            <a
              href={`/api/projects/${encodeURIComponent(project.project_id)}/scenarios/${encodeURIComponent(sc.scenario_id)}/export-alx?fmt=xlsx`}
              className="inline-flex items-center gap-1 rounded bg-[var(--bg-surface)] px-2 py-1 font-medium text-[var(--text-secondary)] hover:text-[var(--accent-primary)]"
            >
              <Download className="h-3 w-3" />
              导出ALX
            </a>
            <button
              type="button"
              onClick={() =>
                setImportAlxTarget({ projectId: project.project_id, scenarioId: sc.scenario_id })
              }
              className="inline-flex items-center gap-1 rounded bg-[var(--bg-surface)] px-2 py-1 font-medium text-[var(--text-secondary)] hover:text-[var(--accent-primary)]"
            >
              <Upload className="h-3 w-3" />
              回传ALX
            </button>
          </>
        )}
      </div>
    </div>
  )

  const tabBar = (
    <div className="flex flex-wrap items-center gap-1.5" role="tablist" aria-label="决策总览子页签">
      {OVERVIEW_TABS.map((t) => (
        <button
          key={t.id}
          type="button"
          role="tab"
          aria-selected={overviewTab === t.id}
          onClick={() => setOverviewTab(t.id)}
          className={`rounded-md px-3 py-1.5 text-xs font-medium transition-colors ${
            overviewTab === t.id
              ? 'bg-[var(--accent-primary)] text-white'
              : 'bg-[var(--bg-surface)] text-[var(--text-secondary)] hover:text-[var(--text-primary)]'
          }`}
        >
          {t.label}
        </button>
      ))}
    </div>
  )

  if (overviewTab === 'financials') {
    return (
      <div className="space-y-5">
        {tabBar}
        <FinancialsPage project={project} comparison={comparison} />
      </div>
    )
  }

  if (overviewTab === 'operations') {
    return (
      <div className="space-y-5">
        {tabBar}
        <OperationsCarbonPage comparison={comparison} />
      </div>
    )
  }

  if (overviewTab === 'executive') {
    return (
      <div className="space-y-5">
        {tabBar}
        <ExecutiveWorkspace
          projectId={project?.project_id}
          scenarios={scenarios}
          horizonStart={project?.horizon_start}
          horizonWeeks={project?.horizon_weeks}
        />
      </div>
    )
  }

  return (
    <div className="space-y-5">
      {tabBar}
      {/* 顶部 6 项核心 KPI 摘要带 */}
      <section aria-label="核心 KPI 摘要">
        <div className="mb-2.5 flex items-center justify-between text-xs text-[var(--text-muted)]">
          <span>
            聚焦方案：<strong className="text-[var(--text-primary)]">{headlineRun?.scenario_id ?? '-'}</strong>
            {headlineRun && headlineRun.run_id !== comparison?.benchmark_run_id && (
              <span className="ml-2">（Δ% 相对基准 {runs.find((r) => r.run_id === comparison?.benchmark_run_id)?.scenario_id}）</span>
            )}
          </span>
          <span className="num">
            {isComparing ? '正在从后端引擎对齐指标...' : `对比篮共 ${runs.length} 条运行`}
          </span>
        </div>

        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3 2xl:grid-cols-6">
          <KpiCard label="供应链总成本" {...kCost} subtitle="采购+加工+换型+运输+持有" />
          <KpiCard label="净利润" {...kProfit} subtitle="营收扣除全部成本项" />
          <KpiCard label="履约 / 服务水平" {...kService} formatMode="percent" subtitle="订单准时或产品 ELT 均值" />
          <KpiCard label="产线换型耗时" {...kCo} subtitle="厂内顺序切换累计损耗" />
          <KpiCard label="完工总产量" {...kProd} subtitle="车间累计入库成品量" />
          <KpiCard label="平均可用库存" {...kInv} subtitle="全网络在库平均水位" />
        </div>
      </section>

      {/* 主体：左侧场景派生树 + 右侧多维自适应对比中心 */}
      <div className="grid grid-cols-1 gap-5 xl:grid-cols-[296px_minmax(0,1fr)]">
        {/* 左侧 Base + Overlay 谱系树 */}
        <section className="surface-card flex flex-col p-4">
          <div className="flex items-center justify-between border-b border-[var(--border-subtle)] pb-3">
            <div className="flex items-center gap-2">
              <GitBranch className="h-4 w-4 text-[var(--accent-primary)]" />
              <h2 className="text-sm font-semibold">Base + Overlay 场景谱系</h2>
            </div>
            <button
              type="button"
              onClick={() => setDeriveModalOpen(true)}
              disabled={!project}
              className="inline-flex h-7 items-center gap-1 rounded-md bg-[var(--accent-primary)] px-2.5 text-xs font-medium text-white hover:bg-[var(--accent-primary-hover)] disabled:opacity-50"
            >
              <Plus className="h-3.5 w-3.5" />
              派生变体
            </button>
          </div>

          <div className="mt-3 space-y-2.5 overflow-y-auto pr-0.5">
            {scenarios.length === 0 && (
              <div className="rounded-lg border border-dashed border-[var(--border-subtle)] p-6 text-center text-xs text-[var(--text-muted)]">
                暂无场景数据，请点击顶部「同步」扫描 cases/
              </div>
            )}
            {treeNodes.roots.map((rootSc) => {
              const children = treeNodes.childrenByParent.get(rootSc.scenario_id) ?? []
              return (
                <div key={rootSc.scenario_id} className="space-y-2">
                  {renderScenarioCard(rootSc, false)}
                  {children.map((ch) => renderScenarioCard(ch, true))}
                </div>
              )
            })}
          </div>
        </section>

        {/* 右侧 多维自适应对比中心 */}
        <section className="surface-card flex min-w-0 flex-col p-4">
          {/* 控制栏：切面 × 稀疏交并集 × 视图模式 */}
          <div className="flex flex-wrap items-center justify-between gap-2.5 border-b border-[var(--border-subtle)] pb-3">
            <div className="flex flex-wrap items-center gap-1 rounded-lg bg-[var(--bg-surface-muted)] p-1">
              {SCOPE_OPTIONS.map((opt) => (
                <button
                  key={opt.id}
                  type="button"
                  onClick={() => setCompareScope(opt.id)}
                  className={`rounded-md px-2.5 py-1 text-xs font-medium transition-colors ${
                    compareScope === opt.id
                      ? 'bg-[var(--bg-surface)] text-[var(--text-primary)] shadow-xs'
                      : 'text-[var(--text-muted)] hover:text-[var(--text-primary)]'
                  }`}
                >
                  {opt.label}
                </button>
              ))}
            </div>

            <div className="flex flex-wrap items-center gap-2">
              {/* 并集 vs 交集 */}
              <div className="inline-flex rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] p-0.5 text-[11px]">
                <button
                  type="button"
                  onClick={() => setCompareMode('union')}
                  className={`rounded px-2 py-1 font-medium ${
                    compareMode === 'union'
                      ? 'bg-[var(--accent-primary-soft)] text-[var(--accent-primary)]'
                      : 'text-[var(--text-muted)]'
                  }`}
                >
                  并集(含未导出)
                </button>
                <button
                  type="button"
                  onClick={() => setCompareMode('intersection')}
                  className={`rounded px-2 py-1 font-medium ${
                    compareMode === 'intersection'
                      ? 'bg-[var(--accent-primary-soft)] text-[var(--accent-primary)]'
                      : 'text-[var(--text-muted)]'
                  }`}
                >
                  严格交集
                </button>
              </div>

              {/* 视图模式 */}
              <div className="inline-flex rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] p-0.5 text-[11px]">
                {(
                  [
                    ['auto', '自适应'],
                    ['matrix', '深度矩阵'],
                    ['pareto', '帕累托排行'],
                  ] as Array<[CompareViewStyle, string]>
                ).map(([id, lbl]) => (
                  <button
                    key={id}
                    type="button"
                    onClick={() => setCompareViewStyle(id)}
                    className={`rounded px-2 py-1 font-medium ${
                      compareViewStyle === id
                        ? 'bg-[var(--bg-surface-muted)] text-[var(--text-primary)]'
                        : 'text-[var(--text-muted)]'
                    }`}
                  >
                    {lbl}
                  </button>
                ))}
              </div>
            </div>
          </div>

          {/* 内容区：深度矩阵 vs 帕累托排行 */}
          {runs.length === 0 ? (
            <div className="flex flex-1 items-center justify-center p-12 text-xs text-[var(--text-muted)]">
              请在左侧谱系或顶部「对比篮」中选择至少 1 个运行快照
            </div>
          ) : effectiveStyle === 'matrix' ? (
            <div className="mt-3 overflow-x-auto">
              <table className="w-full border-collapse text-xs">
                <thead>
                  <tr className="border-b border-[var(--border-subtle)] text-[var(--text-muted)]">
                    <th className="sticky left-0 z-10 min-w-[156px] whitespace-nowrap bg-[var(--bg-surface)] py-2.5 pr-3 text-left font-semibold">
                      指标 ({comparison?.rows.length ?? 0})
                    </th>
                    <th className="whitespace-nowrap px-2 py-2.5 text-left font-medium">单位</th>
                    {runs.map((r) => {
                      const isBench = r.run_id === comparison?.benchmark_run_id
                      return (
                        <th
                          key={r.run_id}
                          className={`min-w-[114px] px-2.5 py-2 text-right font-semibold ${
                            isBench ? 'bg-[var(--accent-primary-soft)]' : ''
                          }`}
                        >
                          <div className="flex items-center justify-end gap-1 text-[var(--text-primary)]">
                            {isBench && <Star className="h-3 w-3 shrink-0 text-[var(--accent-primary)]" />}
                            <span className="max-w-[110px] truncate" title={r.scenario_id}>
                              {r.scenario_id}
                            </span>
                          </div>
                          <div className="mt-0.5 flex items-center justify-end gap-1.5 text-[10px] font-normal text-[var(--text-muted)]">
                            <span className="mono">{r.backend}</span>
                            <span className="num">
                              {r.exported_metrics_count}/{r.total_registry_count}项
                            </span>
                            {!isBench && (
                              <button
                                type="button"
                                onClick={() => setBenchmarkRunId(r.run_id)}
                                className="text-[var(--accent-primary)] hover:underline"
                              >
                                设基准
                              </button>
                            )}
                          </div>
                        </th>
                      )
                    })}
                  </tr>
                </thead>
                <tbody className="divide-y divide-[var(--border-subtle)]">
                  {(comparison?.rows ?? []).map((row) => (
                    <tr key={row.metric_key} className="hover:bg-[var(--bg-surface-hover)]">
                      <td className="sticky left-0 z-10 whitespace-nowrap bg-[var(--bg-surface)] py-2.5 pr-3 font-medium text-[var(--text-primary)]">
                        <div>{row.label}</div>
                        <div className="text-[10px] font-normal text-[var(--text-muted)]">
                          {GROUP_LABELS[row.group]}
                        </div>
                      </td>
                      <td className="mono px-2 py-2.5 text-[11px] text-[var(--text-muted)]">
                        {row.unit === 'ratio' ? '%' : row.unit}
                      </td>
                      {runs.map((r) => {
                        const cell = row.cells[r.run_id]
                        const isBench = r.run_id === comparison?.benchmark_run_id
                        if (!cell || cell.status === 'NOT_EXPORTED' || cell.value === null) {
                          return (
                            <td
                              key={r.run_id}
                              className={`px-3 py-2.5 text-right ${
                                isBench ? 'bg-[var(--accent-primary-soft)]/50' : ''
                              }`}
                            >
                              <span className="inline-block rounded bg-[var(--bg-surface-muted)] px-1.5 py-0.5 text-[10px] text-[var(--text-muted)]">
                                未导出
                              </span>
                            </td>
                          )
                        }

                        const valStr = formatMetricValue(cell.value, 'number', row.unit)
                        let pctClass = 'text-[var(--text-muted)]'
                        if (cell.delta_pct !== null && Math.abs(cell.delta_pct) > 0.01) {
                          const improved =
                            (row.better === 'higher' && cell.delta_pct > 0) ||
                            (row.better === 'lower' && cell.delta_pct < 0)
                          const worsened =
                            (row.better === 'higher' && cell.delta_pct < 0) ||
                            (row.better === 'lower' && cell.delta_pct > 0)
                          pctClass = improved
                            ? 'text-[var(--positive)]'
                            : worsened
                              ? 'text-[var(--danger)]'
                              : 'text-[var(--text-muted)]'
                        }

                        return (
                          <td
                            key={r.run_id}
                            className={`num px-3 py-2.5 text-right ${
                              isBench ? 'bg-[var(--accent-primary-soft)]/50 font-medium' : ''
                            }`}
                          >
                            <div className="text-[var(--text-primary)]">{valStr}</div>
                            {!isBench && cell.delta_pct !== null && (
                              <div className={`text-[10px] ${pctClass}`}>
                                {cell.delta_pct > 0 ? `+${cell.delta_pct.toFixed(1)}%` : `${cell.delta_pct.toFixed(1)}%`}
                              </div>
                            )}
                          </td>
                        )
                      })}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : (
            <div className="mt-4 space-y-4">
              {/* 双切面帕累托散点图 */}
              <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
                <div className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-canvas)] p-3">
                  <div className="mb-1 text-xs font-semibold text-[var(--text-primary)]">
                    厂际权衡前沿：总成本 ↓ vs 服务水平 ↑
                  </div>
                  <EChartBox
                    height={255}
                    option={buildParetoOption(
                      '厂际权衡前沿：总成本 ↓ vs 服务水平 ↑',
                      'total_cost',
                      `总成本 (${comparison?.currency ?? 'USD'})`,
                      'pareto_service_level',
                      '服务水平 (%)',
                      comparison?.pareto_frontier.cost_vs_service ?? [],
                      true,
                    )}
                  />
                </div>
                <div className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-canvas)] p-3">
                  <div className="mb-1 text-xs font-semibold text-[var(--text-primary)]">
                    厂内权衡前沿：换型耗时 ↓ vs 完工产量 ↑
                  </div>
                  <EChartBox
                    height={255}
                    option={buildParetoOption(
                      '厂内权衡前沿：换型耗时 ↓ vs 完工产量 ↑',
                      'changeover_hours',
                      '换型耗时 (h)',
                      'total_produced_qty',
                      '完工产量 (pcs)',
                      comparison?.pareto_frontier.changeover_vs_output ?? [],
                      false,
                    )}
                  />
                </div>
              </div>

              {/* 行列转置排行榜（N 方案可扩展） */}
              <div className="overflow-x-auto rounded-lg border border-[var(--border-subtle)]">
                <table className="w-full border-collapse text-xs">
                  <thead>
                    <tr className="border-b border-[var(--border-subtle)] bg-[var(--bg-surface-muted)] text-[var(--text-secondary)]">
                      <th className="whitespace-nowrap px-2 py-2 text-left font-semibold">方案 / 引擎</th>
                      <th className="whitespace-nowrap px-1.5 py-2 text-center font-semibold">前沿</th>
                      {(
                        [
                          ['total_cost', `总成本(${comparison?.currency ?? 'USD'})`],
                          ['pareto_service_level', '服务水平'],
                          ['changeover_hours', '换型(h)'],
                          ['total_produced_qty', '产量'],
                        ] as const
                      ).map(([k, lbl]) => (
                        <th key={k} className="whitespace-nowrap px-2 py-2 text-right font-semibold">
                          <button
                            type="button"
                            onClick={() => {
                              if (rankSortKey === k) setRankSortAsc(!rankSortAsc)
                              else {
                                setRankSortKey(k)
                                setRankSortAsc(k === 'total_cost' || k === 'changeover_hours')
                              }
                            }}
                            className="inline-flex items-center gap-1 hover:text-[var(--accent-primary)]"
                          >
                            {lbl}
                            <ArrowUpDown className="h-3 w-3" />
                          </button>
                        </th>
                      ))}
                      <th className="whitespace-nowrap px-2 py-2 text-right font-semibold">覆盖</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-[var(--border-subtle)]">
                    {sortedRunsForRank.map((r) => {
                      const isParetoNet = comparison?.pareto_frontier.cost_vs_service.includes(r.run_id)
                      const isParetoSf = comparison?.pareto_frontier.changeover_vs_output.includes(r.run_id)
                      const isBench = r.run_id === comparison?.benchmark_run_id
                      return (
                        <tr key={r.run_id} className="hover:bg-[var(--bg-surface-hover)]">
                          <td className="px-2 py-2">
                            <div className="flex items-center gap-1 font-medium">
                              {isBench && <Star className="h-3 w-3 shrink-0 text-[var(--accent-primary)]" />}
                              <span className="max-w-[96px] truncate" title={r.scenario_id}>
                                {r.scenario_id}
                              </span>
                              <span className="mono shrink-0 rounded bg-[var(--bg-surface-muted)] px-1 py-0.5 text-[10px] text-[var(--text-muted)]">
                                {r.backend}
                              </span>
                            </div>
                          </td>
                          <td className="whitespace-nowrap px-1 py-2 text-center">
                            <div className="inline-flex justify-center gap-1">
                              {isParetoNet && (
                                <span className="inline-flex items-center gap-0.5 whitespace-nowrap rounded-full bg-[var(--positive-soft)] px-1.5 py-0.5 text-[10px] font-medium text-[var(--positive)]">
                                  <Sparkles className="h-2.5 w-2.5 shrink-0" />
                                  厂际
                                </span>
                              )}
                              {isParetoSf && (
                                <span className="inline-flex items-center whitespace-nowrap rounded-full bg-[var(--accent-primary-soft)] px-1.5 py-0.5 text-[10px] font-medium text-[var(--accent-primary)]">
                                  厂内
                                </span>
                              )}
                            </div>
                          </td>
                          <td className="num whitespace-nowrap px-1.5 py-2 text-right">
                            {formatMetricValue(r.flat_metrics.total_cost, 'number')}
                          </td>
                          <td className="num whitespace-nowrap px-1.5 py-2 text-right">
                            {formatMetricValue(r.flat_metrics.pareto_service_level, 'percent')}
                          </td>
                          <td className="num whitespace-nowrap px-1.5 py-2 text-right">
                            {formatMetricValue(r.flat_metrics.changeover_hours, 'number')}
                          </td>
                          <td className="num whitespace-nowrap px-1.5 py-2 text-right">
                            {formatMetricValue(r.flat_metrics.total_produced_qty, 'number')}
                          </td>
                          <td className="num whitespace-nowrap px-1.5 py-2 text-right text-[var(--text-muted)]">
                            {r.exported_metrics_count}/{r.total_registry_count}
                          </td>
                        </tr>
                      )
                    })}
                  </tbody>
                </table>
              </div>
            </div>
          )}
        </section>
      </div>
    </div>
  )
}
