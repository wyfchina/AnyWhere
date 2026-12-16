import { useQuery } from '@tanstack/react-query'
import type { EChartsOption } from 'echarts'
import {
  AlertCircle,
  ArrowRight,
  CheckCircle2,
  Factory,
  Flame,
  Play,
  Search,
  Wrench,
} from 'lucide-react'
import { useMemo, useState } from 'react'
import { apiClient } from '../api/client'
import type { ProjectItem, RunSnapshotSummary, ScenarioNode } from '../api/types'
import { EChartBox } from '../components/EChartBox'
import { useWorkspaceStore } from '../store/workspaceStore'

interface ShopfloorTracePageProps {
  project: ProjectItem | undefined
  scenarios: ScenarioNode[]
  runs: RunSnapshotSummary[]
  onRefreshAll: () => void
}

const CAUSE_LABELS: Record<string, string> = {
  ON_TIME: '准时交付',
  SHOPFLOOR_CHANGEOVER: '车间换型延误',
  SHOPFLOOR_BREAKDOWN: '设备故障停机',
  SHOPFLOOR_MATERIAL_SHORT: '原料缺料阻塞',
  SHOPFLOOR_WIP_BLOCK: 'WIP 队列阻塞',
  DC_STOCKOUT: 'DC 安全库存缺货',
  MISSED_CUTOFF: '错过干线/末端截单',
  LASTMILE_LATE: '末端配送超窗',
}

