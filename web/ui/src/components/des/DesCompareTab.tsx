import { useMutation } from '@tanstack/react-query'
import type { EChartsOption } from 'echarts'
import { GitCompare, Play, ShieldCheck } from 'lucide-react'
import { useEffect, useMemo, useState } from 'react'
import { apiClient } from '../../api/client'
import type {
  DesConfigPayload,
  DesScenarioCompareResponse,
  ProjectItem,
  ScenarioNode,
} from '../../api/types'
import { EChartBox } from '../EChartBox'
import { useWorkspaceStore } from '../../store/workspaceStore'

interface DesCompareTabProps {
  project: ProjectItem | undefined
  scenarios: ScenarioNode[]
  baseConfig: DesConfigPayload
  gridColor: string
  onBatchPersisted: (runIds: string[]) => void
  /** P3.3：运行门禁未通过时禁用运行按钮 */
  runDisabled?: boolean
}

const COLORS = ['#2563eb', '#059669', '#d97706', '#dc2626', '#7c3aed', '#0d9488']

export function DesCompareTab({
  project,
  scenarios,
  baseConfig,
  gridColor,
  onBatchPersisted,
  runDisabled,
}: DesCompareTabProps) {
  const { pushToast } = useWorkspaceStore()
  const [selectedIds, setSelectedIds] = useState<string[]>([])
  const [persistToDb, setPersistToDb] = useState<boolean>(true)
  const [trendMetric, setTrendMetric] = useState<'target_service_level' | 'profit' | 'available_inventory'>(
    'target_service_level',
  )
  const [result, setResult] = useState<DesScenarioCompareResponse | null>(null)

  useEffect(() => {
    if (selectedIds.length === 0 && scenarios.length >= 2) {
      setSelectedIds(scenarios.slice(0, Math.min(4, scenarios.length)).map((s) => s.scenario_id))
    }
  }, [scenarios, selectedIds.length])

  const cmpMut = useMutation({
    mutationFn: () =>
      apiClient.compareDesScenarios({
        project_id: project!.project_id,
        scenario_ids: selectedIds,
        config: baseConfig,
        persist_to_db: persistToDb,
      }),
    onSuccess: (res) => {
      setResult(res)
      if (persistToDb) {
        onBatchPersisted(Object.values(res.run_ids))
      }
      pushToast(
        'success',
        `多场景对比运行完成：${res.rows.length} 套方案各 ${res.n_replications} 次复制（${res.elapsed_seconds.toFixed(2)}s）`,
      )
    },
    onError: (err) => {
      pushToast('error', err instanceof Error ? err.message : '多场景批量对比失败')
    },
  })

  const barOption = useMemo<EChartsOption>(() => {
    if (!result || result.rows.length === 0) return {}
    return {
      tooltip: { trigger: 'axis', axisPointer: { type: 'shadow' } },
      legend: { top: 0, textStyle: { fontSize: 11 } },
      grid: { left: 66, right: 20, top: 42, bottom: 38 },
      xAxis: {
        type: 'category',
        data: result.rows.map((r) => r.label),
        axisLabel: { fontSize: 10 },
      },
      yAxis: {
        type: 'value',
        name: 'CNY',
        axisLabel: {
          fontSize: 10,
          formatter: (v: number) =>
            Math.abs(v) >= 1_000_000 ? `${(v / 1_000_000).toFixed(2)}M` : `${Math.round(v / 1000)}k`,
        },
        splitLine: { lineStyle: { color: gridColor } },
      },
      series: [
        {
          name: '供应链总成本',
          type: 'bar',
          itemStyle: { color: '#64748b', borderRadius: [4, 4, 0, 0] },
          data: result.rows.map((r) => Number(r.total_cost_cny.toFixed(0))),
        },
        {
          name: '预期净利润',
          type: 'bar',
          itemStyle: { color: '#2563eb', borderRadius: [4, 4, 0, 0] },
          data: result.rows.map((r) => Number(r.profit_cny.toFixed(0))),
        },
      ],
    }
  }, [result, gridColor])

  const trendOption = useMemo<EChartsOption>(() => {
    if (!result || result.rows.length === 0) return {}
    const firstId = result.rows[0].scenario_id
    const basePts = result.bands_by_scenario[firstId]?.[trendMetric] ?? []
    const days = basePts.map((p) => `D${Math.round(p.day_no)}`)
    return {
      tooltip: { trigger: 'axis' },
      legend: { top: 0, textStyle: { fontSize: 11 } },
      grid: { left: 64, right: 20, top: 42, bottom: 30 },
      xAxis: { type: 'category', data: days, axisLabel: { fontSize: 10 } },
      yAxis: {
        type: 'value',
        scale: true,
        axisLabel: {
          fontSize: 10,
          formatter: (v: number) => {
            if (trendMetric === 'target_service_level') return `${(v * 100).toFixed(0)}%`
            return Math.abs(v) >= 1_000_000 ? `${(v / 1_000_000).toFixed(1)}M` : `${Math.round(v / 1000)}k`
          },
        },
        splitLine: { lineStyle: { color: gridColor } },
      },
      series: result.rows.map((row, idx) => {
        const pts = result.bands_by_scenario[row.scenario_id]?.[trendMetric] ?? []
        return {
          name: row.label,
          type: 'line',
          symbol: 'none',
          lineStyle: { width: idx === 0 ? 2.4 : 2.0, color: COLORS[idx % COLORS.length] },
          data: pts.map((p) => Number(p.mean.toFixed(4))),
        }
      }),
    }
  }, [result, trendMetric, gridColor])

  return (
    <div className="space-y-5">
      <section className="surface-card p-4">
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[var(--border-subtle)] pb-2.5">
          <div className="flex items-center gap-2">
            <GitCompare className="h-4 w-4 text-[var(--accent-primary)]" />
            <h3 className="text-xs font-semibold">同随机种子（CRN）多场景一键对比实验</h3>
          </div>
          <span className="text-[11px] text-[var(--text-muted)]">
            以首个勾选场景为基准，锁定同一组随机需求和交期扰动样本进行公平横向对照
          </span>
        </div>

        <div className="mt-3 flex flex-wrap gap-2.5">
          {scenarios.map((sc) => {
            const checked = selectedIds.includes(sc.scenario_id)
            return (
              <label
                key={sc.scenario_id}
                className={`inline-flex cursor-pointer items-center gap-2 rounded-lg border px-3 py-2 text-xs transition-colors ${
                  checked
                    ? 'border-[var(--accent-primary)] bg-[var(--accent-primary-soft)] font-medium'
                    : 'border-[var(--border-subtle)] bg-[var(--bg-canvas)]'
                }`}
              >
                <input
                  type="checkbox"
                  checked={checked}
                  onChange={(e) => {
                    if (e.target.checked) {
                      setSelectedIds([...selectedIds, sc.scenario_id])
                    } else {
                      setSelectedIds(selectedIds.filter((id) => id !== sc.scenario_id))
                    }
                  }}
                />
                <span>{sc.scenario_name || sc.scenario_id}</span>
                {selectedIds[0] === sc.scenario_id && (
                  <span className="rounded bg-[var(--accent-primary)] px-1.5 py-0.5 text-[10px] text-white">
                    基准
                  </span>
                )}
              </label>
            )
          })}
        </div>

        <div className="mt-3 flex flex-wrap items-center justify-between gap-3 border-t border-[var(--border-subtle)] pt-3">
          <label className="inline-flex items-center gap-1.5 text-xs">
            <input
              type="checkbox"
              checked={persistToDb}
              onChange={(e) => setPersistToDb(e.target.checked)}
            />
            <span>同步写入方案对比库（便于在全链路总览页联动查看）</span>
          </label>
          <button
            type="button"
            onClick={() => cmpMut.mutate()}
            disabled={!project || selectedIds.length < 2 || cmpMut.isPending || runDisabled}
            className="inline-flex h-8 items-center gap-1.5 rounded-md bg-[var(--accent-primary)] px-3.5 text-xs font-medium text-white hover:bg-[var(--accent-primary-hover)] disabled:opacity-50"
          >
            <Play className="h-3.5 w-3.5" />
            {cmpMut.isPending ? '正在并行运行多场景对比...' : `一键对比所选 ${selectedIds.length} 套方案`}
          </button>
        </div>
      </section>

      {result && (
        <>
          <div className="grid grid-cols-1 gap-5 lg:grid-cols-2">
            <section className="surface-card p-4">
              <div className="flex items-center justify-between border-b border-[var(--border-subtle)] pb-2.5">
                <h3 className="text-sm font-semibold">各方案总成本与净利润对比</h3>
                <span className="inline-flex items-center gap-1 text-[11px] text-[var(--text-muted)]">
                  <ShieldCheck
                    className={`h-3.5 w-3.5 ${result.all_conserved ? 'text-[var(--positive)]' : 'text-[var(--danger)]'}`}
                  />
                  {result.all_conserved ? '全方案守恒通过' : '存在守恒异常'}
                </span>
              </div>
              <div className="mt-3">
                <EChartBox option={barOption} height={280} />
              </div>
            </section>

            <section className="surface-card p-4">
              <div className="flex items-center justify-between border-b border-[var(--border-subtle)] pb-2.5">
                <h3 className="text-sm font-semibold">多场景日度走势叠图（均值曲线）</h3>
                <select
                  value={trendMetric}
                  onChange={(e) =>
                    setTrendMetric(
                      e.target.value as 'target_service_level' | 'profit' | 'available_inventory',
                    )
                  }
                  className="h-7 rounded border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-2 text-xs"
                >
                  <option value="target_service_level">准时履约率 (OTIF)</option>
                  <option value="profit">累计净利润 (CNY)</option>
                  <option value="available_inventory">全网可用库存 (件)</option>
                </select>
              </div>
              <div className="mt-3">
                <EChartBox option={trendOption} height={280} />
              </div>
            </section>
          </div>

          <section className="surface-card p-4">
            <div className="border-b border-[var(--border-subtle)] pb-2">
              <h3 className="text-sm font-semibold">多场景横向对比明细（相对基准方案差额）</h3>
            </div>
            <div className="mt-3 overflow-x-auto">
              <table className="w-full text-xs">
                <thead>
                  <tr className="border-b border-[var(--border-subtle)] text-[var(--text-muted)]">
                    <th className="py-1.5 text-left font-semibold">方案名称</th>
                    <th className="py-1.5 text-right font-semibold">总成本 (CNY)</th>
                    <th className="py-1.5 text-right font-semibold">成本较基准</th>
                    <th className="py-1.5 text-right font-semibold">净利润 (CNY)</th>
                    <th className="py-1.5 text-right font-semibold">利润较基准</th>
                    <th className="py-1.5 text-right font-semibold">OTIF 均值</th>
                    <th className="py-1.5 text-right font-semibold">P10 履约下界</th>
                    <th className="py-1.5 text-right font-semibold">平均库存</th>
                    <th className="py-1.5 text-right font-semibold">丢单量</th>
                    <th className="py-1.5 text-right font-semibold">换型工时 (h)</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-[var(--border-subtle)]">
                  {result.rows.map((r) => (
                    <tr key={r.scenario_id}>
                      <td className="py-1.5 font-medium">
                        {r.label}{' '}
                        {r.is_baseline && (
                          <span className="ml-1 rounded bg-[var(--bg-surface-muted)] px-1.5 py-0.5 text-[10px]">
                            基准
                          </span>
                        )}
                      </td>
                      <td className="num py-1.5 text-right">¥{r.total_cost_cny.toLocaleString()}</td>
                      <td className="num py-1.5 text-right">
                        {r.is_baseline
                          ? '—'
                          : `${r.cost_delta_pct > 0 ? '+' : ''}${r.cost_delta_pct}%`}
                      </td>
                      <td className="num py-1.5 text-right font-semibold">¥{r.profit_cny.toLocaleString()}</td>
                      <td
                        className={`num py-1.5 text-right font-medium ${
                          r.profit_delta_cny > 0
                            ? 'text-[var(--positive)]'
                            : r.profit_delta_cny < 0
                              ? 'text-[var(--danger)]'
                              : ''
                        }`}
                      >
                        {r.is_baseline
                          ? '—'
                          : `${r.profit_delta_cny > 0 ? '+' : ''}¥${r.profit_delta_cny.toLocaleString()}`}
                      </td>
                      <td className="num py-1.5 text-right">{(r.otif * 100).toFixed(2)}%</td>
                      <td className="num py-1.5 text-right">{(r.otif_p10 * 100).toFixed(2)}%</td>
                      <td className="num py-1.5 text-right">{r.avg_inventory.toLocaleString()}</td>
                      <td className="num py-1.5 text-right">{r.dropped_qty.toLocaleString()}</td>
                      <td className="num py-1.5 text-right">{r.changeover_hours}</td>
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
