import { useMutation, useQuery } from '@tanstack/react-query'
import type { EChartsOption } from 'echarts'
import {
  CheckCircle2,
  Database,
  Play,
  ShieldCheck,
  SlidersHorizontal,
  Sparkles,
  Table2,
  Upload,
  XCircle,
} from 'lucide-react'
import { useMemo, useState } from 'react'
import { apiClient } from '../api/client'
import type {
  AsyncJob,
  CalibrationSignoffResult,
  ProjectItem,
  ScenarioNode,
} from '../api/types'
import { EChartBox } from '../components/EChartBox'
import { useWorkspaceStore } from '../store/workspaceStore'

interface DataStudioPageProps {
  project: ProjectItem | undefined
  scenarios: ScenarioNode[]
  jobs: AsyncJob[]
  onRefreshAll: () => void
}

type StudioTab = 'tables' | 'etl' | 'clustering' | 'calibration'

const TABLE_NAMES: Array<{ id: string; label: string }> = [
  { id: 'sites', label: 'sites · 站点网络' },
  { id: 'products', label: 'products · 产品与属性' },
  { id: 'bom', label: 'bom · 物料清单' },
  { id: 'supplier_catalog', label: 'supplier_catalog · 供应清单' },
  { id: 'production_lines', label: 'production_lines · 产线资源' },
  { id: 'changeover_matrix', label: 'changeover_matrix · 换型矩阵' },
  { id: 'transport_lanes', label: 'transport_lanes · 运输与费率' },
  { id: 'inventory_policies', label: 'inventory_policies · 库存策略' },
  { id: 'sourcing_rules', label: 'sourcing_rules · 寻源规则' },
  { id: 'demand_orders', label: 'demand_orders · 客户订单' },
  { id: 'facility_expenses', label: 'facility_expenses · 场地费用' },
  { id: 'events', label: 'events · 风险事件' },
  { id: 'fleets', label: 'fleets · 车队配置' },
]