export function ShopfloorTracePage({
  project,
  scenarios,
  runs,
  onRefreshAll,
}: ShopfloorTracePageProps) {
  const { theme, selectedRunIds, setJobsOpen, pushToast } = useWorkspaceStore()
  const isDark = theme === 'dark'
  const gridColor = isDark ? '#1f2937' : '#e5e7eb'

  const [factoryFilter, setFactoryFilter] = useState<string>('ALL')
  const [rightTab, setRightTab] = useState<'changeover' | 'capacity'>('changeover')
  const [coRunId, setCoRunId] = useState<string>('')

  const l1Runs = useMemo(() => runs.filter((r) => r.backend.startsWith('L1')), [runs])
  const [selectedTraceRunId, setSelectedTraceRunId] = useState<string>('')
  const activeTraceRunId =
    l1Runs.find((r) => r.run_id === selectedTraceRunId)?.run_id ?? l1Runs[0]?.run_id ?? ''

  const [rootCauseFilter, setRootCauseFilter] = useState<string>('ALL')
  const [traceSearch, setTraceSearch] = useState<string>('')
  const [selectedTraceId, setSelectedTraceId] = useState<string>('')

  const shopfloorQuery = useQuery({
    queryKey: ['shopfloor', selectedRunIds],
    queryFn: () => apiClient.getShopfloor(selectedRunIds),
    enabled: selectedRunIds.length > 0,
  })

  const tracesQuery = useQuery({
    queryKey: ['traces', activeTraceRunId, rootCauseFilter, traceSearch],
    queryFn: () =>
      apiClient.listTraces({
        runId: activeTraceRunId,
        rootCause: rootCauseFilter,
        q: traceSearch,
        limit: 40,
      }),
    enabled: Boolean(activeTraceRunId),
  })

  const activeTraceId =
    selectedTraceId || tracesQuery.data?.items[0]?.trace_id || ''

  const traceChainQuery = useQuery({
    queryKey: ['trace-chain', activeTraceRunId, activeTraceId],
    queryFn: () => apiClient.getTraceChain(activeTraceRunId, activeTraceId),
    enabled: Boolean(activeTraceRunId && activeTraceId),
  })

  const sfRuns = shopfloorQuery.data?.runs ?? []

  // 动态扫描可用工厂列表
  const availableFactories = useMemo(() => {
    const fset = new Set<string>()
    for (const r of sfRuns) {
      for (const st of Object.values(r.line_stats)) {
        if (st.factory) fset.add(String(st.factory))
      }
    }
    return ['ALL', ...Array.from(fset).sort()]
  }, [sfRuns])

  // 1. 多方案产线工时构成对比柱图（采用横向堆叠条形，标签永不重叠）
  const lineBarsOption = useMemo<EChartsOption>(() => {
    const labels: string[] = []
    const busyVals: number[] = []
    const coVals: number[] = []
    const idleVals: number[] = []

    for (const r of sfRuns) {
      for (const [lid, st] of Object.entries(r.line_stats)) {
        if (factoryFilter !== 'ALL' && st.factory !== factoryFilter) continue
        const shortScen = r.scenario_id.length > 14 ? `…${r.scenario_id.slice(-12)}` : r.scenario_id
        labels.push(`${lid} · ${shortScen}`)
        const proc = Number(st.busy_hours ?? st.processing_hours ?? 0)
        const co = Number(st.changeover_hours ?? 0)
        const idle = Number(st.idle_hours ?? st.downtime_hours ?? 0)
        busyVals.push(Number(proc.toFixed(1)))
        coVals.push(Number(co.toFixed(1)))
        idleVals.push(Number(idle.toFixed(1)))
      }
    }

    return {
      tooltip: { trigger: 'axis', axisPointer: { type: 'shadow' } },
      legend: { top: 0, textStyle: { fontSize: 11 } },
      grid: { left: 150, right: 20, top: 38, bottom: 32 },
      xAxis: {
        type: 'value',
        name: '小时 (h)',
        nameGap: 18,
        splitLine: { lineStyle: { color: gridColor } },
      },
      yAxis: {
        type: 'category',
        inverse: true,
        data: labels,
        axisLabel: { interval: 0, fontSize: 10 },
      },
      series: [
        { name: '有效加工/Busy', type: 'bar', stack: 'hrs', itemStyle: { color: '#2563eb' }, data: busyVals },
        { name: '换型损耗', type: 'bar', stack: 'hrs', itemStyle: { color: '#d97706' }, data: coVals },
        { name: '空闲/停机损耗', type: 'bar', stack: 'hrs', itemStyle: { color: '#94a3b8' }, data: idleVals },
      ],
    }
  }, [sfRuns, factoryFilter, gridColor])

  // 2A. 换型矩阵热力图（消费 ALX Changeover Matrix）
  const runsWithCoMatrix = useMemo(
    () => sfRuns.filter((r) => r.changeover_matrix_stats.length > 0),
    [sfRuns],
  )
  const activeCoRun =
    runsWithCoMatrix.find((r) => r.run_id === coRunId) ?? runsWithCoMatrix[0] ?? null

  const changeoverHeatmapOption = useMemo<EChartsOption>(() => {
    if (!activeCoRun) return {}
    const skus = Array.from(
      new Set(
        activeCoRun.changeover_matrix_stats.flatMap((c) => [c.from_sku, c.to_sku]),
      ),
    ).sort()
    const idxMap = new Map(skus.map((s, idx) => [s, idx]))
    const cellTotals = new Map<string, number>()
    for (const c of activeCoRun.changeover_matrix_stats) {
      const k = `${c.from_sku}__${c.to_sku}`
      cellTotals.set(k, (cellTotals.get(k) ?? 0) + c.hours)
    }
    const data: Array<[number, number, number]> = []
    let maxVal = 0.1
    for (const [k, h] of cellTotals.entries()) {
      const [f, t] = k.split('__')
      const fi = idxMap.get(f)
      const ti = idxMap.get(t)
      if (fi !== undefined && ti !== undefined) {
        const rounded = Number(h.toFixed(2))
        maxVal = Math.max(maxVal, rounded)
        data.push([ti, fi, rounded])
      }
    }

    return {
      tooltip: {
        position: 'top',
        formatter: (params: unknown) => {
          const p = params as { value?: [number, number, number] }
          if (!p.value) return ''
          return `${skus[p.value[1]]} → ${skus[p.value[0]]}: <strong>${p.value[2]} h</strong>`
        },
      },
      grid: { left: 72, right: 20, top: 18, bottom: 56 },
      xAxis: { type: 'category', data: skus, name: '切换至', nameLocation: 'middle', nameGap: 32, axisLabel: { fontSize: 10 } },
      yAxis: { type: 'category', data: skus, axisLabel: { fontSize: 10 } },
      visualMap: {
        min: 0,
        max: maxVal,
        calculable: false,
        orient: 'horizontal',
        left: 'center',
        bottom: 0,
        itemWidth: 12,
        itemHeight: 80,
        inRange: { color: isDark ? ['#161e2e', '#d97706', '#dc2626'] : ['#f1f5f9', '#f59e0b', '#dc2626'] },
        textStyle: { fontSize: 10 },
      },
      series: [
        {
          name: '换型耗时 (h)',
          type: 'heatmap',
          data,
          label: { show: true, fontSize: 10 },
        },
      ],
    }
  }, [activeCoRun, isDark])

  // 2B. L1 有效产能折减与延迟原因
  const l1RunWithCap = useMemo(
    () => sfRuns.find((r) => r.capacity_timeline.length > 0) ?? null,
    [sfRuns],
  )
  const capTimelineOption = useMemo<EChartsOption>(() => {
    if (!l1RunWithCap) return {}
    const periods = Array.from(new Set(l1RunWithCap.capacity_timeline.map((c) => c.period_id))).sort()
    const lines = Array.from(new Set(l1RunWithCap.capacity_timeline.map((c) => c.line_id))).sort()
    return {
      tooltip: { trigger: 'axis' },
      legend: { top: 0, type: 'scroll', textStyle: { fontSize: 11 } },
      grid: { left: 52, right: 18, top: 40, bottom: 32 },
      xAxis: { type: 'category', data: periods, axisLabel: { fontSize: 10 } },
      yAxis: {
        type: 'value',
        min: 0,
        max: 1.05,
        axisLabel: { fontSize: 10, formatter: (v: number) => `${Math.round(v * 100)}%` },
        splitLine: { lineStyle: { color: gridColor } },
      },
      series: lines.map((lid) => ({
        name: lid,
        type: 'line' as const,
        smooth: true,
        data: periods.map((pid) => {
          const rec = l1RunWithCap.capacity_timeline.find((c) => c.period_id === pid && c.line_id === lid)
          return rec ? rec.effective_cap_ratio : null
        }),
      })),
    }
  }, [l1RunWithCap, gridColor])

  const handleRunL1ForTrace = async () => {
    if (!project || scenarios.length === 0) return
    const targetSid = scenarios[0].scenario_id
    try {
      const job = await apiClient.triggerFastLoop({
        project_id: project.project_id,
        scenario_id: targetSid,
        max_iters: 3,
      })
      pushToast('info', `已提交 L1 快循环任务 (${job.job_id.slice(0, 12)})，完成后可展开四段式归因`)
      setJobsOpen(true)
      onRefreshAll()
    } catch (err) {
      pushToast('error', err instanceof Error ? err.message : '快循环触发失败')
    }
  }

  return (
    <div className="space-y-5">
      {/* 上行：厂内车间瓶颈对比（产线工时 + 换型矩阵热力 / 产能折减） */}
      <div className="grid grid-cols-1 gap-5 lg:grid-cols-2">
        <section className="surface-card p-4">
          <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[var(--border-subtle)] pb-3">
            <div className="flex items-center gap-2">
              <Factory className="h-4 w-4 text-[var(--accent-primary)]" />
              <div>
                <h2 className="text-sm font-semibold">多方案厂内产线负荷与换型对比</h2>
                <p className="text-[11px] text-[var(--text-muted)]">
                  同屏对比各方案下各工厂产线有效加工、换型损耗与停机空闲工时
                </p>
              </div>
            </div>

            <select
              value={factoryFilter}
              onChange={(e) => setFactoryFilter(e.target.value)}
              className="h-8 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-2.5 text-xs outline-none"
            >
              {availableFactories.map((fid) => (
                <option key={fid} value={fid}>
                  {fid === 'ALL' ? '全部工厂' : fid}
                </option>
              ))}
            </select>
          </div>
          <div className="mt-3">
            <EChartBox height={290} option={lineBarsOption} />
          </div>
        </section>

        <section className="surface-card p-4">
          <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[var(--border-subtle)] pb-3">
            <div className="inline-flex rounded-md bg-[var(--bg-surface-muted)] p-0.5 text-xs">
              <button
                type="button"
                onClick={() => setRightTab('changeover')}
                className={`inline-flex items-center gap-1 rounded px-2.5 py-1 font-medium ${
                  rightTab === 'changeover'
                    ? 'bg-[var(--bg-surface)] text-[var(--text-primary)] shadow-xs'
                    : 'text-[var(--text-muted)]'
                }`}
              >
                <Flame className="h-3.5 w-3.5 text-[var(--warning)]" />
                顺序换型热点矩阵
              </button>
              <button
                type="button"
                onClick={() => setRightTab('capacity')}
                className={`inline-flex items-center gap-1 rounded px-2.5 py-1 font-medium ${
                  rightTab === 'capacity'
                    ? 'bg-[var(--bg-surface)] text-[var(--text-primary)] shadow-xs'
                    : 'text-[var(--text-muted)]'
                }`}
              >
                <Wrench className="h-3.5 w-3.5 text-[var(--accent-primary)]" />
                周度产能折减曲线
              </button>
            </div>

            {rightTab === 'changeover' && runsWithCoMatrix.length > 0 && (
              <select
                value={activeCoRun?.run_id ?? ''}
                onChange={(e) => setCoRunId(e.target.value)}
                className="h-8 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-2 text-xs outline-none"
              >
                {runsWithCoMatrix.map((r) => (
                  <option key={r.run_id} value={r.run_id}>
                    {r.scenario_id}
                  </option>
                ))}
              </select>
            )}
          </div>

          <div className="mt-3">
            {rightTab === 'changeover' ? (
              activeCoRun ? (
                <EChartBox height={290} option={changeoverHeatmapOption} />
              ) : (
                <div className="flex h-[290px] items-center justify-center text-xs text-[var(--text-muted)]">
                  暂无顺序换型矩阵明细
                </div>
              )
            ) : l1RunWithCap ? (
              <EChartBox height={290} option={capTimelineOption} />
            ) : (
              <div className="flex h-[290px] flex-col items-center justify-center gap-2 text-xs text-[var(--text-muted)]">
                <span>需运行 L1 快循环生成周度产线有效产能反馈</span>
                <button
                  type="button"
                  onClick={handleRunL1ForTrace}
                  className="inline-flex h-8 items-center gap-1 rounded-md bg-[var(--accent-primary)] px-3 text-xs font-medium text-white"
                >
                  <Play className="h-3.5 w-3.5" />
                  立即运行 L1 快循环
                </button>
              </div>
            )}
          </div>
        </section>
      </div>

      {/* 下行：四段式 trace_id 全链路因果下钻 */}
      <section className="surface-card p-4">
        <div className="flex flex-wrap items-center justify-between gap-3 border-b border-[var(--border-subtle)] pb-3">
          <div>
            <h2 className="text-sm font-semibold">全链路四段式 trace_id 因果归因下钻</h2>
            <p className="text-[11px] text-[var(--text-muted)]">
              选择任意 L1 运行批次与异常订单，串联展开「车间工单执行 → DC与干线 → 末端月台 → 客户交付」因果链
            </p>
          </div>

          <div className="flex items-center gap-2 text-xs">
            {l1Runs.length > 0 && (
              <select
                value={activeTraceRunId}
                onChange={(e) => {
                  setSelectedTraceRunId(e.target.value)
                  setSelectedTraceId('')
                }}
                className="h-8 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-2.5 font-medium outline-none"
              >
                {l1Runs.map((r) => (
                  <option key={r.run_id} value={r.run_id}>
                    {r.scenario_id} ({r.run_id.slice(0, 18)})
                  </option>
                ))}
              </select>
            )}
            <button
              type="button"
              onClick={handleRunL1ForTrace}
              className="inline-flex h-8 items-center gap-1 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2.5 font-medium hover:border-[var(--accent-primary)]"
            >
              <Play className="h-3.5 w-3.5 text-[var(--accent-primary)]" />
              新增 L1 运行
            </button>
          </div>
        </div>

        {!activeTraceRunId ? (
          <div className="my-4 flex flex-col items-center justify-center rounded-lg border border-dashed border-[var(--border-subtle)] p-10 text-center">
            <p className="text-xs text-[var(--text-secondary)]">
              当前工程尚无包含四段式追踪台账（orders_trace）的 L1 快循环运行记录
            </p>
            <button
              type="button"
              onClick={handleRunL1ForTrace}
              className="mt-3 inline-flex h-8 items-center gap-1.5 rounded-md bg-[var(--accent-primary)] px-3.5 text-xs font-medium text-white hover:bg-[var(--accent-primary-hover)]"
            >
              <Play className="h-3.5 w-3.5" />
              运行 L1 快循环生成归因台账
            </button>
          </div>
        ) : (
          <div className="mt-4 grid grid-cols-1 gap-4 xl:grid-cols-12">
            {/* 左侧订单筛选与队列 */}
            <div className="space-y-3 xl:col-span-5">
              <div className="flex flex-wrap gap-1.5 text-[11px]">
                <button
                  type="button"
                  onClick={() => setRootCauseFilter('ALL')}
                  className={`rounded-full px-2.5 py-1 font-medium ${
                    rootCauseFilter === 'ALL'
                      ? 'bg-[var(--accent-primary)] text-white'
                      : 'bg-[var(--bg-surface-muted)] text-[var(--text-secondary)]'
                  }`}
                >
                  全部
                </button>
                {Object.entries(tracesQuery.data?.root_cause_counts ?? {}).map(([tag, cnt]) => (
                  <button
                    key={tag}
                    type="button"
                    onClick={() => setRootCauseFilter(tag)}
                    className={`num rounded-full px-2.5 py-1 font-medium ${
                      rootCauseFilter === tag
                        ? 'bg-[var(--accent-primary)] text-white'
                        : tag === 'ON_TIME'
                          ? 'bg-[var(--positive-soft)] text-[var(--positive)]'
                          : 'bg-[var(--danger-soft)] text-[var(--danger)]'
                    }`}
                  >
                    {CAUSE_LABELS[tag] ?? tag} ({cnt})
                  </button>
                ))}
              </div>

              <div className="relative">
                <Search className="pointer-events-none absolute top-2.5 left-3 h-3.5 w-3.5 text-[var(--text-muted)]" />
                <input
                  type="text"
                  value={traceSearch}
                  onChange={(e) => setTraceSearch(e.target.value)}
                  placeholder="按 trace_id、客户或 SKU 搜索..."
                  className="h-8 w-full rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] pr-3 pl-8 text-xs outline-none focus:border-[var(--accent-primary)]"
                />
              </div>

              <div className="max-h-72 space-y-1.5 overflow-y-auto pr-1">
                {(tracesQuery.data?.items ?? []).map((item) => {
                  const selected = item.trace_id === activeTraceId
                  return (
                    <button
                      key={item.trace_id}
                      type="button"
                      onClick={() => setSelectedTraceId(item.trace_id)}
                      className={`flex w-full items-center justify-between rounded-lg border px-3 py-2 text-left text-xs transition-colors ${
                        selected
                          ? 'border-[var(--accent-primary)] bg-[var(--accent-primary-soft)]'
                          : 'border-[var(--border-subtle)] bg-[var(--bg-canvas)] hover:border-[var(--border-strong)]'
                      }`}
                    >
                      <div className="min-w-0">
                        <div className="mono truncate font-semibold">{item.trace_id}</div>
                        <div className="mt-0.5 text-[11px] text-[var(--text-muted)]">
                          {item.customer_id} · {item.sku_id} · {item.order_qty} pcs
                        </div>
                      </div>
                      <span
                        className={`shrink-0 rounded-full px-2 py-0.5 text-[10px] font-medium ${
                          item.on_time_flag
                            ? 'bg-[var(--positive-soft)] text-[var(--positive)]'
                            : 'bg-[var(--danger-soft)] text-[var(--danger)]'
                        }`}
                      >
                        {CAUSE_LABELS[item.root_cause_tag] ?? item.root_cause_tag}
                      </span>
                    </button>
                  )
                })}
              </div>
            </div>

            {/* 右侧四段式横向因果展开 */}
            <div className="xl:col-span-7">
              {!traceChainQuery.data ? (
                <div className="flex h-full min-h-[240px] items-center justify-center rounded-lg border border-dashed border-[var(--border-subtle)] text-xs text-[var(--text-muted)]">
                  选择左侧订单追踪条目查看四段式因果链
                </div>
              ) : (
                <div className="space-y-3 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-canvas)] p-4">
                  <div className="flex items-center justify-between border-b border-[var(--border-subtle)] pb-2.5 text-xs">
                    <div>
                      <span className="text-[var(--text-muted)]">追踪单号：</span>
                      <span className="mono font-semibold">{traceChainQuery.data.trace_id}</span>
                    </div>
                    <span
                      className={`rounded-full px-2.5 py-0.5 text-[11px] font-semibold ${
                        traceChainQuery.data.root_cause_tag === 'ON_TIME'
                          ? 'bg-[var(--positive-soft)] text-[var(--positive)]'
                          : 'bg-[var(--danger-soft)] text-[var(--danger)]'
                      }`}
                    >
                      根因判定：{CAUSE_LABELS[traceChainQuery.data.root_cause_tag] ?? traceChainQuery.data.root_cause_tag}
                    </span>
                  </div>

                  {/* 从因果上游（车间）到下游（客户交付）排列 4 阶段 */}
                  <div className="grid grid-cols-1 gap-3 md:grid-cols-2 2xl:grid-cols-4">
                    {[...traceChainQuery.data.chain].reverse().map((st, idx) => {
                      const isBad = st.status === 'ERROR' || st.status === 'DELAYED'
                      const isWarn = st.status === 'WARNING'
                      return (
                        <div
                          key={st.stage}
                          className="relative rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-3 text-xs"
                        >
                          <div className="flex items-center justify-between">
                            <span className="inline-flex items-center gap-1.5 font-semibold">
                              <span className="num flex h-5 w-5 items-center justify-center rounded-full bg-[var(--bg-surface-muted)] text-[10px]">
                                {idx + 1}
                              </span>
                              {st.title}
                            </span>
                            {isBad ? (
                              <AlertCircle className="h-4 w-4 text-[var(--danger)]" />
                            ) : isWarn ? (
                              <AlertCircle className="h-4 w-4 text-[var(--warning)]" />
                            ) : (
                              <CheckCircle2 className="h-4 w-4 text-[var(--positive)]" />
                            )}
                          </div>

                          <div className="mt-2.5 space-y-1 text-[11px] text-[var(--text-secondary)]">
                            {Object.entries(st.detail).map(([k, v]) => {
                              let disp = v === null || v === undefined ? '-' : String(v)
                              if (typeof v === 'string' && /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}/.test(v)) {
                                disp = v.slice(0, 16).replace('T', ' ')
                              }
                              return (
                                <div key={k} className="flex items-center justify-between gap-2">
                                  <span className="shrink-0 text-[var(--text-muted)]">{k}</span>
                                  <span className="mono truncate font-medium text-[var(--text-primary)]" title={String(v ?? '-')}>
                                    {disp}
                                  </span>
                                </div>
                              )
                            })}
                          </div>
                          {idx < 3 && (
                            <ArrowRight className="pointer-events-none absolute top-3 -right-2.5 hidden h-4 w-4 text-[var(--border-strong)] 2xl:block" />
                          )}
                        </div>
                      )
                    })}
                  </div>
                </div>
              )}
            </div>
          </div>
        )}
      </section>
    </div>
  )
}
