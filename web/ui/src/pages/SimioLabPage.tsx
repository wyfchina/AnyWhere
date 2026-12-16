import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import type { EChartsOption } from 'echarts'
import {
  AlertCircle,
  CheckCircle2,
  Copy,
  Cpu,
  Database,
  Play,
  RefreshCw,
  ShieldCheck,
  UploadCloud,
} from 'lucide-react'
import { useMemo, useState } from 'react'
import { apiClient } from '../api/client'
import type {
  ProjectItem,
  RunSnapshotSummary,
  ScenarioNode,
  SimioRunResultResponse,
} from '../api/types'
import { EChartBox } from '../components/EChartBox'
import { KpiCard } from '../components/KpiCard'
import { useWorkspaceStore } from '../store/workspaceStore'

interface SimioLabPageProps {
  project: ProjectItem | undefined
  scenarios: ScenarioNode[]
  runs: RunSnapshotSummary[]
  onRefreshAll: () => void
}

type ChannelTab = 'mcp' | 'exchange'

const ISA95_TABLES = [
  'ManufacturingOrders',
  'Resources',
  'RoutingDestinations',
  'Routings',
  'Materials',
  'MaterialLots',
  'BillOfMaterials',
  'WorkInProcess',
  'ChangeoverMatrix',
] as const

