import { useQueries, useQuery } from '@tanstack/react-query'
import type { EChartsOption } from 'echarts'
import { CheckCircle2, Play, Scale } from 'lucide-react'
import { useMemo, useState } from 'react'
import { apiClient } from '../api/client'
import type { CompareResponse, ProjectItem, RunDetail } from '../api/types'
import { EChartBox } from '../components/EChartBox'
import { useWorkspaceStore } from '../store/workspaceStore'

interface FinancialsPageProps {
  project: ProjectItem | undefined
  comparison: CompareResponse | undefined
  onRefreshAll: () => void
}

const BAND_LABELS: Record<string, string> = {
  profit: '净利润 (Replication 分布)',
  revenue: '营业收入 (Replication 分布)',
  total_cost: '总成本 (Replication 分布)',
  available_inventory: '全网可用库存 (件)',
  mean_lead_time: '平均交期 (天)',
  max_lead_time: '最大交期 (天)',
  bullwhip: '牛鞭效应指数',
  target_service_level: '目标服务水平',
  fulfillment_on_time: '按时履约累计量 (件)',
  fulfillment_late: '延迟履约累计量 (件)',
  demand_dropped: '未满足丢单量 (件)',
  fulfillment_by_customer: '客户接收履约累计量 (件)',
}

export function FinancialsPage({ project, comparison, onRefreshAll }: FinancialsPageProps) {
  const {
    theme,
    selectedRunIds,
    currency,
    setJobsOpen,
    pushToast,
  } = useWorkspaceStore()

  const isDark = theme === 'dark'
  const gridColor = isDark ? '#1f2937' : '#e5e7eb'
  const cnyRate = project?.cny_per_usd ?? 7.2

  const detailQueries = useQueries({
    queries: selectedRunIds.map((rid) => ({
      queryKey: ['run-detail', rid],
      queryFn: () => apiClient.getRunDetail(rid),
    })),
  })

  const runDetails = useMemo(
    () => detailQueries.map((q) => q.data).filter((d): d is RunDetail => Boolean(d)),
    [detailQueries],
  )

  const [waterfallRunId, setWaterfallRunId] = useState<string>('')
  const activeWaterfallRun =
    runDetails.find((r) => r.run_id === waterfallRunId) ?? runDetails[0] ?? null

  const fxScale = (nativeCurr: string) => {
    const src = (nativeCurr || 'USD').toUpperCase()
    if (src === currency) return 1.0
    if (src === 'USD' && currency === 'CNY') return cnyRate
    if (src === 'CNY' && currency === 'USD') return 1.0 / cnyRate
    return 1.0
  }

  // 1. P&L 瀑布图构造
  const waterfallOption = useMemo<EChartsOption>(() => {
    if (!activeWaterfallRun) return {}
    const scale = fxScale(activeWaterfallRun.native_currency)
    const pnl = activeWaterfallRun.summary.pnl ?? {}
    const cb = activeWaterfallRun.summary.cost_breakdown_cny ?? {}
    const hasPnl = Object.keys(pnl).length > 0

    const rev = hasPnl ? (pnl['Revenue'] ?? 0) * scale : 0
    const invSpend = (hasPnl ? (pnl['Inventory Spend'] ?? 0) : (cb['procurement_cost_cny'] ?? 0)) * scale
    const prod = (hasPnl ? (pnl['Production Cost'] ?? 0) : (cb['production_cost_cny'] ?? 0)) * scale
    const co = (hasPnl ? (pnl['Changeover Cost'] ?? 0) : 0) * scale
    const tx = (hasPnl ? (pnl['Transportation Cost'] ?? 0) : (cb['transport_cost_cny'] ?? 0)) * scale
    const holdFac = hasPnl
      ? ((pnl['Facility Cost'] ?? 0) +
          (pnl['Inventory Carrying Cost'] ?? 0) +
          (pnl['Inbound Processing Cost'] ?? 0) +
          (pnl['Outbound Processing Cost'] ?? 0) +
          (pnl['Other Cost'] ?? 0)) *
        scale
      : ((cb['holding_cost_cny'] ?? 0) + (cb['stockout_penalty_cny'] ?? 0)) * scale
    const profit = hasPnl ? (pnl['Profit'] ?? rev - invSpend - prod - co - tx - holdFac) * scale : -1 * (invSpend + prod + tx + holdFac)

    const steps = hasPnl
      ? [
          { name: '营业收入', delta: rev, total: true },
          { name: '采购/原料', delta: -invSpend },
          { name: '加工生产', delta: -prod },
          { name: '产线换型', delta: -co },
          { name: '干线运输', delta: -tx },
          { name: '场地持有', delta: -holdFac },
          { name: '净利润', delta: profit, total: true },
        ]
      : [
          { name: '采购/原料', delta: invSpend },
          { name: '加工生产', delta: prod },
          { name: '运输成本', delta: tx },
          { name: '库存/缺货惩罚', delta: holdFac },
          { name: '总代理成本', delta: invSpend + prod + tx + holdFac, total: true },
        ]

    let cum = 0
    const placeholders: number[] = []
    const posVals: Array<number | '-'> = []
    const negVals: Array<number | '-'> = []

    for (const st of steps) {
      const val = Number(st.delta.toFixed(2))
      if (st.total) {
        placeholders.push(val >= 0 ? 0 : val)
        if (val >= 0) {
          posVals.push(val)
          negVals.push('-')
        } else {
          posVals.push('-')
          negVals.push(Math.abs(val))
        }
        cum = val
      } else if (val >= 0) {
        placeholders.push(Number(cum.toFixed(2)))
        posVals.push(val)
        negVals.push('-')
        cum += val
      } else {
        const nextCum = cum + val
        placeholders.push(Number(Math.min(cum, nextCum).toFixed(2)))
        posVals.push('-')
        negVals.push(Number(Math.abs(val).toFixed(2)))
        cum = nextCum
      }
    }

    return {
      tooltip: { trigger: 'axis', axisPointer: { type: 'shadow' } },
      grid: { left: 68, right: 20, top: 38, bottom: 42 },
      xAxis: {
        type: 'category',
        data: steps.map((s) => s.name),
        axisLabel: { interval: 0, fontSize: 11 },
      },
      yAxis: {
        type: 'value',
        name: currency,
        nameGap: 12,
        axisLabel: {
          fontSize: 10,
          formatter: (v: number) =>
            Math.abs(v) >= 1_000_000 ? `${(v / 1_000_000).toFixed(1)}M` : Math.abs(v) >= 1000 ? `${Math.round(v / 1000)}k` : String(v),
        },
        splitLine: { lineStyle: { color: gridColor } },
      },
      series: [
        {
          name: '基座',
          type: 'bar',
          stack: 'wf',
          silent: true,
          itemStyle: { borderColor: 'transparent', color: 'transparent' },
          data: placeholders,
        },
        {
          name: hasPnl ? '收入 / 结余' : '成本分项',
          type: 'bar',
          stack: 'wf',
          itemStyle: { color: hasPnl ? '#059669' : '#2563eb', borderRadius: [4, 4, 0, 0] },
          data: posVals,
        },
        {
          name: '成本扣减',
          type: 'bar',
          stack: 'wf',
          itemStyle: { color: '#d97706', borderRadius: [0, 0, 4, 4] },
          data: negVals,
        },
      ],
    }
  }, [activeWaterfallRun, currency, cnyRate, gridColor])

  // 2. 多方案成本堆叠柱图（直接消费 comparison.runs）
  const stackedCostOption = useMemo<EChartsOption>(() => {
    const runs = comparison?.runs ?? []
    const cats = runs.map((r) => `${r.scenario_id}\n(${r.backend})`)
    const seriesDefs = [
      { key: 'procurement_cost', name: '采购/原料', color: '#475569' },
      { key: 'production_cost', name: '加工生产', color: '#2563eb' },
      { key: 'changeover_cost', name: '产线换型', color: '#d97706' },
      { key: 'transportation_cost', name: '运输成本', color: '#0d9488' },
      { key: 'carrying_and_facility_cost', name: '场地与持有', color: '#6366f1' },
    ]
    return {
      tooltip: { trigger: 'axis', axisPointer: { type: 'shadow' } },
      legend: { top: 0, textStyle: { fontSize: 11 } },
      grid: { left: 68, right: 20, top: 60, bottom: 50 },
      xAxis: {
        type: 'category',
        data: cats,
        axisLabel: {
          interval: 0,
          fontSize: 10,
          formatter: (val: string) => {
            const parts = val.split('\n')
            const s = parts[0] ?? val
            const shortS = s.length > 16 ? `…${s.slice(-14)}` : s
            return parts[1] ? `${shortS}\n${parts[1]}` : shortS
          },
        },
      },
      yAxis: {
        type: 'value',
        name: currency,
        nameGap: 12,
        axisLabel: {
          fontSize: 10,
          formatter: (v: number) =>
            Math.abs(v) >= 1_000_000 ? `${(v / 1_000_000).toFixed(1)}M` : Math.abs(v) >= 1000 ? `${Math.round(v / 1000)}k` : String(v),
        },
        splitLine: { lineStyle: { color: gridColor } },
      },
      series: seriesDefs.map((sd) => ({
        name: sd.name,
        type: 'bar',
        stack: 'cost',
        itemStyle: { color: sd.color },
        data: runs.map((r) => r.flat_metrics[sd.key] ?? 0),
      })),
    }
  }, [comparison, currency, gridColor])

  // 3. 多 Replication 置信带
  const availableBandKeys = useMemo(() => {
    const keys = new Set<string>()
    for (const r of runDetails) {
      for (const k of Object.keys(r.summary.replication_bands ?? {})) {
        keys.add(k)
      }
    }
    return Array.from(keys)
  }, [runDetails])

  const [selectedBandKey, setSelectedBandKey] = useState<string>('profit')
  const [selectedBandRunId, setSelectedBandRunId] = useState<string>('')
  const activeBandKey = availableBandKeys.includes(selectedBandKey)
    ? selectedBandKey
    : (availableBandKeys[0] ?? '')

  const runsWithActiveBand = useMemo(
    () => runDetails.filter((r) => (r.summary.replication_bands?.[activeBandKey]?.length ?? 0) > 0),
    [runDetails, activeBandKey],
  )
  const activeBandRun =
    runsWithActiveBand.find((r) => r.run_id === selectedBandRunId) ?? runsWithActiveBand[0] ?? null

  const bandOption = useMemo<EChartsOption>(() => {
    if (!activeBandKey || !activeBandRun) return {}
    const pts = activeBandRun.summary.replication_bands![activeBandKey]
    const isMoney = activeBandKey === 'profit' || activeBandKey === 'revenue' || activeBandKey === 'total_cost'
    const scale = isMoney ? fxScale(activeBandRun.native_currency) : 1.0

    const days = pts.map((p) => `D${Math.round(p.day_no)}`)
    const bestArr = pts.map((p) => Number((p.best * scale).toFixed(2)))
    const worstArr = pts.map((p) => Number((p.worst * scale).toFixed(2)))
    const meanArr = pts.map((p) => Number((p.mean * scale).toFixed(2)))
    const lowArr = bestArr.map((b, i) => Math.min(b, worstArr[i]))
    const highArr = bestArr.map((b, i) => Math.max(b, worstArr[i]))
    const bandFill = isDark ? 'rgba(59,130,246,0.22)' : 'rgba(37,99,235,0.16)'
    const bandPolygonData = pts.map((_, idx) => [idx, lowArr[idx], highArr[idx]])

    const yUnitName = isMoney
      ? currency
      : activeBandKey === 'mean_lead_time' || activeBandKey === 'max_lead_time'
        ? '天'
        : activeBandKey === 'fulfillment_on_time' ||
            activeBandKey === 'fulfillment_late' ||
            activeBandKey === 'demand_dropped' ||
            activeBandKey === 'fulfillment_by_customer'
          ? '件'
          : ''

    return {
      tooltip: { trigger: 'axis' },
      legend: { top: 0, itemGap: 10, textStyle: { fontSize: 10.5 } },
      grid: { left: 68, right: 20, top: 72, bottom: 34 },
      xAxis: { type: 'category', data: days },
      yAxis: {
        type: 'value',
        name: yUnitName,
        nameGap: 12,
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
          name: '置信区间 (Best-Worst)',
          type: 'custom',
          clip: true,
          silent: true,
          z: 1,
          tooltip: { show: false },
          itemStyle: { color: bandFill },
          encode: { x: 0, y: [1, 2] },
          renderItem: (params, api) => {
            const idx = params.dataIndex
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
          data: bandPolygonData,
        },
        {
          name: '最好 (Best)',
          type: 'line',
          symbol: 'none',
          z: 2,
          lineStyle: { width: 1.3, type: 'dashed', color: '#16a34a' },
          itemStyle: { color: '#16a34a' },
          data: bestArr,
        },
        {
          name: '最坏 (Worst)',
          type: 'line',
          symbol: 'none',
          z: 2,
          lineStyle: { width: 1.3, type: 'dashed', color: '#dc2626' },
          itemStyle: { color: '#dc2626' },
          data: worstArr,
        },
        {
          name: `${activeBandRun.scenario_id} 均值`,
          type: 'line',
          symbol: 'none',
          z: 3,
          lineStyle: { width: 2.2, color: '#2563eb' },
          itemStyle: { color: '#2563eb' },
          data: meanArr,
        },
      ],
    }
  }, [activeBandKey, activeBandRun, currency, cnyRate, gridColor, isDark])

  // 4. 双引擎交叉对账（DES_NATIVE / DES_OPT / L1_FAST vs ALX_SIM）
  const selfRuns = useMemo(
    () => runDetails.filter((r) => r.backend.startsWith('DES') || r.backend.startsWith('L1')),
    [runDetails],
  )
  const alxRuns = useMemo(
    () => runDetails.filter((r) => r.backend.startsWith('ALX')),
    [runDetails],
  )
  const [reconcileSelfId, setReconcileSelfId] = useState<string>('')
  const [reconcileAlxId, setReconcileAlxId] = useState<string>('')

  const fastRun =
    selfRuns.find((r) => r.run_id === reconcileSelfId) ??
    selfRuns.find((r) => r.backend.startsWith('DES')) ??
    selfRuns[0] ??
    null
  const alxRun = alxRuns.find((r) => r.run_id === reconcileAlxId) ?? alxRuns[0] ?? null

  const reconcileQuery = useQuery({
    queryKey: ['reconcile-engines', project?.project_id, fastRun?.run_id, alxRun?.run_id],
    queryFn: () =>
      apiClient.reconcileEngines(project!.project_id, fastRun!.run_id, alxRun!.run_id),
    enabled: Boolean(project && fastRun && alxRun),
  })

  const handleQuickFastLoop = async () => {
    if (!project || !alxRun) return
    try {
      const job = await apiClient.triggerFastLoop({
        project_id: project.project_id,
        scenario_id: alxRun.scenario_id,
        max_iters: 3,
      })
      pushToast('info', `已触发 ${alxRun.scenario_id} 快循环任务 (${job.job_id.slice(0, 12)})`)
      setJobsOpen(true)
      onRefreshAll()
    } catch (err) {
      pushToast('error', err instanceof Error ? err.message : '触发失败')
    }
  }

  return (
    <div className="space-y-5">
      {/* 上行：P&L 瀑布 + 多方案成本结构 */}
      <div className="grid grid-cols-1 gap-5 lg:grid-cols-2">
        <section className="surface-card p-4">
          <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[var(--border-subtle)] pb-3">
            <div>
              <h2 className="text-sm font-semibold">P&L 损益瀑布拆解</h2>
              <p className="text-[11px] text-[var(--text-muted)]">
                统一按 {currency}（汇率 1 USD = {cnyRate} CNY）展示收支扣减流
              </p>
            </div>
            <select
              value={activeWaterfallRun?.run_id ?? ''}
              onChange={(e) => setWaterfallRunId(e.target.value)}
              className="h-8 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-2.5 text-xs outline-none"
            >
              {runDetails.map((r) => (
                <option key={r.run_id} value={r.run_id}>
                  {r.scenario_id} ({r.backend})
                </option>
              ))}
            </select>
          </div>
          <div className="mt-3">
            {activeWaterfallRun ? (
              <EChartBox height={310} option={waterfallOption} />
            ) : (
              <div className="flex h-[310px] items-center justify-center text-xs text-[var(--text-muted)]">
                暂无已选运行详情
              </div>
            )}
          </div>
        </section>

        <section className="surface-card p-4">
          <div className="border-b border-[var(--border-subtle)] pb-3">
            <h2 className="text-sm font-semibold">多方案成本结构横向堆叠对比</h2>
            <p className="text-[11px] text-[var(--text-muted)]">
              拆解采购、加工、换型、运输与持有场地费用占比
            </p>
          </div>
          <div className="mt-3">
            <EChartBox height={310} option={stackedCostOption} />
          </div>
        </section>
      </div>

      {/* 下行：Replication 置信带 + 双引擎对账 */}
      <div className="grid grid-cols-1 gap-5 lg:grid-cols-2">
        <section className="surface-card p-4">
          <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[var(--border-subtle)] pb-3">
            <div>
              <h2 className="text-sm font-semibold">随机实验多 Replication 置信带</h2>
              <p className="text-[11px] text-[var(--text-muted)]">
                基于 Best / Mean / Worst 曲线呈现风险扰动上下限
              </p>
            </div>
            {availableBandKeys.length > 0 && (
              <div className="flex flex-wrap items-center gap-2">
                {runsWithActiveBand.length > 1 && (
                  <select
                    value={activeBandRun?.run_id ?? ''}
                    onChange={(e) => setSelectedBandRunId(e.target.value)}
                    aria-label="选择置信带所属方案"
                    className="h-8 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-2.5 text-xs outline-none"
                  >
                    {runsWithActiveBand.map((r) => (
                      <option key={r.run_id} value={r.run_id}>
                        {r.scenario_id}
                      </option>
                    ))}
                  </select>
                )}
                <select
                  value={activeBandKey}
                  onChange={(e) => setSelectedBandKey(e.target.value)}
                  aria-label="选择置信带指标"
                  className="h-8 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-2.5 text-xs outline-none"
                >
                  {availableBandKeys.map((k) => (
                    <option key={k} value={k}>
                      {BAND_LABELS[k] ?? k}
                    </option>
                  ))}
                </select>
              </div>
            )}
          </div>
          <div className="mt-3">
            {availableBandKeys.length > 0 ? (
              <EChartBox height={280} option={bandOption} />
            ) : (
              <div className="flex h-[280px] items-center justify-center rounded-lg border border-dashed border-[var(--border-subtle)] text-xs text-[var(--text-muted)]">
                当前对比篮中的运行未导出 Best-Mean-Worst 置信带（可将 mitigation / shock 入篮）
              </div>
            )}
          </div>
        </section>

        <section className="surface-card p-4">
          <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[var(--border-subtle)] pb-3">
            <div className="flex items-center gap-2">
              <Scale className="h-4 w-4 text-[var(--accent-primary)]" />
              <div>
                <h2 className="text-sm font-semibold">双引擎交叉对账（自主 DES / L1 vs ALX 实跑）</h2>
                <p className="text-[11px] text-[var(--text-muted)]">
                  支持 DES_NATIVE 与 ALX_SIM 逐项 P&L、履约及库位均值精度对照
                </p>
              </div>
            </div>
            {selfRuns.length > 0 && alxRuns.length > 0 && (
              <div className="flex flex-wrap items-center gap-1.5 text-xs">
                <select
                  value={fastRun?.run_id ?? ''}
                  onChange={(e) => setReconcileSelfId(e.target.value)}
                  aria-label="选择自研引擎运行"
                  className="h-7 rounded border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-2 text-[11px]"
                >
                  {selfRuns.map((r) => (
                    <option key={r.run_id} value={r.run_id}>
                      {r.scenario_id} ({r.backend})
                    </option>
                  ))}
                </select>
                <span className="text-[var(--text-muted)]">vs</span>
                <select
                  value={alxRun?.run_id ?? ''}
                  onChange={(e) => setReconcileAlxId(e.target.value)}
                  aria-label="选择ALX参考运行"
                  className="h-7 rounded border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-2 text-[11px]"
                >
                  {alxRuns.map((r) => (
                    <option key={r.run_id} value={r.run_id}>
                      {r.scenario_id} ({r.backend})
                    </option>
                  ))}
                </select>
              </div>
            )}
          </div>

          {!fastRun || !alxRun ? (
            <div className="mt-4 flex flex-col items-center justify-center rounded-lg border border-dashed border-[var(--border-subtle)] p-8 text-center">
              <p className="text-xs text-[var(--text-secondary)]">
                当前对比篮尚未同时包含自研引擎（DES_NATIVE / L1_FAST）与 ALX_SIM 运行记录
              </p>
              {alxRun && (
                <button
                  type="button"
                  onClick={handleQuickFastLoop}
                  className="mt-3 inline-flex h-8 items-center gap-1.5 rounded-md bg-[var(--accent-primary)] px-3 text-xs font-medium text-white hover:bg-[var(--accent-primary-hover)]"
                >
                  <Play className="h-3.5 w-3.5" />
                  为 {alxRun.scenario_id} 运行 L1 快循环
                </button>
              )}
            </div>
          ) : (
            <div className="mt-3 space-y-3">
              <table className="w-full border-collapse text-xs">
                <thead>
                  <tr className="border-b border-[var(--border-subtle)] text-[var(--text-muted)]">
                    <th className="py-2 text-left font-semibold">对账指标</th>
                    <th className="py-2 text-right font-semibold">
                      {fastRun.backend.startsWith('DES') ? '自主 DES' : 'L1 快循环'}
                    </th>
                    <th className="py-2 text-right font-semibold">ALX 实跑</th>
                    <th className="py-2 text-right font-semibold">差值</th>
                    <th className="py-2 text-right font-semibold">偏差 %</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-[var(--border-subtle)]">
                  {(reconcileQuery.data?.items ?? []).map((it) => (
                    <tr key={it.metric}>
                      <td className="py-1.5 font-medium">{it.metric}</td>
                      <td className="num py-1.5 text-right">
                        {it.fast_loop !== null ? it.fast_loop.toLocaleString() : '-'}
                      </td>
                      <td className="num py-1.5 text-right">
                        {it.alx_slow !== null ? it.alx_slow.toLocaleString() : '-'}
                      </td>
                      <td className="num py-1.5 text-right text-[var(--text-secondary)]">
                        {it.delta !== null ? (it.delta > 0 ? `+${it.delta}` : `${it.delta}`) : '-'}
                      </td>
                      <td className="num py-1.5 text-right text-[var(--text-muted)]">
                        {it.delta_pct !== null && it.delta_pct !== undefined
                          ? `${it.delta_pct > 0 ? '+' : ''}${it.delta_pct}%`
                          : '-'}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>

              <div className="space-y-1.5 rounded-lg bg-[var(--bg-canvas)] p-3 text-[11px] text-[var(--text-secondary)]">
                {(reconcileQuery.data?.attributions ?? []).map((note, idx) => (
                  <div key={idx} className="flex items-start gap-1.5">
                    <CheckCircle2 className="mt-0.5 h-3.5 w-3.5 shrink-0 text-[var(--accent-primary)]" />
                    <span>{note}</span>
                  </div>
                ))}
              </div>
            </div>
          )}
        </section>
      </div>
    </div>
  )
}
