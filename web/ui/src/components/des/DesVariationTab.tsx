import { useMutation } from '@tanstack/react-query'
import type { EChartsOption } from 'echarts'
import { Play, ShieldCheck, Sliders } from 'lucide-react'
import { useMemo, useState } from 'react'
import { apiClient } from '../../api/client'
import type {
  DesConfigPayload,
  DesVariationParamMeta,
  DesVariationResponse,
  ProjectItem,
} from '../../api/types'
import { EChartBox } from '../EChartBox'
import { useWorkspaceStore } from '../../store/workspaceStore'

interface DesVariationTabProps {
  project: ProjectItem | undefined
  scenarioId: string
  baseConfig: DesConfigPayload
  paramCatalog: DesVariationParamMeta[]
  isDark: boolean
  gridColor: string
  /** P3.3：运行门禁未通过时禁用运行按钮 */
  runDisabled?: boolean
}

const FALLBACK_CATALOG: DesVariationParamMeta[] = [
  {
    param_name: 'safety_stock_multiplier',
    label: '安全库存倍率',
    unit: '倍',
    kind: 'float',
    default_min: 0.5,
    default_max: 2.0,
    default_steps: 6,
  },
  {
    param_name: 'demand_cv',
    label: '需求波动系数',
    unit: 'CV',
    kind: 'float',
    default_min: 0.0,
    default_max: 0.35,
    default_steps: 6,
  },
  {
    param_name: 'backorder_mode',
    label: '缺货履约策略',
    unit: '',
    kind: 'enum',
    options: [
      { value: 'unlimited_backorder', label: '无限期欠单待补' },
      { value: 'backorder_with_timeout', label: '超时转丢单' },
      { value: 'lost_sales', label: '立即丢单' },
    ],
  },
]

function buildNumericSeries(minV: number, maxV: number, steps: number, isInt: boolean): number[] {
  const n = Math.max(2, Math.min(16, Math.round(steps)))
  const lo = Math.min(minV, maxV)
  const hi = Math.max(minV, maxV)
  const raw = Array.from({ length: n }, (_, i) => {
    const val = lo + ((hi - lo) * i) / (n - 1)
    return isInt ? Math.round(val) : Number(val.toFixed(3))
  })
  return Array.from(new Set(raw))
}