export function SimioLabPage({
  project,
  scenarios,
  runs,
  onRefreshAll,
}: SimioLabPageProps) {
  const qc = useQueryClient()
  const { theme, pushToast } = useWorkspaceStore()
  const isDark = theme === 'dark'
  const gridColor = isDark ? '#1f2937' : '#e5e7eb'
  const textColor = isDark ? '#94a3b8' : '#475569'

  const [channelTab, setChannelTab] = useState<ChannelTab>('mcp')

  const defaultScenario =
    scenarios.find((s) => !s.parent_scenario_id)?.scenario_id ?? scenarios[0]?.scenario_id ?? ''
  const [scenarioId, setScenarioId] = useState<string>('')
  const effectiveScenarioId = scenarioId || defaultScenario

  const l1Runs = useMemo(() => runs.filter((r) => r.backend.startsWith('L1')), [runs])
  const [sourceRunId, setSourceRunId] = useState<string>('')

  const [mode, setMode] = useState<'plan' | 'sim' | 'experiment'>('plan')
  const [routingMode, setRoutingMode] = useState<'product' | 'order'>('product')

  // Channel 1: MCP params
  const [endpointUrl, setEndpointUrl] = useState<string>('http://localhost:51310/')
  const [contractVersion, setContractVersion] = useState<string>('1.0')
  const [expectedModelName, setExpectedModelName] = useState<string>('')
  const [maxOrders, setMaxOrders] = useState<string>('20')
  const [compareL1, setCompareL1] = useState<boolean>(true)
  const [persistL2, setPersistL2] = useState<boolean>(true)
  const [mcpError, setMcpError] = useState<string | null>(null)

  // Channel 2: Exchange workspace
  const [selectedBatchId, setSelectedBatchId] = useState<string>('')
  const [selectedTable, setSelectedTable] = useState<string>('ManufacturingOrders')

  // Shared comparison result
  const [latestResult, setLatestResult] = useState<SimioRunResultResponse | null>(null)

  const simioRunsQuery = useQuery({
    queryKey: ['simio-runs'],
    queryFn: apiClient.listSimioRuns,
  })
  const stagedRuns = useMemo(() => simioRunsQuery.data?.runs ?? [], [simioRunsQuery.data])
  const activeBatch =
    stagedRuns.find((r) => r.run_id === selectedBatchId) ?? stagedRuns[0] ?? null
  const activeBatchId = activeBatch?.run_id ?? ''

  const tablePreviewQuery = useQuery({
    queryKey: ['simio-table-page', activeBatchId, selectedTable],
    queryFn: () => apiClient.getSimioTablePage(activeBatchId, selectedTable, 0, 50),
    enabled: Boolean(channelTab === 'exchange' && activeBatchId && selectedTable),
  })

  const mcpMutation = useMutation({
    mutationFn: () => {
      setMcpError(null)
      const parsedMax = Number(maxOrders)
      return apiClient.runSimioMcp({
        project_id: project!.project_id,
        scenario_id: effectiveScenarioId,
        source_run_id: sourceRunId || null,
        endpoint_url: endpointUrl.trim() || 'http://localhost:51310/',
        mode,
        routing_mode: routingMode,
        expected_contract_version: contractVersion.trim() || '1.0',
        expected_model_name: expectedModelName.trim() || null,
        max_orders:
          maxOrders.trim() && Number.isFinite(parsedMax) && parsedMax > 0
            ? Math.round(parsedMax)
            : null,
        compare_l1: compareL1,
        persist: persistL2,
      })
    },
    onSuccess: (res) => {
      setLatestResult(res)
      if (res.persisted) {
        onRefreshAll()
      }
      pushToast(
        'success',
        `Simio MCP 闭环完成（${res.orders_count ?? res.wo_rows} 笔工单，Run: ${res.run_id}）`,
      )
    },
    onError: (err) => {
      const msg = err instanceof Error ? err.message : 'Simio MCP 执行失败'
      setMcpError(msg)
      pushToast('error', msg)
    },
  })

  const stageMutation = useMutation({
    mutationFn: () =>
      apiClient.stageSimioRun({
        project_id: project!.project_id,
        scenario_id: effectiveScenarioId,
        source_run_id: sourceRunId || null,
        mode,
        routing_mode: routingMode,
      }),
    onSuccess: (res) => {
      setSelectedBatchId(res.run_id)
      void qc.invalidateQueries({ queryKey: ['simio-runs'] })
      pushToast('success', `已暂存 ISA-95 交换批次：${res.run_id}`)
    },
    onError: (err) => {
      pushToast('error', err instanceof Error ? err.message : '暂存交换批次失败')
    },
  })

  const finalizeMutation = useMutation({
    mutationFn: (runId: string) => apiClient.finalizeSimioRun(runId, compareL1),
    onSuccess: (res) => {
      setLatestResult(res)
      onRefreshAll()
      pushToast('success', `已核验并落库 L2_SIMIO：${res.run_id}`)
    },
    onError: (err) => {
      pushToast('error', err instanceof Error ? err.message : 'Finalize 失败')
    },
  })

  const capCompareOption = useMemo<EChartsOption>(() => {
    const diffs = latestResult?.l1_vs_l2?.line_diffs ?? []
    return {
      tooltip: { trigger: 'axis', axisPointer: { type: 'shadow' } },
      legend: { top: 0, textStyle: { fontSize: 11, color: textColor } },
      grid: { left: 48, right: 20, top: 36, bottom: 32 },
      xAxis: {
        type: 'category',
        data: diffs.map((d) => d.line_id),
        axisLabel: { color: textColor, fontSize: 10 },
      },
      yAxis: {
        type: 'value',
        name: '有效产能比',
        min: 0,
        max: 1.05,
        splitLine: { lineStyle: { color: gridColor } },
        axisLabel: { color: textColor, fontSize: 10 },
      },
      series: [
        {
          name: 'L1 Python 有效产能比',
          type: 'bar',
          itemStyle: { color: '#2563eb' },
          data: diffs.map((d) => Number(d.l1_effective_cap_ratio.toFixed(4))),
        },
        {
          name: 'L2 Simio 有效产能比',
          type: 'bar',
          itemStyle: { color: '#059669' },
          data: diffs.map((d) => Number(d.l2_effective_cap_ratio.toFixed(4))),
        },
      ],
    }
  }, [latestResult, gridColor, textColor])

  const previewRows = tablePreviewQuery.data ?? []
  const previewColumns = useMemo(
    () => (previewRows.length > 0 ? Object.keys(previewRows[0]) : []),
    [previewRows],
  )

  const copyText = async (txt: string, label: string) => {
    try {
      await navigator.clipboard.writeText(txt)
      pushToast('success', `已复制${label}`)
    } catch {
      pushToast('info', txt)
    }
  }

  if (!project) {
    return (
      <div className="surface-card flex h-64 items-center justify-center text-sm text-[var(--text-muted)]">
        请先同步或选择一个工程以使用 Simio L2 联调工作台
      </div>
    )
  }

  const origin = typeof window !== 'undefined' ? window.location.origin : 'http://127.0.0.1:8000'
  const currentTableUrl = activeBatchId
    ? `${origin}/api/simio/runs/${activeBatchId}/tables/${selectedTable}?offset=0&limit=1000`
    : ''
  const currentOutputPushUrl = activeBatchId
    ? `${origin}/api/simio/runs/${activeBatchId}/outputs/ManufacturingOrdersOutput`
    : ''
  const diff = latestResult?.l1_vs_l2 ?? null

  return (
    <div className="space-y-4">
      {/* 1. 契约边界与通道切换头 */}
      <section className="surface-card p-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-2.5">
            <Cpu className="h-4 w-4 text-[var(--accent-primary)]" />
            <div>
              <h2 className="text-sm font-semibold">Simio L2 双通道车间联调工作台</h2>
              <p className="text-[11px] text-[var(--text-muted)]">
                ISA-95 ProductBased 9 表双向契约 · L1/L2 热切换与偏差对账
              </p>
            </div>
          </div>

          <div className="flex items-center gap-2 rounded-md bg-[var(--positive-soft)] px-2.5 py-1 text-[11px] font-medium text-[var(--positive)]">
            <ShieldCheck className="h-3.5 w-3.5" />
            <span>Pre-flight 安全门禁已启用 · 绝不自动覆盖保存 .spfx</span>
          </div>
        </div>

        {/* 公共上下文筛选与通道 Tab */}
        <div className="mt-3 flex flex-wrap items-end justify-between gap-3 border-t border-[var(--border-subtle)] pt-3">
          <div className="flex flex-wrap items-end gap-3">
            <div>
              <label className="mb-1 block text-[11px] text-[var(--text-muted)]">目标场景</label>
              <select
                value={effectiveScenarioId}
                onChange={(e) => setScenarioId(e.target.value)}
                className="h-8 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2 text-xs outline-none focus:border-[var(--accent-primary)]"
              >
                {scenarios.map((s) => (
                  <option key={s.scenario_id} value={s.scenario_id}>
                    {s.scenario_id}
                  </option>
                ))}
              </select>
            </div>

            <div>
              <label className="mb-1 block text-[11px] text-[var(--text-muted)]">源工单批次（可选）</label>
              <select
                value={sourceRunId}
                onChange={(e) => setSourceRunId(e.target.value)}
                className="h-8 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2 text-xs outline-none focus:border-[var(--accent-primary)]"
              >
                <option value="">自动基于当前场景生成快循环工单</option>
                {l1Runs.map((r) => (
                  <option key={r.run_id} value={r.run_id}>
                    {r.run_id} ({r.scenario_id})
                  </option>
                ))}
              </select>
            </div>

            <div>
              <label className="mb-1 block text-[11px] text-[var(--text-muted)]">运行模式</label>
              <select
                value={mode}
                onChange={(e) => setMode(e.target.value as 'plan' | 'sim' | 'experiment')}
                className="h-8 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2 text-xs outline-none focus:border-[var(--accent-primary)]"
              >
                <option value="plan">plan · 确定性 RPS 排程</option>
                <option value="sim">sim · 随机仿真单次运行</option>
                <option value="experiment">experiment · 实验多复制批跑</option>
              </select>
            </div>

            <div>
              <label className="mb-1 block text-[11px] text-[var(--text-muted)]">工艺口径</label>
              <select
                value={routingMode}
                onChange={(e) => setRoutingMode(e.target.value as 'product' | 'order')}
                className="h-8 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2 text-xs outline-none focus:border-[var(--accent-primary)]"
              >
                <option value="product">product (默认 ProductBased)</option>
                <option value="order">order (工单专属工艺)</option>
              </select>
            </div>
          </div>

          <div className="flex gap-1 rounded-lg bg-[var(--bg-surface-muted)] p-1">
            <button
              type="button"
              onClick={() => setChannelTab('mcp')}
              className={`rounded-md px-3 py-1 text-xs font-medium transition-colors ${
                channelTab === 'mcp'
                  ? 'bg-[var(--bg-surface)] text-[var(--accent-primary)] shadow-xs'
                  : 'text-[var(--text-secondary)] hover:text-[var(--text-primary)]'
              }`}
            >
              通道 1：MCP 直连闭环
            </button>
            <button
              type="button"
              onClick={() => setChannelTab('exchange')}
              className={`rounded-md px-3 py-1 text-xs font-medium transition-colors ${
                channelTab === 'exchange'
                  ? 'bg-[var(--bg-surface)] text-[var(--accent-primary)] shadow-xs'
                  : 'text-[var(--text-secondary)] hover:text-[var(--text-primary)]'
              }`}
            >
              通道 2：Web API / 文件交换
            </button>
          </div>
        </div>
      </section>

      {/* 2A. 通道 1：Simio Desktop MCP 直连闭环 */}
      {channelTab === 'mcp' && (
        <section className="surface-card p-4">
          <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[var(--border-subtle)] pb-3">
            <div>
              <h3 className="text-sm font-semibold">通道 1 · Simio Desktop Interactive MCP 直连</h3>
              <p className="text-[11px] text-[var(--text-muted)]">
                先读取目标模型 ModelProperty 校验契约版本，再写入内存临时行执行并回收 ManufacturingOrdersOutput 与日志。
              </p>
            </div>
            <button
              type="button"
              disabled={!effectiveScenarioId || mcpMutation.isPending}
              onClick={() => mcpMutation.mutate()}
              className="inline-flex h-8 items-center gap-1.5 rounded-md bg-[var(--accent-primary)] px-4 text-xs font-medium text-white hover:bg-[var(--accent-primary-hover)] disabled:opacity-50"
            >
              <Play className="h-3.5 w-3.5" />
              {mcpMutation.isPending ? '正在调用 Simio MCP...' : '执行 MCP 排产并与 L1 对账'}
            </button>
          </div>

          <div className="mt-3 grid grid-cols-1 gap-3 md:grid-cols-5">
            <div className="md:col-span-2">
              <label className="mb-1 block text-[11px] text-[var(--text-muted)]">Simio MCP 端点 URL</label>
              <input
                type="text"
                value={endpointUrl}
                onChange={(e) => setEndpointUrl(e.target.value)}
                className="mono h-8 w-full rounded-md border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2 text-xs outline-none focus:border-[var(--accent-primary)]"
              />
            </div>

            <div>
              <label className="mb-1 block text-[11px] text-[var(--text-muted)]">契约版本门禁</label>
              <input
                type="text"
                value={contractVersion}
                onChange={(e) => setContractVersion(e.target.value)}
                className="mono h-8 w-full rounded-md border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2 text-xs outline-none focus:border-[var(--accent-primary)]"
              />
            </div>

            <div>
              <label className="mb-1 block text-[11px] text-[var(--text-muted)]">预期模型名（可选）</label>
              <input
                type="text"
                placeholder="留空不校验名称"
                value={expectedModelName}
                onChange={(e) => setExpectedModelName(e.target.value)}
                className="mono h-8 w-full rounded-md border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2 text-xs outline-none focus:border-[var(--accent-primary)]"
              />
            </div>

            <div>
              <label className="mb-1 block text-[11px] text-[var(--text-muted)]">工单采样上限 (max_orders)</label>
              <input
                type="number"
                min={1}
                placeholder="留空传全部"
                value={maxOrders}
                onChange={(e) => setMaxOrders(e.target.value)}
                className="num h-8 w-full rounded-md border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2 text-xs outline-none focus:border-[var(--accent-primary)]"
              />
            </div>
          </div>

          <div className="mt-3 flex flex-wrap items-center gap-5 text-xs text-[var(--text-secondary)]">
            <label className="inline-flex cursor-pointer items-center gap-1.5">
              <input
                type="checkbox"
                checked={compareL1}
                onChange={(e) => setCompareL1(e.target.checked)}
              />
              <span>同步执行同批工单 L1 Python 基准对比</span>
            </label>
            <label className="inline-flex cursor-pointer items-center gap-1.5">
              <input
                type="checkbox"
                checked={persistL2}
                onChange={(e) => setPersistL2(e.target.checked)}
              />
              <span>结果写入工程库 (backend = L2_SIMIO)</span>
            </label>
          </div>

          {mcpError && (
            <div className="mt-3 flex items-start gap-2.5 rounded-lg border border-[var(--danger)] bg-[var(--danger-soft)] p-3 text-xs text-[var(--danger)]">
              <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" />
              <div>
                <div className="font-semibold">Simio MCP 未执行或被安全门禁拦截</div>
                <div className="mt-0.5">{mcpError}</div>
                <div className="mt-1 text-[11px] opacity-85">
                  请确认本机 Simio 桌面端已打开参考模板且 Interactive MCP 已启用（默认 http://localhost:51310/），并声明了目标 AnyloContractVersion 属性；若无实时桌面环境，可切换至「通道 2：Web API / 文件交换」暂存与预览 ISA-95 契约表。
                </div>
              </div>
            </div>
          )}
        </section>
      )}

      {/* 2B. 通道 2：CSV / JSON / Web API 交换工作台 */}
      {channelTab === 'exchange' && (
        <section className="grid grid-cols-1 gap-4 lg:grid-cols-12">
          {/* 左栏：已暂存批次管理 */}
          <div className="surface-card flex flex-col p-4 lg:col-span-4">
            <div className="flex items-center justify-between gap-2 border-b border-[var(--border-subtle)] pb-2.5">
              <div className="flex items-center gap-1.5">
                <Database className="h-4 w-4 text-[var(--accent-primary)]" />
                <h3 className="text-sm font-semibold">ISA-95 交换批次</h3>
              </div>
              <div className="flex items-center gap-1.5">
                <button
                  type="button"
                  onClick={() => void simioRunsQuery.refetch()}
                  title="刷新批次列表"
                  className="inline-flex h-7 w-7 items-center justify-center rounded border border-[var(--border-subtle)] text-[var(--text-secondary)] hover:bg-[var(--bg-surface-muted)]"
                >
                  <RefreshCw className={`h-3.5 w-3.5 ${simioRunsQuery.isFetching ? 'animate-spin' : ''}`} />
                </button>
                <button
                  type="button"
                  disabled={!effectiveScenarioId || stageMutation.isPending}
                  onClick={() => stageMutation.mutate()}
                  className="inline-flex h-7 items-center gap-1 rounded-md bg-[var(--accent-primary)] px-2.5 text-xs font-medium text-white hover:bg-[var(--accent-primary-hover)] disabled:opacity-50"
                >
                  <UploadCloud className="h-3.5 w-3.5" />
                  {stageMutation.isPending ? '暂存中...' : '暂存新批次'}
                </button>
              </div>
            </div>

            <div className="mt-3 max-h-[360px] flex-1 space-y-2 overflow-y-auto pr-1">
              {stagedRuns.length === 0 ? (
                <div className="rounded-md bg-[var(--bg-surface-muted)] p-4 text-center text-xs text-[var(--text-muted)]">
                  暂无暂存批次，请点击右上角「暂存新批次」生成 ISA-95 8 表交换包。
                </div>
              ) : (
                stagedRuns.map((item) => {
                  const selected = item.run_id === activeBatchId
                  return (
                    <button
                      key={item.run_id}
                      type="button"
                      onClick={() => setSelectedBatchId(item.run_id)}
                      className={`w-full rounded-lg border p-2.5 text-left transition-colors ${
                        selected
                          ? 'border-[var(--accent-primary)] bg-[var(--accent-primary-soft)]'
                          : 'border-[var(--border-subtle)] bg-[var(--bg-surface-muted)] hover:border-[var(--border-strong)]'
                      }`}
                    >
                      <div className="flex items-center justify-between gap-2">
                        <span className="mono truncate text-xs font-semibold text-[var(--text-primary)]">
                          {item.run_id}
                        </span>
                        <span
                          className={`shrink-0 rounded px-1.5 py-0.5 text-[10px] font-medium ${
                            item.has_outputs
                              ? 'bg-[var(--positive-soft)] text-[var(--positive)]'
                              : 'bg-[var(--warning-soft)] text-[var(--warning)]'
                          }`}
                        >
                          {item.has_outputs ? '输出就绪' : '待回传'}
                        </span>
                      </div>
                      <div className="mt-1 flex items-center justify-between text-[11px] text-[var(--text-muted)]">
                        <span>
                          {item.scenario_id} · {item.mode}/{item.routing_mode}
                        </span>
                        <span className="num">
                          工单 {item.table_row_counts.ManufacturingOrders ?? 0} 行
                        </span>
                      </div>
                    </button>
                  )
                })
              )}
            </div>

            {activeBatch && (
              <div className="mt-3 border-t border-[var(--border-subtle)] pt-3">
                <button
                  type="button"
                  disabled={!activeBatch.has_outputs || finalizeMutation.isPending}
                  onClick={() => finalizeMutation.mutate(activeBatch.run_id)}
                  className="inline-flex h-8 w-full items-center justify-center gap-1.5 rounded-md bg-[var(--positive)] px-3 text-xs font-medium text-white hover:opacity-90 disabled:opacity-45"
                >
                  <CheckCircle2 className="h-3.5 w-3.5" />
                  {finalizeMutation.isPending
                    ? '核验落库中...'
                    : activeBatch.has_outputs
                      ? 'Finalize 核验并落库 (L2_SIMIO)'
                      : '等待 Simio 回传结果后可 Finalize'}
                </button>
              </div>
            )}
          </div>

          {/* 右栏：ISA-95 8 表预览 & Web API 连接器端点 */}
          <div className="surface-card flex flex-col p-4 lg:col-span-8">
            {!activeBatch ? (
              <div className="flex h-64 items-center justify-center text-xs text-[var(--text-muted)]">
                请先在左侧选择或暂存一个 ISA-95 交换批次
              </div>
            ) : (
              <>
                {/* 8 张 ISA-95 标准表标签页 */}
                <div className="flex flex-wrap gap-1.5 border-b border-[var(--border-subtle)] pb-2.5">
                  {ISA95_TABLES.map((tbl) => {
                    const cnt = activeBatch.table_row_counts[tbl] ?? 0
                    const active = selectedTable === tbl
                    return (
                      <button
                        key={tbl}
                        type="button"
                        onClick={() => setSelectedTable(tbl)}
                        className={`rounded-md px-2 py-1 text-[11px] font-medium transition-colors ${
                          active
                            ? 'bg-[var(--accent-primary)] text-white'
                            : 'bg-[var(--bg-surface-muted)] text-[var(--text-secondary)] hover:text-[var(--text-primary)]'
                        }`}
                      >
                        {tbl} <span className="num opacity-80">({cnt})</span>
                      </button>
                    )
                  })}
                </div>

                {/* Web API 连接器端点指引 */}
                <div className="mt-2.5 grid grid-cols-1 gap-2 md:grid-cols-2">
                  <div className="flex min-w-0 items-center justify-between gap-2 overflow-hidden rounded bg-[var(--bg-surface-muted)] px-2.5 py-1.5 text-[11px]">
                    <div className="min-w-0 flex-1 overflow-hidden">
                      <span className="font-medium text-[var(--text-secondary)]">Importer GET：</span>
                      <span
                        className="mono block truncate text-[var(--text-muted)]"
                        title={currentTableUrl}
                      >
                        {currentTableUrl}
                      </span>
                    </div>
                    <button
                      type="button"
                      onClick={() => void copyText(currentTableUrl, 'Importer URL')}
                      className="shrink-0 text-[var(--accent-primary)] hover:opacity-80"
                    >
                      <Copy className="h-3.5 w-3.5" />
                    </button>
                  </div>

                  <div className="flex min-w-0 items-center justify-between gap-2 overflow-hidden rounded bg-[var(--bg-surface-muted)] px-2.5 py-1.5 text-[11px]">
                    <div className="min-w-0 flex-1 overflow-hidden">
                      <span className="font-medium text-[var(--text-secondary)]">Exporter POST：</span>
                      <span
                        className="mono block truncate text-[var(--text-muted)]"
                        title={currentOutputPushUrl}
                      >
                        {currentOutputPushUrl}
                      </span>
                    </div>
                    <button
                      type="button"
                      onClick={() => void copyText(currentOutputPushUrl, 'Exporter URL')}
                      className="shrink-0 text-[var(--accent-primary)] hover:opacity-80"
                    >
                      <Copy className="h-3.5 w-3.5" />
                    </button>
                  </div>
                </div>

                {/* 表格实时数据预览 */}
                <div className="mt-3 max-h-[340px] flex-1 overflow-auto rounded border border-[var(--border-subtle)]">
                  {tablePreviewQuery.isLoading ? (
                    <div className="p-6 text-center text-xs text-[var(--text-muted)]">正在读取表数据...</div>
                  ) : tablePreviewQuery.isError ? (
                    <div className="p-6 text-center text-xs text-[var(--danger)]">
                      读取表 {selectedTable} 失败：
                      {tablePreviewQuery.error instanceof Error
                        ? tablePreviewQuery.error.message
                        : '请求失败'}
                    </div>
                  ) : previewRows.length === 0 ? (
                    <div className="p-6 text-center text-xs text-[var(--text-muted)]">
                      表 {selectedTable} 当前为空（0 行）
                    </div>
                  ) : (
                    <table className="w-full text-left text-[11px]">
                      <thead className="sticky top-0 bg-[var(--bg-surface-muted)]">
                        <tr className="border-b border-[var(--border-subtle)] text-[var(--text-muted)]">
                          {previewColumns.map((col) => (
                            <th key={col} className="mono whitespace-nowrap px-2.5 py-1.5 font-medium">
                              {col}
                            </th>
                          ))}
                        </tr>
                      </thead>
                      <tbody className="divide-y divide-[var(--border-subtle)]">
                        {previewRows.map((row, idx) => (
                          <tr key={idx} className="hover:bg-[var(--bg-surface-hover)]">
                            {previewColumns.map((col) => (
                              <td
                                key={col}
                                className="mono max-w-[220px] truncate whitespace-nowrap px-2.5 py-1.5"
                                title={String(row[col] ?? '')}
                              >
                                {row[col] === null || row[col] === undefined ? '' : String(row[col])}
                              </td>
                            ))}
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  )}
                </div>
              </>
            )}
          </div>
        </section>
      )}

      {/* 3. L1 Python vs L2 Simio 交叉对账结果看板 */}
      {latestResult && (
        <section className="space-y-4">
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-4">
            <KpiCard
              label="L2 Simio 工单完成量"
              value={diff ? diff.l2.completed_qty : latestResult.wo_rows}
              unit={diff ? 'pcs' : '单'}
              subtitle={`Run: ${latestResult.run_id} · 工单反馈 ${latestResult.wo_rows} 行`}
            />
            <KpiCard
              label="换型损耗工时 Δ (L2 - L1)"
              value={diff ? diff.deltas.changeover_hours : null}
              unit="h"
              better="lower"
              subtitle={
                diff ? `L1 ${diff.l1.changeover_hours}h vs L2 ${diff.l2.changeover_hours}h` : undefined
              }
            />
            <KpiCard
              label="平均延误偏差 Δ (L2 - L1)"
              value={diff ? diff.deltas.avg_delay_minutes : null}
              unit="min"
              better="lower"
              subtitle={
                diff
                  ? `L1 ${diff.l1.avg_delay_minutes}min vs L2 ${diff.l2.avg_delay_minutes}min`
                  : undefined
              }
            />
            <KpiCard
              label="产线有效产能比最大偏差"
              value={diff ? diff.deltas.max_line_cap_ratio_diff * 100 : null}
              unit="%"
              better="lower"
              subtitle={
                diff
                  ? `L2 OTIF ${(diff.l2.otif_ratio * 100).toFixed(1)}% vs L1 ${(diff.l1.otif_ratio * 100).toFixed(1)}%`
                  : undefined
              }
            />
          </div>

          {diff && (
            <div className="grid grid-cols-1 gap-4 lg:grid-cols-12">
              <div className="surface-card p-4 lg:col-span-6">
                <h3 className="mb-2 text-sm font-semibold">各产线有效产能比对比 (L1 vs L2)</h3>
                <EChartBox option={capCompareOption} height={280} />
              </div>

              <div className="surface-card p-4 lg:col-span-6">
                <h3 className="mb-2 text-sm font-semibold">L1 Python vs L2 Simio 指标汇总</h3>
                <div className="overflow-x-auto">
                  <table className="w-full text-left text-xs">
                    <thead>
                      <tr className="border-b border-[var(--border-subtle)] text-[var(--text-muted)]">
                        <th className="py-2 pr-2">校核指标</th>
                        <th className="py-2 pr-2 text-right">L1 Python</th>
                        <th className="py-2 pr-2 text-right">L2 Simio</th>
                        <th className="py-2 text-right">Δ (L2 - L1)</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-[var(--border-subtle)]">
                      <tr>
                        <td className="py-2 pr-2">完成工单数</td>
                        <td className="num py-2 pr-2 text-right">{diff.l1.orders}</td>
                        <td className="num py-2 pr-2 text-right">{diff.l2.orders}</td>
                        <td className="num py-2 text-right">{diff.l2.orders - diff.l1.orders}</td>
                      </tr>
                      <tr>
                        <td className="py-2 pr-2">完成总产量</td>
                        <td className="num py-2 pr-2 text-right">{diff.l1.completed_qty}</td>
                        <td className="num py-2 pr-2 text-right">{diff.l2.completed_qty}</td>
                        <td className="num py-2 text-right">
                          {(diff.l2.completed_qty - diff.l1.completed_qty).toFixed(2)}
                        </td>
                      </tr>
                      <tr>
                        <td className="py-2 pr-2">总换型工时 (h)</td>
                        <td className="num py-2 pr-2 text-right">{diff.l1.changeover_hours}</td>
                        <td className="num py-2 pr-2 text-right">{diff.l2.changeover_hours}</td>
                        <td className="num py-2 text-right">{diff.deltas.changeover_hours}</td>
                      </tr>
                      <tr>
                        <td className="py-2 pr-2">平均延误 (min)</td>
                        <td className="num py-2 pr-2 text-right">{diff.l1.avg_delay_minutes}</td>
                        <td className="num py-2 pr-2 text-right">{diff.l2.avg_delay_minutes}</td>
                        <td className="num py-2 text-right">{diff.deltas.avg_delay_minutes}</td>
                      </tr>
                      <tr>
                        <td className="py-2 pr-2">准时完工率 (OTIF)</td>
                        <td className="num py-2 pr-2 text-right">
                          {(diff.l1.otif_ratio * 100).toFixed(1)}%
                        </td>
                        <td className="num py-2 pr-2 text-right">
                          {(diff.l2.otif_ratio * 100).toFixed(1)}%
                        </td>
                        <td className="num py-2 text-right">
                          {(diff.deltas.otif_ratio * 100).toFixed(1)}%
                        </td>
                      </tr>
                      <tr>
                        <td className="py-2 pr-2">平均有效产能比</td>
                        <td className="num py-2 pr-2 text-right">
                          {(diff.l1.avg_effective_cap_ratio * 100).toFixed(2)}%
                        </td>
                        <td className="num py-2 pr-2 text-right">
                          {(diff.l2.avg_effective_cap_ratio * 100).toFixed(2)}%
                        </td>
                        <td className="num py-2 text-right">
                          {(diff.deltas.avg_effective_cap_ratio * 100).toFixed(2)}%
                        </td>
                      </tr>
                    </tbody>
                  </table>
                </div>
              </div>
            </div>
          )}
        </section>
      )}
    </div>
  )
}