export function DataStudioPage({
  project,
  scenarios,
  jobs,
  onRefreshAll,
}: DataStudioPageProps) {
  const { theme, setJobsOpen, pushToast } = useWorkspaceStore()
  const isDark = theme === 'dark'
  const gridColor = isDark ? '#1f2937' : '#e5e7eb'

  const [activeTab, setActiveTab] = useState<StudioTab>('tables')
  const [scenarioId, setScenarioId] = useState<string>('')
  const effectiveScenarioId = scenarioId || scenarios[0]?.scenario_id || ''

  // Tab 1: 主数据表浏览
  const [tableName, setTableName] = useState<string>('sites')
  const [pageOffset, setPageOffset] = useState<number>(0)
  const pageLimit = 30

  const tableQuery = useQuery({
    queryKey: ['studio-table', project?.project_id, effectiveScenarioId, tableName, pageOffset],
    queryFn: () =>
      apiClient.getTablePreview(
        project!.project_id,
        effectiveScenarioId,
        tableName,
        pageOffset,
        pageLimit,
      ),
    enabled: Boolean(project && effectiveScenarioId && activeTab === 'tables'),
  })

  // Tab 2: 规范数据集体检 (M3.1)
  const etlMutation = useMutation({
    mutationFn: () => apiClient.runEtlCheck(project!.project_id, effectiveScenarioId),
    onSuccess: (res) => {
      pushToast(
        res.passed ? 'success' : 'error',
        res.passed ? '规范数据集体检全部通过' : `发现 ${res.error_count} 项数据异常`,
      )
    },
    onError: (err) => {
      pushToast('error', err instanceof Error ? err.message : '体检失败')
    },
  })

  // Tab 3: 大规模聚类降维 (M3.2)
  const [targetSkus, setTargetSkus] = useState<number>(6)
  const [targetCustomers, setTargetCustomers] = useState<number>(5)
  const [geoMode, setGeoMode] = useState<'weighted_kmeans' | 'grid'>('weighted_kmeans')
  const [bomAffinity, setBomAffinity] = useState<'none' | 'warn_only' | 'signature'>('warn_only')

  const clusterMutation = useMutation({
    mutationFn: () =>
      apiClient.runClusterPreview({
        project_id: project!.project_id,
        scenario_id: effectiveScenarioId,
        target_skus: targetSkus,
        target_customers: targetCustomers,
        geo_mode: geoMode,
        bom_affinity_mode: bomAffinity,
      }),
    onSuccess: (res) => {
      pushToast(
        res.fidelity.passed ? 'success' : 'info',
        `聚类完成（代表 SKU ${res.sku_clusters_count} · 客户 ${res.customer_clusters_count}）`,
      )
    },
    onError: (err) => {
      pushToast('error', err instanceof Error ? err.message : '聚类预演失败')
    },
  })

  // Tab 4: 历史基线校准 (M3.3)
  const [calibInputMode, setCalibInputMode] = useState<'upload' | 'dir'>('upload')
  const [actualsDir, setActualsDir] = useState<string>('')
  const [periodFile, setPeriodFile] = useState<File | null>(null)
  const [costFile, setCostFile] = useState<File | null>(null)
  const [maxRounds, setMaxRounds] = useState<number>(2)
  const [maxEvals, setMaxEvals] = useState<number>(24)
  const [applyYaml, setApplyYaml] = useState<boolean>(true)

  const latestCalibJob = useMemo(() => {
    return (
      jobs.find(
        (j) =>
          j.job_type === 'calibration' &&
          j.status === 'COMPLETED' &&
          (!project || j.project_id === project.project_id),
      ) ?? null
    )
  }, [jobs, project])

  const calibSignoff = (latestCalibJob?.result ?? null) as CalibrationSignoffResult | null

  const calibMutation = useMutation({
    mutationFn: async () => {
      if (!project || !effectiveScenarioId) throw new Error('请先选择工程与场景')
      if (calibInputMode === 'upload') {
        if (!periodFile) throw new Error('请上传 period_actuals.csv 历史真值表')
        return apiClient.triggerCalibrationUpload({
          project_id: project.project_id,
          scenario_id: effectiveScenarioId,
          max_rounds: maxRounds,
          max_evals: maxEvals,
          apply_yaml: applyYaml,
          periodActualsFile: periodFile,
          costActualsFile: costFile,
        })
      }
      if (!actualsDir.trim()) throw new Error('请输入历史真值目录路径')
      return apiClient.triggerCalibration({
        project_id: project.project_id,
        scenario_id: effectiveScenarioId,
        actuals_dir: actualsDir.trim(),
        max_rounds: maxRounds,
        max_evals: maxEvals,
        apply_yaml: applyYaml,
      })
    },
    onSuccess: (job) => {
      pushToast('info', `已提交基线校准任务 ${job.job_id.slice(0, 14)}`)
      setJobsOpen(true)
      onRefreshAll()
    },
    onError: (err) => {
      pushToast('error', err instanceof Error ? err.message : '校准提交失败')
    },
  })

  const sensitivityOption = useMemo<EChartsOption>(() => {
    const curves = calibSignoff?.sensitivity_curves
    if (!curves) return {}
    const paramNames = Object.keys(curves)
    if (paramNames.length === 0) return {}
    const palette = ['#2563eb', '#059669', '#d97706', '#6366f1']

    return {
      tooltip: { trigger: 'axis' },
      legend: { top: 0, type: 'scroll', textStyle: { fontSize: 11 } },
      grid: { left: 56, right: 18, top: 44, bottom: 34 },
      xAxis: {
        type: 'value',
        name: '参数乘子',
        nameLocation: 'middle',
        nameGap: 22,
        min: 0.45,
        max: 2.05,
        splitLine: { lineStyle: { color: gridColor } },
      },
      yAxis: {
        type: 'value',
        name: 'WAPE 损失',
        nameGap: 10,
        splitLine: { lineStyle: { color: gridColor } },
      },
      series: paramNames.map((pname, idx) => ({
        name: pname,
        type: 'line' as const,
        smooth: true,
        itemStyle: { color: palette[idx % palette.length] },
        data: curves[pname].map((pt) => [pt.value, pt.overall_loss]),
      })),
    }
  }, [calibSignoff, gridColor])

  return (
    <div className="space-y-5">
      {/* 顶部控制卡 */}
      <section className="surface-card flex flex-wrap items-center justify-between gap-3 p-4">
        <div className="flex flex-wrap items-center gap-1 rounded-lg bg-[var(--bg-surface-muted)] p-1 text-xs">
          {(
            [
              ['tables', '规范主数据浏览器', Table2],
              ['etl', '规范体检 (M3.1)', ShieldCheck],
              ['clustering', '聚类降维保真度 (M3.2)', Sparkles],
              ['calibration', '年度基线校准 (M3.3)', SlidersHorizontal],
            ] as Array<[StudioTab, string, typeof Table2]>
          ).map(([id, lbl, Icon]) => (
            <button
              key={id}
              type="button"
              onClick={() => setActiveTab(id)}
              className={`inline-flex items-center gap-1.5 rounded-md px-3 py-1.5 font-medium transition-colors ${
                activeTab === id
                  ? 'bg-[var(--bg-surface)] text-[var(--text-primary)] shadow-xs'
                  : 'text-[var(--text-muted)] hover:text-[var(--text-primary)]'
              }`}
            >
              <Icon className="h-3.5 w-3.5" />
              {lbl}
            </button>
          ))}
        </div>

        <div className="flex items-center gap-2 text-xs">
          <span className="text-[var(--text-muted)]">目标情景</span>
          <select
            value={effectiveScenarioId}
            onChange={(e) => {
              setScenarioId(e.target.value)
              setPageOffset(0)
            }}
            className="h-8 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-2.5 font-medium outline-none"
          >
            {scenarios.map((sc) => (
              <option key={sc.scenario_id} value={sc.scenario_id}>
                {sc.scenario_id}
              </option>
            ))}
          </select>
        </div>
      </section>

      {/* Tab 1: 规范主数据浏览器 */}
      {activeTab === 'tables' && (
        <section className="surface-card p-4">
          <div className="flex flex-wrap items-center justify-between gap-3 border-b border-[var(--border-subtle)] pb-3">
            <div className="flex items-center gap-2 text-xs">
              <Database className="h-4 w-4 text-[var(--accent-primary)]" />
              <select
                value={tableName}
                onChange={(e) => {
                  setTableName(e.target.value)
                  setPageOffset(0)
                }}
                aria-label="选择主数据表"
                className="h-8 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-2.5 font-medium outline-none"
              >
                {TABLE_NAMES.map((t) => (
                  <option key={t.id} value={t.id}>
                    {t.label}
                  </option>
                ))}
              </select>
              <span className="num text-[var(--text-muted)]">
                共 {tableQuery.data?.total_rows ?? 0} 行
              </span>
            </div>

            <div className="flex items-center gap-2 text-xs">
              <button
                type="button"
                disabled={pageOffset === 0}
                onClick={() => setPageOffset(Math.max(0, pageOffset - pageLimit))}
                className="h-7 rounded border border-[var(--border-subtle)] px-2.5 disabled:opacity-45"
              >
                上一页
              </button>
              <span className="num text-[var(--text-muted)]">
                {tableQuery.data
                  ? `${pageOffset + 1}–${Math.min(pageOffset + pageLimit, tableQuery.data.total_rows)} / ${tableQuery.data.total_rows}`
                  : '-'}
              </span>
              <button
                type="button"
                disabled={!tableQuery.data || pageOffset + pageLimit >= tableQuery.data.total_rows}
                onClick={() => setPageOffset(pageOffset + pageLimit)}
                className="h-7 rounded border border-[var(--border-subtle)] px-2.5 disabled:opacity-45"
              >
                下一页
              </button>
            </div>
          </div>

          <div className="mt-3 overflow-x-auto">
            {tableQuery.isLoading ? (
              <div className="py-10 text-center text-xs text-[var(--text-muted)]">
                正在读取规范工程表...
              </div>
            ) : !tableQuery.data || tableQuery.data.rows.length === 0 ? (
              <div className="py-10 text-center text-xs text-[var(--text-muted)]">
                当前表为空或尚未入库
              </div>
            ) : (
              <table className="w-full border-collapse text-xs">
                <thead>
                  <tr className="border-b border-[var(--border-subtle)] bg-[var(--bg-surface-muted)] text-[var(--text-secondary)]">
                    {tableQuery.data.columns.map((col) => (
                      <th key={col} className="mono whitespace-nowrap px-3 py-2 text-left font-semibold">
                        {col}
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody className="divide-y divide-[var(--border-subtle)]">
                  {tableQuery.data.rows.map((row, idx) => (
                    <tr key={idx} className="hover:bg-[var(--bg-surface-hover)]">
                      {tableQuery.data!.columns.map((col) => {
                        const v = row[col]
                        return (
                          <td
                            key={col}
                            className={`max-w-[240px] truncate px-3 py-2 ${
                              typeof v === 'number' ? 'num text-right' : ''
                            }`}
                            title={v === null || v === undefined ? '' : String(v)}
                          >
                            {v === null || v === undefined ? (
                              <span className="text-[var(--text-muted)]">-</span>
                            ) : (
                              String(v)
                            )}
                          </td>
                        )
                      })}
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </div>
        </section>
      )}

      {/* Tab 2: 规范数据集体检 */}
      {activeTab === 'etl' && (
        <section className="surface-card space-y-4 p-5">
          <div className="flex flex-wrap items-center justify-between gap-3 border-b border-[var(--border-subtle)] pb-3">
            <div>
              <h2 className="text-sm font-semibold">规范数据集外键、坐标与边界体检</h2>
              <p className="text-[11px] text-[var(--text-muted)]">
                核验站点经纬度范围、库存上下限 `(s, S)` 合法性、订单孤儿外键与非正单量
              </p>
            </div>
            <button
              type="button"
              disabled={!project || !effectiveScenarioId || etlMutation.isPending}
              onClick={() => etlMutation.mutate()}
              className="inline-flex h-8 items-center gap-1.5 rounded-md bg-[var(--accent-primary)] px-3.5 text-xs font-medium text-white hover:bg-[var(--accent-primary-hover)] disabled:opacity-50"
            >
              <Play className="h-3.5 w-3.5" />
              {etlMutation.isPending ? '正在体检...' : '立即执行体检'}
            </button>
          </div>

          {!etlMutation.data ? (
            <div className="rounded-lg border border-dashed border-[var(--border-subtle)] p-10 text-center text-xs text-[var(--text-muted)]">
              点击右上角「立即执行体检」，核验场景 {effectiveScenarioId} 的规范数据一致性
            </div>
          ) : (
            <div className="space-y-4">
              <div
                className={`flex items-center gap-2.5 rounded-lg border px-4 py-3 text-xs font-medium ${
                  etlMutation.data.passed
                    ? 'border-[var(--positive)]/40 bg-[var(--positive-soft)] text-[var(--positive)]'
                    : 'border-[var(--danger)]/40 bg-[var(--danger-soft)] text-[var(--danger)]'
                }`}
              >
                {etlMutation.data.passed ? (
                  <CheckCircle2 className="h-4 w-4 shrink-0" />
                ) : (
                  <XCircle className="h-4 w-4 shrink-0" />
                )}
                <span>
                  {etlMutation.data.passed
                    ? `场景 ${etlMutation.data.scenario_id} 数据健康体检通过（0 处异常）`
                    : `检出 ${etlMutation.data.error_count} 项违规：${etlMutation.data.errors.join('；')}`}
                </span>
              </div>

              <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-4 xl:grid-cols-6">
                {Object.entries(etlMutation.data.table_counts).map(([tname, cnt]) => (
                  <div
                    key={tname}
                    className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-canvas)] p-3"
                  >
                    <div className="mono truncate text-[11px] text-[var(--text-muted)]">{tname}</div>
                    <div className="num mt-1 text-lg font-semibold">{cnt.toLocaleString()}</div>
                  </div>
                ))}
              </div>
            </div>
          )}
        </section>
      )}

      {/* Tab 3: 聚类降维保真度 */}
      {activeTab === 'clustering' && (
        <section className="surface-card space-y-4 p-5">
          <div className="flex flex-wrap items-end justify-between gap-3 border-b border-[var(--border-subtle)] pb-4 text-xs">
            <div className="flex flex-wrap items-end gap-3">
              <div>
                <label className="mb-1 block text-[var(--text-muted)]">目标代表 SKU 族</label>
                <input
                  type="number"
                  min={2}
                  max={500}
                  value={targetSkus}
                  onChange={(e) => setTargetSkus(Number(e.target.value) || 6)}
                  className="num h-8 w-24 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-2.5 outline-none"
                />
              </div>
              <div>
                <label className="mb-1 block text-[var(--text-muted)]">目标代表客户</label>
                <input
                  type="number"
                  min={2}
                  max={500}
                  value={targetCustomers}
                  onChange={(e) => setTargetCustomers(Number(e.target.value) || 5)}
                  className="num h-8 w-24 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-2.5 outline-none"
                />
              </div>
              <div>
                <label className="mb-1 block text-[var(--text-muted)]">空间聚类方式</label>
                <select
                  value={geoMode}
                  onChange={(e) => setGeoMode(e.target.value as 'weighted_kmeans' | 'grid')}
                  className="h-8 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-2.5 outline-none"
                >
                  <option value="weighted_kmeans">加权 K-Means</option>
                  <option value="grid">经纬度空间网格</option>
                </select>
              </div>
              <div>
                <label className="mb-1 block text-[var(--text-muted)]">BOM 亲和模式</label>
                <select
                  value={bomAffinity}
                  onChange={(e) =>
                    setBomAffinity(e.target.value as 'none' | 'warn_only' | 'signature')
                  }
                  className="h-8 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-2.5 outline-none"
                >
                  <option value="warn_only">仅警告 (warn_only)</option>
                  <option value="signature">签名硬隔离 (signature)</option>
                  <option value="none">不限制 (none)</option>
                </select>
              </div>
            </div>

            <button
              type="button"
              disabled={!project || !effectiveScenarioId || clusterMutation.isPending}
              onClick={() => clusterMutation.mutate()}
              className="inline-flex h-8 items-center gap-1.5 rounded-md bg-[var(--accent-primary)] px-3.5 font-medium text-white hover:bg-[var(--accent-primary-hover)] disabled:opacity-50"
            >
              <Sparkles className="h-3.5 w-3.5" />
              {clusterMutation.isPending ? '测算降维中...' : '运行降维预演'}
            </button>
          </div>

          {!clusterMutation.data ? (
            <div className="rounded-lg border border-dashed border-[var(--border-subtle)] p-10 text-center text-xs text-[var(--text-muted)]">
              配置目标族数并运行降维预演，验证需求总量、货值、吨公里、服务圈与 BOM 混并五项保真度指标
            </div>
          ) : (
            <div className="space-y-4">
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-5">
                {[
                  ['总量守恒误差', clusterMutation.data.fidelity.total_demand_qty_error_pct, '%'],
                  ['总货值误差', clusterMutation.data.fidelity.total_demand_value_error_pct, '%'],
                  ['加权吨公里误差', clusterMutation.data.fidelity.weighted_ton_km_error_pct, '%'],
                  ['4h–16h 服务圈最大差', clusterMutation.data.fidelity.service_area_max_diff_pct, '%'],
                  ['跨 BOM 混并率', clusterMutation.data.fidelity.cross_bom_mix_rate * 100, '%'],
                ].map(([lbl, val, unit]) => (
                  <div
                    key={String(lbl)}
                    className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-canvas)] p-3.5"
                  >
                    <div className="text-[11px] text-[var(--text-muted)]">{lbl}</div>
                    <div
                      className={`num mt-1 text-xl font-semibold ${
                        Number(val) <= 2.0 ? 'text-[var(--positive)]' : 'text-[var(--warning)]'
                      }`}
                    >
                      {Number(val).toFixed(3)}
                      {unit}
                    </div>
                  </div>
                ))}
              </div>

              <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
                <div>
                  <h3 className="mb-2 text-xs font-semibold">SKU 簇映射样本（前 20 条）</h3>
                  <div className="max-h-56 overflow-auto rounded-lg border border-[var(--border-subtle)]">
                    <table className="w-full border-collapse text-[11px]">
                      <thead>
                        <tr className="border-b border-[var(--border-subtle)] bg-[var(--bg-surface-muted)]">
                          {Object.keys(clusterMutation.data.sku_map_sample[0] ?? {}).map((k) => (
                            <th key={k} className="mono px-2.5 py-1.5 text-left font-semibold">
                              {k}
                            </th>
                          ))}
                        </tr>
                      </thead>
                      <tbody className="divide-y divide-[var(--border-subtle)]">
                        {clusterMutation.data.sku_map_sample.map((r, i) => (
                          <tr key={i}>
                            {Object.values(r).map((v, j) => (
                              <td key={j} className="mono px-2.5 py-1.5">
                                {String(v ?? '-')}
                              </td>
                            ))}
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </div>

                <div>
                  <h3 className="mb-2 text-xs font-semibold">客户空间簇映射样本（前 20 条）</h3>
                  <div className="max-h-56 overflow-auto rounded-lg border border-[var(--border-subtle)]">
                    <table className="w-full border-collapse text-[11px]">
                      <thead>
                        <tr className="border-b border-[var(--border-subtle)] bg-[var(--bg-surface-muted)]">
                          {Object.keys(clusterMutation.data.customer_map_sample[0] ?? {}).map((k) => (
                            <th key={k} className="mono px-2.5 py-1.5 text-left font-semibold">
                              {k}
                            </th>
                          ))}
                        </tr>
                      </thead>
                      <tbody className="divide-y divide-[var(--border-subtle)]">
                        {clusterMutation.data.customer_map_sample.map((r, i) => (
                          <tr key={i}>
                            {Object.values(r).map((v, j) => (
                              <td key={j} className="mono px-2.5 py-1.5">
                                {String(v ?? '-')}
                              </td>
                            ))}
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </div>
              </div>
            </div>
          )}
        </section>
      )}

      {/* Tab 4: 历史年度基线校准 */}
      {activeTab === 'calibration' && (
        <div className="space-y-5">
          <section className="surface-card space-y-4 p-5 text-xs">
            <div className="flex flex-wrap items-center justify-between gap-3 border-b border-[var(--border-subtle)] pb-3">
              <div>
                <h2 className="text-sm font-semibold">四维参数自动校准（提前期 / 换型 / 库存 / 运价）</h2>
                <p className="text-[11px] text-[var(--text-muted)]">
                  上传历史实绩 period_actuals.csv 与可选 cost_actuals.json（或填写服务器目录），后台搜索最优乘子并签收
                </p>
              </div>
              <div className="inline-flex rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] p-0.5">
                <button
                  type="button"
                  onClick={() => setCalibInputMode('upload')}
                  className={`rounded px-2.5 py-1 font-medium ${
                    calibInputMode === 'upload'
                      ? 'bg-[var(--accent-primary-soft)] text-[var(--accent-primary)]'
                      : 'text-[var(--text-muted)]'
                  }`}
                >
                  浏览器上传真值文件
                </button>
                <button
                  type="button"
                  onClick={() => setCalibInputMode('dir')}
                  className={`rounded px-2.5 py-1 font-medium ${
                    calibInputMode === 'dir'
                      ? 'bg-[var(--accent-primary-soft)] text-[var(--accent-primary)]'
                      : 'text-[var(--text-muted)]'
                  }`}
                >
                  本地目录路径
                </button>
              </div>
            </div>

            <div className="grid grid-cols-1 gap-4 lg:grid-cols-12">
              <div className="space-y-3 lg:col-span-6">
                {calibInputMode === 'upload' ? (
                  <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                    <label className="flex cursor-pointer flex-col items-center justify-center rounded-lg border border-dashed border-[var(--border-strong)] bg-[var(--bg-canvas)] p-4 text-center hover:border-[var(--accent-primary)]">
                      <Upload className="h-5 w-5 text-[var(--accent-primary)]" />
                      <span className="mt-1.5 font-medium">
                        {periodFile ? periodFile.name : 'period_actuals.csv (必填)'}
                      </span>
                      <input
                        type="file"
                        accept=".csv"
                        className="hidden"
                        onChange={(e) => setPeriodFile(e.target.files?.[0] ?? null)}
                      />
                    </label>
                    <label className="flex cursor-pointer flex-col items-center justify-center rounded-lg border border-dashed border-[var(--border-strong)] bg-[var(--bg-canvas)] p-4 text-center hover:border-[var(--accent-primary)]">
                      <Upload className="h-5 w-5 text-[var(--text-muted)]" />
                      <span className="mt-1.5 font-medium">
                        {costFile ? costFile.name : 'cost_actuals.json (可选)'}
                      </span>
                      <input
                        type="file"
                        accept=".json,.yaml,.yml,.csv"
                        className="hidden"
                        onChange={(e) => setCostFile(e.target.files?.[0] ?? null)}
                      />
                    </label>
                  </div>
                ) : (
                  <div>
                    <label className="mb-1 block text-[var(--text-muted)]">真值目录绝对路径</label>
                    <input
                      type="text"
                      value={actualsDir}
                      onChange={(e) => setActualsDir(e.target.value)}
                      placeholder="例如 output/actuals_2025"
                      className="h-9 w-full rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-3 outline-none"
                    />
                  </div>
                )}
              </div>

              <div className="flex flex-wrap items-end gap-3 lg:col-span-6">
                <div>
                  <label className="mb-1 block text-[var(--text-muted)]">最大搜索轮次</label>
                  <input
                    type="number"
                    min={1}
                    max={3}
                    value={maxRounds}
                    onChange={(e) => setMaxRounds(Number(e.target.value) || 2)}
                    className="num h-8 w-20 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-2 outline-none"
                  />
                </div>
                <div>
                  <label className="mb-1 block text-[var(--text-muted)]">仿真预算上限</label>
                  <input
                    type="number"
                    min={4}
                    max={80}
                    value={maxEvals}
                    onChange={(e) => setMaxEvals(Number(e.target.value) || 24)}
                    className="num h-8 w-20 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-2 outline-none"
                  />
                </div>
                <label className="flex h-8 cursor-pointer items-center gap-1.5 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-2.5">
                  <input
                    type="checkbox"
                    checked={applyYaml}
                    onChange={(e) => setApplyYaml(e.target.checked)}
                  />
                  <span>自动生成 calibrated_baseline.yaml</span>
                </label>
                <button
                  type="button"
                  disabled={calibMutation.isPending}
                  onClick={() => calibMutation.mutate()}
                  className="inline-flex h-8 items-center gap-1.5 rounded-md bg-[var(--accent-primary)] px-4 font-medium text-white hover:bg-[var(--accent-primary-hover)] disabled:opacity-50"
                >
                  <Play className="h-3.5 w-3.5" />
                  {calibMutation.isPending ? '提交中...' : '启动异步校准'}
                </button>
              </div>
            </div>
          </section>

          {calibSignoff && calibSignoff.baseline_eval && (
            <section className="grid grid-cols-1 gap-5 lg:grid-cols-2">
              <div className="surface-card space-y-3 p-4">
                <div className="flex items-center justify-between border-b border-[var(--border-subtle)] pb-2.5">
                  <h3 className="text-sm font-semibold">最近一次基线校准签收单</h3>
                  <span className="num rounded-full bg-[var(--positive-soft)] px-2.5 py-0.5 text-xs font-semibold text-[var(--positive)]">
                    WAPE 降幅 {calibSignoff.loss_reduction_pct.toFixed(1)}%
                  </span>
                </div>

                <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-4">
                  {Object.entries(calibSignoff.best_multipliers ?? {}).map(([k, v]) => (
                    <div
                      key={k}
                      className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-canvas)] p-2.5"
                    >
                      <div className="truncate text-[10px] text-[var(--text-muted)]">{k}</div>
                      <div className="num mt-0.5 text-base font-semibold text-[var(--accent-primary)]">
                        ×{Number(v).toFixed(3)}
                      </div>
                    </div>
                  ))}
                </div>

                <div className="overflow-x-auto">
                  <table className="w-full border-collapse text-xs">
                    <thead>
                      <tr className="border-b border-[var(--border-subtle)] text-[var(--text-muted)]">
                        <th className="py-1.5 text-left">指标</th>
                        <th className="py-1.5 text-right">历史均值</th>
                        <th className="py-1.5 text-right">校准后仿真</th>
                        <th className="py-1.5 text-right">校准后 WAPE</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-[var(--border-subtle)]">
                      {calibSignoff.calibrated_eval.metric_errors.map((m) => (
                        <tr key={m.metric_name}>
                          <td className="mono py-1.5">{m.metric_name}</td>
                          <td className="num py-1.5 text-right">{m.actual_mean.toFixed(2)}</td>
                          <td className="num py-1.5 text-right">{m.sim_mean.toFixed(2)}</td>
                          <td className="num py-1.5 text-right">{(m.wape * 100).toFixed(2)}%</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </div>

              <div className="surface-card p-4">
                <h3 className="mb-2 text-sm font-semibold">四维参数单维灵敏度扫描曲线</h3>
                <EChartBox height={280} option={sensitivityOption} />
              </div>
            </section>
          )}
        </div>
      )}
    </div>
  )
}
