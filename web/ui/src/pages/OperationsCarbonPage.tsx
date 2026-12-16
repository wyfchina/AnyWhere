import { useQuery } from '@tanstack/react-query'
import type { EChartsOption } from 'echarts'
import { Activity, Leaf, Route, Timer, Truck } from 'lucide-react'
import { useMemo, useState } from 'react'
import { apiClient } from '../api/client'
import type { CompareResponse } from '../api/types'
import { EChartBox } from '../components/EChartBox'
import { useWorkspaceStore } from '../store/workspaceStore'

interface OperationsCarbonPageProps {
  comparison: CompareResponse | undefined
}

const METRIC_LABELS: Record<string, string> = {
  available_inventory: '全网可用库存 (pcs)',
  elt_service_level: '产品 ELT 服务水平',
  target_service_level: '目标服务水平',
  bullwhip_mean: '牛鞭效应指数均值',
  bullwhip: '牛鞭效应 (Replication)',
  bullwhip_demand_vs_order: '下游订单放大波动 (L1)',
  mean_lead_time: '平均订单提前期 (天)',
  max_lead_time: '最大订单提前期 (天)',
  fulfillment_on_time: '准时交付累计 (pcs)',
  fulfillment_late: '延迟交付累计 (pcs)',
  demand_dropped: '丢单/未满足需求 (pcs)',
  profit: '累计净利润',
  revenue: '累计营收',
  total_cost: '累计总成本',
}

const LINE_PALETTE = ['#2563eb', '#059669', '#d97706', '#dc2626', '#6366f1', '#0d9488']

function compactAxisTick(v: number): string {
  if (Math.abs(v) >= 1_000_000) return `${(v / 1_000_000).toFixed(1)}M`
  if (Math.abs(v) >= 1_000) return `${Math.round(v / 1_000)}k`
  return Number.isInteger(v) ? String(v) : v.toFixed(2)
}

