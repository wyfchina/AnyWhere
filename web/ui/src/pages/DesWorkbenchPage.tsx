import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import type { EChartsOption } from 'echarts'
import {
  Activity,
  CheckCircle2,
  Play,
  ShieldCheck,
  SlidersHorizontal,
  Sparkles,
} from 'lucide-react'
import { useEffect, useMemo, useState } from 'react'
import { apiClient } from '../api/client'
import type {
  DesConfigPayload,
  DesOptimizeResponse,
  DesRunResponse,
  ProjectItem,
  ScenarioNode,
} from '../api/types'
import { EChartBox } from '../components/EChartBox'
import { DesCompareTab } from '../components/des/DesCompareTab'
import { DesRiskAnalysisTab } from '../components/des/DesRiskAnalysisTab'
import { DesVariationTab } from '../components/des/DesVariationTab'
import { RunGateBar } from '../components/RunGateBar'
import { useWorkspaceStore } from '../store/workspaceStore'

interface DesWorkbenchPageProps {
  project: ProjectItem | undefined
  scenarios: ScenarioNode[]
  onRefreshAll: () => void
}

const BAND_LABELS: Record<string, string> = {
  profit: '净利润累计曲线 (CNY)',
  total_cost: '总成本累计曲线 (CNY)',
  revenue: '营业收入累计曲线 (CNY)',
  target_service_level: '累计服务水平 / OTIF',
  available_inventory: '全网可用库存水位 (件)',
  mean_lead_time: '平均订单交期 (天)',
  fulfillment_on_time: '按时履约累计量 (件)',
  fulfillment_late: '延迟履约累计量 (件)',
  demand_dropped: '未满足丢单累计量 (件)',
}

const DEFAULT_CFG: DesConfigPayload = {
  replenishment_policy: 'ss',
  review_period_days: 0,
  dos_target_days: 14,
  dos_rop_days: 7,
  sourcing_policy: 'closest',
  facility_cost_basis: 'running_peak',
  production_policy: 'min_changeover',
  production_batch_size: 1,
  consolidation_policy: 'ftl_lanes_only',
  min_load_factor: 0.7,
  max_consolidation_wait_hours: 24,
  allow_split_orders: true,
  backorder_mode: 'unlimited_backorder',
  backorder_grace_hours: 72,
  n_replications: 10,
  base_seed: 42,
  demand_cv: 0.1,
  lead_time_cv: 0.08,
  enable_disruptions: true,
  parallel_mode: 'auto',
  max_workers: 4,
}

