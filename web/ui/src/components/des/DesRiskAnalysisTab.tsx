import { useMutation, useQuery } from '@tanstack/react-query'
import type { EChartsOption } from 'echarts'
import { AlertTriangle, Plus, ShieldAlert, ShieldCheck, Trash2 } from 'lucide-react'
import { useEffect, useMemo, useState } from 'react'
import { apiClient } from '../../api/client'
import type {
  DesConfigPayload,
  DesRiskAnalysisResponse,
  ProjectItem,
  StochasticDisruptionSpec,
} from '../../api/types'
import { EChartBox } from '../EChartBox'
import { useWorkspaceStore } from '../../store/workspaceStore'

interface DesRiskAnalysisTabProps {
  project: ProjectItem | undefined
  scenarioId: string
  baseConfig: DesConfigPayload
  isDark: boolean
  gridColor: string
  onPersistedRun: (runId: string) => void
  /** P3.3：运行门禁未通过时禁用运行按钮 */
  runDisabled?: boolean
}

export function DesRiskAnalysisTab({
  project,
  scenarioId,
  baseConfig,
  isDark,
  gridColor,
  onPersistedRun,
  runDisabled,
}: DesRiskAnalysisTabProps) {
  const { pushToast } = useWorkspaceStore()
  const [nReps, setNReps] = useState<number>(20)
  const [includeScenarioEvents, setIncludeScenarioEvents] = useState<boolean>(true)
  const [persistToDb, setPersistToDb] = useState<boolean>(true)
  const [disruptions, setDisruptions] = useState<StochasticDisruptionSpec[]>([])
  const [result, setResult] = useState<DesRiskAnalysisResponse | null>(null)

  const presetsQuery = useQuery({
    queryKey: ['des-risk-presets', project?.project_id, scenarioId],
    queryFn: () => apiClient.getDesRiskPresets(project!.project_id, scenarioId),
    enabled: Boolean(project?.project_id && scenarioId),
  })

  const presets = presetsQuery.data

  useEffect(() => {
    if (presets?.default_disruptions) {
      setDisruptions(presets.default_disruptions)
      setResult(null)
    }
  }, [presets?.scenario_id])

  const targetOptions = useMemo(() => {
    const opts: Array<{ value: string; label: string; kind: StochasticDisruptionSpec['event_type'] }> = [
      { value: 'ALL_FACTORIES', label: '随机抽取任一工厂停机', kind: 'FacilityStateChange' },
      { value: 'ALL_SUPPLIERS', label: '随机抽取任一供应商断供', kind: 'FacilityStateChange' },
      { value: 'ALL_DCS', label: '随机抽取任一区域仓停摆', kind: 'FacilityStateChange' },
      { value: 'ALL_LANES', label: '随机抽取任一运输干线中断', kind: 'PathStateChange' },
      { value: 'ALL_DEMAND', label: '全网需求突发波动', kind: 'DemandCoefficient' },
    ]
    if (presets) {
      presets.targets.factories.forEach((f) =>
        opts.push({ value: f.id, label: `工厂：${f.name}`, kind: 'FacilityStateChange' }),
      )
      presets.targets.suppliers.forEach((s) =>
        opts.push({ value: s.id, label: `供应商：${s.name}`, kind: 'FacilityStateChange' }),
      )
      presets.targets.dcs.forEach((d) =>
        opts.push({ value: d.id, label: `物流仓：${d.name}`, kind: 'FacilityStateChange' }),
      )
      presets.targets.lanes.forEach((ln) =>
        opts.push({ value: ln.id, label: `通道：${ln.name}`, kind: 'PathStateChange' }),
      )
    }
    return opts
  }, [presets])

  const addDisruption = () => {
    const nextIdx = disruptions.length + 1
    setDisruptions([
      ...disruptions,
      {
        spec_id: `RISK_${nextIdx}`,
        name: `新增随机风险事件 #${nextIdx}`,
        event_type: 'FacilityStateChange',
        target_id: 'ALL_FACTORIES',
        trigger_probability: 0.5,
        onset_min_day: 14,
        onset_max_day: Math.max(30, Math.round((presets?.horizon_days ?? 120) * 0.7)),
        duration_min_days: 3,
        duration_mode_days: 7,
        duration_max_days: 14,
        demand_multiplier: 1.4,
      },
    ])
  }

  const updateRow = (idx: number, patch: Partial<StochasticDisruptionSpec>) => {
    setDisruptions(disruptions.map((d, i) => (i === idx ? { ...d, ...patch } : d)))
  }

  const riskMut = useMutation({
    mutationFn: () =>
      apiClient.runDesRiskAnalysis({
        project_id: project!.project_id,
        scenario_id: scenarioId,
        n_replications: nReps,
        disruptions,
        include_scenario_events: includeScenarioEvents,
        base_config: baseConfig,
        persist_to_db: persistToDb,
      }),
    onSuccess: (res) => {
      setResult(res)
      if (res.persisted) {
        onPersistedRun(res.run_id)
      }
      pushToast(
        'success',
        `随机风险分析完成（${res.n_replications} 次蒙特卡洛复制 · 韧性评分 ${res.risk_kpis.resilience_score}）`,
      )
    },
    onError: (err) => {
      pushToast('error', err instanceof Error ? err.message : '风险分析运行失败')
    },
  })

  const ttrHistOption = useMemo<EChartsOption>(() => {
    if (!result) return {}
    return {
      tooltip: { trigger: 'axis', axisPointer: { type: 'shadow' } },
      grid: { left: 48, right: 20, top: 28, bottom: 36 },
      xAxis: {
        type: 'category',
        data: result.ttr_histogram.map((b) => b.bucket),
        axisLabel: { fontSize: 10 },
      },
      yAxis: {
        type: 'value',
        name: '命中次数',
        minInterval: 1,
        axisLabel: { fontSize: 10 },
        splitLine: { lineStyle: { color: gridColor } },
      },
      series: [
        {
          type: 'bar',
          barWidth: '52%',
          itemStyle: { color: '#d97706', borderRadius: [4, 4, 0, 0] },
          data: result.ttr_histogram.map((b) => b.count),
        },
      ],
    }
  }, [result, gridColor])

  const shockVsBaseOption = useMemo<EChartsOption>(() => {
    const pts = result?.shock_bands?.target_service_level ?? []
    const basePts = result?.baseline_otif_curve ?? []
    if (pts.length === 0) return {}
    const days = pts.map((p) => `D${Math.round(p.day_no)}`)
    const lowArr = pts.map((p) => Number(Math.min(p.p10, p.p90).toFixed(4)))
    const highArr = pts.map((p) => Number(Math.max(p.p10, p.p90).toFixed(4)))
    const bandFill = isDark ? 'rgba(220,38,38,0.20)' : 'rgba(220,38,38,0.14)'
    return {
      tooltip: { trigger: 'axis' },
      legend: { top: 0, textStyle: { fontSize: 11 } },
      grid: { left: 54, right: 20, top: 42, bottom: 30 },
      xAxis: { type: 'category', data: days, axisLabel: { fontSize: 10 } },
      yAxis: {
        type: 'value',
        scale: true,
        axisLabel: { fontSize: 10, formatter: (v: number) => `${(v * 100).toFixed(0)}%` },
        splitLine: { lineStyle: { color: gridColor } },
      },
      series: [
        {
          name: '冲击 P10–P90 区间',
          type: 'custom',
          clip: true,
          silent: true,
          z: 1,
          renderItem: (_params, api) => {
            const idx = _params.dataIndex
            if (idx >= lowArr.length - 1) return null
            return {
              type: 'polygon',
              shape: {
                points: [
                  api.coord([idx, lowArr[idx]]),
                  api.coord([idx + 1, lowArr[idx + 1]]),
                  api.coord([idx + 1, highArr[idx + 1]]),
                  api.coord([idx, highArr[idx]]),
                ],
              },
              style: { fill: bandFill },
            }
          },
          data: pts.map((_, idx) => [idx, lowArr[idx], highArr[idx]]),
        },
        {
          name: '无冲击基线均值',
          type: 'line',
          symbol: 'none',
          lineStyle: { width: 2, type: 'dashed', color: '#059669' },
          data: basePts.map((p) => Number(p.mean.toFixed(4))),
        },
        {
          name: '冲击后均值',
          type: 'line',
          symbol: 'none',
          lineStyle: { width: 2.2, color: '#dc2626' },
          data: pts.map((p) => Number(p.mean.toFixed(4))),
        },
        {
          name: '最坏 P10 下界',
          type: 'line',
          symbol: 'none',
          lineStyle: { width: 1.2, type: 'dotted', color: '#b91c1c' },
          data: pts.map((p) => Number(p.p10.toFixed(4))),
        },
      ],
    }
  }, [result, gridColor, isDark])

  const scatterLossOption = useMemo<EChartsOption>(() => {
    if (!result) return {}
    return {
      tooltip: {
        trigger: 'item',
        formatter: (params: unknown) => {
          const p = params as { data?: { rep?: number; targets?: string[]; value?: [number, number] } }
          if (!p.data?.value) return ''
          const t = p.data.targets?.length ? p.data.targets.join(', ') : '未触发中断'
          return `<div style="font-size:12px">第 #${p.data.rep} 次样本 (${t})<br/>业务恢复时长 (TTR): ${p.data.value[0]} 天<br/>利润损失: ¥${p.data.value[1].toLocaleString()}</div>`
        },
      },
      grid: { left: 66, right: 24, top: 28, bottom: 40 },
      xAxis: {
        type: 'value',
        name: '业务恢复时长 TTR (天)',
        nameLocation: 'middle',
        nameGap: 24,
        axisLabel: { fontSize: 10 },
        splitLine: { lineStyle: { color: gridColor } },
      },
      yAxis: {
        type: 'value',
        name: '单次利润损失 (CNY)',
        axisLabel: {
          fontSize: 10,
          formatter: (v: number) =>
            Math.abs(v) >= 1_000_000 ? `${(v / 1_000_000).toFixed(1)}M` : `${Math.round(v / 1000)}k`,
        },
        splitLine: { lineStyle: { color: gridColor } },
      },
      series: [
        {
          type: 'scatter',
          symbolSize: 10,
          data: result.replication_records.map((r) => ({
            rep: r.replication,
            targets: r.targets,
            value: [r.ttr_days, r.profit_loss_cny],
            itemStyle: { color: r.triggered ? '#dc2626' : '#059669' },
          })),
        },
      ],
    }
  }, [result, gridColor])

  return (
    <div className="space-y-5">
      {/* 风险规则编辑器 */}
      <section className="surface-card p-4">
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[var(--border-subtle)] pb-2.5">
          <div className="flex items-center gap-2">
            <AlertTriangle className="h-4 w-4 text-[var(--warning)]" />
            <h3 className="text-xs font-semibold">随机概率断供与风险分析规则设置</h3>
          </div>
          <button
            type="button"
            onClick={addDisruption}
            className="inline-flex h-7 items-center gap-1 rounded border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-2.5 text-[11px] font-medium hover:bg-[var(--bg-surface-muted)]"
          >
            <Plus className="h-3.5 w-3.5" />
            新增随机风险事件
          </button>
        </div>

        <div className="mt-3 space-y-2.5">
          {disruptions.map((d, idx) => (
            <div
              key={`${d.spec_id}-${idx}`}
              className="grid grid-cols-1 gap-2 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-canvas)] p-3 text-xs md:grid-cols-12"
            >
              <div className="md:col-span-3">
                <span className="text-[11px] text-[var(--text-muted)]">冲击事件名称</span>
                <input
                  type="text"
                  value={d.name}
                  onChange={(e) => updateRow(idx, { name: e.target.value })}
                  className="mt-1 h-7 w-full rounded border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2"
                />
              </div>
              <div className="md:col-span-3">
                <span className="text-[11px] text-[var(--text-muted)]">作用对象</span>
                <select
                  value={d.target_id}
                  onChange={(e) => {
                    const found = targetOptions.find((o) => o.value === e.target.value)
                    updateRow(idx, {
                      target_id: e.target.value,
                      event_type: found?.kind ?? d.event_type,
                    })
                  }}
                  className="mt-1 h-7 w-full rounded border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2"
                >
                  {targetOptions.map((o) => (
                    <option key={`${o.kind}-${o.value}`} value={o.value}>
                      {o.label}
                    </option>
                  ))}
                </select>
              </div>
              <div className="md:col-span-2">
                <span className="text-[11px] text-[var(--text-muted)]">触发概率 (%)</span>
                <input
                  type="number"
                  min={0}
                  max={100}
                  value={Math.round(d.trigger_probability * 100)}
                  onChange={(e) =>
                    updateRow(idx, {
                      trigger_probability: Math.max(0, Math.min(1, (Number(e.target.value) || 0) / 100)),
                    })
                  }
                  className="mt-1 h-7 w-full rounded border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2 text-right"
                />
              </div>
              <div className="md:col-span-2">
                <span className="text-[11px] text-[var(--text-muted)]">持续天数 (最可能/最长)</span>
                <div className="mt-1 flex items-center gap-1">
                  <input
                    type="number"
                    min={1}
                    max={90}
                    value={d.duration_mode_days}
                    onChange={(e) => updateRow(idx, { duration_mode_days: Math.max(1, Number(e.target.value) || 7) })}
                    className="h-7 w-1/2 rounded border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-1.5 text-right"
                  />
                  <input
                    type="number"
                    min={1}
                    max={120}
                    value={d.duration_max_days}
                    onChange={(e) => updateRow(idx, { duration_max_days: Math.max(1, Number(e.target.value) || 14) })}
                    className="h-7 w-1/2 rounded border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-1.5 text-right"
                  />
                </div>
              </div>
              <div className="flex items-end justify-between gap-2 md:col-span-2">
                {d.event_type === 'DemandCoefficient' ? (
                  <label className="w-full">
                    <span className="text-[11px] text-[var(--text-muted)]">需求倍率</span>
                    <input
                      type="number"
                      min={0.5}
                      max={3.0}
                      step={0.05}
                      value={d.demand_multiplier}
                      onChange={(e) => updateRow(idx, { demand_multiplier: Number(e.target.value) || 1.4 })}
                      className="mt-1 h-7 w-full rounded border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-1.5 text-right"
                    />
                  </label>
                ) : (
                  <label className="w-full">
                    <span className="text-[11px] text-[var(--text-muted)]">最晚发生日 (天)</span>
                    <input
                      type="number"
                      min={7}
                      max={360}
                      value={d.onset_max_day}
                      onChange={(e) => updateRow(idx, { onset_max_day: Math.max(7, Number(e.target.value) || 90) })}
                      className="mt-1 h-7 w-full rounded border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-1.5 text-right"
                    />
                  </label>
                )}
                <button
                  type="button"
                  onClick={() => setDisruptions(disruptions.filter((_, i) => i !== idx))}
                  className="mb-0.5 rounded p-1.5 text-[var(--text-muted)] hover:bg-[var(--bg-surface-muted)] hover:text-[var(--danger)]"
                  title="移除该风险事件"
                >
                  <Trash2 className="h-3.5 w-3.5" />
                </button>
              </div>
            </div>
          ))}
        </div>

        <div className="mt-3 flex flex-wrap items-center justify-between gap-3 border-t border-[var(--border-subtle)] pt-3 text-xs">
          <div className="flex flex-wrap items-center gap-4">
            <label className="flex items-center gap-1.5">
              <span className="text-[var(--text-muted)]">蒙特卡洛抽样次数</span>
              <input
                type="number"
                min={4}
                max={100}
                value={nReps}
                onChange={(e) => setNReps(Math.max(4, Math.min(100, Number(e.target.value) || 20)))}
                className="h-7 w-16 rounded border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-2 text-right"
              />
            </label>
            <label className="inline-flex items-center gap-1.5">
              <input
                type="checkbox"
                checked={includeScenarioEvents}
                onChange={(e) => setIncludeScenarioEvents(e.target.checked)}
              />
              <span>叠加场景自带固定事件</span>
            </label>
            <label className="inline-flex items-center gap-1.5">
              <input
                type="checkbox"
                checked={persistToDb}
                onChange={(e) => setPersistToDb(e.target.checked)}
              />
              <span>同步保存风险结果至运行库</span>
            </label>
          </div>

          <button
            type="button"
            onClick={() => riskMut.mutate()}
            disabled={!project || !scenarioId || riskMut.isPending || runDisabled}
            className="inline-flex h-8 items-center gap-1.5 rounded-md bg-[var(--accent-primary)] px-3.5 text-xs font-medium text-white hover:bg-[var(--accent-primary-hover)] disabled:opacity-50"
          >
            <ShieldAlert className="h-3.5 w-3.5" />
            {riskMut.isPending ? '正在执行蒙特卡洛风险分析...' : '启动随机风险分析实验'}
          </button>
        </div>
      </section>

      {result && (
        <>
          <div className="grid grid-cols-2 gap-3 lg:grid-cols-5">
            <div className="surface-card p-3">
              <div className="text-[11px] text-[var(--text-muted)]">供应链韧性评分</div>
              <div className="num mt-1 text-lg font-bold text-[var(--accent-primary)]">
                {result.risk_kpis.resilience_score} / 100
              </div>
              <div className="text-[10px] text-[var(--text-muted)]">
                触发风险比例 {(result.risk_kpis.trigger_rate * 100).toFixed(1)}%
              </div>
            </div>
            <div className="surface-card p-3">
              <div className="text-[11px] text-[var(--text-muted)]">P90 风险利润损失 (VaR90)</div>
              <div className="num mt-1 text-lg font-bold text-[var(--danger)]">
                ¥{result.risk_kpis.profit_at_risk_p90_cny.toLocaleString()}
              </div>
              <div className="text-[10px] text-[var(--text-muted)]">
                均值损失 ¥{result.risk_kpis.mean_profit_loss_cny.toLocaleString()}
              </div>
            </div>
            <div className="surface-card p-3">
              <div className="text-[11px] text-[var(--text-muted)]">平均业务恢复时长 (TTR)</div>
              <div className="num mt-1 text-lg font-bold text-[var(--warning)]">
                {result.risk_kpis.mean_ttr_days} 天
              </div>
              <div className="text-[10px] text-[var(--text-muted)]">
                P90 最慢恢复 {result.risk_kpis.p90_ttr_days} 天
              </div>
            </div>
            <div className="surface-card p-3">
              <div className="text-[11px] text-[var(--text-muted)]">抗冲击缓冲时间 (TTS)</div>
              <div className="num mt-1 text-lg font-bold">
                {result.risk_kpis.mean_tts_days} 天
              </div>
              <div className="text-[10px] text-[var(--text-muted)]">
                最短缓冲 {result.risk_kpis.min_tts_days} 天
              </div>
            </div>
            <div className="surface-card p-3">
              <div className="text-[11px] text-[var(--text-muted)]">冲击后履约率 & 守恒</div>
              <div className="num mt-1 text-lg font-bold">
                {(result.shock_summary.otif * 100).toFixed(2)}%
              </div>
              <div className="flex items-center gap-1 text-[10px] text-[var(--text-muted)]">
                <ShieldCheck className="h-3.5 w-3.5 text-[var(--positive)]" />
                <span>无冲击 {(result.baseline_summary.otif * 100).toFixed(1)}% · 全样本守恒</span>
              </div>
            </div>
          </div>

          <div className="grid grid-cols-1 gap-5 lg:grid-cols-3">
            <section className="surface-card p-4">
              <div className="border-b border-[var(--border-subtle)] pb-2">
                <h3 className="text-sm font-semibold">业务恢复时长（TTR）分布直方图</h3>
              </div>
              <div className="mt-3">
                <EChartBox option={ttrHistOption} height={260} />
              </div>
            </section>
            <section className="surface-card p-4">
              <div className="border-b border-[var(--border-subtle)] pb-2">
                <h3 className="text-sm font-semibold">冲击 vs 无冲击履约率置信带</h3>
              </div>
              <div className="mt-3">
                <EChartBox option={shockVsBaseOption} height={260} />
              </div>
            </section>
            <section className="surface-card p-4">
              <div className="border-b border-[var(--border-subtle)] pb-2">
                <h3 className="text-sm font-semibold">单次抽样恢复时长与利润损失</h3>
              </div>
              <div className="mt-3">
                <EChartBox option={scatterLossOption} height={260} />
              </div>
            </section>
          </div>

          <section className="surface-card p-4">
            <div className="border-b border-[var(--border-subtle)] pb-2">
              <h3 className="text-sm font-semibold">网络薄弱节点脆弱性排行</h3>
            </div>
            <div className="mt-3 overflow-x-auto">
              {result.target_vulnerability.length === 0 ? (
                <p className="text-xs text-[var(--text-muted)]">本次抽样中未命中任何断供事件（触发率为 0%）。</p>
              ) : (
                <table className="w-full text-xs">
                  <thead>
                    <tr className="border-b border-[var(--border-subtle)] text-[var(--text-muted)]">
                      <th className="py-1.5 text-left font-semibold">风险命中对象</th>
                      <th className="py-1.5 text-right font-semibold">命中次数</th>
                      <th className="py-1.5 text-right font-semibold">样本命中率</th>
                      <th className="py-1.5 text-right font-semibold">平均利润损失 (CNY)</th>
                      <th className="py-1.5 text-right font-semibold">最大利润损失 (CNY)</th>
                      <th className="py-1.5 text-right font-semibold">平均 TTR (天)</th>
                      <th className="py-1.5 text-right font-semibold">平均 OTIF 降幅</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-[var(--border-subtle)]">
                    {result.target_vulnerability.map((v) => (
                      <tr key={v.target}>
                        <td className="py-1.5 font-medium">{v.target}</td>
                        <td className="num py-1.5 text-right">{v.hit_count}</td>
                        <td className="num py-1.5 text-right">{(v.hit_rate * 100).toFixed(1)}%</td>
                        <td className="num py-1.5 text-right font-semibold text-[var(--danger)]">
                          ¥{v.mean_profit_loss_cny.toLocaleString()}
                        </td>
                        <td className="num py-1.5 text-right">¥{v.max_profit_loss_cny.toLocaleString()}</td>
                        <td className="num py-1.5 text-right">{v.mean_ttr_days}</td>
                        <td className="num py-1.5 text-right">-{(v.mean_otif_drop * 100).toFixed(2)}%</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}
            </div>
          </section>
        </>
      )}
    </div>
  )
}