export function OperationsCarbonPage({ comparison }: OperationsCarbonPageProps) {
  const { theme, selectedRunIds, benchmarkRunId } = useWorkspaceStore()
  const isDark = theme === 'dark'
  const gridColor = isDark ? '#1f2937' : '#e5e7eb'

  const runsMeta = comparison?.runs ?? []
  const [selectedMetric, setSelectedMetric] = useState<string>('available_inventory')
  const [opsRunId, setOpsRunId] = useState<string>('')
  const [focusRunId, setFocusRunId] = useState<string>('')

  const tsQuery = useQuery({
    queryKey: ['timeseries', selectedRunIds],
    queryFn: () => apiClient.getTimeseries(selectedRunIds),
    enabled: selectedRunIds.length > 0,
  })

  const availableMetrics = tsQuery.data?.metrics_available ?? []
  const activeMetric = availableMetrics.includes(selectedMetric)
    ? selectedMetric
    : (availableMetrics[0] ?? '')

  const activeOpsRunId =
    runsMeta.find((r) => r.run_id === opsRunId)?.run_id ??
    runsMeta.find((r) => r.backend.startsWith('L1'))?.run_id ??
    runsMeta.find((r) => r.capabilities.includes('shipments'))?.run_id ??
    runsMeta[0]?.run_id ??
    ''

  const opsQuery = useQuery({
    queryKey: ['operations', activeOpsRunId],
    queryFn: () => apiClient.getOperations(activeOpsRunId),
    enabled: Boolean(activeOpsRunId),
  })

  // 1. 多方案时序叠加（>6 方案启用 Focus+Context 降噪）
  const timeseriesOption = useMemo<EChartsOption>(() => {
    const tsData = tsQuery.data
    if (!tsData || !activeMetric) return {}

    const useFocusContext = runsMeta.length > 6
    const allDaysSet = new Set<number>()
    const rawSeriesByRun: Array<{
      runId: string
      label: string
      map: Map<number, number>
      band?: Array<{ day_no: number; best: number; worst: number; mean: number }>
    }> = []

    for (const r of runsMeta) {
      const pts = tsData.series_by_run[r.run_id]?.[activeMetric] ?? []
      const band = tsData.replication_bands_by_run[r.run_id]?.[activeMetric]
      const dayMap = new Map<number, number>()
      for (const p of pts) {
        const d = Number(p.day_no.toFixed(1))
        dayMap.set(d, (dayMap.get(d) ?? 0) + (p.object_id === 'ALL' ? p.value : p.value))
        allDaysSet.add(d)
      }
      if (dayMap.size === 0 && band) {
        for (const bp of band) {
          const d = Number(bp.day_no.toFixed(1))
          dayMap.set(d, bp.mean)
          allDaysSet.add(d)
        }
      }
      if (dayMap.size > 0) {
        rawSeriesByRun.push({
          runId: r.run_id,
          label: `${r.scenario_id} (${r.backend})`,
          map: dayMap,
          band,
        })
      }
    }

    const days = Array.from(allDaysSet).sort((a, b) => a - b)
    return {
      tooltip: { trigger: 'axis' },
      legend: { top: 0, type: 'scroll', textStyle: { fontSize: 11 } },
      grid: { left: 60, right: 20, top: 44, bottom: 34 },
      xAxis: {
        type: 'category',
        data: days.map((d) => `D${Math.round(d)}`),
        axisLabel: { fontSize: 10 },
      },
      yAxis: {
        type: 'value',
        axisLabel: { fontSize: 10, formatter: compactAxisTick },
        splitLine: { lineStyle: { color: gridColor } },
      },
      series: rawSeriesByRun.map((sr, idx) => {
        const isBench = sr.runId === benchmarkRunId
        const isFocus = sr.runId === focusRunId || isBench || !useFocusContext
        return {
          name: sr.label,
          type: 'line' as const,
          smooth: true,
          symbol: 'none',
          lineStyle: {
            width: isBench ? 2.4 : isFocus ? 2 : 1,
            opacity: isFocus ? 1 : 0.22,
            color: isFocus ? LINE_PALETTE[idx % LINE_PALETTE.length] : '#94a3b8',
          },
          data: days.map((d) => sr.map.get(d) ?? null),
        }
      }),
    }
  }, [tsQuery.data, activeMetric, runsMeta, benchmarkRunId, focusRunId, gridColor])

  // 2. 运力装载率分布 OR Milk Runs 里程对比
  const ops = opsQuery.data
  const transportChartOption = useMemo<EChartsOption>(() => {
    if (!ops) return {}
    const hasBins = Object.values(ops.load_factor_bins).some((v) => v > 0)
    if (hasBins) {
      const cats = Object.keys(ops.load_factor_bins)
      return {
        tooltip: { trigger: 'axis', axisPointer: { type: 'shadow' } },
        grid: { left: 52, right: 18, top: 30, bottom: 32 },
        xAxis: { type: 'category', data: cats, axisLabel: { interval: 0, fontSize: 11 } },
        yAxis: {
          type: 'value',
          name: '车次',
          nameGap: 10,
          splitLine: { lineStyle: { color: gridColor } },
        },
        series: [
          {
            name: '车次分布',
            type: 'bar',
            barMaxWidth: 42,
            itemStyle: { color: '#2563eb', borderRadius: [4, 4, 0, 0] },
            data: cats.map((k) => ops.load_factor_bins[k]),
          },
        ],
      }
    }

    // 回退显示 Milk Run 路径距离对比
    const mr = ops.milk_runs.slice(0, 10)
    return {
      tooltip: { trigger: 'axis', axisPointer: { type: 'shadow' } },
      grid: { left: 54, right: 18, top: 30, bottom: 64 },
      xAxis: {
        type: 'category',
        data: mr.map((m) => `${m.source}→${m.destinations.split(',')[0]}`),
        axisLabel: { interval: 0, fontSize: 10, rotate: 24 },
      },
      yAxis: {
        type: 'value',
        name: 'km',
        nameGap: 10,
        splitLine: { lineStyle: { color: gridColor } },
      },
      series: [
        {
          name: '行驶距离 (km)',
          type: 'bar',
          barMaxWidth: 38,
          itemStyle: { color: '#0d9488', borderRadius: [4, 4, 0, 0] },
          data: mr.map((m) => Number(m.distance_km.toFixed(2))),
        },
      ],
    }
  }, [ops, gridColor])

  // 3. 月台排队耗时 OR 履约拆分柱图
  const dockOrFulfillOption = useMemo<EChartsOption>(() => {
    if (!ops) return {}
    if (ops.dock_wait_by_dc.length > 0) {
      return {
        tooltip: { trigger: 'axis', axisPointer: { type: 'shadow' } },
        legend: { top: 0, textStyle: { fontSize: 11 } },
        grid: { left: 56, right: 18, top: 56, bottom: 32 },
        xAxis: {
          type: 'category',
          data: ops.dock_wait_by_dc.map((d) => d.dc_id),
          axisLabel: { interval: 0, fontSize: 11 },
        },
        yAxis: {
          type: 'value',
          name: 'min',
          nameGap: 12,
          splitLine: { lineStyle: { color: gridColor } },
        },
        series: [
          {
            name: '平均月台排队 (min)',
            type: 'bar',
            itemStyle: { color: '#2563eb' },
            data: ops.dock_wait_by_dc.map((d) => d.avg_wait_minutes),
          },
          {
            name: '峰值等待 (min)',
            type: 'bar',
            itemStyle: { color: '#d97706' },
            data: ops.dock_wait_by_dc.map((d) => d.max_wait_minutes),
          },
        ],
      }
    }

    if (ops.fulfillment_summary) {
      const f = ops.fulfillment_summary
      const items = [
        { name: '准时交付', val: f.on_time_qty ?? 0, color: '#059669' },
        { name: '延迟交付', val: f.late_qty ?? 0, color: '#d97706' },
        { name: '未满足/丢单', val: f.dropped_qty ?? 0, color: '#dc2626' },
      ]
      return {
        tooltip: { trigger: 'axis', axisPointer: { type: 'shadow' } },
        grid: { left: 62, right: 18, top: 30, bottom: 32 },
        xAxis: { type: 'category', data: items.map((i) => i.name), axisLabel: { interval: 0, fontSize: 11 } },
        yAxis: {
          type: 'value',
          axisLabel: { fontSize: 10, formatter: compactAxisTick },
          splitLine: { lineStyle: { color: gridColor } },
        },
        series: [
          {
            type: 'bar',
            barMaxWidth: 46,
            data: items.map((i) => ({ value: i.val, itemStyle: { color: i.color } })),
          },
        ],
      }
    }
    return {}
  }, [ops, gridColor])

  return (
    <div className="space-y-5">
      {/* 顶部多方案联动时序 */}
      <section className="surface-card p-4">
        <div className="flex flex-wrap items-center justify-between gap-3 border-b border-[var(--border-subtle)] pb-3">
          <div>
            <h2 className="text-sm font-semibold">多方案库存、服务水平与牛鞭效应时序叠加</h2>
            <p className="text-[11px] text-[var(--text-muted)]">
              按统一模拟时间轴对齐各方案运行曲线；超过 6 个方案时自动开启 Focus+Context 降噪聚焦
            </p>
          </div>

          <div className="flex flex-wrap items-center gap-2 text-xs">
            {runsMeta.length > 6 && (
              <select
                value={focusRunId}
                onChange={(e) => setFocusRunId(e.target.value)}
                className="h-8 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-2.5 outline-none"
              >
                <option value="">聚焦：仅基准</option>
                {runsMeta.map((r) => (
                  <option key={r.run_id} value={r.run_id}>
                    高亮：{r.scenario_id}
                  </option>
                ))}
              </select>
            )}
            <select
              value={activeMetric}
              onChange={(e) => setSelectedMetric(e.target.value)}
              className="h-8 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-2.5 font-medium outline-none"
            >
              {availableMetrics.length === 0 && <option value="">暂无导出时序指标</option>}
              {availableMetrics.map((m) => (
                <option key={m} value={m}>
                  {METRIC_LABELS[m] ?? m}
                </option>
              ))}
            </select>
          </div>
        </div>

        <div className="mt-3">
          {availableMetrics.length > 0 ? (
            <EChartBox height={290} option={timeseriesOption} />
          ) : (
            <div className="flex h-[240px] items-center justify-center text-xs text-[var(--text-muted)]">
              当前对比篮中的运行暂无可用时序序列（可将 mitigation / shock 或 L1_FAST 入篮）
            </div>
          )}
        </div>
      </section>

      {/* 下部：运营与碳排剖析（按单运行选择器驱动） */}
      <section className="space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <h2 className="text-sm font-semibold">运输装载率、月台排队与绿色碳排拆解</h2>
            <p className="text-[11px] text-[var(--text-muted)]">
              L1_FAST 展示真实 CVRPTW 装载分箱与月台排队；ALX_SIM 展示 Milk Runs、提前期与履约漏斗
            </p>
          </div>
          <select
            value={activeOpsRunId}
            onChange={(e) => setOpsRunId(e.target.value)}
            className="h-8 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2.5 text-xs font-medium outline-none"
          >
            {runsMeta.map((r) => (
              <option key={r.run_id} value={r.run_id}>
                {r.scenario_id} ({r.backend})
              </option>
            ))}
          </select>
        </div>

        {/* 4 个指标摘要小卡 */}
        <div className="grid grid-cols-1 gap-3.5 sm:grid-cols-2 lg:grid-cols-4">
          <div className="surface-card flex items-center gap-3 p-3.5">
            <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg bg-[var(--positive-soft)] text-[var(--positive)]">
              <Leaf className="h-4 w-4" />
            </div>
            <div>
              <div className="text-[11px] text-[var(--text-muted)]">碳排放总量 (CO₂)</div>
              <div className="num text-lg font-semibold">
                {ops?.co2_total_kg !== null && ops?.co2_total_kg !== undefined
                  ? `${ops.co2_total_kg.toLocaleString()} kg`
                  : '未导出'}
              </div>
            </div>
          </div>

          <div className="surface-card flex items-center gap-3 p-3.5">
            <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg bg-[var(--accent-primary-soft)] text-[var(--accent-primary)]">
              <Route className="h-4 w-4" />
            </div>
            <div>
              <div className="text-[11px] text-[var(--text-muted)]">末端 / Milk Run 总里程</div>
              <div className="num text-lg font-semibold">
                {ops?.lastmile_distance_km !== null && ops?.lastmile_distance_km !== undefined
                  ? `${ops.lastmile_distance_km.toLocaleString()} km`
                  : '未导出'}
              </div>
            </div>
          </div>

          <div className="surface-card flex items-center gap-3 p-3.5">
            <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg bg-[var(--warning-soft)] text-[var(--warning)]">
              <Timer className="h-4 w-4" />
            </div>
            <div>
              <div className="text-[11px] text-[var(--text-muted)]">
                {ops?.lead_time_summary ? '平均 / 最大交期' : '月台截单延误'}
              </div>
              <div className="num text-lg font-semibold">
                {ops?.lead_time_summary
                  ? `${ops.lead_time_summary.mean_days ?? '-'} / ${ops.lead_time_summary.max_days ?? '-'} d`
                  : `${ops?.missed_cutoff_count ?? 0} 笔`}
              </div>
            </div>
          </div>

          <div className="surface-card flex items-center gap-3 p-3.5">
            <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg bg-[var(--bg-surface-muted)] text-[var(--text-secondary)]">
              {ops?.safety_stock_summary ? <Activity className="h-4 w-4" /> : <Truck className="h-4 w-4" />}
            </div>
            <div>
              <div className="text-[11px] text-[var(--text-muted)]">
                {ops?.safety_stock_summary ? '安全库存估计均值' : 'Milk Runs 路线数'}
              </div>
              <div className="num text-lg font-semibold">
                {ops?.safety_stock_summary
                  ? `${Math.round(ops.safety_stock_summary.mean_units ?? 0)} pcs`
                  : `${ops?.milk_runs.length ?? 0} 条`}
              </div>
            </div>
          </div>
        </div>

        {/* 双图 + 明细表 */}
        <div className="grid grid-cols-1 gap-5 lg:grid-cols-2">
          <div className="surface-card p-4">
            <h3 className="text-xs font-semibold">
              {ops && Object.values(ops.load_factor_bins).some((v) => v > 0)
                ? '干线与末端车辆装载率分布'
                : 'ALX Milk Runs 路径里程分析'}
            </h3>
            <div className="mt-2">
              <EChartBox height={250} option={transportChartOption} />
            </div>
          </div>

          <div className="surface-card p-4">
            <h3 className="text-xs font-semibold">
              {ops && ops.dock_wait_by_dc.length > 0
                ? '各分拨中心（DC）月台排队等待时长'
                : '订单履约拆分（准时 vs 延迟 vs 丢单）'}
            </h3>
            <div className="mt-2">
              <EChartBox height={250} option={dockOrFulfillOption} />
            </div>
          </div>
        </div>

        {ops && ops.milk_runs.length > 0 && (
          <div className="surface-card p-4">
            <h3 className="mb-2.5 text-xs font-semibold">ALX 末端 Milk Runs 路径明细（已自动去重）</h3>
            <div className="overflow-x-auto">
              <table className="w-full border-collapse text-xs">
                <thead>
                  <tr className="border-b border-[var(--border-subtle)] text-[var(--text-muted)]">
                    <th className="py-2 text-left font-semibold">始发站点</th>
                    <th className="py-2 text-left font-semibold">串联停靠客户</th>
                    <th className="py-2 text-left font-semibold">车型</th>
                    <th className="py-2 text-right font-semibold">装运耗时 (h)</th>
                    <th className="py-2 text-right font-semibold">行驶距离 (km)</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-[var(--border-subtle)]">
                  {ops.milk_runs.slice(0, 12).map((mr, i) => (
                    <tr key={`${mr.source}-${mr.destinations}-${i}`} className="hover:bg-[var(--bg-surface-hover)]">
                      <td className="mono py-2 font-medium">{mr.source}</td>
                      <td className="py-2 text-[var(--text-secondary)]">{mr.destinations}</td>
                      <td className="mono py-2 text-[var(--text-muted)]">{mr.vehicle_type}</td>
                      <td className="num py-2 text-right">{mr.duration_hours.toFixed(2)}</td>
                      <td className="num py-2 text-right">{mr.distance_km.toFixed(2)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        )}
      </section>
    </div>
  )
}