export function DesWorkbenchPage({ project, scenarios, onRefreshAll }: DesWorkbenchPageProps) {
  const {
    theme,
    selectedRunIds,
    setSelectedRunIds,
    setActiveNav,
    setOverviewTab,
    pushToast,
  } = useWorkspaceStore()

  const isDark = theme === 'dark'
  const gridColor = isDark ? '#1f2937' : '#e5e7eb'

  const [tab, setTab] = useState<'sim' | 'variation' | 'compare' | 'opt' | 'risk'>('sim')
  const [scenarioId, setScenarioId] = useState<string>('')
  const [cfg, setCfg] = useState<DesConfigPayload>(DEFAULT_CFG)
  const [persistToDb, setPersistToDb] = useState(true)
  const [bandKey, setBandKey] = useState<string>('target_service_level')
  const [desResult, setDesResult] = useState<DesRunResponse | null>(null)

  // 自动寻优参数
  const [targetOtif, setTargetOtif] = useState(0.95)
  const [optScope, setOptScope] = useState<'global_dc' | 'per_dc'>('global_dc')
  const [maxEvals, setMaxEvals] = useState(16)
  const [repsPerEval, setRepsPerEval] = useState(4)
  const [confirmReps, setConfirmReps] = useState(8)
  const [minMult, setMinMult] = useState(0.5)
  const [maxMult, setMaxMult] = useState(2.2)
  const [optResult, setOptResult] = useState<DesOptimizeResponse | null>(null)

  useEffect(() => {
    if (!scenarioId && scenarios.length > 0) {
      setScenarioId(scenarios[0].scenario_id)
    }
  }, [scenarios, scenarioId])

  const metaQuery = useQuery({
    queryKey: ['des-meta'],
    queryFn: apiClient.getDesMeta,
  })
  const meta = metaQuery.data

  const attachRunAndRefresh = (rid: string, persisted: boolean) => {
    if (persisted) {
      if (!selectedRunIds.includes(rid)) {
        setSelectedRunIds([...selectedRunIds, rid])
      }
      onRefreshAll()
    }
  }

  // P3.3 运行前输入硬门禁：未通过时禁用全部仿真 / 寻优 / 变化 / 对比 / 风险入口（服务端仍会二次硬阻断）
  const qc = useQueryClient()
  const runGateQuery = useQuery({
    queryKey: ['run-gate', project?.project_id, scenarioId],
    enabled: Boolean(project?.project_id && scenarioId),
    queryFn: () => apiClient.getRunGate(project!.project_id, scenarioId),
  })
  const gatePassed = runGateQuery.data?.passed === true

  const runDesMut = useMutation({
    mutationFn: () =>
      apiClient.runDes({
        project_id: project!.project_id,
        scenario_id: scenarioId,
        config: cfg,
        persist_to_db: persistToDb,
      }),
    onSuccess: (res) => {
      setDesResult(res)
      attachRunAndRefresh(res.run_id, res.persisted)
      pushToast(
        'success',
        `自主 DES 仿真完成（${res.n_replications} 次复制 · ${res.elapsed_seconds.toFixed(2)}s · ${res.orders_per_second.toLocaleString()} 单/秒）`,
      )
    },
    onError: (err) => {
      pushToast('error', err instanceof Error ? err.message : 'DES 仿真运行失败')
    },
  })

  const optMut = useMutation({
    mutationFn: (applyToScenario: boolean) =>
      apiClient.optimizeDes({
        project_id: project!.project_id,
        scenario_id: scenarioId,
        opt_config: {
          target_otif: targetOtif,
          scope: optScope,
          max_evals: maxEvals,
          replications_per_eval: repsPerEval,
          confirm_replications: confirmReps,
          min_multiplier: minMult,
          max_multiplier: maxMult,
          base_des_config: cfg,
        },
        persist_best_run: true,
        apply_to_scenario: applyToScenario,
        write_back_csv: false,
      }),
    onSuccess: (res) => {
      setOptResult(res)
      attachRunAndRefresh(res.best_run_id, res.persisted)
      pushToast(
        'success',
        res.applied_to_scenario
          ? `已应用最优安全库存方案（${res.applied_rows} 行已写入 ${res.scenario_id}）`
          : `自动寻优完成：${res.history.length} 次评估，最优总成本 ¥${res.best_summary.total_cost_cny.toLocaleString()}`,
      )
      // 应用最优方案会改写情景输入 → 输入哈希变化，门禁状态需重新确认
      void qc.invalidateQueries({ queryKey: ['run-gate'] })
    },
    onError: (err) => {
      pushToast('error', err instanceof Error ? err.message : '自动寻优失败')
    },
  })

  // 置信带图
  const bandOption = useMemo<EChartsOption>(() => {
    const pts = desResult?.replication_bands?.[bandKey] ?? []
    if (pts.length === 0) return {}
    const days = pts.map((p) => `D${Math.round(p.day_no)}`)
    const p10Arr = pts.map((p) => Number(p.p10.toFixed(3)))
    const p90Arr = pts.map((p) => Number(p.p90.toFixed(3)))
    const lowArr = pts.map((p) => Number(Math.min(p.p10, p.p90).toFixed(3)))
    const highArr = pts.map((p) => Number(Math.max(p.p10, p.p90).toFixed(3)))
    const meanArr = pts.map((p) => Number(p.mean.toFixed(3)))
    const bandFill = isDark ? 'rgba(59,130,246,0.22)' : 'rgba(37,99,235,0.16)'
    return {
      tooltip: { trigger: 'axis' },
      legend: { top: 0, textStyle: { fontSize: 11 } },
      grid: { left: 64, right: 20, top: 44, bottom: 30 },
      xAxis: { type: 'category', data: days, axisLabel: { fontSize: 10 } },
      yAxis: {
        type: 'value',
        scale: true,
        axisLabel: {
          fontSize: 10,
          formatter: (v: number) =>
            Math.abs(v) >= 1_000_000
              ? `${(v / 1_000_000).toFixed(1)}M`
              : Math.abs(v) >= 1000
                ? `${Math.round(v / 1000)}k`
                : String(v),
        },
        splitLine: { lineStyle: { color: gridColor } },
      },
      series: [
        {
          name: 'P10–P90 区间',
          type: 'custom',
          clip: true,
          silent: true,
          z: 1,
          itemStyle: { color: bandFill },
          renderItem: (_params, api) => {
            const idx = _params.dataIndex
            if (idx >= lowArr.length - 1) return null
            const p1 = api.coord([idx, lowArr[idx]])
            const p2 = api.coord([idx + 1, lowArr[idx + 1]])
            const p3 = api.coord([idx + 1, highArr[idx + 1]])
            const p4 = api.coord([idx, highArr[idx]])
            return {
              type: 'polygon',
              shape: { points: [p1, p2, p3, p4] },
              style: { fill: bandFill },
            }
          },
          data: pts.map((_, idx) => [idx, lowArr[idx], highArr[idx]]),
        },
        {
          name: 'P90 上分位',
          type: 'line',
          symbol: 'none',
          lineStyle: { width: 1.2, type: 'dashed', color: '#16a34a' },
          data: p90Arr,
        },
        {
          name: '均值 Mean',
          type: 'line',
          symbol: 'none',
          lineStyle: { width: 2.2, color: '#2563eb' },
          data: meanArr,
        },
        {
          name: 'P10 下分位',
          type: 'line',
          symbol: 'none',
          lineStyle: { width: 1.2, type: 'dashed', color: '#dc2626' },
          data: p10Arr,
        },
      ],
    }
  }, [desResult, bandKey, gridColor, isDark])

  // P&L 成本拆解柱图
  const pnlBarOption = useMemo<EChartsOption>(() => {
    if (!desResult) return {}
    const items = [
      { name: '原料采购', val: desResult.pnl['Inventory Spend'] ?? 0, color: '#475569' },
      { name: '加工制造', val: desResult.pnl['Production Cost'] ?? 0, color: '#2563eb' },
      { name: '换型损耗', val: desResult.pnl['Changeover Cost'] ?? 0, color: '#d97706' },
      { name: '干线/末端运输', val: desResult.pnl['Transportation Cost'] ?? 0, color: '#0d9488' },
      { name: '库存持有', val: desResult.pnl['Inventory Carrying Cost'] ?? 0, color: '#6366f1' },
      { name: '场地固定', val: desResult.pnl['Facility Cost'] ?? 0, color: '#8b5cf6' },
      { name: '缺货罚金', val: desResult.pnl['Other Cost'] ?? 0, color: '#dc2626' },
    ]
    return {
      tooltip: { trigger: 'axis', axisPointer: { type: 'shadow' } },
      grid: { left: 66, right: 20, top: 28, bottom: 40 },
      xAxis: {
        type: 'category',
        data: items.map((i) => i.name),
        axisLabel: { fontSize: 10, interval: 0, rotate: 15 },
      },
      yAxis: {
        type: 'value',
        name: 'CNY',
        axisLabel: {
          fontSize: 10,
          formatter: (v: number) =>
            Math.abs(v) >= 1_000_000
              ? `${(v / 1_000_000).toFixed(1)}M`
              : Math.abs(v) >= 1000
                ? `${Math.round(v / 1000)}k`
                : String(v),
        },
        splitLine: { lineStyle: { color: gridColor } },
      },
      series: [
        {
          type: 'bar',
          barWidth: '52%',
          data: items.map((i) => ({
            value: Number(i.val.toFixed(2)),
            itemStyle: { color: i.color, borderRadius: [4, 4, 0, 0] },
          })),
        },
      ],
    }
  }, [desResult, gridColor])

  // 寻优收敛曲线
  const optConvOption = useMemo<EChartsOption>(() => {
    const hist = optResult?.history ?? []
    if (hist.length === 0) return {}
    let runningBest = Infinity
    const bestSoFar = hist.map((h) => {
      if (h.objective < runningBest) runningBest = h.objective
      return Number(runningBest.toFixed(2))
    })
    return {
      tooltip: { trigger: 'axis' },
      legend: { top: 0, textStyle: { fontSize: 11 } },
      grid: { left: 68, right: 20, top: 42, bottom: 32 },
      xAxis: {
        type: 'category',
        data: hist.map((h) => `#${h.eval_no}`),
        axisLabel: { fontSize: 10 },
      },
      yAxis: {
        type: 'value',
        name: '综合目标 (CNY)',
        scale: true,
        axisLabel: {
          fontSize: 10,
          formatter: (v: number) =>
            Math.abs(v) >= 1_000_000 ? `${(v / 1_000_000).toFixed(2)}M` : `${Math.round(v / 1000)}k`,
        },
        splitLine: { lineStyle: { color: gridColor } },
      },
      series: [
        {
          name: '每次评估目标值',
          type: 'line',
          symbolSize: 6,
          lineStyle: { width: 1.5, color: '#94a3b8' },
          itemStyle: { color: '#64748b' },
          data: hist.map((h) => Number(h.objective.toFixed(2))),
        },
        {
          name: '当前最优包络',
          type: 'line',
          symbol: 'none',
          lineStyle: { width: 2.4, color: '#2563eb' },
          data: bestSoFar,
        },
      ],
    }
  }, [optResult, gridColor])

  // 成本 vs OTIF 散点图
  const optScatterOption = useMemo<EChartsOption>(() => {
    const hist = optResult?.history ?? []
    if (hist.length === 0) return {}
    return {
      tooltip: {
        trigger: 'item',
        formatter: (params: unknown) => {
          const p = params as { data?: { value?: [number, number]; evalNo?: number; feasible?: boolean } }
          if (!p.data?.value) return ''
          return `<div style="font-size:12px">
            评估 #${p.data.evalNo} (${p.data.feasible ? '达标' : '未达SLA'})<br/>
            总成本: ¥${p.data.value[0].toLocaleString()}<br/>
            OTIF: ${p.data.value[1].toFixed(2)}%
          </div>`
        },
      },
      grid: { left: 66, right: 26, top: 34, bottom: 40 },
      xAxis: {
        type: 'value',
        name: '总成本 (CNY)',
        nameLocation: 'middle',
        nameGap: 24,
        scale: true,
        axisLabel: {
          fontSize: 10,
          formatter: (v: number) =>
            Math.abs(v) >= 1_000_000 ? `${(v / 1_000_000).toFixed(2)}M` : `${Math.round(v / 1000)}k`,
        },
        splitLine: { lineStyle: { color: gridColor } },
      },
      yAxis: {
        type: 'value',
        name: 'OTIF (%)',
        scale: true,
        axisLabel: { fontSize: 10, formatter: '{value}%' },
        splitLine: { lineStyle: { color: gridColor } },
      },
      series: [
        {
          type: 'scatter',
          symbolSize: 10,
          data: hist.map((h) => ({
            evalNo: h.eval_no,
            feasible: h.feasible,
            value: [Number(h.total_cost_cny.toFixed(0)), Number((h.otif * 100).toFixed(2))],
            itemStyle: {
              color: h.is_best ? '#2563eb' : h.feasible ? '#059669' : '#d97706',
            },
          })),
          markLine: {
            silent: true,
            lineStyle: { type: 'dashed', color: '#dc2626', width: 1.5 },
            data: [{ yAxis: Number((targetOtif * 100).toFixed(1)), name: '目标 SLA' }],
          },
        },
      ],
    }
  }, [optResult, gridColor, targetOtif])

  return (
    <div className="space-y-5 pb-6">
      {/* 顶部控制条 */}
      <section className="surface-card flex flex-wrap items-center justify-between gap-3 p-4">
        <div className="flex items-center gap-3">
          <div className="flex h-9 w-9 items-center justify-center rounded-lg bg-[var(--accent-primary-soft)] text-[var(--accent-primary)]">
            <Activity className="h-5 w-5" />
          </div>
          <div>
            <h2 className="text-sm font-semibold">自主表驱动供应链离散事件仿真（DES）与安全库存寻参</h2>
            <p className="text-[11px] text-[var(--text-muted)]">
              零 DataFrame 紧凑数组事件堆 · 4 大可插拔策略 · 严格跨节点守恒审计 · 并行置信带与 OptQuest 级自动寻参
            </p>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <select
            value={scenarioId}
            onChange={(e) => setScenarioId(e.target.value)}
            aria-label="选择目标场景"
            className="h-8 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-2.5 text-xs outline-none"
          >
            {scenarios.map((sc) => (
              <option key={sc.scenario_id} value={sc.scenario_id}>
                {sc.scenario_id}
              </option>
            ))}
          </select>

          <div className="inline-flex flex-wrap rounded-lg bg-[var(--bg-surface-muted)] p-1 text-xs">
            {[
              { id: 'sim', label: '仿真实验' },
              { id: 'variation', label: '参数变化实验' },
              { id: 'compare', label: '多场景对比实验' },
              { id: 'opt', label: '安全库存自动寻优' },
              { id: 'risk', label: '风险分析实验' },
            ].map((item) => (
              <button
                key={item.id}
                type="button"
                onClick={() => setTab(item.id as typeof tab)}
                className={`inline-flex items-center gap-1 rounded-md px-2.5 py-1 font-medium transition-colors ${
                  tab === item.id
                    ? 'bg-[var(--bg-surface)] text-[var(--text-primary)] shadow-xs'
                    : 'text-[var(--text-muted)]'
                }`}
              >
                {item.id === 'opt' && <Sparkles className="h-3.5 w-3.5" />}
                {item.label}
              </button>
            ))}
          </div>
        </div>
      </section>

      {/* P3.3 运行前输入硬门禁状态条（未通过时运行按钮禁用，可一键跳回数据工坊） */}
      <RunGateBar gate={runGateQuery.data ?? null} loading={runGateQuery.isFetching} />

      {/* 4 大可插拔策略插槽面板 */}
      <section className="surface-card p-4">
        <div className="flex items-center justify-between border-b border-[var(--border-subtle)] pb-2.5">
          <div className="flex items-center gap-2">
            <SlidersHorizontal className="h-4 w-4 text-[var(--accent-primary)]" />
            <h3 className="text-xs font-semibold">4 大可插拔业务策略插槽与随机参数</h3>
          </div>
          <span className="text-[11px] text-[var(--text-muted)]">
            {tab === 'sim'
              ? '直接执行多复制实验并生成置信带'
              : tab === 'variation'
                ? '参数变化扫描器将在下方策略底座上运行 1D/2D 网格'
                : tab === 'compare'
                  ? '多场景对比将锁定同一随机种子公平对比多套方案'
                  : tab === 'risk'
                    ? '蒙特卡洛风险分析将在下方策略底座上抽样断供与恢复指标'
                    : '自动寻优器将在下方所选物理策略底座上搜索最优 (s, S)'}
          </span>
        </div>

        <div className="mt-3 grid grid-cols-1 gap-3 md:grid-cols-2 xl:grid-cols-4">
          <div className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-canvas)] p-3">
            <label className="block text-[11px] font-semibold text-[var(--text-secondary)]">
              1. 补货策略插槽
            </label>
            <select
              value={cfg.replenishment_policy}
              onChange={(e) =>
                setCfg({ ...cfg, replenishment_policy: e.target.value as DesConfigPayload['replenishment_policy'] })
              }
              className="mt-1.5 h-8 w-full rounded border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2 text-xs"
            >
              {(meta?.replenishment_policies ?? [
                { id: 'ss', label: '(s, S) 订货至上限' },
                { id: 'rq', label: '(R, Q) 固定批量' },
                { id: 'dos', label: '动态覆盖天数 (DOS)' },
              ]).map((o) => (
                <option key={o.id} value={o.id}>
                  {o.label}
                </option>
              ))}
            </select>
            <div className="mt-2 flex items-center justify-between gap-2 text-[11px]">
              <span className="text-[var(--text-muted)]">盘点周期 (0=连续)</span>
              <input
                type="number"
                min={0}
                max={30}
                value={cfg.review_period_days}
                onChange={(e) => setCfg({ ...cfg, review_period_days: Math.max(0, Number(e.target.value) || 0) })}
                className="h-7 w-16 rounded border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2 text-right text-xs"
              />
            </div>
          </div>

          <div className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-canvas)] p-3">
            <label className="block text-[11px] font-semibold text-[var(--text-secondary)]">
              2. 寻源策略插槽
            </label>
            <select
              value={cfg.sourcing_policy}
              onChange={(e) =>
                setCfg({ ...cfg, sourcing_policy: e.target.value as DesConfigPayload['sourcing_policy'] })
              }
              className="mt-1.5 h-8 w-full rounded border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2 text-xs"
            >
              {(meta?.sourcing_policies ?? [
                { id: 'priority', label: '主备优先级' },
                { id: 'cheapest', label: '最低到岸成本' },
                { id: 'closest', label: '最近地理运距' },
                { id: 'split_ratio', label: '按配额比例分摊' },
              ]).map((o) => (
                <option key={o.id} value={o.id}>
                  {o.label}
                </option>
              ))}
            </select>
            <div className="mt-2 flex items-center justify-between gap-2 text-[11px]">
              <span className="text-[var(--text-muted)]">缺货处理机制</span>
              <select
                value={cfg.backorder_mode}
                onChange={(e) =>
                  setCfg({ ...cfg, backorder_mode: e.target.value as DesConfigPayload['backorder_mode'] })
                }
                className="h-7 rounded border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-1.5 text-[11px]"
              >
                <option value="backorder_with_timeout">限期欠单</option>
                <option value="lost_sales">即时丢单</option>
                <option value="unlimited_backorder">无限期挂欠</option>
              </select>
            </div>
          </div>

          <div className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-canvas)] p-3">
            <label className="block text-[11px] font-semibold text-[var(--text-secondary)]">
              3. 车间排程策略插槽
            </label>
            <select
              value={cfg.production_policy}
              onChange={(e) =>
                setCfg({ ...cfg, production_policy: e.target.value as DesConfigPayload['production_policy'] })
              }
              className="mt-1.5 h-8 w-full rounded border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2 text-xs"
            >
              {(meta?.production_policies ?? [
                { id: 'min_changeover', label: '最小换型 + 防饥饿' },
                { id: 'edd', label: '最早交期优先 (EDD)' },
                { id: 'fifo', label: '先进先出 (FIFO)' },
              ]).map((o) => (
                <option key={o.id} value={o.id}>
                  {o.label}
                </option>
              ))}
            </select>
            <div className="mt-2 flex items-center justify-between gap-2 text-[11px]">
              <span className="text-[var(--text-muted)]">生产批量取整 (件)</span>
              <input
                type="number"
                min={1}
                step={10}
                value={cfg.production_batch_size}
                onChange={(e) => setCfg({ ...cfg, production_batch_size: Math.max(1, Number(e.target.value) || 1) })}
                className="h-7 w-16 rounded border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2 text-right text-xs"
              />
            </div>
          </div>

          <div className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-canvas)] p-3">
            <label className="block text-[11px] font-semibold text-[var(--text-secondary)]">
              4. 发运合运与拆单策略
            </label>
            <select
              value={cfg.consolidation_policy}
              onChange={(e) =>
                setCfg({ ...cfg, consolidation_policy: e.target.value as DesConfigPayload['consolidation_policy'] })
              }
              className="mt-1.5 h-8 w-full rounded border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2 text-xs"
            >
              {(meta?.consolidation_policies ?? [
                { id: 'ftl_lanes_only', label: '干线 FTL 合运 + 末端直发（推荐）' },
                { id: 'immediate', label: '全通道即到即发' },
                { id: 'ftl_min_load', label: '全通道凑整车合运' },
              ]).map((o) => (
                <option key={o.id} value={o.id}>
                  {o.label}
                </option>
              ))}
            </select>
            <div className="mt-2 flex items-center justify-between gap-2 text-[11px]">
              <label className="flex items-center gap-1.5 text-[var(--text-muted)]">
                <input
                  type="checkbox"
                  checked={!cfg.allow_split_orders}
                  onChange={(e) => setCfg({ ...cfg, allow_split_orders: !e.target.checked })}
                />
                禁止部分拆单
              </label>
              <label className="flex items-center gap-1.5 text-[var(--text-muted)]">
                <input
                  type="checkbox"
                  checked={cfg.enable_disruptions}
                  onChange={(e) => setCfg({ ...cfg, enable_disruptions: e.target.checked })}
                />
                启用中断事件
              </label>
            </div>
          </div>
        </div>

        {/* 参数条与执行按钮 */}
        {tab === 'sim' && (
          <div className="mt-3 flex flex-wrap items-center justify-between gap-3 border-t border-[var(--border-subtle)] pt-3">
            <div className="flex flex-wrap items-center gap-4 text-xs">
              <label className="flex items-center gap-1.5">
                <span className="text-[var(--text-muted)]">Replication 次数</span>
                <input
                  type="number"
                  min={1}
                  max={100}
                  value={cfg.n_replications}
                  onChange={(e) => setCfg({ ...cfg, n_replications: Math.max(1, Number(e.target.value) || 1) })}
                  className="h-7 w-16 rounded border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-2 text-right"
                />
              </label>
              <label className="flex items-center gap-1.5">
                <span className="text-[var(--text-muted)]">需求波动 CV</span>
                <input
                  type="number"
                  min={0}
                  max={0.5}
                  step={0.02}
                  value={cfg.demand_cv}
                  onChange={(e) => setCfg({ ...cfg, demand_cv: Math.max(0, Number(e.target.value) || 0) })}
                  className="h-7 w-16 rounded border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-2 text-right"
                />
              </label>
              <label className="flex items-center gap-1.5">
                <span className="text-[var(--text-muted)]">提前期波动 CV</span>
                <input
                  type="number"
                  min={0}
                  max={0.5}
                  step={0.02}
                  value={cfg.lead_time_cv}
                  onChange={(e) => setCfg({ ...cfg, lead_time_cv: Math.max(0, Number(e.target.value) || 0) })}
                  className="h-7 w-16 rounded border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-2 text-right"
                />
              </label>
              <label className="flex items-center gap-1.5 text-[var(--text-secondary)]">
                <input
                  type="checkbox"
                  checked={persistToDb}
                  onChange={(e) => setPersistToDb(e.target.checked)}
                />
                持久化入库并加入对比篮
              </label>
            </div>

            <button
              type="button"
              onClick={() => runDesMut.mutate()}
              disabled={!project || !scenarioId || runDesMut.isPending || !gatePassed}
              className="inline-flex h-8 items-center gap-1.5 rounded-md bg-[var(--accent-primary)] px-3.5 text-xs font-medium text-white hover:bg-[var(--accent-primary-hover)] disabled:opacity-50"
            >
              <Play className="h-3.5 w-3.5" />
              {runDesMut.isPending ? '正在运行 DES 仿真...' : '运行自主 DES 仿真'}
            </button>
          </div>
        )}
        {tab === 'opt' && (
          <div className="mt-3 flex flex-wrap items-center justify-between gap-3 border-t border-[var(--border-subtle)] pt-3">
            <div className="flex flex-wrap items-center gap-4 text-xs">
              <label className="flex items-center gap-1.5">
                <span className="text-[var(--text-muted)]">目标 OTIF 下限</span>
                <input
                  type="number"
                  min={0.5}
                  max={1.0}
                  step={0.01}
                  value={targetOtif}
                  onChange={(e) => setTargetOtif(Math.min(1, Math.max(0.5, Number(e.target.value) || 0.95)))}
                  className="h-7 w-16 rounded border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-2 text-right"
                />
              </label>
              <label className="flex items-center gap-1.5">
                <span className="text-[var(--text-muted)]">寻优维度</span>
                <select
                  value={optScope}
                  onChange={(e) => setOptScope(e.target.value as 'global_dc' | 'per_dc')}
                  className="h-7 rounded border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-2 text-xs"
                >
                  <option value="global_dc">全局 DC (s, S) 倍率</option>
                  <option value="per_dc">按各 DC 独立倍率</option>
                </select>
              </label>
              <label className="flex items-center gap-1.5">
                <span className="text-[var(--text-muted)]">最大评估次数</span>
                <input
                  type="number"
                  min={4}
                  max={60}
                  value={maxEvals}
                  onChange={(e) => setMaxEvals(Math.max(4, Number(e.target.value) || 12))}
                  className="h-7 w-16 rounded border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-2 text-right"
                />
              </label>
              <label className="flex items-center gap-1.5">
                <span className="text-[var(--text-muted)]">倍率范围</span>
                <input
                  type="number"
                  min={0.1}
                  max={1.5}
                  step={0.1}
                  value={minMult}
                  onChange={(e) => setMinMult(Number(e.target.value) || 0.5)}
                  className="h-7 w-14 rounded border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-1.5 text-right"
                />
                <span>~</span>
                <input
                  type="number"
                  min={1.0}
                  max={4.0}
                  step={0.1}
                  value={maxMult}
                  onChange={(e) => setMaxMult(Number(e.target.value) || 2.2)}
                  className="h-7 w-14 rounded border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-1.5 text-right"
                />
              </label>
              <label className="flex items-center gap-1.5">
                <span className="text-[var(--text-muted)]">每次复制 / 终验</span>
                <input
                  type="number"
                  min={1}
                  max={20}
                  value={repsPerEval}
                  onChange={(e) => setRepsPerEval(Math.max(1, Number(e.target.value) || 4))}
                  className="h-7 w-12 rounded border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-1.5 text-right"
                />
                <span>/</span>
                <input
                  type="number"
                  min={1}
                  max={30}
                  value={confirmReps}
                  onChange={(e) => setConfirmReps(Math.max(1, Number(e.target.value) || 8))}
                  className="h-7 w-12 rounded border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-1.5 text-right"
                />
              </label>
            </div>

            <button
              type="button"
              onClick={() => optMut.mutate(false)}
              disabled={!project || !scenarioId || optMut.isPending || !gatePassed}
              className="inline-flex h-8 items-center gap-1.5 rounded-md bg-[var(--accent-primary)] px-3.5 text-xs font-medium text-white hover:bg-[var(--accent-primary-hover)] disabled:opacity-50"
            >
              <Sparkles className="h-3.5 w-3.5" />
              {optMut.isPending ? '正在执行 CRN 自动寻优...' : '启动安全库存自动寻优'}
            </button>
          </div>
        )}
      </section>

      {/* Tab 1 结果展示区 */}
      {tab === 'sim' && desResult && (
        <>
          <div className="grid grid-cols-2 gap-3 lg:grid-cols-3 2xl:grid-cols-6">
            <div className="surface-card p-3">
              <div className="text-[11px] text-[var(--text-muted)]">供应链总成本</div>
              <div className="num mt-1 text-base font-semibold">
                ¥{desResult.total_cost.toLocaleString()}
              </div>
              <div className="text-[10px] text-[var(--text-muted)]">{desResult.n_replications} 次复制均值</div>
            </div>
            <div className="surface-card p-3">
              <div className="text-[11px] text-[var(--text-muted)]">净利润</div>
              <div className="num mt-1 text-base font-semibold">
                ¥{(desResult.pnl['Profit'] ?? 0).toLocaleString()}
              </div>
              <div className="text-[10px] text-[var(--text-muted)]">
                P&L 勾稽：{desResult.pnl_balanced ? '严格平衡' : '存在尾差'}
              </div>
            </div>
            <div className="surface-card p-3">
              <div className="text-[11px] text-[var(--text-muted)]">OTIF 准时履约率</div>
              <div className="num mt-1 text-base font-semibold">
                {((desResult.service_level_summary['orders_end_mean'] ?? 0) * 100).toFixed(2)}%
              </div>
              <div className="text-[10px] text-[var(--text-muted)]">
                P10–P90: {((desResult.service_level_summary['orders_p10'] ?? 0) * 100).toFixed(1)}%–
                {((desResult.service_level_summary['orders_p90'] ?? 0) * 100).toFixed(1)}%
              </div>
            </div>
            <div className="surface-card p-3">
              <div className="text-[11px] text-[var(--text-muted)]">平均可用库存</div>
              <div className="num mt-1 text-base font-semibold">
                {(desResult.inventory_summary['mean'] ?? 0).toLocaleString()} 件
              </div>
              <div className="text-[10px] text-[var(--text-muted)]">
                安全库存均值 {(desResult.safety_stock_summary['mean_units'] ?? 0).toLocaleString()}
              </div>
            </div>
            <div className="surface-card p-3">
              <div className="text-[11px] text-[var(--text-muted)]">未满足丢单量</div>
              <div className="num mt-1 text-base font-semibold">
                {(desResult.fulfillment_summary['dropped_qty'] ?? 0).toLocaleString()} 件
              </div>
              <div className="text-[10px] text-[var(--text-muted)]">
                触发风险事件 {desResult.events_triggered_count} 次
              </div>
            </div>
            <div className="surface-card p-3">
              <div className="text-[11px] text-[var(--text-muted)]">物理守恒与速率</div>
              <div className="mt-1 flex items-center gap-1.5 text-sm font-semibold">
                <ShieldCheck
                  className={`h-4 w-4 ${desResult.conservation_audit.passed ? 'text-[var(--positive)]' : 'text-[var(--danger)]'}`}
                />
                <span>{desResult.conservation_audit.passed ? '严格守恒通过' : '守恒异常'}</span>
              </div>
              <div className="num text-[10px] text-[var(--text-muted)]">
                {desResult.elapsed_seconds.toFixed(2)}s · {desResult.orders_per_second.toLocaleString()} 单/s
              </div>
            </div>
          </div>

          <div className="grid grid-cols-1 gap-5 lg:grid-cols-2">
            <section className="surface-card p-4">
              <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[var(--border-subtle)] pb-2.5">
                <div>
                  <h3 className="text-sm font-semibold">多 Replication 置信带（P10–P90 / Mean）</h3>
                  <p className="text-[11px] text-[var(--text-muted)]">
                    基于 {desResult.n_replications} 组独立随机种子仿真日度分布
                  </p>
                </div>
                <select
                  value={bandKey}
                  onChange={(e) => setBandKey(e.target.value)}
                  aria-label="选择置信带指标"
                  className="h-8 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-2.5 text-xs outline-none"
                >
                  {Object.keys(desResult.replication_bands).map((k) => (
                    <option key={k} value={k}>
                      {BAND_LABELS[k] ?? k}
                    </option>
                  ))}
                </select>
              </div>
              <div className="mt-3">
                <EChartBox height={290} option={bandOption} />
              </div>
            </section>

            <section className="surface-card p-4">
              <div className="flex items-center justify-between border-b border-[var(--border-subtle)] pb-2.5">
                <div>
                  <h3 className="text-sm font-semibold">P&L 成本结构拆解（CNY）</h3>
                  <p className="text-[11px] text-[var(--text-muted)]">
                    总营收 ¥{(desResult.pnl['Revenue'] ?? 0).toLocaleString()} · 产线换型 {(desResult.changeover_total_hours ?? 0).toFixed(1)}h · 碳排 {desResult.co2_total.toLocaleString()}kg
                  </p>
                </div>
                {desResult.persisted && (
                  <button
                    type="button"
                    onClick={() => {
                      setActiveNav('overview')
                      setOverviewTab('financials')
                    }}
                    className="rounded border border-[var(--border-subtle)] px-2.5 py-1 text-[11px] font-medium hover:border-[var(--accent-primary)] hover:text-[var(--accent-primary)]"
                  >
                    在财务对账中查看
                  </button>
                )}
              </div>
              <div className="mt-3">
                <EChartBox height={290} option={pnlBarOption} />
              </div>
            </section>
          </div>

          <section className="surface-card flex flex-wrap items-center justify-between gap-2 px-4 py-2.5 text-xs text-[var(--text-secondary)]">
            <div className="flex items-center gap-2">
              <CheckCircle2 className="h-4 w-4 text-[var(--positive)]" />
              <span>
                守恒审计已核验 {desResult.conservation_audit.checked_pairs} 个（站点, SKU）台账对：最大守恒偏差{' '}
                <strong className="mono">{desResult.conservation_audit.max_abs_error}</strong>，全过程最小在手库存{' '}
                <strong className="mono">{desResult.conservation_audit.min_on_hand}</strong>。
              </span>
            </div>
            <span className="mono text-[11px] text-[var(--text-muted)]">run_id: {desResult.run_id}</span>
          </section>
        </>
      )}

      {/* Tab 2 结果展示区 */}
      {tab === 'opt' && optResult && (
        <>
          <div className="grid grid-cols-1 gap-3 md:grid-cols-4">
            <div className="surface-card p-3">
              <div className="text-[11px] text-[var(--text-muted)]">基线总成本 → 最优总成本</div>
              <div className="num mt-1 text-base font-semibold">
                ¥{optResult.baseline_summary.total_cost_cny.toLocaleString()} → ¥
                {optResult.best_summary.total_cost_cny.toLocaleString()}
              </div>
              <div className="text-[10px] text-[var(--positive)]">
                成本变化：{optResult.best_summary.cost_delta_pct > 0 ? '+' : ''}
                {optResult.best_summary.cost_delta_pct}%
              </div>
            </div>
            <div className="surface-card p-3">
              <div className="text-[11px] text-[var(--text-muted)]">OTIF 服务水平达标校验</div>
              <div className="num mt-1 text-base font-semibold">
                {(optResult.baseline_summary.otif * 100).toFixed(2)}% →{' '}
                {(optResult.best_summary.otif * 100).toFixed(2)}%
              </div>
              <div className="text-[10px] text-[var(--text-muted)]">
                目标 {(targetOtif * 100).toFixed(1)}% ({optResult.best_summary.feasible ? '已达标' : '未达标'})
              </div>
            </div>
            <div className="surface-card p-3">
              <div className="text-[11px] text-[var(--text-muted)]">最优安全库存倍率</div>
              <div className="mono mt-1 text-xs font-semibold">
                {Object.entries(optResult.best_params)
                  .map(([k, v]) => `${k}=${v}`)
                  .join(' · ')}
              </div>
              <div className="text-[10px] text-[var(--text-muted)]">
                平均库存 {optResult.best_summary.avg_inventory.toLocaleString()} 件
              </div>
            </div>
            <div className="surface-card flex flex-col justify-between p-3">
              <div className="text-[11px] text-[var(--text-muted)]">
                {optResult.history.length} 轮 CRN 评估 · {optResult.elapsed_seconds.toFixed(2)}s
              </div>
              <button
                type="button"
                onClick={() => optMut.mutate(true)}
                disabled={optMut.isPending || !gatePassed}
                className="mt-2 inline-flex h-8 items-center justify-center gap-1 rounded-md bg-[var(--positive)] px-3 text-xs font-medium text-white hover:opacity-90 disabled:opacity-50"
              >
                应用最优 (s, S) 至当前场景
              </button>
            </div>
          </div>

          <div className="grid grid-cols-1 gap-5 lg:grid-cols-2">
            <section className="surface-card p-4">
              <h3 className="border-b border-[var(--border-subtle)] pb-2 text-sm font-semibold">
                寻优迭代收敛轨迹（共同随机数 CRN）
              </h3>
              <div className="mt-3">
                <EChartBox height={280} option={optConvOption} />
              </div>
            </section>
            <section className="surface-card p-4">
              <h3 className="border-b border-[var(--border-subtle)] pb-2 text-sm font-semibold">
                总成本 vs OTIF 权衡散点与目标 SLA 红线
              </h3>
              <div className="mt-3">
                <EChartBox height={280} option={optScatterOption} />
              </div>
            </section>
          </div>

          <section className="surface-card p-4">
            <div className="flex items-center justify-between border-b border-[var(--border-subtle)] pb-2">
              <h3 className="text-sm font-semibold">推荐库存策略调整明细（s, S）</h3>
              <span className="text-[11px] text-[var(--text-muted)]">
                共 {optResult.recommended_policies.length} 条（应用后自动受在线编辑保护，不被例行同步覆盖）
              </span>
            </div>
            <div className="mt-3 max-h-64 overflow-y-auto">
              <table className="w-full border-collapse text-xs">
                <thead className="sticky top-0 bg-[var(--bg-surface)] text-[var(--text-muted)]">
                  <tr className="border-b border-[var(--border-subtle)]">
                    <th className="py-1.5 text-left font-semibold">站点</th>
                    <th className="py-1.5 text-left font-semibold">物料</th>
                    <th className="py-1.5 text-right font-semibold">原安全库存 s</th>
                    <th className="py-1.5 text-right font-semibold">推荐安全库存 s</th>
                    <th className="py-1.5 text-right font-semibold">原上限 S</th>
                    <th className="py-1.5 text-right font-semibold">推荐上限 S</th>
                    <th className="py-1.5 text-right font-semibold">变化 %</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-[var(--border-subtle)]">
                  {optResult.recommended_policies.slice(0, 30).map((row) => (
                    <tr key={`${row.facility_id}-${row.sku_id}`}>
                      <td className="mono py-1.5">{row.facility_id}</td>
                      <td className="mono py-1.5">{row.sku_id}</td>
                      <td className="num py-1.5 text-right">{row.old_s}</td>
                      <td className="num py-1.5 text-right font-semibold text-[var(--accent-primary)]">
                        {row.new_s}
                      </td>
                      <td className="num py-1.5 text-right">{row.old_S}</td>
                      <td className="num py-1.5 text-right font-semibold">{row.new_S}</td>
                      <td className="num py-1.5 text-right">
                        {row.delta_s_pct > 0 ? `+${row.delta_s_pct}%` : `${row.delta_s_pct}%`}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>
        </>
      )}

      {tab === 'variation' && (
        <DesVariationTab
          project={project}
          scenarioId={scenarioId}
          baseConfig={cfg}
          paramCatalog={meta?.variation_params ?? []}
          isDark={isDark}
          gridColor={gridColor}
          runDisabled={!gatePassed}
        />
      )}

      {tab === 'compare' && (
        <DesCompareTab
          project={project}
          scenarios={scenarios}
          baseConfig={cfg}
          gridColor={gridColor}
          runDisabled={!gatePassed}
          onBatchPersisted={(rids) => {
            const merged = Array.from(new Set([...selectedRunIds, ...rids]))
            setSelectedRunIds(merged)
            onRefreshAll()
          }}
        />
      )}

      {tab === 'risk' && (
        <DesRiskAnalysisTab
          project={project}
          scenarioId={scenarioId}
          baseConfig={cfg}
          isDark={isDark}
          gridColor={gridColor}
          runDisabled={!gatePassed}
          onPersistedRun={(rid) => attachRunAndRefresh(rid, true)}
        />
      )}
    </div>
  )
}