export function DesVariationTab({
  project,
  scenarioId,
  baseConfig,
  paramCatalog,
  gridColor,
  runDisabled,
}: DesVariationTabProps) {
  const { pushToast } = useWorkspaceStore()
  const catalog = paramCatalog.length > 0 ? paramCatalog : FALLBACK_CATALOG

  const [axis1Name, setAxis1Name] = useState<string>('safety_stock_multiplier')
  const [axis1Min, setAxis1Min] = useState<number>(0.5)
  const [axis1Max, setAxis1Max] = useState<number>(2.0)
  const [axis1Steps, setAxis1Steps] = useState<number>(6)
  const [axis1SelectedEnums, setAxis1SelectedEnums] = useState<string[]>([])

  const [enableAxis2, setEnableAxis2] = useState<boolean>(false)
  const [axis2Name, setAxis2Name] = useState<string>('demand_cv')
  const [axis2Min, setAxis2Min] = useState<number>(0.0)
  const [axis2Max, setAxis2Max] = useState<number>(0.25)
  const [axis2Steps, setAxis2Steps] = useState<number>(3)
  const [axis2SelectedEnums, setAxis2SelectedEnums] = useState<string[]>([])

  const [repsPerPoint, setRepsPerPoint] = useState<number>(5)
  const [result, setResult] = useState<DesVariationResponse | null>(null)

  const meta1 = catalog.find((p) => p.param_name === axis1Name) ?? catalog[0]
  const meta2 = catalog.find((p) => p.param_name === axis2Name) ?? catalog[1] ?? catalog[0]

  const applyDefaultsForAxis = (axisNo: 1 | 2, pname: string) => {
    const m = catalog.find((p) => p.param_name === pname)
    if (!m) return
    if (axisNo === 1) {
      setAxis1Name(pname)
      if (m.kind === 'enum') {
        setAxis1SelectedEnums((m.options ?? []).map((o) => o.value))
      } else {
        setAxis1Min(m.default_min ?? 0.5)
        setAxis1Max(m.default_max ?? 2.0)
        setAxis1Steps(m.default_steps ?? 5)
      }
    } else {
      setAxis2Name(pname)
      if (m.kind === 'enum') {
        setAxis2SelectedEnums((m.options ?? []).map((o) => o.value))
      } else {
        setAxis2Min(m.default_min ?? 0.0)
        setAxis2Max(m.default_max ?? 0.3)
        setAxis2Steps(3)
      }
    }
  }

  const varMut = useMutation({
    mutationFn: () => {
      const vals1 =
        meta1.kind === 'enum'
          ? axis1SelectedEnums.length > 0
            ? axis1SelectedEnums
            : (meta1.options ?? []).map((o) => o.value)
          : buildNumericSeries(axis1Min, axis1Max, axis1Steps, meta1.kind === 'int')

      const axes: Array<{ param_name: string; values: Array<string | number> }> = [
        { param_name: meta1.param_name, values: vals1 },
      ]

      if (enableAxis2 && meta2.param_name !== meta1.param_name) {
        const vals2 =
          meta2.kind === 'enum'
            ? axis2SelectedEnums.length > 0
              ? axis2SelectedEnums
              : (meta2.options ?? []).map((o) => o.value)
            : buildNumericSeries(axis2Min, axis2Max, axis2Steps, meta2.kind === 'int')
        axes.push({ param_name: meta2.param_name, values: vals2 })
      }

      return apiClient.runDesVariation({
        project_id: project!.project_id,
        scenario_id: scenarioId,
        axes,
        replications_per_point: repsPerPoint,
        base_config: baseConfig,
      })
    },
    onSuccess: (res) => {
      setResult(res)
      pushToast(
        'success',
        `参数变化扫描完成：共 ${res.n_points} 组参数组合，耗时 ${res.elapsed_seconds.toFixed(2)}s`,
      )
    },
    onError: (err) => {
      pushToast('error', err instanceof Error ? err.message : '参数变化扫描失败')
    },
  })

  const chartOption = useMemo<EChartsOption>(() => {
    if (!result || result.points.length === 0) return {}
    const xLabels = result.points.map((pt) =>
      result.axes.length === 1
        ? String(pt.params[result.axes[0].param_name])
        : `#${pt.point_no}`,
    )
    const profits = result.points.map((pt) => Number(pt.profit_cny.toFixed(0)))
    const otifs = result.points.map((pt) => Number((pt.otif * 100).toFixed(2)))
    return {
      tooltip: { trigger: 'axis' },
      legend: { top: 0, textStyle: { fontSize: 11 } },
      grid: { left: 66, right: 56, top: 42, bottom: 38 },
      xAxis: {
        type: 'category',
        data: xLabels,
        axisLabel: { fontSize: 10 },
      },
      yAxis: [
        {
          type: 'value',
          name: '净利润 (CNY)',
          scale: true,
          axisLabel: {
            fontSize: 10,
            formatter: (v: number) =>
              Math.abs(v) >= 1_000_000 ? `${(v / 1_000_000).toFixed(2)}M` : `${Math.round(v / 1000)}k`,
          },
          splitLine: { lineStyle: { color: gridColor } },
        },
        {
          type: 'value',
          name: '准时履约率 (%)',
          min: 0,
          max: 100,
          axisLabel: { fontSize: 10, formatter: '{value}%' },
          splitLine: { show: false },
        },
      ],
      series: [
        {
          name: '预期净利润',
          type: 'bar',
          barWidth: '42%',
          yAxisIndex: 0,
          itemStyle: { color: '#2563eb', borderRadius: [4, 4, 0, 0] },
          data: profits,
        },
        {
          name: '准时履约率 (OTIF)',
          type: 'line',
          yAxisIndex: 1,
          symbolSize: 7,
          lineStyle: { width: 2.2, color: '#059669' },
          itemStyle: { color: '#059669' },
          data: otifs,
        },
      ],
    }
  }, [result, gridColor])

  const tradeOffOption = useMemo<EChartsOption>(() => {
    if (!result || result.points.length === 0) return {}
    return {
      tooltip: {
        trigger: 'item',
        formatter: (params: unknown) => {
          const p = params as { data?: { name?: string; value?: [number, number] } }
          if (!p.data?.value) return ''
          return `<div style="font-size:12px">${p.data.name ?? ''}<br/>总成本: ¥${p.data.value[0].toLocaleString()}<br/>准时履约率: ${p.data.value[1].toFixed(2)}%</div>`
        },
      },
      grid: { left: 66, right: 26, top: 30, bottom: 40 },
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
          symbolSize: 11,
          itemStyle: { color: '#0d9488' },
          data: result.points.map((pt) => ({
            name: pt.label,
            value: [Number(pt.total_cost_cny.toFixed(0)), Number((pt.otif * 100).toFixed(2))],
          })),
        },
      ],
    }
  }, [result, gridColor])

  return (
    <div className="space-y-5">
      {/* 扫描配置面板 */}
      <section className="surface-card p-4">
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[var(--border-subtle)] pb-2.5">
          <div className="flex items-center gap-2">
            <Sliders className="h-4 w-4 text-[var(--accent-primary)]" />
            <h3 className="text-xs font-semibold">通用参数变化扫描（敏感性曲线 / 二维网格）</h3>
          </div>
          <span className="text-[11px] text-[var(--text-muted)]">
            基于上方当前物理策略底座，采用同随机种子逐点扫描（最多 36 组组合）
          </span>
        </div>

        <div className="mt-3 grid grid-cols-1 gap-4 lg:grid-cols-2">
          {/* 主扫描维度 */}
          <div className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-canvas)] p-3 text-xs">
            <div className="font-semibold">主扫描参数（维度 1）</div>
            <select
              value={axis1Name}
              onChange={(e) => applyDefaultsForAxis(1, e.target.value)}
              className="mt-2 h-8 w-full rounded border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2 text-xs"
            >
              {catalog.map((p) => (
                <option key={p.param_name} value={p.param_name}>
                  {p.label}{p.unit ? ` (${p.unit})` : ''}
                </option>
              ))}
            </select>

            {meta1.kind === 'enum' ? (
              <div className="mt-2.5 flex flex-wrap gap-2">
                {(meta1.options ?? []).map((opt) => {
                  const active =
                    axis1SelectedEnums.length === 0 || axis1SelectedEnums.includes(opt.value)
                  return (
                    <label key={opt.value} className="inline-flex items-center gap-1.5">
                      <input
                        type="checkbox"
                        checked={active}
                        onChange={(e) => {
                          const allVals = (meta1.options ?? []).map((o) => o.value)
                          const cur = axis1SelectedEnums.length === 0 ? allVals : axis1SelectedEnums
                          const next = e.target.checked
                            ? Array.from(new Set([...cur, opt.value]))
                            : cur.filter((x) => x !== opt.value)
                          setAxis1SelectedEnums(next.length > 0 ? next : [opt.value])
                        }}
                      />
                      <span>{opt.label}</span>
                    </label>
                  )
                })}
              </div>
            ) : (
              <div className="mt-2.5 grid grid-cols-3 gap-2">
                <label className="block">
                  <span className="text-[11px] text-[var(--text-muted)]">起点</span>
                  <input
                    type="number"
                    step={meta1.kind === 'int' ? 1 : 0.05}
                    value={axis1Min}
                    onChange={(e) => setAxis1Min(Number(e.target.value))}
                    className="mt-1 h-7 w-full rounded border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2 text-right"
                  />
                </label>
                <label className="block">
                  <span className="text-[11px] text-[var(--text-muted)]">终点</span>
                  <input
                    type="number"
                    step={meta1.kind === 'int' ? 1 : 0.05}
                    value={axis1Max}
                    onChange={(e) => setAxis1Max(Number(e.target.value))}
                    className="mt-1 h-7 w-full rounded border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2 text-right"
                  />
                </label>
                <label className="block">
                  <span className="text-[11px] text-[var(--text-muted)]">采样点数</span>
                  <input
                    type="number"
                    min={2}
                    max={12}
                    value={axis1Steps}
                    onChange={(e) => setAxis1Steps(Math.max(2, Math.min(12, Number(e.target.value) || 5)))}
                    className="mt-1 h-7 w-full rounded border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2 text-right"
                  />
                </label>
              </div>
            )}
          </div>

          {/* 交叉维度 2 */}
          <div className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-canvas)] p-3 text-xs">
            <div className="flex items-center justify-between">
              <span className="font-semibold">交叉参数（可选维度 2）</span>
              <label className="inline-flex items-center gap-1.5 text-[11px]">
                <input
                  type="checkbox"
                  checked={enableAxis2}
                  onChange={(e) => setEnableAxis2(e.target.checked)}
                />
                <span>启用二维正交网格</span>
              </label>
            </div>

            {enableAxis2 ? (
              <>
                <select
                  value={axis2Name}
                  onChange={(e) => applyDefaultsForAxis(2, e.target.value)}
                  className="mt-2 h-8 w-full rounded border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2 text-xs"
                >
                  {catalog
                    .filter((p) => p.param_name !== meta1.param_name)
                    .map((p) => (
                      <option key={p.param_name} value={p.param_name}>
                        {p.label}{p.unit ? ` (${p.unit})` : ''}
                      </option>
                    ))}
                </select>

                {meta2.kind === 'enum' ? (
                  <div className="mt-2.5 flex flex-wrap gap-2">
                    {(meta2.options ?? []).map((opt) => {
                      const active =
                        axis2SelectedEnums.length === 0 || axis2SelectedEnums.includes(opt.value)
                      return (
                        <label key={opt.value} className="inline-flex items-center gap-1.5">
                          <input
                            type="checkbox"
                            checked={active}
                            onChange={(e) => {
                              const allVals = (meta2.options ?? []).map((o) => o.value)
                              const cur = axis2SelectedEnums.length === 0 ? allVals : axis2SelectedEnums
                              const next = e.target.checked
                                ? Array.from(new Set([...cur, opt.value]))
                                : cur.filter((x) => x !== opt.value)
                              setAxis2SelectedEnums(next.length > 0 ? next : [opt.value])
                            }}
                          />
                          <span>{opt.label}</span>
                        </label>
                      )
                    })}
                  </div>
                ) : (
                  <div className="mt-2.5 grid grid-cols-3 gap-2">
                    <label className="block">
                      <span className="text-[11px] text-[var(--text-muted)]">起点</span>
                      <input
                        type="number"
                        step={meta2.kind === 'int' ? 1 : 0.05}
                        value={axis2Min}
                        onChange={(e) => setAxis2Min(Number(e.target.value))}
                        className="mt-1 h-7 w-full rounded border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2 text-right"
                      />
                    </label>
                    <label className="block">
                      <span className="text-[11px] text-[var(--text-muted)]">终点</span>
                      <input
                        type="number"
                        step={meta2.kind === 'int' ? 1 : 0.05}
                        value={axis2Max}
                        onChange={(e) => setAxis2Max(Number(e.target.value))}
                        className="mt-1 h-7 w-full rounded border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2 text-right"
                      />
                    </label>
                    <label className="block">
                      <span className="text-[11px] text-[var(--text-muted)]">采样点数</span>
                      <input
                        type="number"
                        min={2}
                        max={6}
                        value={axis2Steps}
                        onChange={(e) => setAxis2Steps(Math.max(2, Math.min(6, Number(e.target.value) || 3)))}
                        className="mt-1 h-7 w-full rounded border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2 text-right"
                      />
                    </label>
                  </div>
                )}
              </>
            ) : (
              <p className="mt-3 text-[11px] text-[var(--text-muted)]">
                当前为单参数敏感性扫描。勾选上方开关后可同时交叉扫描两个参数（例如“安全库存倍率 × 需求波动系数”）。
              </p>
            )}
          </div>
        </div>

        <div className="mt-3 flex flex-wrap items-center justify-between gap-3 border-t border-[var(--border-subtle)] pt-3">
          <label className="flex items-center gap-1.5 text-xs">
            <span className="text-[var(--text-muted)]">每个组合随机复制次数</span>
            <input
              type="number"
              min={1}
              max={30}
              value={repsPerPoint}
              onChange={(e) => setRepsPerPoint(Math.max(1, Math.min(30, Number(e.target.value) || 5)))}
              className="h-7 w-16 rounded border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-2 text-right"
            />
          </label>
          <button
            type="button"
            onClick={() => varMut.mutate()}
            disabled={!project || !scenarioId || varMut.isPending || runDisabled}
            className="inline-flex h-8 items-center gap-1.5 rounded-md bg-[var(--accent-primary)] px-3.5 text-xs font-medium text-white hover:bg-[var(--accent-primary-hover)] disabled:opacity-50"
          >
            <Play className="h-3.5 w-3.5" />
            {varMut.isPending ? '正在执行参数扫描...' : '启动参数变化实验'}
          </button>
        </div>
      </section>

      {result && (
        <>
          <div className="grid grid-cols-1 gap-3 md:grid-cols-4">
            <div className="surface-card p-3">
              <div className="text-[11px] text-[var(--text-muted)]">最高净利润组合</div>
              <div className="num mt-1 text-base font-semibold text-[var(--positive)]">
                ¥{result.best_profit_point.profit_cny.toLocaleString()}
              </div>
              <div className="mt-0.5 text-[11px] text-[var(--text-secondary)]">
                {result.best_profit_point.label}
              </div>
            </div>
            <div className="surface-card p-3">
              <div className="text-[11px] text-[var(--text-muted)]">最高履约率组合</div>
              <div className="num mt-1 text-base font-semibold text-[var(--accent-primary)]">
                {(result.best_otif_point.otif * 100).toFixed(2)}%
              </div>
              <div className="mt-0.5 text-[11px] text-[var(--text-secondary)]">
                {result.best_otif_point.label}
              </div>
            </div>
            <div className="surface-card p-3">
              <div className="text-[11px] text-[var(--text-muted)]">最低总成本组合</div>
              <div className="num mt-1 text-base font-semibold">
                ¥{result.lowest_cost_point.total_cost_cny.toLocaleString()}
              </div>
              <div className="mt-0.5 text-[11px] text-[var(--text-secondary)]">
                {result.lowest_cost_point.label}
              </div>
            </div>
            <div className="surface-card p-3">
              <div className="text-[11px] text-[var(--text-muted)]">批量守恒审计</div>
              <div className="mt-1 flex items-center gap-1.5 text-sm font-semibold">
                <ShieldCheck
                  className={`h-4 w-4 ${result.all_conserved ? 'text-[var(--positive)]' : 'text-[var(--danger)]'}`}
                />
                <span>{result.all_conserved ? '全部组合守恒通过' : '存在守恒异常'}</span>
              </div>
              <div className="num mt-0.5 text-[10px] text-[var(--text-muted)]">
                {result.n_points} 组 × {result.replications_per_point} 次 · 耗时 {result.elapsed_seconds}s
              </div>
            </div>
          </div>

          <div className="grid grid-cols-1 gap-5 lg:grid-cols-2">
            <section className="surface-card p-4">
              <div className="border-b border-[var(--border-subtle)] pb-2.5">
                <h3 className="text-sm font-semibold">参数变化敏感性趋势（净利润 vs 准时履约率）</h3>
              </div>
              <div className="mt-3">
                <EChartBox option={chartOption} height={290} />
              </div>
            </section>
            <section className="surface-card p-4">
              <div className="border-b border-[var(--border-subtle)] pb-2.5">
                <h3 className="text-sm font-semibold">成本—服务水平权衡边界</h3>
              </div>
              <div className="mt-3">
                <EChartBox option={tradeOffOption} height={290} />
              </div>
            </section>
          </div>

          <section className="surface-card p-4">
            <div className="border-b border-[var(--border-subtle)] pb-2">
              <h3 className="text-sm font-semibold">参数扫描全量结果明细</h3>
            </div>
            <div className="mt-3 overflow-x-auto">
              <table className="w-full text-xs">
                <thead>
                  <tr className="border-b border-[var(--border-subtle)] text-[var(--text-muted)]">
                    <th className="py-1.5 text-left font-semibold">序号</th>
                    <th className="py-1.5 text-left font-semibold">参数组合</th>
                    <th className="py-1.5 text-right font-semibold">总成本 (CNY)</th>
                    <th className="py-1.5 text-right font-semibold">净利润 (CNY)</th>
                    <th className="py-1.5 text-right font-semibold">OTIF 均值</th>
                    <th className="py-1.5 text-right font-semibold">P10 履约下界</th>
                    <th className="py-1.5 text-right font-semibold">平均库存 (件)</th>
                    <th className="py-1.5 text-right font-semibold">运输费 (CNY)</th>
                    <th className="py-1.5 text-right font-semibold">换型工时 (h)</th>
                    <th className="py-1.5 text-right font-semibold">丢单量 (件)</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-[var(--border-subtle)]">
                  {result.points.map((pt) => (
                    <tr key={pt.point_no}>
                      <td className="num py-1.5">#{pt.point_no}</td>
                      <td className="py-1.5 font-medium">{pt.label}</td>
                      <td className="num py-1.5 text-right">¥{pt.total_cost_cny.toLocaleString()}</td>
                      <td className="num py-1.5 text-right font-semibold">¥{pt.profit_cny.toLocaleString()}</td>
                      <td className="num py-1.5 text-right">{(pt.otif * 100).toFixed(2)}%</td>
                      <td className="num py-1.5 text-right">{(pt.otif_p10 * 100).toFixed(2)}%</td>
                      <td className="num py-1.5 text-right">{pt.avg_inventory.toLocaleString()}</td>
                      <td className="num py-1.5 text-right">¥{pt.transport_cost_cny.toLocaleString()}</td>
                      <td className="num py-1.5 text-right">{pt.changeover_hours}</td>
                      <td className="num py-1.5 text-right">{pt.dropped_qty.toLocaleString()}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>
        </>
      )}
    </div>
  )
}
